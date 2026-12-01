"""Парсер Arbuz (arbuz.kz).

Источник — публичные HTML-страницы каталога, которые разрешены в robots.txt
(раздел /api/ закрыт для роботов, поэтому к нему мы не обращаемся).
Каждая карточка товара на странице содержит JSON с данными товара в атрибуте `:product`.
Страницы категорий поддерживают параметры sort[name]=1 (стабильный порядок), limit и page.
Дерево категорий берётся из `window.siteCatalogTree` главной страницы.
"""
from __future__ import annotations

import html
import json
import os
import re

from ..normalize import barcode_from_filename, clean, clean_ingredients, normalize_gtin, parse_size, Size
from .base import BaseScraper, ScrapedOffer, ScrapeResult, discount_from_prices
from .http import ScrapeError

SITE = "https://arbuz.kz"
PAGE_LIMIT = 100
PRODUCT_RE = re.compile(r':product="([^"]+)"')
UUID_PREFIX_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-", re.I)
# Подборки и разделы, которые не обходим: «Скидки» дублирует основные категории,
# алкоголь и аптека — товары с ограничениями продажи.
DEFAULT_EXCLUDE = {"skidki", "alkogol", "apteka"}


class ArbuzScraper(BaseScraper):
    code = "arbuz"
    name = "Arbuz"
    base_url = SITE
    color = "#3987E5"
    default_interval_min = 120

    def __init__(self, ctx):
        self.request_delay = ctx.settings.arbuz_request_delay
        super().__init__(ctx)
        raw = os.getenv("ARBUZ_EXCLUDE_CATEGORIES")
        self.exclude = {x.strip() for x in raw.split(",") if x.strip()} if raw is not None else DEFAULT_EXCLUDE

    def extra_headers(self) -> dict:
        return {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}

    # ------------------------------------------------------------------
    def _categories(self, city: str) -> list[dict]:
        page = self.http.get(f"{SITE}/ru/{city}/").text
        marker = "window.siteCatalogTree"
        i = page.find(marker)
        if i < 0:
            raise ScrapeError("На главной странице не найдено дерево категорий (siteCatalogTree)")
        j = page.find("[", i)
        tree, _ = json.JSONDecoder().raw_decode(page[j:])
        cats = []
        self.excluded_names: set[str] = set()
        for node in tree:
            uri = node.get("uri") or ""
            m = re.search(r"/catalog/cat/(\d+)-([a-z0-9_]+)", uri)
            if not m:
                continue
            slug = m.group(2)
            if slug in self.exclude or m.group(1) in self.exclude:
                self.excluded_names.add(clean(node.get("name")).lower())
                continue
            cats.append({"id": m.group(1), "slug": slug, "name": clean(node.get("name")), "uri": uri})
        return cats

    def scrape(self) -> ScrapeResult:
        city = self.ctx.settings.city_info["arbuz_slug"]
        cats = self._categories(city)
        if not cats:
            return ScrapeResult([], complete=False, pages=1, errors=1, notes=["не найдено ни одной категории"])
        self.ctx.log("info", f"Arbuz: категорий для обхода — {len(cats)}", ", ".join(c["name"] for c in cats))

        offers: dict[str, ScrapedOffer] = {}
        pages, errors = 1, 0
        complete = True
        max_pages = self.ctx.settings.arbuz_max_pages_per_category
        for cat in cats:
            seen_in_cat: set[str] = set()
            first_size = None
            page = 1
            while page <= max_pages:
                try:
                    resp = self.http.get(
                        SITE + cat["uri"],
                        params={"sort[name]": 1, "limit": PAGE_LIMIT, "page": page},
                    )
                    items = self._parse_page(resp.text)
                except (ScrapeError, ValueError) as exc:
                    errors += 1
                    complete = False
                    self.ctx.log("error", f"Arbuz: ошибка в категории «{cat['name']}», стр. {page}", str(exc))
                    break
                pages += 1
                if not items:
                    break
                new_ids = 0
                for raw in items:
                    pid = str(raw.get("id") or "")
                    if not pid or pid in seen_in_cat:
                        continue
                    seen_in_cat.add(pid)
                    new_ids += 1
                    if pid in offers:
                        continue
                    try:
                        offer = self._parse_product(raw, cat["name"])
                    except Exception as exc:
                        errors += 1
                        self.ctx.log("warning", "Arbuz: не удалось разобрать товар", f"{pid}: {exc}")
                        continue
                    if offer is not None:
                        offers[pid] = offer
                self.ctx.heartbeat(pages, len(offers))
                if new_ids == 0:
                    break
                if first_size is None:
                    first_size = len(items)
                if len(items) < first_size:
                    break
                page += 1
            else:
                self.ctx.log("warning", f"Arbuz: достигнут лимит страниц в «{cat['name']}»", str(max_pages))

        notes = [f"категорий: {len(cats)}"]
        if complete and not offers:
            complete = False
            notes.append("не получено ни одного товара — возможно, изменилась вёрстка")
        return ScrapeResult(list(offers.values()), complete=complete, pages=pages, errors=errors, notes=notes)

    # ------------------------------------------------------------------
    @staticmethod
    def _parse_page(text: str) -> list[dict]:
        out = []
        for m in PRODUCT_RE.finditer(text):
            out.append(json.loads(html.unescape(m.group(1))))
        return out

    @staticmethod
    def _image(url: str | None) -> str | None:
        if not url:
            return None
        return url.replace("%w", "400").replace("%h", "400")

    @staticmethod
    def _piece_size(raw: dict) -> Size | None:
        """Весовой товар, который продаётся штуками («Форель … 300/400 кг», «Капуста цветная, кг»).
        Arbuz пишет: «Цена за штуку указана с учетом максимального веса», поэтому цена — за одну
        штуку весом pieceWeightMin–pieceWeightMax кг, а цена за кг = цена / pieceWeightMax.
        None — товар не такой; пустой Size — такой, но вес штуки неизвестен."""
        if not raw.get("isWeighted") or (raw.get("measure") or "").strip().lower() != "шт":
            return None
        try:
            lo = float(raw.get("pieceWeightMin") or 0)
            hi = float(raw.get("pieceWeightMax") or 0)
        except (TypeError, ValueError):
            return Size()
        hi = hi or lo
        if hi <= 0:
            return Size()
        lo = lo if 0 < lo < hi else hi
        kg = lambda v: f"{v:.3f}".rstrip("0").rstrip(".").replace(".", ",")  # noqa: E731
        weight = f"{kg(lo)}–{kg(hi)} кг" if lo < hi else f"{kg(hi)} кг"
        return Size(round(hi * 1000, 1), "g", f"1 шт, {weight}", is_range=True)

    @staticmethod
    def _barcode(raw: dict) -> str | None:
        code = normalize_gtin(str(raw.get("barcode") or ""))
        if code:
            return code
        url = raw.get("image") or ""
        base = url.split("?", 1)[0].rsplit("/", 1)[-1]
        if base.startswith("file_name__"):
            rest = UUID_PREFIX_RE.sub("", base[len("file_name__"):])
            return barcode_from_filename(rest)
        return None

    @staticmethod
    def _manufacturer(raw: dict) -> str | None:
        ch = raw.get("characteristics")
        if isinstance(ch, list):
            for item in ch:
                if isinstance(item, dict):
                    title = str(item.get("name") or item.get("title") or "").lower()
                    if "производител" in title:
                        val = clean(str(item.get("value") or ""))
                        return val or None
        return None

    @staticmethod
    def _nutrition(raw: dict) -> dict | None:
        """Пищевая ценность на 100 г: {'fats': '1,3', 'kcal': '316', 'carbs': '63,3', 'protein': '11,5'}."""
        n = raw.get("nutrition")
        if not isinstance(n, dict):
            return None
        out = {}
        for src, dst in (("kcal", "kcal"), ("protein", "protein"), ("fats", "fat"), ("carbs", "carbs")):
            try:
                v = float(str(n.get(src)).replace(",", ".").strip())
            except (TypeError, ValueError):
                continue
            if 0 <= v <= (1000 if dst == "kcal" else 100):
                out[dst] = round(v, 2)
        return out or None

    def _parse_product(self, raw: dict, top_category: str) -> ScrapedOffer | None:
        name = clean(raw.get("name"))
        price = raw.get("priceActual")
        if not name or price in (None, "") or float(price) <= 0:
            return None
        price = round(float(price), 2)
        prev = raw.get("pricePrevious")
        old_price = round(float(prev), 2) if prev and float(prev) > price else None

        info = raw.get("additionalInformation") or {}
        levels = [clean(info.get(k)) for k in ("categoryLevel1", "categoryLevel2", "categoryLevel3") if info.get(k)]
        if levels and levels[0].lower() in getattr(self, "excluded_names", set()):
            return None  # товар из исключённого раздела, попавший через подборку
        category_raw = " / ".join(levels) if levels else top_category

        weighted = bool(raw.get("isWeighted")) and (raw.get("measure") or "").strip().lower() == "кг"
        piece = None if weighted else self._piece_size(raw)
        if weighted:
            size = Size(1000.0, "g", "1 кг", per_kg=True)
        else:
            size = piece if piece is not None else parse_size(name)

        is_markdown = name.lower().startswith("дисконт")
        label = clean(raw.get("saleLabel")) or None
        if is_markdown:
            label = "Уценка (короткий срок годности)"
        elif old_price and not raw.get("discount") and raw.get("friendsDiscount"):
            label = "Скидка Arbuz Friends"

        uri = raw.get("uri") or ""
        return ScrapedOffer(
            external_id=str(raw["id"]),
            source_id=str(raw["id"]),
            name=name,
            price=price,
            old_price=old_price,
            discount_pct=discount_from_prices(price, old_price),
            brand=clean(raw.get("brandName")) or None,
            manufacturer=self._manufacturer(raw),
            country=clean(raw.get("producerCountry")) or None,
            category_raw=category_raw,
            barcode=self._barcode(raw),
            size=size,
            is_weighted=weighted,
            url=SITE + uri if uri.startswith("/") else (uri or None),
            image_url=self._image(raw.get("image")),
            promo_label=label,
            is_available=bool(raw.get("isAvailable")) and not bool(raw.get("isComingSoon")),
            is_markdown=is_markdown,
            ingredients=clean_ingredients(raw.get("ingredients") or raw.get("compound")),
            nutrition=self._nutrition(raw),
        )
