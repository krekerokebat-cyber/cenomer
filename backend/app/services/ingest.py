"""Приём результатов парсинга: обновление цен, история цен и скидок, обнаружение исчезнувших товаров."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, load_only

from ..categories import OTHER_SLUG, category_ids_by_slug, map_category_slug
from ..models import DiscountEpisode, PriceHistory, Product, Store, StoredImage, StoreProduct
from ..normalize import format_size, unit_price
from ..scrapers.base import IMAGES_PATH, ScrapedOffer
from ..timeutil import utcnow

# Сколько успешных полных сборов подряд товар должен отсутствовать, чтобы считаться исчезнувшим.
MISSING_RUNS_TO_DISAPPEAR = 2
# Защита от ложного «исчезновения» всего каталога при сбое вёрстки.
MIN_SEEN_SHARE = 0.5
# Хранимые фото, которые давно не встречались при сборе, удаляются (место в бесплатной базе)
STORED_IMAGE_KEEP_DAYS = 180

# Колонки, которые читаются из базы при повторном сборе. Описательные поля (название, ссылки,
# фото...) не читаются: их изменение определяется по content_hash. Это в разы уменьшает трафик
# с удалённой базой (важно для бесплатных тарифов с лимитом исходящего трафика).
_INGEST_COLUMNS = (
    StoreProduct.id, StoreProduct.store_id, StoreProduct.external_id, StoreProduct.product_id,
    StoreProduct.content_hash, StoreProduct.price, StoreProduct.old_price, StoreProduct.discount_pct,
    StoreProduct.is_available, StoreProduct.is_active, StoreProduct.missing_runs,
)


@dataclass
class IngestStats:
    seen: int = 0
    new: int = 0
    updated: int = 0
    price_changes: int = 0
    disappeared: int = 0
    reappeared: int = 0
    content_changed: int = 0
    new_product_ids: list[int] | None = None
    # Карточки, чьи агрегаты (цена, скидка, наличие, название) нужно пересчитать
    affected_product_ids: set[int] = field(default_factory=set)
    note: str | None = None

    @property
    def match_dirty(self) -> bool:
        """Нужно ли пересопоставление: появились, вернулись, исчезли товары или изменились их описания."""
        return bool(self.new or self.content_changed or self.reappeared or self.disappeared)


def _same(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) < 0.005


def ingest_offers(session: Session, store: Store, run_id: int | None, offers: list[ScrapedOffer],
                  complete: bool) -> IngestStats:
    stats = IngestStats(new_product_ids=[])
    now = utcnow()
    cat_ids = category_ids_by_slug(session)
    segment = store.kind or "grocery"
    save_images(session, offers, now)
    session.flush()
    existing: dict[str, StoreProduct] = {
        sp.external_id: sp for sp in session.scalars(
            select(StoreProduct).where(StoreProduct.store_id == store.id)
            .options(load_only(*_INGEST_COLUMNS)).execution_options(populate_existing=True))
    }
    open_eps: dict[int, DiscountEpisode] = {
        ep.store_product_id: ep for ep in session.scalars(
            select(DiscountEpisode).join(StoreProduct, StoreProduct.id == DiscountEpisode.store_product_id)
            .where(StoreProduct.store_id == store.id, DiscountEpisode.ended_at.is_(None))
        )
    }
    previously_active = sum(1 for sp in existing.values() if sp.is_active)

    seen: set[str] = set()
    new_sps: list[StoreProduct] = []
    for o in offers:
        if o.external_id in seen:
            continue
        seen.add(o.external_id)
        stats.seen += 1
        up, ul = unit_price(o.price, o.size)
        fields = _fields(o, cat_ids, segment)
        digest = _digest(fields)
        sp = existing.get(o.external_id)
        if sp is None:
            sp = StoreProduct(store_id=store.id, external_id=o.external_id, first_seen_at=now, missing_runs=0)
            _set_fields(sp, fields)
            sp.content_hash = digest
            sp.price, sp.old_price, sp.discount_pct = o.price, o.old_price, o.discount_pct
            sp.unit_price, sp.unit_label = up, ul
            sp.is_available = o.is_available
            sp.is_active = True
            sp.last_seen_at = sp.last_checked_at = sp.last_changed_at = now
            session.add(sp)
            new_sps.append(sp)
            stats.new += 1
            continue

        content_changed = sp.content_hash != digest
        if content_changed:
            _set_fields(sp, fields)
            sp.content_hash = digest
            stats.content_changed += 1
        price_changed = not _same(sp.price, o.price)
        disc_changed = not _same(sp.old_price, o.old_price)
        avail_changed = sp.is_available != o.is_available
        reappeared = not sp.is_active
        event = None
        if reappeared:
            event = "reappeared"
            stats.reappeared += 1
        elif price_changed:
            event = "price"
        elif disc_changed:
            event = "discount"
        elif avail_changed:
            event = "availability"
        if event:
            session.add(PriceHistory(store_product_id=sp.id, run_id=run_id, recorded_at=now, price=o.price,
                                     old_price=o.old_price, discount_pct=o.discount_pct,
                                     is_available=o.is_available, event=event))
            sp.last_changed_at = now
            stats.updated += 1
            if price_changed:
                stats.price_changes += 1
        if event or content_changed or not _same(sp.discount_pct, o.discount_pct):
            if sp.product_id:
                stats.affected_product_ids.add(sp.product_id)
            sp.unit_price, sp.unit_label = up, ul
        if reappeared:
            sp.disappeared_at = None
        sp.price, sp.old_price, sp.discount_pct = o.price, o.old_price, o.discount_pct
        sp.is_available = o.is_available
        sp.is_active = True
        sp.missing_runs = 0
        sp.last_seen_at = sp.last_checked_at = now
        _sync_discount(session, sp, o, open_eps.get(sp.id), now)

    session.flush()
    # Новые предложения: первая точка истории, эпизод скидки и собственная карточка товара.
    # Карточки вставляются одним пакетом (id приходят через RETURNING) — это важно при удалённой базе.
    new_products: list[tuple[StoreProduct, Product]] = []
    for sp in new_sps:
        session.add(PriceHistory(store_product_id=sp.id, run_id=run_id, recorded_at=now, price=sp.price,
                                 old_price=sp.old_price, discount_pct=sp.discount_pct,
                                 is_available=sp.is_available, event="initial"))
        if sp.old_price:
            session.add(DiscountEpisode(store_product_id=sp.id, started_at=now, last_seen_at=now, price=sp.price,
                                        old_price=sp.old_price, discount_pct=sp.discount_pct,
                                        label=sp.promo_label, valid_until=sp.promo_ends))
        product = Product(name=sp.name, brand=sp.brand, category_id=sp.category_id, image_url=sp.image_url,
                          size_value=sp.size_value, size_unit=sp.size_unit, size_text=sp.size_text,
                          barcode=sp.barcode, search_text="")
        session.add(product)
        new_products.append((sp, product))
    if new_products:
        session.flush()
        for sp, product in new_products:
            sp.product_id = product.id
            stats.new_product_ids.append(product.id)
            stats.affected_product_ids.add(product.id)

    # Исчезнувшие товары — только по полному и правдоподобному сбору
    if complete:
        if previously_active > 50 and stats.seen < previously_active * MIN_SEEN_SHARE:
            stats.note = (f"получено {stats.seen} товаров при {previously_active} активных — "
                          f"исчезновения не фиксируются (подозрение на сбой источника)")
        else:
            for ext_id, sp in existing.items():
                if ext_id in seen or not sp.is_active:
                    continue
                sp.missing_runs = (sp.missing_runs or 0) + 1
                if sp.missing_runs >= MISSING_RUNS_TO_DISAPPEAR:
                    sp.is_active = False
                    sp.disappeared_at = now
                    session.add(PriceHistory(store_product_id=sp.id, run_id=run_id, recorded_at=now,
                                             price=sp.price, old_price=sp.old_price,
                                             discount_pct=sp.discount_pct, is_available=False,
                                             event="disappeared"))
                    ep = open_eps.get(sp.id)
                    if ep is not None:
                        ep.ended_at = now
                    stats.disappeared += 1
                    if sp.product_id:
                        stats.affected_product_ids.add(sp.product_id)
    session.flush()
    # Время проверки карточек обновляется одним запросом на стороне базы, без чтения карточек
    session.execute(
        update(Product)
        .where(Product.id.in_(select(StoreProduct.product_id).where(
            StoreProduct.store_id == store.id, StoreProduct.last_checked_at == now)))
        .values(last_checked_at=now)
        .execution_options(synchronize_session=False)
    )
    return stats


def save_images(session: Session, offers: list[ScrapedOffer], now) -> None:
    """Сохраняет фото, которые парсер передал содержимым (image_data), под ключом из image_url.
    Одинаковое фото хранится один раз; давно не встречавшиеся фото удаляются."""
    found: dict[str, tuple[bytes, str]] = {}
    for o in offers:
        if o.image_data and o.image_url and o.image_url.startswith(IMAGES_PATH):
            key, _, ext = o.image_url[len(IMAGES_PATH):].partition(".")
            found[key] = (o.image_data, ext or "webp")
    if not found:
        return
    known = set(session.scalars(select(StoredImage.key).where(StoredImage.key.in_(list(found)))))
    for key, (data, ext) in found.items():
        if key not in known:
            session.add(StoredImage(key=key, mime=f"image/{ext}", data=data, created_at=now, last_used_at=now))
    if known:
        session.execute(update(StoredImage).where(StoredImage.key.in_(list(known))).values(last_used_at=now)
                        .execution_options(synchronize_session=False))
    session.execute(delete(StoredImage).where(StoredImage.last_used_at < now - timedelta(days=STORED_IMAGE_KEEP_DAYS))
                    .execution_options(synchronize_session=False))


_COMPOSITION = ("ingredients", "kcal", "protein", "fat", "carbs")


def _fields(o: ScrapedOffer, cat_ids: dict[str, int], segment: str = "grocery") -> dict:
    size_value = o.size.value if o.size.known else None
    size_unit = o.size.unit if o.size.known else None
    fields = {
        "source_id": o.source_id,
        "name": o.name[:500],
        "brand": (o.brand or None) and o.brand[:200],
        "manufacturer": o.manufacturer,
        "country": o.country,
        "category_raw": (o.category_raw or None) and o.category_raw[:300],
        "category_id": (cat_ids.get(map_category_slug(o.category_raw, segment))
                        or cat_ids.get(OTHER_SLUG.get(segment, "other"))),
        "barcode": o.barcode,
        "size_value": size_value,
        "size_unit": size_unit,
        "size_text": (o.size.text or None) if o.size.is_range else format_size(size_value, size_unit),
        "is_weighted": o.is_weighted,
        "url": o.url,
        "image_url": o.image_url,
        "promo_label": o.promo_label,
        "promo_starts": o.promo_starts,
        "promo_ends": o.promo_ends,
        "is_markdown": o.is_markdown,
    }
    # Состав попадает в отпечаток, только если он есть: у магазинов без состава отпечаток прежний,
    # и появление этих полей не вызывает лишнего пересопоставления
    nutri = o.nutrition or {}
    if o.ingredients or nutri:
        fields["ingredients"] = (o.ingredients or None) and o.ingredients[:1000]
        for key in ("kcal", "protein", "fat", "carbs"):
            fields[key] = nutri.get(key)
    return fields


def _digest(fields: dict) -> str:
    raw = json.dumps(fields, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _set_fields(sp: StoreProduct, fields: dict) -> None:
    for key, value in fields.items():
        setattr(sp, key, value)
    if "ingredients" not in fields:  # состав больше не публикуется (без чтения старого значения из базы)
        for key in _COMPOSITION:
            setattr(sp, key, None)


def _sync_discount(session: Session, sp: StoreProduct, o: ScrapedOffer, ep: DiscountEpisode | None, now) -> None:
    if o.old_price:
        if ep is not None and _same(ep.price, o.price) and _same(ep.old_price, o.old_price):
            ep.last_seen_at = now
            ep.valid_until = o.promo_ends or ep.valid_until
            return
        if ep is not None:
            ep.ended_at = now
        session.add(DiscountEpisode(store_product_id=sp.id, started_at=now, last_seen_at=now, price=o.price,
                                    old_price=o.old_price, discount_pct=o.discount_pct, label=o.promo_label,
                                    valid_until=o.promo_ends))
    elif ep is not None:
        ep.ended_at = now
