"""Карточки товаров: выбор отображаемых полей и пересчёт агрегатов (лучшая цена, экономия, скидка)."""
from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product, Store, StoreProduct
from ..normalize import format_size, prettify_upper_name, search_blob
from ..timeutil import utcnow

# Чьё название и фото показывать в карточке, если товар есть в нескольких магазинах (меньше — приоритетнее)
NAME_PRIORITY = {"arbuz": 10, "magnum": 20, "astore": 30}  # названия A-Store распознаны с картинок


def _primary(offers: list[StoreProduct], codes: dict[int, str]) -> StoreProduct:
    return sorted(
        offers,
        key=lambda o: (not o.is_active, o.is_markdown, NAME_PRIORITY.get(codes.get(o.store_id, ""), 50), o.id),
    )[0]


def refresh_fields(product: Product, offers: list[StoreProduct], codes: dict[int, str]) -> None:
    if not offers:
        return
    p = _primary(offers, codes)
    if not product.name_locked:
        product.name = prettify_upper_name(p.name)[:500]
    brand = p.brand or next((o.brand for o in offers if o.brand), None)
    product.brand = prettify_upper_name(brand) if brand and brand.isupper() and len(brand) > 3 else brand
    product.size_value, product.size_unit = p.size_value, p.size_unit
    product.size_text = p.size_text or format_size(p.size_value, p.size_unit)
    product.barcode = p.barcode or next((o.barcode for o in offers if o.barcode), None)
    product.image_url = p.image_url or next((o.image_url for o in offers if o.image_url), None)
    if not product.category_locked:
        product.category_id = p.category_id or next((o.category_id for o in offers if o.category_id), None)


def recompute(session: Session, product_ids: set[int] | None = None) -> int:
    """Пересчитывает агрегаты карточек. product_ids=None — все карточки."""
    if product_ids is not None and not product_ids:
        return 0
    # Несохранённые изменения пишутся в базу, затем предложения читаются полностью
    # (populate_existing дочитывает поля, не загруженные при приёме данных и сопоставлении)
    session.flush()
    codes = {s.id: s.code for s in session.scalars(select(Store))}
    q = select(StoreProduct).where(StoreProduct.product_id.is_not(None)).execution_options(populate_existing=True)
    if product_ids is not None:
        q = q.where(StoreProduct.product_id.in_(product_ids))
    by_product: dict[int, list[StoreProduct]] = defaultdict(list)
    for sp in session.scalars(q):
        by_product[sp.product_id].append(sp)

    pq = select(Product)
    if product_ids is not None:
        pq = pq.where(Product.id.in_(product_ids))
    count = 0
    now = utcnow()
    for product in session.scalars(pq):
        offers = by_product.get(product.id, [])
        if not offers:
            if product.is_active:
                product.is_active = False
                product.active_offers = 0
                product.has_comparison = False
                product.updated_at = now
            continue
        refresh_fields(product, offers, codes)
        _aggregate(product, offers, codes)
        count += 1
    session.flush()
    return count


def _aggregate(product: Product, offers: list[StoreProduct], codes: dict[int, str]) -> None:
    active = [o for o in offers if o.is_active and o.price is not None]
    available = [o for o in active if o.is_available is not False]
    pool = available or active
    product.active_offers = len(active)
    product.is_active = bool(active)
    product.is_markdown = bool(active) and all(o.is_markdown for o in active)
    product.store_mask = "," + ",".join(sorted({codes.get(o.store_id, "") for o in active})) + "," if active else ""
    if pool:
        best = min(pool, key=lambda o: (o.price, o.id))
        product.best_price = best.price
        product.best_store_id = best.store_id
        product.max_price = max(o.price for o in pool)
    else:
        product.best_price = product.best_store_id = product.max_price = None

    stores_in_pool = {o.store_id for o in available}
    if len(stores_in_pool) >= 2:
        hi, lo = product.max_price, product.best_price
        product.has_comparison = True
        product.savings_abs = round(hi - lo, 2)
        product.savings_pct = round((hi - lo) / hi * 100, 1) if hi else None
    else:
        product.has_comparison = False
        product.savings_abs = product.savings_pct = None

    discounts = [o.discount_pct for o in pool if o.discount_pct]
    product.max_discount_pct = max(discounts) if discounts else None
    units = [(o.unit_price, o.unit_label) for o in pool if o.unit_price]
    if units:
        product.best_unit_price, product.unit_label = min(units)
    else:
        product.best_unit_price = product.unit_label = None
    product.last_checked_at = max((o.last_checked_at for o in offers if o.last_checked_at), default=None)
    product.last_price_change_at = max((o.last_changed_at for o in offers if o.last_changed_at), default=None)
    names = {o.name for o in offers}
    brands = {o.brand for o in offers if o.brand}
    product.search_text = search_blob(product.name, *sorted(names), *sorted(brands), product.barcode)
