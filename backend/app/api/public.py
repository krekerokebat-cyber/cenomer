"""Публичное API сайта."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from ..categories import in_segment, segment_of
from ..config import settings
from ..db import get_session
from ..models import Category, DiscountEpisode, PriceHistory, Product, ScrapeRun, Store, StoredImage, StoreProduct
from ..services import analytics as analytics_service
from ..services import assortment
from ..services import basket as basket_service
from ..services import discounts
from ..services import promos as promos_service
from ..services import scope as scope_service
from ..services import search as search_service
from ..services import similar, users
from ..timeutil import iso, utcnow
from .serializers import Ctx, linked_json, load_offers, offer_json, product_card, r

router = APIRouter(prefix="/api")


def _attach_checks(session: Session, cards: list[dict], offers: list[StoreProduct]) -> None:
    """Добавляет к предложениям со скидкой результат проверки скидки (discount_check)."""
    checks = discounts.checks_for(session, offers)
    if not checks:
        return
    for card in cards:
        for key in ("offers", "offers_all"):
            for o in card.get(key) or []:
                res = checks.get(o["id"])
                if res:
                    o["discount_check"] = res


def _cards(session: Session, rows: list[Product], ctx: Ctx,
           scope: "scope_service.Scope | None" = None) -> list[dict]:
    """Карточки для списка: свои предложения, связи «в ассортименте» и проверка скидок.
    scope — «Мои магазины»: в карточке остаются только предложения выбранных магазинов."""
    ids = [p.id for p in rows]
    offers = load_offers(session, ids)
    extras = assortment.load_extras(session, ids)
    cards = [product_card(p, offers.get(p.id, []), ctx, extras.get(p.id)) for p in rows]
    _attach_checks(session, cards, [o for lst in offers.values() for o in lst]
                   + [e.offer for lst in extras.values() for e in lst])
    if scope is not None:
        for c in cards:
            scope_service.rescope_card(c, scope.codes)
    return cards


def _comparable():
    """Есть сравнение цен. Карточки вариантов, сравнимые только с акцией «в ассортименте»,
    в разделы сравнения не попадают: их там представляет одна карточка самой акции."""
    return and_(Product.has_comparison.is_(True),
                or_(Product.compare_via.is_(None), Product.compare_via != "variant"))


SORTS ={"relevance", "price_asc", "price_desc", "discount", "savings", "unit_price", "name", "updated"}


def _visible():
    return and_(Product.is_active.is_(True), Product.is_hidden.is_(False), Product.merged_into_id.is_(None))


def _like_escape(w: str) -> str:
    return w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_condition(session: Session, q: str):
    """Условие поиска и план запроса (исправленные опечатки и раскладка — services/search.py).
    Каждое слово запроса должно найтись хотя бы в одном из своих вариантов написания."""
    def cond_for(alternatives, prefix="%"):
        return and_(*[or_(*[Product.search_text.like(f"{prefix}{_like_escape(a)}%", escape="\\") for a in alts])
                      for alts in alternatives])

    def has_results(alternatives) -> bool:
        return session.scalar(select(Product.id).where(_visible(), cond_for(alternatives)).limit(1)) is not None

    pl = search_service.plan(session, q, has_results=has_results)
    if pl is None:
        return None, None
    pl.word_start = cond_for(pl.alternatives, prefix="% ")  # каждое слово найдено с начала слова
    return cond_for(pl.alternatives), pl


@router.get("/health")
def health(session: Session = Depends(get_session)):
    session.execute(select(1))
    return {"status": "ok", "time": iso(utcnow())}


_IMAGE_NAME_RE = re.compile(r"([0-9a-f]{32})\.(webp|jpg|png)")


@router.get("/images/{name}")
def stored_image(name: str, session: Session = Depends(get_session)):
    """Фото, вырезанное из каталога-картинки (A-Store). Ключ — хеш содержимого, поэтому кешируется навсегда."""
    m = _IMAGE_NAME_RE.fullmatch(name)
    img = session.get(StoredImage, m.group(1)) if m else None
    if img is None:
        raise HTTPException(404, "Фото не найдено")
    return Response(img.data, media_type=img.mime,
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.get("/meta")
def meta(session: Session = Depends(get_session)):
    """Справочник сайта. Магазины и категории обоих разделов (kind / segment: grocery — продукты,
    tech — техника); totals — по продуктам, tech_totals — по технике."""
    stores = []
    for st in session.scalars(select(Store).order_by(Store.id)):
        active = session.scalar(select(func.count()).select_from(StoreProduct).where(
            StoreProduct.store_id == st.id, StoreProduct.is_active.is_(True)))
        last_data = session.scalar(select(func.max(StoreProduct.last_checked_at)).where(
            StoreProduct.store_id == st.id))
        running = session.scalar(select(func.count()).select_from(ScrapeRun).where(
            ScrapeRun.store_id == st.id, ScrapeRun.status == "running"))
        stores.append({
            "code": st.code, "name": st.name, "color": st.color, "base_url": st.base_url,
            "kind": st.kind or "grocery",
            "is_enabled": st.is_enabled, "update_interval_minutes": st.update_interval_minutes,
            "last_success_at": iso(st.last_success_at), "last_data_at": iso(last_data),
            "last_status": st.last_status, "active_offers": active, "updating_now": bool(running),
        })
    counts = dict(session.execute(
        select(Product.category_id, func.count()).where(_visible()).group_by(Product.category_id)).all())
    cats = [{"slug": c.slug, "name": c.name, "count": counts.get(c.id, 0), "segment": c.segment or "grocery"}
            for c in session.scalars(select(Category).order_by(Category.sort_order))]
    kinds = {s["code"]: s["kind"] for s in stores}

    def offers_of(kind: str) -> int:
        return sum(s["active_offers"] for s in stores if kinds[s["code"]] == kind)

    def seg_totals(seg: str) -> dict:
        return {
            "products": session.scalar(select(func.count()).select_from(Product).where(_visible(), in_segment(seg))),
            "comparable": session.scalar(select(func.count()).select_from(Product)
                                         .where(_visible(), _comparable(), in_segment(seg))),
            "offers": offers_of(seg),
        }

    totals = seg_totals("grocery")
    totals["price_points"] = session.scalar(select(func.count()).select_from(PriceHistory))
    return {
        "city": {"slug": settings.city, "name": settings.city_info["name"]},
        "stores": stores,
        "categories": cats,
        "totals": totals,
        "tech_totals": seg_totals("tech"),
        "generated_at": iso(utcnow()),
    }


def _filtered(q: str | None, store: str | None, category: str | None, min_price: float | None,
              max_price: float | None, min_discount: float | None, compare: bool, session: Session,
              scope: "scope_service.Scope | None" = None, in_stock: bool = False, segment: str = "grocery"):
    """Запрос карточек по фильтрам каталога раздела segment (grocery | tech). Возвращает (запрос,
    план поиска, ключи сортировки в пределах «Моих магазинов» или None, если магазины не ограничены)."""
    stmt = select(Product).where(_visible(), in_segment(segment))
    pl = None
    keys = None
    if scope is not None:
        sc = scope_service.offers_subquery(scope)
        stmt = stmt.join(sc, sc.c.pid == Product.id)  # есть своё предложение в выбранном магазине
        keys = scope_service.keys(session, sc, scope)
    if in_stock:
        stmt = stmt.where(scope_service.in_stock(scope))
    if q and q.strip():
        cond, pl = _search_condition(session, q)
        if cond is not None:
            stmt = stmt.where(cond)
    if store:
        codes = [c.strip() for c in store.split(",") if c.strip()]
        if codes:
            stmt = stmt.where(or_(*[Product.store_mask.like(f"%,{_like_escape(c)},%", escape="\\") for c in codes]))
    if category:
        cat = session.scalar(select(Category).where(Category.slug == category))
        if cat is None:
            raise HTTPException(404, "Категория не найдена")
        stmt = stmt.where(Product.category_id == cat.id)
    price = keys.lo if keys else Product.best_price
    disc = keys.disc if keys else Product.max_discount_pct
    if min_price is not None:
        stmt = stmt.where(price >= min_price)
    if max_price is not None:
        stmt = stmt.where(price <= max_price)
    if min_discount:
        stmt = stmt.where(disc >= min_discount)
    if compare:
        stmt = stmt.where(_comparable())
        if keys is not None:
            stmt = stmt.where(keys.comparable)  # есть с чем сравнить среди выбранных магазинов
    return stmt, pl, keys


def _order(stmt, sort: str, pl: "search_service.Plan | None", keys: "scope_service.Keys | None" = None):
    nulls_last = lambda col: case((col.is_(None), 1), else_=0)  # noqa: E731
    price = keys.lo if keys else Product.best_price
    if sort == "price_asc":
        return stmt.order_by(nulls_last(price), price.asc(), Product.id)
    if sort == "price_desc":
        return stmt.order_by(nulls_last(price), price.desc(), Product.id)
    if sort == "discount":
        disc = keys.disc if keys else Product.max_discount_pct
        return stmt.order_by(nulls_last(disc), disc.desc(), Product.id)
    if sort == "savings":
        sav = keys.savings if keys else Product.savings_pct
        return stmt.order_by(nulls_last(sav), sav.desc(), Product.id)
    if sort == "unit_price":
        unit = keys.unit if keys else Product.best_unit_price
        return stmt.order_by(nulls_last(unit), Product.unit_label, unit, Product.id)
    if sort == "name":
        return stmt.order_by(Product.name, Product.id)
    if sort == "updated":
        return stmt.order_by(nulls_last(Product.last_price_change_at), Product.last_price_change_at.desc(), Product.id)
    # relevance: все слова запроса найдены с начала слова («кола» в «Coca-Cola», а не в «шоколад»),
    # название начинается с первого слова, затем сравнимые и со скидкой, затем по цене
    order = [Product.has_comparison.desc(), Product.active_offers.desc()]
    if pl is not None and pl.words:
        order.insert(0, case((Product.search_text.like(f" {_like_escape(pl.words[0])}%", escape="\\"), 0), else_=1))
        if getattr(pl, "word_start", None) is not None:
            order.insert(0, case((pl.word_start, 0), else_=1))
    return stmt.order_by(*order, nulls_last(Product.max_discount_pct), Product.best_price.asc(), Product.id)


@router.get("/products")
def list_products(
    q: str | None = None,
    store: str | None = None,
    category: str | None = None,
    min_price: float | None = Query(None, ge=0),
    max_price: float | None = Query(None, ge=0),
    min_discount: float | None = Query(None, ge=0, le=100),
    compare: bool = False,
    sort: str = "relevance",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(24, ge=1, le=60),
    scope: str | None = Query(None, max_length=200),
    in_stock: bool = False,
    segment: str = Query("grocery", max_length=10),
    session: Session = Depends(get_session),
):
    """scope — «Мои магазины» из настроек (коды через запятую), in_stock — «Только в наличии»,
    segment — раздел сайта: grocery (продукты, по умолчанию) или tech (техника)."""
    if sort not in SORTS:
        sort = "relevance"
    seg = segment_of(segment)
    sc = scope_service.parse(session, scope, seg)
    stmt, pl, keys = _filtered(q, store, category, min_price, max_price, min_discount, compare, session,
                               scope=sc, in_stock=in_stock, segment=seg)
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = list(session.scalars(_order(stmt, sort, pl, keys).offset((page - 1) * page_size).limit(page_size)))
    items = _cards(session, rows, Ctx(session), sc)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": (total + page_size - 1) // page_size,
        "corrected": pl.corrected if pl and total else None,
    }


@router.get("/suggest")
def suggest(q: str = Query(..., min_length=1, max_length=100), segment: str = Query("grocery", max_length=10),
            session: Session = Depends(get_session)):
    cond, pl = _search_condition(session, q)
    if cond is None:
        return {"items": []}
    stmt = _order(select(Product).where(_visible(), in_segment(segment_of(segment)), cond), "relevance", pl).limit(8)
    ctx = Ctx(session)
    items = [{
        "id": p.id, "name": p.name, "image_url": p.image_url, "best_price": r(p.best_price),
        "best_store": ctx.store_code(p.best_store_id), "has_comparison": p.has_comparison,
        "size_text": p.size_text,
    } for p in session.scalars(stmt)]
    return {"items": items, "corrected": pl.corrected if items else None}


@router.get("/products/{product_id}/similar")
def product_similar(product_id: int, session: Session = Depends(get_session)):
    """Аналоги (похожие товары, которые сейчас продаются) и замена бренда (дешевле в пересчёте
    на ту же фасовку). Как считается похожесть — services/similar.py."""
    p = session.get(Product, product_id)
    if p is None or p.is_hidden:
        raise HTTPException(404, "Товар не найден")
    base = similar.product_features(session, p)
    subs = similar.substitutes(session, p, base=base) if p.is_active else []
    analog = similar.analogues(session, p, base=base)
    ids = list(dict.fromkeys([x["product_id"] for x in subs + analog]))
    prods = {x.id: x for x in session.scalars(select(Product).where(Product.id.in_(ids), _visible()))} if ids else {}
    cards = {c["id"]: c for c in _cards(session, list(prods.values()), Ctx(session))}

    def merge(lst):
        return [dict(cards[x["product_id"]], match=x) for x in lst if x["product_id"] in cards]

    return {"available": bool(p.is_active and users.is_available(session, p.id)),
            "has_composition": base.comp is not None,
            "substitutes": merge(subs), "analogues": merge(analog)}


@router.get("/substitutes")
def basket_substitutes(ids: str = Query("", max_length=2000), session: Session = Depends(get_session)):
    """Лучшая замена бренда для каждого товара списка (корзины): {id: замена или null}."""
    wanted = [pid for pid, _ in basket_service.parse_items(ids)][:40]
    prods = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(wanted), _visible()))} if wanted else {}
    best: dict[int, dict] = {}
    for pid in wanted:
        p = prods.get(pid)
        if p is None:
            continue
        subs = similar.substitutes(session, p, limit=1)
        if subs:
            best[pid] = subs[0]
    sub_ids = {x["product_id"] for x in best.values()}
    sub_prods = list(session.scalars(select(Product).where(Product.id.in_(sub_ids)))) if sub_ids else []
    cards = {c["id"]: c for c in _cards(session, sub_prods, Ctx(session))}
    return {"items": {str(pid): dict(cards[x["product_id"]], match=x) for pid, x in best.items()
                      if x["product_id"] in cards}}


@router.get("/products/{product_id}")
def product_detail(product_id: int, session: Session = Depends(get_session)):
    p = session.get(Product, product_id)
    if p is None or p.is_hidden:
        raise HTTPException(404, "Товар не найден")
    if p.merged_into_id:
        target = session.get(Product, p.merged_into_id)
        hops = 0
        while target is not None and target.merged_into_id and hops < 5:
            target = session.get(Product, target.merged_into_id)
            hops += 1
        if target is not None:
            return {"merged_into": target.id}
    ctx = Ctx(session)
    offers = list(session.scalars(select(StoreProduct).where(StoreProduct.product_id == p.id)))
    extras = assortment.load_extras(session, [p.id]).get(p.id, []) if p.is_active else []
    card = product_card(p, offers, ctx, extras)
    all_offers = [offer_json(o, ctx, full=True) for o in offers] + [linked_json(e, ctx, full=True) for e in extras]
    card["offers_all"] = sorted(all_offers, key=lambda o: (not o["is_active"], o["price"] or 0))
    _attach_checks(session, [card], offers + [e.offer for e in extras])
    card["is_active"] = p.is_active
    card["barcode"] = p.barcode
    card["last_price_change_at"] = iso(p.last_price_change_at)
    ids = [o.id for o in offers]
    episodes = []
    if ids:
        for ep in session.scalars(select(DiscountEpisode).where(DiscountEpisode.store_product_id.in_(ids))
                                  .order_by(DiscountEpisode.started_at.desc()).limit(60)):
            sp = next(o for o in offers if o.id == ep.store_product_id)
            st = ctx.stores.get(sp.store_id)
            episodes.append({
                "store": st.code if st else None, "store_name": st.name if st else None,
                "started_at": iso(ep.started_at), "ended_at": iso(ep.ended_at),
                "last_seen_at": iso(ep.last_seen_at), "price": r(ep.price), "old_price": r(ep.old_price),
                "discount_pct": r(ep.discount_pct, 1), "label": ep.label, "valid_until": iso(ep.valid_until),
            })
    card["discount_history"] = episodes
    # Статистика по истории: минимум/максимум за всё время наблюдения
    if ids:
        mn, mx, first = session.execute(select(func.min(PriceHistory.price), func.max(PriceHistory.price),
                                               func.min(PriceHistory.recorded_at))
                                        .where(PriceHistory.store_product_id.in_(ids),
                                               PriceHistory.price.is_not(None))).one()
        changes, last_change = session.execute(
            select(func.count(), func.max(PriceHistory.recorded_at)).where(
                PriceHistory.store_product_id.in_(ids), PriceHistory.event.in_(("price", "discount")))).one()
        card["history_stats"] = {"min_price": r(mn), "max_price": r(mx), "since": iso(first),
                                 "changes": changes, "last_change_at": iso(last_change)}
    return card


@router.get("/products/{product_id}/history")
def product_history(product_id: int, days: int = Query(90, ge=1, le=3650), session: Session = Depends(get_session)):
    p = session.get(Product, product_id)
    if p is None:
        raise HTTPException(404, "Товар не найден")
    ctx = Ctx(session)
    now = utcnow()
    since = now - timedelta(days=days)
    series = []
    for sp in session.scalars(select(StoreProduct).where(StoreProduct.product_id == p.id)):
        pts = list(session.scalars(select(PriceHistory).where(
            PriceHistory.store_product_id == sp.id, PriceHistory.recorded_at >= since)
            .order_by(PriceHistory.recorded_at)))
        before = session.scalar(select(PriceHistory).where(
            PriceHistory.store_product_id == sp.id, PriceHistory.recorded_at < since)
            .order_by(PriceHistory.recorded_at.desc()).limit(1))
        points = []
        if before is not None:
            points.append({"t": iso(since), "price": r(before.price), "old_price": r(before.old_price),
                           "available": before.is_available, "event": "carry"})
        for h in pts:
            points.append({"t": iso(h.recorded_at), "price": r(h.price), "old_price": r(h.old_price),
                           "available": h.is_available, "event": h.event})
        if not points:
            continue
        st = ctx.stores.get(sp.store_id)
        series.append({
            "offer_id": sp.id, "store": st.code if st else None, "store_name": st.name if st else None,
            "color": st.color if st else None, "is_active": sp.is_active,
            "last_checked_at": iso(sp.last_checked_at), "points": points,
        })
    return {"from": iso(since), "to": iso(now), "series": series}


@router.get("/deals")
def deals(kind: str = Query("cheaper_elsewhere"), limit: int = Query(12, ge=1, le=48),
          category: str | None = None, scope: str | None = Query(None, max_length=200),
          segment: str = Query("grocery", max_length=10), session: Session = Depends(get_session)):
    """Подборки главной (segment — раздел сайта). scope — «Мои магазины» из настроек (коды через запятую)."""
    ctx = Ctx(session)
    seg = segment_of(segment)
    sc = scope_service.parse(session, scope, seg)
    # в подборки попадают только товары, которые сейчас можно купить хотя бы в одном (из выбранных) магазине
    base = select(Product).where(_visible(), in_segment(seg), scope_service.in_stock(sc))
    keys = None
    if sc is not None:
        sub = scope_service.offers_subquery(sc)
        base = base.join(sub, sub.c.pid == Product.id)
        keys = scope_service.keys(session, sub, sc)
    if category:
        cat = session.scalar(select(Category).where(Category.slug == category))
        if cat is not None:
            base = base.where(Product.category_id == cat.id)
    extra: dict[int, dict] = {}
    if kind == "cheaper_elsewhere":
        sav = keys.savings if keys else Product.savings_pct
        stmt = base.where(_comparable(), sav >= 1)
        if keys is not None:
            stmt = stmt.where(keys.comparable)
        rows = list(session.scalars(stmt.order_by(sav.desc(), Product.id).limit(limit)))
    elif kind == "discounts":
        disc = keys.disc if keys else Product.max_discount_pct
        rows = list(session.scalars(base.where(disc.is_not(None), Product.is_markdown.is_(False))
                                    .order_by(disc.desc(), Product.id).limit(limit)))
    elif kind == "price_drops":
        rows, extra = _price_drops(session, base, limit, sc.ids if sc else None)
    else:
        raise HTTPException(400, "Неизвестный тип подборки")
    items = _cards(session, rows, ctx, sc)
    for p, card in zip(rows, items):
        card.update(extra.get(p.id, {}))
    return {"kind": kind, "items": items}


@router.get("/analytics")
def analytics(days: int = Query(30), session: Session = Depends(get_session)):
    """Аналитика рынка за период: снижения цен, рост регулярных цен, индекс корзины, проверка скидок."""
    if days not in analytics_service.PERIODS:
        raise HTTPException(400, "Период может быть 7, 30 или 90 дней")
    data = dict(analytics_service.overview(session, days))
    # карточки проверенных скидок собираются заново: цены в них должны быть текущими
    ids = data.get("real_discounts") or []
    cards = []
    if ids:
        prods = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(ids), _visible()))}
        cards = _cards(session, [prods[i] for i in ids if i in prods], Ctx(session))
    data["real_discounts"] = cards
    return data


@router.get("/promos/summary")
def promos_summary(days: int = Query(90), session: Session = Depends(get_session)):
    """Архив акций: как часто магазины проводят и повторяют акции (services/promos.py)."""
    if days not in promos_service.PERIODS:
        raise HTTPException(400, "Период может быть 30, 90 или 365 дней")
    return promos_service.summary(session, days)


@router.get("/promos/archive")
def promos_archive(store: str | None = Query(None, max_length=32), category: str | None = None,
                   q: str | None = Query(None, max_length=100), page: int = Query(1, ge=1, le=10000),
                   page_size: int = Query(30, ge=1, le=60), session: Session = Depends(get_session)):
    """Завершившиеся акции, новые сверху."""
    cat_id = None
    if category:
        cat = session.scalar(select(Category).where(Category.slug == category))
        if cat is None:
            raise HTTPException(404, "Категория не найдена")
        cat_id = cat.id
    cond = None
    if q and q.strip():
        cond, _pl = _search_condition(session, q)
    return promos_service.archive(session, store=store or None, category_id=cat_id, product_ids_cond=cond,
                                  page=page, page_size=page_size)


@router.get("/basket")
def basket(items: str = Query("", max_length=2000), scope: str | None = Query(None, max_length=200),
           session: Session = Depends(get_session)):
    """Стоимость корзины по магазинам. items — «id:количество» через запятую, например 12:2,15:1;
    scope — «Мои магазины» из настроек: считаются только они."""
    parsed = basket_service.parse_items(items)
    return basket_service.compute(session, parsed, store_ids=scope_service.store_ids_any_segment(session, scope))


def _price_drops(session: Session, base, limit: int, store_ids: list[int] | None = None):
    """Товары по минимальной цене за всё время наблюдения после недавнего снижения
    (store_ids — снижение цены только в этих магазинах)."""
    since = utcnow() - timedelta(days=30)
    changed = select(PriceHistory.store_product_id).where(
        PriceHistory.event == "price", PriceHistory.recorded_at >= since).distinct()
    cond = [StoreProduct.id.in_(changed), StoreProduct.is_active.is_(True), StoreProduct.is_markdown.is_(False)]
    if store_ids:
        cond.append(StoreProduct.store_id.in_(store_ids))
    sps = {sp.id: sp for sp in session.scalars(select(StoreProduct).where(*cond))}
    if not sps:
        return [], {}
    hist: dict[int, list[PriceHistory]] = defaultdict(list)
    for h in session.scalars(select(PriceHistory).where(PriceHistory.store_product_id.in_(list(sps)))
                             .order_by(PriceHistory.recorded_at)):
        if h.price is not None:
            hist[h.store_product_id].append(h)
    best: dict[int, dict] = {}
    for sid, pts in hist.items():
        sp = sps[sid]
        cur = sp.price
        if cur is None or len(pts) < 2:
            continue
        idx = len(pts) - 1
        while idx >= 0 and abs(pts[idx].price - cur) < 0.005:
            idx -= 1
        if idx < 0:
            continue
        prev = pts[idx].price
        changed_at = pts[idx + 1].recorded_at if idx + 1 < len(pts) else sp.last_changed_at
        if prev <= cur or cur > min(h.price for h in pts) + 0.005:
            continue
        drop = (prev - cur) / prev * 100
        if drop < 3 or changed_at is None or changed_at < since:
            continue
        cur_best = best.get(sp.product_id)
        if cur_best is None or drop > cur_best["drop_pct"]:
            best[sp.product_id] = {"drop_pct": round(drop, 1), "previous_price": r(prev),
                                   "dropped_at": iso(changed_at), "drop_store": sp.store_id}
    if not best:
        return [], {}
    rows = list(session.scalars(base.where(Product.id.in_(list(best)))))
    rows.sort(key=lambda p: -best[p.id]["drop_pct"])
    rows = rows[:limit]
    ctx = Ctx(session)
    extra = {}
    for p in rows:
        b = dict(best[p.id])
        b["drop_store"] = ctx.store_code(b["drop_store"])
        extra[p.id] = b
    return rows, extra
