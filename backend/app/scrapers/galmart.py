"""Парсер Galmart (galmart.kz) — сеть супермаркетов, доставка в Алматы и Астане.

Источник — публичные HTML-страницы каталога. Сервер встраивает в каждую страницу данные
в window.__INITIAL_DATA__:
- /catalog — дерево разделов (catalog[].sections[]: id, название, признак adult);
- /catalog/<раздел>/<подраздел> — первые 24 товара подраздела (по популярности): id, артикул,
  название, бренд, производитель, страна, цена, старая цена, единица (шт/кг), наличие.
Следующие страницы подраздела сайт подгружает через /api/, а /api/ закрыт в robots.txt —
к нему мы не обращаемся. Поэтому собираются только первые 24 товара каждого подраздела
плюс товары со страниц акций (/specials/<id>) и подборок (/compilations/<id>).

Город: страница с сервера не зависит от выбранного города (город хранится в браузере).
Проверено 03.12.2026 на 24 товарах раздела «Молоко, сливки»: цены для Алматы и Астаны
совпадают между собой и с данными страницы. Наличие (available) может зависеть от города,
поэтому используется только как подсказка.

Запрета на автоматический сбор в правилах сайта (galmart.kz/legal/*) нет.
Разделы для взрослых (adult — алкоголь, табак) не обходятся.
"""
from __future__ import annotations

import json
import re

from ..normalize import Size, clean, clean_ingredients, parse_size
from .base import BaseScraper, ScrapedOffer, ScrapeResult, discount_from_prices
from .http import BlockedError, ScrapeError, looks_like_challenge

SITE = "https://galmart.kz"
_MARKER = "window.__INITIAL_DATA__="


def initial_data(html: str) -> dict:
    i = html.find(_MARKER)
    if i < 0:
        raise ScrapeError("на странице нет данных __INITIAL_DATA__ — возможно, изменилась вёрстка")
    obj, _ = json.JSONDecoder().raw_decode(html[i + len(_MARKER):])
    return obj if isinstance(obj, dict) else {}


def page_products(data: dict) -> list[dict]:
    """Товары страницы подраздела: __INITIAL_DATA__.category.products."""
    items = (data.get("category") or {}).get("products") or data.get("products") or []
    return [x for x in items if isinstance(x, dict)]


def _truthy(v) -> bool:
    return v is True or str(v).lower() == "true"


def catalog_sections(data: dict) -> list[tuple[str, str, str, str]]:
    """[(id раздела, название раздела, id подраздела, название подраздела)] без разделов для взрослых."""
    out = []
    for cat in data.get("catalog") or []:
        if _truthy(cat.get("adult")):
            continue
        for sec in cat.get("sections") or []:
            if _truthy(sec.get("adult")):
                continue
            out.append((str(cat.get("id")), clean(cat.get("title")), str(sec.get("id")), clean(sec.get("title"))))
    return out


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return round(x, 2) if x > 0 else None


def parse_product(raw: dict, category_raw: str | None) -> ScrapedOffer | None:
    pid = raw.get("id")
    name = clean(raw.get("title"))
    price = _num(raw.get("price"))
    if pid is None or not name or price is None:
        return None
    old = _num(raw.get("old_price"))
    if old is not None and old <= price:
        old = None
    unit = (raw.get("unit") or "").strip().lower()
    weighted = unit == "кг"
    size = Size(1000.0, "g", "1 кг", per_kg=True) if weighted else parse_size(name)
    nutrition = {}
    for src, dst in (("calories", "kcal"), ("protein", "protein"), ("fat", "fat"), ("carbohydrates", "carbs")):
        v = _num(raw.get(src))
        if v is not None and v <= (1000 if dst == "kcal" else 100):
            nutrition[dst] = v
    photos = raw.get("photos") or []
    country = clean(raw.get("country_name"))
    return ScrapedOffer(
        external_id=str(pid),
        source_id=str(raw.get("articul") or pid),
        name=name,
        price=price,
        old_price=old,
        discount_pct=discount_from_prices(price, old),
        brand=clean(raw.get("brand_name")) or None,
        manufacturer=clean(raw.get("manufacturer_name")) or None,
        country=country.capitalize() if country.isupper() else (country or None),
        category_raw=category_raw,
        size=size,
        is_weighted=weighted,
        url=f"{SITE}/product/{pid}",
        image_url=photos[0] if photos and isinstance(photos[0], str) else None,
        promo_label=clean(raw.get("action_badge")) or None if isinstance(raw.get("action_badge"), str) else None,
        is_available=bool(raw.get("available")) if raw.get("available") is not None else None,
        ingredients=clean_ingredients(raw.get("composition")),
        nutrition=nutrition or None,
    )


class GalmartScraper(BaseScraper):
    code = "galmart"
    name = "Galmart"
    base_url = SITE
    color = "#A15BD6"
    default_interval_min = 720
    request_delay = 2.0
    retry_forbidden = False

    def extra_headers(self) -> dict:
        return {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": SITE + "/"}

    def _page(self, path: str) -> tuple[str, dict]:
        text = self.http.get(SITE + path).text
        if looks_like_challenge(text):
            raise BlockedError(f"сайт показал проверку «вы не робот» для {SITE + path}")
        return text, initial_data(text)

    def scrape(self) -> ScrapeResult:
        if self.ctx.settings.city != "almaty":
            return ScrapeResult([], complete=False, notes=["Galmart подключён только для Алматы"])
        offers: dict[str, ScrapedOffer] = {}
        pages = errors = 0
        complete = True
        notes: list[str] = []
        try:
            _t, data = self._page("/catalog")
            pages += 1
        except ScrapeError as exc:
            return ScrapeResult([], complete=False, pages=pages, errors=1, notes=[str(exc)])
        sections = catalog_sections(data)
        if not sections:
            return ScrapeResult([], complete=False, pages=pages, errors=1,
                                notes=["не найдено разделов каталога — возможно, изменилась вёрстка"])
        self.ctx.log("info", f"Galmart: подразделов для обхода — {len(sections)}")

        blocked = None
        for cat_id, cat_name, sec_id, sec_name in sections:
            path = f"/catalog/{cat_id}/{sec_id}"
            try:
                _t, d = self._page(path)
            except BlockedError as exc:
                blocked = str(exc)
                break
            except (ScrapeError, ValueError) as exc:
                errors += 1
                complete = False
                self.ctx.log("error", f"Galmart: ошибка подраздела «{cat_name} / {sec_name}»", f"{path}: {exc}")
                continue
            pages += 1
            for raw in page_products(d):
                o = parse_product(raw, f"{cat_name} / {sec_name}")
                if o is not None:
                    offers.setdefault(o.external_id, o)
            self.ctx.heartbeat(pages, len(offers))

        # Акции и подборки с главной: в них товары со скидкой, которых может не быть среди первых 24
        if not blocked:
            try:
                home, _d = self._page("/")
                pages += 1
                promo, _d = self._page("/promoaction")
                pages += 1
                extra = sorted(set(re.findall(r'href="(/(?:specials|compilations)/\d+)"', home + promo)))
            except (ScrapeError, ValueError):
                extra = []
            for path in extra[:30]:
                try:
                    _t, d = self._page(path)
                except BlockedError as exc:
                    blocked = str(exc)
                    break
                except (ScrapeError, ValueError):
                    continue
                pages += 1
                block = d.get("special") or d.get("compilation") or {}
                label = clean(block.get("title")) if d.get("special") else None
                for raw in block.get("goods_list") or d.get("products") or []:
                    o = parse_product(raw, None)
                    if o is None:
                        continue
                    if o.external_id in offers:
                        if label and offers[o.external_id].old_price and not offers[o.external_id].promo_label:
                            offers[o.external_id].promo_label = label
                        continue
                    if label and o.old_price:
                        o.promo_label = label
                    offers[o.external_id] = o
                self.ctx.heartbeat(pages, len(offers))

        if blocked:
            complete = False
            notes.append(f"сбор остановлен: {blocked}. Защита сайта не обходится — повтор при следующем запуске")
            self.ctx.log("warning", "Galmart: сайт ограничил доступ, сбор остановлен", blocked)
        notes.insert(0, f"подразделов: {len(sections)}; с каждого — первые 24 товара (остальные сайт отдаёт "
                        f"только через /api/, закрытый в robots.txt)")
        if complete and not offers:
            complete = False
            notes.append("не получено ни одного товара — возможно, изменилась вёрстка")
        return ScrapeResult(list(offers.values()), complete=complete, pages=pages, errors=errors, notes=notes)
