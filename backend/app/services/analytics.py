"""Аналитика рынка по накопленной истории цен.

Что считается за период (7 / 30 / 90 дней, но не раньше начала наблюдения за магазином):
  * кто чаще снижает цены — снижения и повышения цен по магазинам (из них — начало и конец акций);
  * что дорожает — изменение регулярной цены (старая цена, если идёт акция, иначе текущая)
    по категориям и товары с самым большим ростом;
  * как меняется стоимость корзины — индекс цен магазина: средняя по товарам доля
    «цена сейчас / цена в начале периода» (×100) для товаров, которые продавались весь период;
  * где акции настоящие — итоги проверки скидок (services/discounts.py) по магазинам.

Тяжёлые подсчёты выполняет база (оконные функции, группировки), в приложение приходят
только итоги — это экономит трафик с удалённой базой. Результат кэшируется на 20 минут.

Аналитика — по продуктовым магазинам (Store.kind = grocery): цены техники другого порядка
и исказили бы индексы и средние по рынку продуктов.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import and_, case, distinct, func, or_, select
from sqlalchemy.orm import Session

from ..models import Category, PriceHistory, Product, Store, StoreProduct
from ..timeutil import iso, utcnow
from . import discounts

PERIODS = (7, 30, 90)
CACHE_TTL = timedelta(minutes=20)
FIRST_RUN_SLACK = timedelta(hours=2)   # первый сбор магазина целиком попадает в начало наблюдения
MIN_SPAN = timedelta(hours=6)          # меньше — сравнивать нечего
EPS = 0.005

_cache: dict[int, tuple[datetime, dict]] = {}


def clear_cache() -> None:
    _cache.clear()


def overview(session: Session, days: int, now: datetime | None = None, use_cache: bool = True) -> dict:
    now = now or utcnow()
    hit = _cache.get(days)
    if use_cache and hit and hit[0] > now:
        return hit[1]
    data = _build(session, days, now)
    _cache[days] = (now + CACHE_TTL, data)
    return data


# ---------------------------------------------------------------------------- сборка

def _build(session: Session, days: int, now: datetime) -> dict:
    since = now - timedelta(days=days)
    stores = list(session.scalars(select(Store).where(_grocery_store()).order_by(Store.id)))
    first_seen = dict(session.execute(
        select(StoreProduct.store_id, func.min(PriceHistory.recorded_at))
        .join(StoreProduct, StoreProduct.id == PriceHistory.store_product_id)
        .group_by(StoreProduct.store_id)).all())
    active = dict(session.execute(
        select(StoreProduct.store_id, func.count())
        .where(StoreProduct.is_active.is_(True), StoreProduct.price.is_not(None))
        .group_by(StoreProduct.store_id)).all())
    moves = _price_moves(session, since)
    disc = _discount_summary(session, now)
    categories = {c.id: c for c in session.scalars(select(Category))}

    out_stores = []
    cat_acc: dict[int | None, list[float]] = defaultdict(lambda: [0, 0, 0, 0.0])
    risers: list[dict] = []
    for st in stores:
        base = None
        if st.id in first_seen:
            base = max(since, first_seen[st.id] + FIRST_RUN_SLACK)
            if now - base < MIN_SPAN:
                base = None
        reg = _regular_changes(session, st.id, base) if base else None
        idx = _cost_index(session, st.id, base, now) if base else None
        if reg:
            for cid, n, up, down, avg in reg["by_category"]:
                acc = cat_acc[cid]
                acc[0] += n
                acc[1] += up
                acc[2] += down
                acc[3] += (avg or 0.0) * n
            risers.extend(dict(r, store=st.code) for r in reg["risers"])
        m = moves.get(st.id, {})
        out_stores.append({
            "code": st.code, "name": st.name, "color": st.color,
            "active_offers": active.get(st.id, 0),
            "observed_since": iso(first_seen.get(st.id)),
            "period_from": iso(base),
            "moves": m or _empty_moves(),
            "regular": {k: reg[k] for k in ("panel", "up", "down", "avg_change_pct")} if reg else None,
            "index": idx,
            "discounts": disc["by_store"].get(st.id, _empty_disc()),
        })

    cats = []
    for cid, (n, up, down, s) in cat_acc.items():
        if n < 5:
            continue
        c = categories.get(cid)
        cats.append({"slug": c.slug if c else None, "name": c.name if c else "Без категории", "panel": int(n),
                     "up": int(up), "down": int(down), "avg_change_pct": round(s / n * 100, 2)})
    cats.sort(key=lambda c: -c["avg_change_pct"])
    risers.sort(key=lambda r: -r["change_pct"])

    observed = [t for t in first_seen.values() if t]
    return {
        "days": days,
        "generated_at": iso(now),
        "since": iso(since),
        "observed_since": iso(min(observed)) if observed else None,
        "stores": out_stores,
        "categories": cats,
        "risers": _with_products(session, risers[:12]),
        "real_discounts": disc["real_top"],
        "method": {"discount_window_days": discounts.LOOKBACK.days,
                   "discount_tolerance_pp": discounts.TOLERANCE_PP},
    }


def _empty_moves() -> dict:
    return {"drops": 0, "rises": 0, "items_down": 0, "items_up": 0, "avg_drop_pct": None,
            "avg_rise_pct": None, "promo_starts": 0, "promo_ends": 0}


def _empty_disc() -> dict:
    return {"discounted": 0, "avg_claimed_pct": None, "real": 0, "inflated": 0, "no_drop": 0,
            "unverified": 0, "compared": 0, "cheapest": 0}


# ---------------------------------------------------------------------------- снижения и повышения

def _price_moves(session: Session, since: datetime) -> dict[int, dict]:
    ph = PriceHistory
    order = (ph.recorded_at, ph.id)
    changed = select(ph.store_product_id).where(ph.recorded_at >= since, ph.event == "price")
    sub = (select(ph.store_product_id.label("sid"), ph.recorded_at.label("t"), ph.event.label("event"),
                  ph.price.label("price"), ph.old_price.label("old"),
                  func.lag(ph.price).over(partition_by=ph.store_product_id, order_by=order).label("prev"),
                  func.lag(ph.old_price).over(partition_by=ph.store_product_id, order_by=order).label("prev_old"))
           .where(ph.store_product_id.in_(changed))).subquery()
    down = sub.c.price < sub.c.prev - EPS
    up = sub.c.price > sub.c.prev + EPS
    promo_start = and_(down, sub.c.old.is_not(None), sub.c.prev_old.is_(None))
    promo_end = and_(up, sub.c.old.is_(None), sub.c.prev_old.is_not(None))
    rows = session.execute(
        select(StoreProduct.store_id,
               func.sum(case((down, 1), else_=0)),
               func.sum(case((up, 1), else_=0)),
               func.count(distinct(case((down, sub.c.sid)))),
               func.count(distinct(case((up, sub.c.sid)))),
               func.avg(case((down, (sub.c.prev - sub.c.price) / sub.c.prev))),
               func.avg(case((up, (sub.c.price - sub.c.prev) / sub.c.prev))),
               func.sum(case((promo_start, 1), else_=0)),
               func.sum(case((promo_end, 1), else_=0)))
        .join(StoreProduct, StoreProduct.id == sub.c.sid)
        .where(sub.c.t >= since, sub.c.event == "price", sub.c.prev.is_not(None), sub.c.prev > 0)
        .group_by(StoreProduct.store_id))
    out = {}
    for sid, drops, rises, items_down, items_up, avg_drop, avg_rise, p_start, p_end in rows:
        out[sid] = {
            "drops": int(drops or 0), "rises": int(rises or 0),
            "items_down": int(items_down or 0), "items_up": int(items_up or 0),
            "avg_drop_pct": round(float(avg_drop) * 100, 1) if avg_drop is not None else None,
            "avg_rise_pct": round(float(avg_rise) * 100, 1) if avg_rise is not None else None,
            "promo_starts": int(p_start or 0), "promo_ends": int(p_end or 0),
        }
    return out


# ---------------------------------------------------------------------------- регулярная цена

def _start_points(store_id: int, base: datetime):
    """Последняя точка истории каждого предложения магазина на момент base."""
    ph = PriceHistory
    rn = func.row_number().over(partition_by=ph.store_product_id, order_by=(ph.recorded_at.desc(), ph.id.desc()))
    return (select(ph.store_product_id.label("sid"), ph.event.label("event"), ph.price.label("price"),
                   func.coalesce(ph.old_price, ph.price).label("reg"), rn.label("rn"))
            .join(StoreProduct, StoreProduct.id == ph.store_product_id)
            .where(StoreProduct.store_id == store_id, ph.recorded_at <= base)).subquery()


def _panel(start):
    """Товары, которые продавались и в начале периода, и сейчас (уценка не учитывается)."""
    sp = StoreProduct
    return and_(start.c.rn == 1, start.c.event != "disappeared", start.c.price.is_not(None), start.c.price > 0,
                start.c.reg > 0, sp.is_active.is_(True), sp.price.is_not(None), sp.is_markdown.is_(False))


def _regular_changes(session: Session, store_id: int, base: datetime) -> dict | None:
    sp = StoreProduct
    start = _start_points(store_id, base)
    reg0 = start.c.reg
    reg1 = func.coalesce(sp.old_price, sp.price)
    up = reg1 > reg0 * (1 + EPS)
    down = reg1 < reg0 * (1 - EPS)
    by_cat = list(session.execute(
        select(sp.category_id, func.count(), func.sum(case((up, 1), else_=0)), func.sum(case((down, 1), else_=0)),
               func.avg(reg1 / reg0 - 1))
        .select_from(sp).join(start, start.c.sid == sp.id).where(_panel(start))
        .group_by(sp.category_id)))
    panel = sum(int(r[1]) for r in by_cat)
    if not panel:
        return None
    ups = sum(int(r[2] or 0) for r in by_cat)
    downs = sum(int(r[3] or 0) for r in by_cat)
    avg = sum((r[4] or 0.0) * r[1] for r in by_cat) / panel
    rows = session.execute(
        select(sp.id, sp.product_id, reg0, reg1)
        .select_from(sp).join(start, start.c.sid == sp.id)
        .where(_panel(start), reg1 > reg0 * 1.01, reg0 >= 100)
        .order_by((reg1 / reg0).desc()).limit(12))
    risers = [{"offer_id": oid, "product_id": pid, "from": round(float(a), 2), "to": round(float(b), 2),
               "change_pct": round((float(b) / float(a) - 1) * 100, 1)} for oid, pid, a, b in rows]
    return {
        "panel": panel, "up": ups, "down": downs, "avg_change_pct": round(avg * 100, 2),
        "by_category": [(r[0], int(r[1]), int(r[2] or 0), int(r[3] or 0), float(r[4] or 0.0)) for r in by_cat],
        "risers": risers,
    }


# ---------------------------------------------------------------------------- индекс стоимости корзины

def _grid(base: datetime, now: datetime) -> list[datetime]:
    step = timedelta(hours=6) if now - base <= timedelta(days=3) else timedelta(days=1)
    pts = []
    t = base
    while t < now - step / 4:
        pts.append(t)
        t += step
    pts.append(now)
    return pts


def _cost_index(session: Session, store_id: int, base: datetime, now: datetime) -> dict | None:
    """Индекс цен (с учётом акций): 100 — уровень цен в начале периода."""
    sp = StoreProduct
    ph = PriceHistory
    start = _start_points(store_id, base)
    panel_ids = select(sp.id).select_from(sp).join(start, start.c.sid == sp.id).where(_panel(start))
    panel = session.scalar(select(func.count()).select_from(panel_ids.subquery())) or 0
    if not panel:
        return None
    changed = list(session.scalars(
        select(ph.store_product_id).where(ph.store_product_id.in_(panel_ids), ph.recorded_at > base).distinct()))
    grid = _grid(base, now)
    sums = [0.0] * len(grid)
    if changed:
        points = discounts.load_points(session, changed)
        for pts in points.values():
            pts.sort(key=lambda p: p.t)
            known = [p for p in pts if p.price is not None and p.event != "disappeared"]
            base_price = next((p.price for p in reversed(known) if p.t <= base), None)
            if not base_price:
                continue
            j = 0
            cur = base_price
            for gi, gt in enumerate(grid):
                while j < len(known) and known[j].t <= gt:
                    cur = known[j].price
                    j += 1
                sums[gi] += cur / base_price - 1
    values = [round(100 + s / panel * 100, 3) for s in sums]
    return {"panel": panel, "changed": len(changed),
            "points": [{"t": iso(t), "value": v} for t, v in zip(grid, values)],
            "change_pct": round(values[-1] - 100, 2)}


# ---------------------------------------------------------------------------- проверка скидок

def _grocery_store():
    return or_(Store.kind.is_(None), Store.kind == "grocery")


def _discount_summary(session: Session, now: datetime) -> dict:
    sp = StoreProduct
    ph = PriceHistory
    cond = and_(sp.is_active.is_(True), sp.price.is_not(None), sp.old_price.is_not(None),
                sp.old_price > sp.price + EPS, sp.is_markdown.is_(False),
                sp.store_id.in_(select(Store.id).where(_grocery_store())))
    by_store: dict[int, dict] = {}
    for sid, n, avg in session.execute(select(sp.store_id, func.count(), func.avg(sp.discount_pct))
                                       .where(cond).group_by(sp.store_id)):
        d = _empty_disc()
        d.update(discounted=int(n), avg_claimed_pct=round(float(avg), 1) if avg is not None else None,
                 unverified=int(n))
        by_store[sid] = d
    # Проверить можно только товары, которые мы видели без скидки (или до исчезновения из каталога):
    # остальные появились уже со скидкой, их историю читать незачем.
    cand_ids = (select(ph.store_product_id).join(sp, sp.id == ph.store_product_id)
                .where(cond, or_(ph.old_price.is_(None), ph.event == "disappeared")).distinct())
    cands = list(session.execute(select(sp.id, sp.store_id, sp.product_id, sp.price, sp.old_price)
                                 .where(sp.id.in_(cand_ids))))
    points = discounts.load_points(session, [c[0] for c in cands])
    real = []
    for oid, sid, pid, price, old in cands:
        res = discounts.check_discount(points.get(oid, []), price, old, now)
        if not res or res["status"] == discounts.UNVERIFIED:
            continue
        d = by_store[sid]
        d[res["status"]] += 1
        d["unverified"] -= 1
        if res["status"] == discounts.REAL and pid:
            real.append((res["real_pct"], pid, oid))
    # Акционная цена ниже, чем у других магазинов (по товарам, которые есть в нескольких магазинах)
    for sid, n, cheapest in session.execute(
            select(sp.store_id, func.count(), func.sum(case((sp.price <= Product.best_price + EPS, 1), else_=0)))
            .join(Product, Product.id == sp.product_id)
            .where(cond, Product.has_comparison.is_(True)).group_by(sp.store_id)):
        if sid in by_store:
            by_store[sid].update(compared=int(n), cheapest=int(cheapest or 0))
    real.sort(reverse=True)
    seen, top = set(), []
    for _pct, pid, _oid in real:
        if pid not in seen:
            seen.add(pid)
            top.append(pid)
        if len(top) >= 8:
            break
    return {"by_store": by_store, "real_top": top}


def _with_products(session: Session, risers: list[dict]) -> list[dict]:
    ids = {r["product_id"] for r in risers if r["product_id"]}
    if not ids:
        return []
    prods = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(ids)))}
    out = []
    for r in risers:
        p = prods.get(r["product_id"])
        if p is None or p.is_hidden:
            continue
        out.append(dict(r, name=p.name, size_text=p.size_text, image_url=p.image_url))
    return out
