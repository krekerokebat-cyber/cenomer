"""Архив акций: завершившиеся скидки и то, как часто магазины их повторяют.

Источник — таблица discount_history (DiscountEpisode). Если цена меняется посреди акции, период
скидки делится на части: старая часть закрывается в тот же момент, когда начинается новая. Для
архива такие части склеиваются в одну акцию:
  * начало акции — часть, у которой нет предшественника (ended_at другой части ≠ её started_at);
  * конец акции — закрытая часть, у которой нет продолжения.
Подсчёты выполняет база (подзапросы и группировки), в приложение приходят только итоги
и одна страница архива — это экономит трафик с удалённой базой. Сводка кэшируется на 30 минут.
Архив — по продуктовым магазинам (Store.kind = grocery), как и аналитика.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from ..models import DiscountEpisode, Product, Store, StoreProduct
from ..timeutil import iso, utcnow

PERIODS = (30, 90, 365)
CACHE_TTL = timedelta(minutes=30)
FIRST_RUN_SLACK = timedelta(hours=2)  # акции, которые шли уже при первом сборе: начало неизвестно
DE = DiscountEpisode

_cache: dict[int, tuple[datetime, dict]] = {}


def clear_cache() -> None:
    _cache.clear()


def _is_start(ep=DE):
    prev = aliased(DiscountEpisode)
    return ~exists().where(prev.store_product_id == ep.store_product_id, prev.ended_at == ep.started_at,
                           prev.id != ep.id)


def _is_end(ep=DE):
    nxt = aliased(DiscountEpisode)
    return and_(ep.ended_at.is_not(None),
                ~exists().where(nxt.store_product_id == ep.store_product_id, nxt.started_at == ep.ended_at,
                                nxt.id != ep.id))


def _chain_start(ep=DE):
    """Начало акции, к которой относится часть ep: последнее «начало» того же товара не позже неё."""
    s = aliased(DiscountEpisode)
    return (select(func.max(s.started_at))
            .where(s.store_product_id == ep.store_product_id, s.started_at <= ep.started_at, _is_start(s))
            .scalar_subquery())


def _days(session: Session, a, b):
    if session.get_bind().dialect.name == "postgresql":
        return func.extract("epoch", b - a) / 86400.0
    return func.julianday(b) - func.julianday(a)


def _r1(v) -> float | None:
    return round(float(v), 1) if v is not None else None


def _grocery_ids():
    """Продуктовые магазины: архив акций и сводка — только по ним (раздел «Техника» отдельно)."""
    return select(Store.id).where(or_(Store.kind.is_(None), Store.kind == "grocery"))


# ---------------------------------------------------------------------------- сводка по магазинам

def summary(session: Session, days: int, now: datetime | None = None, use_cache: bool = True) -> dict:
    now = now or utcnow()
    hit = _cache.get(days)
    if use_cache and hit and hit[0] > now:
        return hit[1]
    data = _summary(session, days, now)
    _cache[days] = (now + CACHE_TTL, data)
    return data


def _summary(session: Session, days: int, now: datetime) -> dict:
    since = now - timedelta(days=days)
    sp = StoreProduct
    first = dict(session.execute(select(sp.store_id, func.min(DE.started_at))
                                 .join(sp, sp.id == DE.store_product_id).group_by(sp.store_id)).all())
    out = []
    for st in session.scalars(select(Store).where(Store.id.in_(_grocery_ids())).order_by(Store.id)):
        f = first.get(st.id)
        if f is None:
            out.append({"code": st.code, "name": st.name, "color": st.color, "observed_since": None})
            continue
        of_store = and_(sp.store_id == st.id, DE.store_product_id == sp.id)
        ended, avg_disc = session.execute(
            select(func.count(), func.avg(DE.discount_pct)).select_from(DE).join(sp, of_store)
            .where(_is_end(), DE.ended_at >= since)).one()
        start = _chain_start()
        # длительность — только у акций, начало которых мы видели (не шли уже при первом сборе)
        avg_len = session.scalar(
            select(func.avg(_days(session, start, DE.ended_at))).select_from(DE).join(sp, of_store)
            .where(_is_end(), DE.ended_at >= since, start >= f + FIRST_RUN_SLACK))
        per_sp = (select(DE.store_product_id.label("sid"), func.count().label("n"),
                         func.min(DE.started_at).label("t0"), func.max(DE.started_at).label("t1"))
                  .join(sp, of_store).where(_is_start(), DE.started_at >= since)
                  .group_by(DE.store_product_id)).subquery()
        items, repeated = session.execute(
            select(func.count(), func.coalesce(func.sum(case((per_sp.c.n >= 2, 1), else_=0)), 0))
            .select_from(per_sp)).one()
        # «началось» — только акции, начало которых мы видели (не шли уже при первом сборе)
        started = session.scalar(select(func.count()).select_from(DE).join(sp, of_store).where(
            _is_start(), DE.started_at >= max(since, f + FIRST_RUN_SLACK)))
        # средний промежуток между началами акций на один и тот же товар
        gap = session.scalar(select(func.avg(_days(session, per_sp.c.t0, per_sp.c.t1) / (per_sp.c.n - 1)))
                             .select_from(per_sp).where(per_sp.c.n >= 2))
        active = session.scalar(select(func.count()).select_from(DE).join(sp, of_store)
                                .where(DE.ended_at.is_(None), sp.is_active.is_(True)))
        out.append({
            "code": st.code, "name": st.name, "color": st.color, "observed_since": iso(f),
            "active_now": int(active or 0), "ended": int(ended or 0), "started": int(started or 0),
            "avg_discount_pct": _r1(avg_disc), "avg_duration_days": _r1(avg_len),
            "items": int(items or 0), "repeated_items": int(repeated or 0),
            "repeat_share_pct": round(int(repeated or 0) / items * 100, 1) if items else None,
            "avg_repeat_gap_days": _r1(gap),
        })
    return {"days": days, "since": iso(since), "generated_at": iso(now), "stores": out,
            "top_repeated": _top_repeated(session, since)}


def _top_repeated(session: Session, since: datetime, limit: int = 10) -> list[dict]:
    sp = StoreProduct
    grocery = select(sp.id).where(sp.store_id.in_(_grocery_ids()))
    rows = session.execute(
        select(DE.store_product_id, func.count().label("n"), func.min(DE.started_at), func.max(DE.started_at))
        .where(_is_start(), DE.started_at >= since, DE.store_product_id.in_(grocery)).group_by(DE.store_product_id)
        .having(func.count() >= 2).order_by(func.count().desc(), DE.store_product_id).limit(limit)).all()
    if not rows:
        return []
    info = {r.id: r for r in session.execute(
        select(sp.id, sp.product_id, sp.name, sp.store_id).where(sp.id.in_([r[0] for r in rows])))}
    stores = {s.id: s.code for s in session.scalars(select(Store))}
    out = []
    for sid, n, t0, t1 in rows:
        o = info.get(sid)
        if o is None:
            continue
        gap = (t1 - t0).total_seconds() / 86400 / (n - 1) if n > 1 else None
        out.append({"product_id": o.product_id, "name": o.name, "store": stores.get(o.store_id), "promos": int(n),
                    "avg_gap_days": _r1(gap)})
    return out


# ---------------------------------------------------------------------------- список завершившихся акций

def archive(session: Session, store: str | None = None, category_id: int | None = None,
            product_ids_cond=None, page: int = 1, page_size: int = 30) -> dict:
    sp = StoreProduct
    q = (select(DE.id).join(sp, sp.id == DE.store_product_id).outerjoin(Product, Product.id == sp.product_id)
         .where(_is_end(), sp.store_id.in_(_grocery_ids())))
    if store:
        q = q.join(Store, Store.id == sp.store_id).where(Store.code == store)
    if category_id is not None:
        q = q.where(func.coalesce(Product.category_id, sp.category_id) == category_id)
    if product_ids_cond is not None:
        q = q.where(product_ids_cond)
    total = session.scalar(select(func.count()).select_from(q.subquery())) or 0
    ids = list(session.scalars(q.order_by(DE.ended_at.desc(), DE.id.desc())
                               .offset((page - 1) * page_size).limit(page_size)))
    items = []
    if ids:
        start = _chain_start()
        rows = session.execute(
            select(DE, start.label("promo_start"), sp.name, sp.product_id, sp.store_id, sp.url, sp.is_active,
                   Product.name, Product.image_url, Product.size_text)
            .join(sp, sp.id == DE.store_product_id).outerjoin(Product, Product.id == sp.product_id)
            .where(DE.id.in_(ids))).all()
        by_id = {row[0].id: row for row in rows}
        sids = list({row[0].store_product_id for row in rows})
        starts: dict[int, list[datetime]] = {}
        for sid, t in session.execute(select(DE.store_product_id, DE.started_at)
                                      .where(DE.store_product_id.in_(sids), _is_start())):
            starts.setdefault(sid, []).append(t)
        running = set(session.scalars(select(DE.store_product_id)
                                      .where(DE.store_product_id.in_(sids), DE.ended_at.is_(None))))
        stores = {s.id: s for s in session.scalars(select(Store))}
        first = dict(session.execute(select(sp.store_id, func.min(DE.started_at))
                                     .join(sp, sp.id == DE.store_product_id).group_by(sp.store_id)).all())
        for eid in ids:
            ep, t0, sp_name, pid, store_id, url, sp_active, p_name, image, size_text = by_id[eid]
            st = stores.get(store_id)
            ts = sorted(starts.get(ep.store_product_id, []))
            gaps = [(b - a).total_seconds() / 86400 for a, b in zip(ts, ts[1:])]
            observed_start = first.get(store_id) is None or t0 >= first[store_id] + FIRST_RUN_SLACK
            items.append({
                "product_id": pid, "name": p_name or sp_name, "image_url": image, "size_text": size_text,
                "store": st.code if st else None, "store_name": st.name if st else None,
                "store_color": st.color if st else None, "url": url,
                "started_at": iso(t0), "start_known": observed_start, "ended_at": iso(ep.ended_at),
                "duration_days": _r1((ep.ended_at - t0).total_seconds() / 86400) if observed_start else None,
                "price": ep.price, "old_price": ep.old_price, "discount_pct": _r1(ep.discount_pct),
                "label": ep.label, "promos_total": len(ts),
                "avg_gap_days": _r1(sum(gaps) / len(gaps)) if gaps else None,
                "running_again": ep.store_product_id in running and bool(sp_active),
            })
    return {"items": items, "total": total, "page": page, "page_size": page_size,
            "pages": (total + page_size - 1) // page_size}
