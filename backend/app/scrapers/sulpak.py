"""Парсер Sulpak (sulpak.kz) — раздел «Техника».

Источник — страницы разделов каталога /f/<раздел> с листанием ?page=N (разрешено в robots.txt).
Карточка товара на странице — блок product__item с атрибутами data-name (название),
data-code (код товара), data-price (цена), data-brand; внутри — старая цена
(product__item-price-old), ссылка /g/<товар>, фото и строка наличия («Есть в наличии»).
Город цен указан на кнопке покупки (data-city-title) и проверяется: нужен Алматы.
Сайт стоит за Cloudflare; если вместо каталога придёт проверка «вы не робот», сбор
остановится (tech.py) — защита не обходится.
"""
from __future__ import annotations

import html as html_lib
import math
import re

from ..normalize import clean
from .base import ScrapedOffer, discount_from_prices
from .tech import CityMismatch, Page, Section, TechScraper, absolute, price_value, text_of

SITE = "https://www.sulpak.kz"

_CARD_START = re.compile(r'<div class="product__item product__item-js[^"]*"')
_TOTAL = re.compile(r'id="totalGoodsCountTitle"[^>]*>\s*(\d[\d\s]*)')


def _attr(tag: str, name: str) -> str | None:
    m = re.search(rf'\b{name}="([^"]*)"', tag)
    return html_lib.unescape(m.group(1)).strip() if m else None


def availability(text: str | None) -> bool | None:
    t = (text or "").lower()
    if "нет в наличии" in t or "отсутств" in t:
        return False
    if "в наличии" in t:
        return True
    return None


def parse_listing(html: str, section_name: str) -> Page:
    """Товары и число страниц раздела из HTML (чистая функция, покрыта тестами)."""
    cities = set(re.findall(r'data-city-title="([^"]+)"', html))
    if cities and cities != {"Алматы"}:
        raise CityMismatch(f"Sulpak: страница с ценами города {', '.join(sorted(cities))}, а не Алматы")
    starts = [m.start() for m in _CARD_START.finditer(html)]
    out = []
    for a, b in zip(starts, starts[1:] + [len(html)]):
        card = html[a:b]
        offer = _offer(card, section_name)
        if offer is not None:
            out.append(offer)
    total = None
    m = _TOTAL.search(html)
    if m and out:
        total = max(1, math.ceil(int(re.sub(r"\D", "", m.group(1))) / len(out)))
    return Page(out, total)


def _offer(card: str, section_name: str) -> ScrapedOffer | None:
    head = card[:card.find(">") + 1]
    code = _attr(head, "data-code")
    name = clean(_attr(head, "data-name"))
    price = price_value(_attr(head, "data-price"))
    if not code or not name or price is None:
        return None
    m = re.search(r'class="product__item-price-old[^"]*"[^>]*>(.*?)</div>', card, re.S)
    old = price_value(text_of(m.group(1))) if m else None
    old = old if old and old > price else None
    link = re.search(r'<a href="(/g/[^"]+)"', card)
    img = re.search(r'(?:data-src|src)="(https://[^"]+\.(?:webp|jpg|jpeg|png))"', card)
    show = re.search(r'class="product__item-showcase[^"]*"[^>]*>(.*?)</div>', card, re.S)
    brand = clean(_attr(head, "data-brand")) or None
    return ScrapedOffer(
        external_id=code,
        source_id=code,
        name=name,
        price=price,
        old_price=old,
        discount_pct=discount_from_prices(price, old),
        brand=brand,
        category_raw=section_name,
        url=absolute(SITE, link.group(1)) if link else None,
        image_url=img.group(1) if img else None,
        is_available=availability(text_of(show.group(1))) if show else None,
    )


class SulpakScraper(TechScraper):
    code = "sulpak"
    name = "Sulpak"
    base_url = SITE
    color = "#D95926"  # слот 2 палитры
    SECTIONS = [
        Section("Смартфоны", "/f/smartfoniy"),
        Section("Ноутбуки", "/f/noutbuki"),
        Section("Планшеты", "/f/planshetiy"),
        Section("Телевизоры", "/f/led_oled_televizoriy"),
        Section("Наушники", "/f/naushniki"),
        Section("Смарт-часы", "/f/smart_chasiy"),
        Section("Игровые приставки", "/f/igroviye_pristavki"),
        Section("Холодильники", "/f/holodilniki"),
        Section("Стиральные машины", "/f/stiralniye_mashiniy"),
        Section("Микроволновые печи", "/f/mikrovolnoviye_pechi"),
    ]

    def parse_page(self, html: str, section: Section, page: int) -> Page:
        return parse_listing(html, section.name)
