"""Парсер Magnum (magnum.kz).

Источник — публичный API, через который работает сам сайт magnum.kz (Strapi, порт 1337).
Сайт Magnum публикует только товары, участвующие в акциях своего города, поэтому
и в базу попадает именно этот ассортимент. Обычная (не акционная) цена товара
на сайте не публикуется — её мы не придумываем.

Особенность: id записи в Strapi — это переиспользуемый «слот» (одна запись хранит
разные товары в разные недели), поэтому стабильный ключ товара строится по штрихкоду
из имени файла картинки, а при его отсутствии — по внутреннему коду или названию.
"""
from __future__ import annotations

from ..normalize import (
    barcode_from_filename,
    clean,
    extract_quoted_brands,
    internal_code_from_filename,
    name_hash,
    parse_size,
)
from ..timeutil import parse_date
from .base import BaseScraper, ScrapedOffer, ScrapeResult, discount_from_prices
from .http import ScrapeError

API = "https://magnum.kz:1337/api"
SITE = "https://magnum.kz"
MEDIA = "https://magnum.kz:1337"
PAGE_SIZE = 100


class MagnumScraper(BaseScraper):
    code = "magnum"
    name = "Magnum"
    base_url = SITE
    color = "#D95926"  # проверено на различимость при дальтонизме в паре с цветом Arbuz
    default_interval_min = 30

    def __init__(self, ctx):
        self.request_delay = ctx.settings.magnum_request_delay
        super().__init__(ctx)

    def extra_headers(self) -> dict:
        return {"Accept": "application/json", "Origin": SITE, "Referer": SITE + "/"}

    # ------------------------------------------------------------------
    def _city(self) -> tuple[int, str]:
        info = self.ctx.settings.city_info
        slug = info["magnum_slug"]
        try:
            data = self.http.get(f"{API}/cities", params={"filters[slug][$eq]": slug}).json()
            items = data.get("data") or []
            if items:
                return int(items[0]["id"]), slug
        except (ScrapeError, ValueError, KeyError) as exc:
            self.ctx.log("warning", "Не удалось уточнить id города Magnum, использую значение по умолчанию", str(exc))
        return int(info["magnum_city_id"]), slug

    def scrape(self) -> ScrapeResult:
        city_id, city_slug = self._city()
        offers: dict[str, ScrapedOffer] = {}
        page, page_count, pages, errors = 1, 1, 0, 0
        skipped_no_price = 0
        duplicates = 0
        complete = True
        while page <= page_count:
            params = {
                "sort[0]": "id:asc",
                "pagination[page]": page,
                "pagination[pageSize]": PAGE_SIZE,
                "filters[shops][city][id][$eq]": city_id,
                "populate[image]": "*",
                "populate[category]": "*",
                "populate[discount_type]": "*",
            }
            try:
                data = self.http.get(f"{API}/products", params=params).json()
            except (ScrapeError, ValueError) as exc:
                errors += 1
                complete = False
                self.ctx.log("error", f"Magnum: ошибка загрузки страницы {page}", str(exc))
                break
            pages += 1
            meta = (data.get("meta") or {}).get("pagination") or {}
            page_count = int(meta.get("pageCount") or 1)
            for rec in data.get("data") or []:
                try:
                    offer = self._parse(rec, city_slug)
                except Exception as exc:  # одна битая запись не должна ронять весь сбор
                    errors += 1
                    self.ctx.log("warning", "Magnum: не удалось разобрать товар", f"{rec.get('id')}: {exc}")
                    continue
                if offer is None:
                    skipped_no_price += 1
                    continue
                prev = offers.get(offer.external_id)
                if prev is not None:
                    duplicates += 1
                    if offer.price >= prev.price:
                        continue
                offers[offer.external_id] = offer
            self.ctx.heartbeat(pages, len(offers))
            page += 1

        notes = []
        if skipped_no_price:
            notes.append(f"пропущено без цены (бонусные акции): {skipped_no_price}")
        if duplicates:
            notes.append(f"дубликатов объединено: {duplicates}")
        if complete and not offers:
            complete = False
            notes.append("API вернул 0 товаров — возможно, изменилась структура")
        return ScrapeResult(list(offers.values()), complete=complete, pages=pages, errors=errors, notes=notes)

    # ------------------------------------------------------------------
    def _parse(self, rec: dict, city_slug: str) -> ScrapedOffer | None:
        a = rec.get("attributes") or {}
        name = clean(a.get("name"))
        final_price = a.get("final_price")
        if not name or final_price in (None, "") or float(final_price) <= 0:
            return None  # «Супер бонус» и подобные акции без цены
        price = round(float(final_price), 2)
        start_price = a.get("start_price")
        old_price = round(float(start_price), 2) if start_price and float(start_price) > price else None

        images = ((a.get("image") or {}).get("data")) or []
        img_url = None
        img_name = None
        if images:
            ia = images[0].get("attributes") or {}
            img_name = ia.get("name") or ia.get("url")
            if ia.get("url"):
                img_url = MEDIA + ia["url"]
        barcode = barcode_from_filename(img_name) or barcode_from_filename(img_url)
        code = None if barcode else (internal_code_from_filename(img_name) or internal_code_from_filename(img_url))
        if barcode:
            external_id = f"ean:{barcode}"
        elif code:
            external_id = f"code:{code}"
        else:
            external_id = f"name:{name_hash(name)}"

        brands = extract_quoted_brands(name)
        category = (((a.get("category") or {}).get("data") or {}).get("attributes") or {}).get("label")
        dtype = (((a.get("discount_type") or {}).get("data") or {}).get("attributes") or {}).get("label")
        label = clean(dtype) if dtype else None
        if a.get("best_price") and not old_price:
            label = "Лучшая цена" if not label else f"{label} · лучшая цена"

        return ScrapedOffer(
            external_id=external_id,
            source_id=str(rec.get("id")),
            name=name,
            price=price,
            old_price=old_price,
            discount_pct=discount_from_prices(price, old_price),
            brand=", ".join(brands) if brands else None,
            category_raw=clean(category) if category else None,
            barcode=barcode,
            size=parse_size(name),
            is_weighted=parse_size(name).per_kg,
            url=f"{SITE}/products/{rec.get('id')}?city={city_slug}",
            image_url=img_url,
            promo_label=label,
            promo_starts=parse_date(a.get("action_start")),
            promo_ends=parse_date(a.get("action_end")),
            is_available=None,  # Magnum не публикует наличие
        )
