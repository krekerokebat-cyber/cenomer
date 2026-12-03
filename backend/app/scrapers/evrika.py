"""Парсер Evrika (evrika.com) — раздел «Техника».

Источник — страницы разделов каталога /catalog/<раздел>/c<номер> с листанием ?page=N
(разрешено в robots.txt). В каждой странице есть микроразметка schema.org (JSON-LD):
Product с AggregateOffer — общее число товаров раздела (offerCount) и товары страницы
(название, цена, ссылка, фото, наличие, город — areaServed, проверяется: нужен Алматы).
Старая (зачёркнутая) цена есть только в карточках на странице — берётся оттуда по ссылке товара.
"""
from __future__ import annotations

import json
import math
import re

from ..normalize import clean
from .base import ScrapedOffer, discount_from_prices
from .http import ScrapeError
from .tech import CityMismatch, Page, Section, TechScraper, price_value

SITE = "https://evrika.com"

_LD = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S)
_PID = re.compile(r"/p(\d+)/?$")
_CARD_SPLIT = re.compile(r'class="[^"]*\bproductCard-ui\b')


def availability(value: str | None) -> bool | None:
    v = (value or "").rsplit("/", 1)[-1].lower()
    if v in {"instock", "limitedavailability", "onlineonly", "instoreonly"}:
        return True
    if v in {"outofstock", "soldout", "discontinued"}:
        return False
    return None


def _old_prices(html: str) -> dict[str, float]:
    """Зачёркнутые цены из карточек страницы: номер товара → старая цена."""
    out: dict[str, float] = {}
    parts = _CARD_SPLIT.split(html)
    for card in parts[1:]:
        link = re.search(r'href="(/catalog/[^"]+/p(\d+))"', card)
        old = re.search(r'__oldPrice\b[^"]*"[^>]*>([\d\s  ]+)', card)
        if link and old:
            value = price_value(old.group(1))
            if value:
                out.setdefault(link.group(2), value)
    return out


def parse_listing(html: str, section_name: str) -> Page:
    """Товары и число страниц раздела из HTML (чистая функция, покрыта тестами)."""
    product = None
    for raw in _LD.findall(html):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product" and isinstance(data.get("offers"), dict) \
                and data["offers"].get("@type") == "AggregateOffer":
            product = data
            break
    if product is None:
        raise ScrapeError("нет микроразметки раздела (AggregateOffer) — изменилась вёрстка")
    agg = product["offers"]
    items = agg.get("offers") or []
    olds = _old_prices(html)
    out = []
    for o in items:
        area = ((o.get("areaServed") or {}).get("name") or "").strip()
        if area and area != "Алматы":
            raise CityMismatch(f"Evrika: страница с ценами города «{area}», а не Алматы")
        url = o.get("url") or ""
        m = _PID.search(url)
        name = clean(o.get("name"))
        price = price_value(o.get("price"))
        if not m or not name or price is None:
            continue
        old = olds.get(m.group(1))
        old = old if old and old > price else None
        out.append(ScrapedOffer(
            external_id=m.group(1),
            source_id=m.group(1),
            name=name,
            price=price,
            old_price=old,
            discount_pct=discount_from_prices(price, old),
            category_raw=section_name,
            url=url,
            image_url=o.get("image") or None,
            is_available=availability(o.get("availability")),
        ))
    total = None
    count = agg.get("offerCount")
    if count and items:
        total = max(1, math.ceil(int(count) / len(items)))
    return Page(out, total)


class EvrikaScraper(TechScraper):
    code = "evrika"
    name = "Evrika"
    base_url = SITE
    color = "#C98500"  # слот 4 палитры
    SECTIONS = [
        Section("Смартфоны", "/catalog/smartfony/c234"),
        Section("Ноутбуки", "/catalog/noutbuki/c207"),
        Section("Планшеты", "/catalog/planshety/c70"),
        Section("Телевизоры", "/catalog/led-televizory/c228"),
        Section("Наушники", "/catalog/naushniki-1/c183"),
        Section("Смарт-часы", "/catalog/smart-chasy/c310"),
        Section("Игровые приставки", "/catalog/igrovye-pristavki/c120"),
        Section("Холодильники", "/catalog/holodilniki/c246"),
        Section("Стиральные машины", "/catalog/stiralnye-mashiny/c249"),
        Section("Пылесосы", "/catalog/pylesosy/c160"),
        Section("Микроволновые печи", "/catalog/mikrovolnovye-pechi/c252"),
    ]

    def parse_page(self, html: str, section: Section, page: int) -> Page:
        return parse_listing(html, section.name)
