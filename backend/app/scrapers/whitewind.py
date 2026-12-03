"""Парсер «Белый Ветер» (shop.kz) — раздел «Техника».

Источник — страницы разделов каталога для Алматы: /almaty/offers/<раздел>/ (в каталоге без
города есть и товары, которых в Алматы нет). Листание — параметр PAGEN_N=<страница> из ссылок
пагинации на самой странице (номер N задаёт сайт). Карточка товара — элемент с атрибутом
data-product (JSON: артикул item_id, название, цена, фото, признак наличия dimension3)
и ссылкой /offer/<товар>/. Цена — «Цена в интернет-магазине», с НДС.
Уценённые товары (в названии «уценённый») отмечаются и в сравнение цен не попадают.
"""
from __future__ import annotations

import html as html_lib
import json
import re

from ..normalize import clean
from .base import ScrapedOffer, discount_from_prices
from .http import ScrapeError
from .tech import CityMismatch, Page, Section, TechScraper, absolute, price_value, text_of

SITE = "https://shop.kz"
CITY_PREFIX = "/almaty"

_CARD = re.compile(r"data-product='([^']*)'")
_PAGEN = re.compile(r'href="[^"]*[?&](PAGEN_\d+)=(\d+)"')
_OLD = re.compile(r'class="[^"]*(?:old-price|price-old|old_price|price_old)[^"]*"[^>]*>(.*?)</', re.S)


def availability(flag: str | None) -> bool | None:
    flag = (flag or "").lower()
    if flag == "available":
        return True
    if flag in {"not_available", "unavailable", "not available", "outofstock"}:
        return False
    return None


def parse_listing(html: str, section_name: str) -> tuple[Page, str | None]:
    """Товары, число страниц и имя параметра листания (чистая функция, покрыта тестами)."""
    canon = re.search(r'<link rel="canonical" href="([^"]+)"', html)
    if not canon or f"shop.kz{CITY_PREFIX}/" not in canon.group(1):
        where = canon.group(1) if canon else "страница без адреса"
        raise CityMismatch(f"Белый Ветер: открылся каталог не для Алматы ({where})")
    matches = list(_CARD.finditer(html))
    out = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else min(len(html), m.end() + 20000)
        offer = _offer(m.group(1), html[m.end():end], section_name)
        if offer is not None:
            out.append(offer)
    pagen = [(name, int(n)) for name, n in _PAGEN.findall(html)]
    param = pagen[0][0] if pagen else None
    total = max((n for _, n in pagen), default=1)
    return Page(out, total), param


def _offer(raw: str, body: str, section_name: str) -> ScrapedOffer | None:
    try:
        data = json.loads(html_lib.unescape(raw))
    except ValueError:
        return None
    ext = clean(str(data.get("item_id") or ""))
    name = clean(data.get("item_name"))
    price = price_value(data.get("price"))
    if not ext or not name or price is None:
        return None
    m = _OLD.search(body)
    old = price_value(text_of(m.group(1))) if m else None
    old = old if old and old > price else None
    link = re.search(r'<link itemprop="url" href="([^"]+)"', body) or re.search(r'href="(/offer/[^"#?]+)"', body)
    url = absolute(SITE, link.group(1)) if link else None
    markdown = "уценен" in name.lower() or "уценён" in name.lower() or bool(url and "utsenen" in url)
    return ScrapedOffer(
        external_id=ext,
        source_id=str(data.get("product_id") or "") or None,
        name=name,
        price=price,
        old_price=old,
        discount_pct=discount_from_prices(price, old),
        brand=clean(data.get("item_brand")) or None,
        category_raw=section_name,
        url=url,
        image_url=absolute(SITE, data.get("image")),
        is_available=availability(data.get("dimension3")),
        is_markdown=markdown,
    )


class WhiteWindScraper(TechScraper):
    code = "whitewind"
    name = "Белый Ветер"
    base_url = SITE
    color = "#199E70"  # слот 3 палитры
    SECTIONS = [
        Section("Смартфоны", f"{CITY_PREFIX}/offers/smartfony/"),
        Section("Ноутбуки", f"{CITY_PREFIX}/offers/noutbuki/"),
        Section("Планшеты", f"{CITY_PREFIX}/offers/planshety/"),
        Section("Телевизоры", f"{CITY_PREFIX}/offers/televizory/"),
        Section("Наушники", f"{CITY_PREFIX}/offers/naushniki-i-garnitury/"),
        Section("Смарт-часы", f"{CITY_PREFIX}/offers/smart-chasy/"),
        Section("Игровые приставки", f"{CITY_PREFIX}/offers/igrovye-pristavki-igry/"),
        Section("Холодильники", f"{CITY_PREFIX}/offers/kholodilniki/"),
        Section("Стиральные машины", f"{CITY_PREFIX}/offers/stiralnye-mashiny/"),
        Section("Пылесосы", f"{CITY_PREFIX}/offers/pylesosy/"),
        Section("Микроволновые печи", f"{CITY_PREFIX}/offers/mikrovolnovye-pechi/"),
    ]

    def __init__(self, ctx):
        super().__init__(ctx)
        self._param: dict[str, str] = {}

    def page_url(self, section: Section, page: int) -> str:
        url = self.base_url + section.path
        if page == 1:
            return url
        param = self._param.get(section.path)
        if not param:
            raise ScrapeError("не найден параметр листания на первой странице раздела")
        return f"{url}?{param}={page}"

    def parse_page(self, html: str, section: Section, page: int) -> Page:
        res, param = parse_listing(html, section.name)
        if page == 1:
            if param:
                self._param[section.path] = param
            else:
                res.total_pages = 1  # ссылок листания нет — в разделе одна страница
        return res
