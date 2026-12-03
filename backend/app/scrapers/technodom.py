"""Парсер Технодома (technodom.kz) — раздел «Техника».

Источник — страницы разделов каталога (например, /catalog/smartfony-i-gadzhety/...). Сайт
отрисовывает их на сервере и кладёт в страницу те же данные, что показывает посетителю,
в блок __NEXT_DATA__ (JSON): props.pageProps.initialState.productList — товары страницы
(артикул, название, бренд, цена, старая цена) и число страниц раздела; core.currentCity —
город цен (по умолчанию Алматы, проверяется). Листание — параметр ?page=N, разрешён в robots.txt.

Наличие по магазинам на странице раздела не публикуется — оно не заполняется.
"""
from __future__ import annotations

import json
import re

from ..normalize import clean
from .base import ScrapedOffer, discount_from_prices
from .http import ScrapeError
from .tech import CityMismatch, Page, Section, TechScraper, price_value

SITE = "https://www.technodom.kz"
IMAGES = "https://api.technodom.kz/f3/api/v1/images/272/272"

_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def parse_listing(html: str, section_name: str) -> Page:
    """Товары и число страниц из HTML страницы раздела (чистая функция, покрыта тестами)."""
    m = _NEXT_DATA.search(html)
    if not m:
        raise ScrapeError("нет блока __NEXT_DATA__ — изменилась вёрстка")
    state = json.loads(m.group(1))["props"]["pageProps"]["initialState"]
    city = ((state.get("core") or {}).get("currentCity") or {}).get("slug")
    if city != "almaty":
        raise CityMismatch(f"Технодом: страница с ценами города «{city}», а не Алматы")
    plist = state.get("productList") or {}
    pages = (plist.get("paginationData") or {}).get("totalPages")
    out = []
    for it in plist.get("items") or []:
        offer = _offer(it, section_name)
        if offer is not None:
            out.append(offer)
    return Page(out, int(pages) if pages else None)


def _offer(it: dict, section_name: str) -> ScrapedOffer | None:
    sku = str(it.get("sku") or "").strip()
    name = clean(it.get("title"))
    payment = it.get("payment") or {}
    price = price_value(it.get("price")) or price_value(payment.get("price"))
    if not sku or not name or price is None:
        return None
    old = price_value(it.get("oldPrice")) or price_value(payment.get("oldPrice"))
    old = old if old and old > price else None
    brand = clean(it.get("brand") or (it.get("brand_info") or {}).get("title")) or None
    images = it.get("images") or []
    uri = it.get("uri")
    return ScrapedOffer(
        external_id=sku,
        source_id=sku,
        name=name,
        price=price,
        old_price=old,
        discount_pct=discount_from_prices(price, old),
        brand=brand,
        category_raw=section_name,
        url=f"{SITE}/p/{uri}" if uri else None,
        image_url=f"{IMAGES}/{images[0]}.jpg" if images else None,
        is_available=None,  # на странице раздела наличие не публикуется
    )


class TechnodomScraper(TechScraper):
    code = "technodom"
    name = "Технодом"
    base_url = SITE
    color = "#3987E5"  # слот 1 палитры; цвета раздела «Техника» подобраны между собой
    SECTIONS = [
        Section("Смартфоны", "/catalog/smartfony-i-gadzhety/smartfony-i-telefony/smartfony"),
        Section("Ноутбуки", "/catalog/noutbuki-i-komp-jutery/noutbuki-i-aksessuary/noutbuki"),
        Section("Планшеты", "/catalog/smartfony-i-gadzhety/planshety-i-jelektronnye-knigi/planshety"),
        Section("Телевизоры", "/catalog/tv-audio-foto-video/televizory/led-televizory"),
        Section("Наушники", "/catalog/smartfony-i-gadzhety/naushniki/vse-naushniki"),
        Section("Смарт-часы", "/catalog/smartfony-i-gadzhety/gadzhety/smart-chasy"),
        Section("Игровые приставки", "/catalog/vsjo-dlja-gejmerov/igrovye-pristavki/vse-igrovye-pristavki"),
        Section("Холодильники", "/catalog/bytovaja-tehnika/hranenie-produktov-i-napitkov/holodil-niki"),
        Section("Стиральные машины", "/catalog/bytovaja-tehnika/uhod-za-odezhdoj/stiral-nye-mashiny"),
        Section("Пылесосы", "/catalog/bytovaja-tehnika/uhod-za-domom/pylesosy"),
        Section("Микроволновые печи", "/catalog/tehnika-dlja-kuhni/kuhonnye-pribory/mikrovolnovye-pechi"),
    ]

    def parse_page(self, html: str, section: Section, page: int) -> Page:
        return parse_listing(html, section.name)
