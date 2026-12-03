"""Преобразование моделей в JSON-ответы."""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Category, Product, Store, StoreProduct
from ..services.assortment import VARIANTS, Extra
from ..timeutil import iso


def r(v: float | None, nd: int = 2) -> float | None:
    if v is None:
        return None
    v = round(float(v), nd)
    return int(v) if v.is_integer() else v


class Ctx:
    """Кэш справочников на время запроса."""

    def __init__(self, session: Session):
        self.stores = {s.id: s for s in session.scalars(select(Store))}
        self.categories = {c.id: c for c in session.scalars(select(Category))}

    def store_code(self, sid: int | None) -> str | None:
        s = self.stores.get(sid) if sid else None
        return s.code if s else None


def offer_json(o: StoreProduct, ctx: Ctx, full: bool = False) -> dict:
    st = ctx.stores.get(o.store_id)
    d = {
        "id": o.id,
        "store": st.code if st else None,
        "store_name": st.name if st else None,
        "store_color": st.color if st else None,
        "name": o.name,
        "price": r(o.price),
        "old_price": r(o.old_price),
        "discount_pct": r(o.discount_pct, 1),
        "unit_price": r(o.unit_price),
        "unit_label": o.unit_label,
        "is_available": o.is_available,
        "is_active": o.is_active,
        "is_weighted": o.is_weighted,
        "is_markdown": o.is_markdown,
        "url": o.url,
        "promo_label": o.promo_label,
        "promo_ends": iso(o.promo_ends),
        "last_checked_at": iso(o.last_checked_at),
    }
    if full:
        d.update({
            "brand": o.brand,
            "manufacturer": o.manufacturer,
            "country": o.country,
            "category_raw": o.category_raw,
            "barcode": o.barcode,
            "size_text": o.size_text,
            "image_url": o.image_url,
            "promo_starts": iso(o.promo_starts),
            "first_seen_at": iso(o.first_seen_at),
            "last_changed_at": iso(o.last_changed_at),
            "disappeared_at": iso(o.disappeared_at),
            "match_method": o.match_method,
            "match_score": r(o.match_score, 3),
            "match_locked": o.match_locked,
            "external_id": o.external_id,
        })
    return d


def linked_json(e: Extra, ctx: Ctx, full: bool = False) -> dict:
    """Предложение другого магазина по связи «в ассортименте» (поле link объясняет, что это)."""
    d = offer_json(e.offer, ctx, full)
    if e.kind == VARIANTS:
        link = {"kind": "variants", "count": len(e.members)}
        if full:
            link["items"] = [{"product_id": o.product_id, "name": o.name, "price": r(o.price),
                              "old_price": r(o.old_price), "is_available": o.is_available}
                             for o in e.members]
    else:
        link = {"kind": "assortment", "product_id": e.offer.product_id}
    d["link"] = link
    return d


def product_card(p: Product, offers: list[StoreProduct], ctx: Ctx, extras: list[Extra] | None = None) -> dict:
    cat = ctx.categories.get(p.category_id) if p.category_id else None
    active = [offer_json(o, ctx) for o in offers if o.is_active]
    if active:  # связи «в ассортименте» показываются, только если товар сейчас продаётся сам
        active += [linked_json(e, ctx) for e in extras or ()]
    active.sort(key=lambda o: (o["price"] is None, o["price"] or 0))
    return {
        "id": p.id,
        "name": p.name,
        "brand": p.brand,
        "size_text": p.size_text,
        "image_url": p.image_url,
        "category": {"slug": cat.slug, "name": cat.name} if cat else None,
        "segment": (cat.segment if cat else None) or "grocery",  # раздел сайта: grocery | tech
        "best_price": r(p.best_price),
        "max_price": r(p.max_price),
        "best_store": ctx.store_code(p.best_store_id),
        "savings_abs": r(p.savings_abs),
        "savings_pct": r(p.savings_pct, 1),
        "max_discount_pct": r(p.max_discount_pct, 1),
        "unit_price": r(p.best_unit_price),
        "unit_label": p.unit_label,
        "has_comparison": p.has_comparison,
        "compare_via": p.compare_via,
        "active_offers": p.active_offers,
        "last_checked_at": iso(p.last_checked_at),
        "offers": active,
    }


def load_offers(session: Session, product_ids: list[int]) -> dict[int, list[StoreProduct]]:
    out: dict[int, list[StoreProduct]] = defaultdict(list)
    if not product_ids:
        return out
    for sp in session.scalars(select(StoreProduct).where(StoreProduct.product_id.in_(product_ids))):
        out[sp.product_id].append(sp)
    return out
