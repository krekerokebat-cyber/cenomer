"""Парсеры Carefood и Galmart на фрагментах реальных страниц (вёрстка от 03.12.2026)."""
from __future__ import annotations

import json
from datetime import date

from app.categories import map_category_slug
from app.scrapers import carefood, galmart, toimart
from app.scrapers.registry import SCRAPERS

CAREFOOD_MENU = """
<a class="cnav__section cnav__section--active" href="/almaty/carefood-delivery/zdorovoe-pitanie_985/bez-glutena_778/">
  Здоровое питание</a>
<a class="cnav__section-sub" href="/almaty/carefood-delivery/zdorovoe-pitanie_985/bez-sahara_779/">Без сахара</a>
<a class="cnav__section " href="/almaty/carefood-delivery/molochnye-produkty-yaytso-maslo_987/yogurty_826/">
  Молочные продукты, яйцо, масло</a>
<a class="cnav__section " href="/almaty/carefood-delivery/alkogol_1010/vino_990/">Алкоголь</a>
"""

CAREFOOD_PAGE = """
<a class="sect__tab sect__tab--active"
   href="/almaty/carefood-delivery/molochnye-produkty-yaytso-maslo_987/yogurty_826/" data-id="826">Йогурты</a>
<a class="sect__tab "
   href="/almaty/carefood-delivery/molochnye-produkty-yaytso-maslo_987/smetana_827/" data-id="827">Сметана</a>
<div class="ddish ddish--with-photo" data-id="151468" data-company="2" data-modifiers='[{"type":"sizes","options":[{"price":2990000,"priceFormatted":"299 ₸","priceFormattedDigit":"338","size":"","sizeFormatted":"","isPartial":false,"partialConfig":null,"priceBefore":3380000,"priceBeforeFormatted":"338 ₸","discountPercent":11.5}]}]' id="dish151468">
  <img src="data:," data-src="https://ecotabys.kz/p/car/4605627003104.png" class="ddish__photo lazyload">
  <div class="ddish__name"><a href="/almaty/carefood-delivery/151468-yogurt-fruttis-8-115-g/" class="ddish__url">Йогурт Fruttis 8% вишня, персик-маракуйя 115 г</a>
    <span class="ddish__size"></span></div>
  <div class="ddish__price "><div class="ddish__sum">299 ₸</div></div>
</div>
<div class="ddish ddish--with-photo" data-id="158553" data-company="2" data-modifiers='[{"type":"sizes","options":[{"price":6250000,"priceFormatted":"625 ₸","priceFormattedDigit":"625","size":"","sizeFormatted":"","isPartial":false,"partialConfig":null}]}]' id="dish158553">
  <img src="data:," data-src="https://ecotabys.kz/p/car/4605627008321.png" class="ddish__photo lazyload">
  <div class="ddish__name"><a href="/almaty/carefood-delivery/158553-napitok-nejnyy-klubnika-01-285-g/" class="ddish__url">Напиток Нежный клубника 0,1% 285 г</a>
    <span class="ddish__size"></span></div>
</div>
"""


def test_carefood_menu_and_tabs():
    sections = carefood.parse_sections(CAREFOOD_MENU)
    assert [n for n, _ in sections] == ["Здоровое питание", "Молочные продукты, яйцо, масло", "Алкоголь"]
    tabs = carefood.parse_tabs(CAREFOOD_PAGE, "/almaty/carefood-delivery/molochnye-produkty-yaytso-maslo_987/")
    assert [n for n, _ in tabs] == ["Йогурты", "Сметана"]
    # алкоголь отсекается при обходе
    assert any(x in sections[2][1] for x in carefood.EXCLUDE_SLUGS)


def test_carefood_cards():
    offers = carefood.parse_cards(CAREFOOD_PAGE, "Молочные продукты, яйцо, масло / Йогурты")
    assert len(offers) == 2
    a, b = offers
    assert a.external_id == "151468" and a.price == 299 and a.old_price == 338 and a.discount_pct == 11.5
    assert a.barcode == "4605627003104"
    assert a.size.value == 115 and a.size.unit == "g"
    assert a.url == "https://carefood.kz/almaty/carefood-delivery/151468-yogurt-fruttis-8-115-g/"
    assert b.price == 625 and b.old_price is None and b.barcode == "4605627008321"
    assert map_category_slug(a.category_raw) == "dairy"


def test_carefood_weighted_by_name():
    # названия из живого сбора 03.12.2026
    assert carefood._weighted_by_name("Томаты Тепличные Красные Вес")
    assert carefood._weighted_by_name("Козинаки вес")
    assert not carefood._weighted_by_name("Подгузники детские Yokosun l20 9-13 кг")
    assert not carefood._weighted_by_name("Доска разделочная Marmiton таблица мер весов 30х185 см")
    assert not carefood._weighted_by_name("Йогурт Fruttis 8% вишня, персик-маракуйя 115 г")


def _galmart_html(data: dict) -> str:
    return f"<html><body><script>window.__INITIAL_DATA__={json.dumps(data, ensure_ascii=False)}</script></body></html>"


GALMART_PRODUCT = {
    "id": 11045, "photos": ["https://galmart.kz/media/goods/7400.webp"], "articul": "13010053",
    "title": "Молоко Lactel с витамином D 2,5% стерилизованное, 1000 мл, Казахстан", "inventory": 313,
    "unit_value": 1, "unit": "шт", "unit_price": 700, "old_unit_price": 789, "currency": "₸", "available": True,
    "calories": None, "protein": None, "fat": None, "carbohydrates": None, "country_name": "КАЗАХСТАН",
    "brand_name": "LACTEL", "manufacturer_name": "АО КОМПАНИЯ ФУДМАСТЕР", "composition": "Молоко нормализованное.",
    "price": 700, "old_price": 789, "action_badge": None,
}


def test_galmart_catalog_tree_skips_adult():
    html = _galmart_html({"catalog": [
        {"id": 4, "title": "Молочные продукты, сыры, яйцо", "sections": [
            {"id": 6, "title": "Молоко, сливки", "adult": False}, {"id": 8, "title": "Сыры", "adult": False}]},
        {"id": 18, "title": "Алкоголь", "adult": True, "sections": [{"id": 90, "title": "Вино", "adult": True}]},
    ]})
    secs = galmart.catalog_sections(galmart.initial_data(html))
    assert secs == [("4", "Молочные продукты, сыры, яйцо", "6", "Молоко, сливки"),
                    ("4", "Молочные продукты, сыры, яйцо", "8", "Сыры")]


def test_galmart_products():
    html = _galmart_html({"category": {"categoryId": "4", "subcategoryId": "6", "products": [
        GALMART_PRODUCT,
        dict(GALMART_PRODUCT, id=999, title="Огурцы короткоплодные", unit="кг", price=1290, old_price=None),
    ]}})
    items = galmart.page_products(galmart.initial_data(html))
    a = galmart.parse_product(items[0], "Молочные продукты, сыры, яйцо / Молоко, сливки")
    assert a.external_id == "11045" and a.source_id == "13010053"
    assert a.price == 700 and a.old_price == 789 and a.discount_pct == 11.3
    assert a.brand == "LACTEL" and a.country == "Казахстан" and a.is_available is True
    assert a.size.value == 1000 and a.size.unit == "ml"
    assert a.url == "https://galmart.kz/product/11045"
    assert map_category_slug(a.category_raw) == "dairy"
    w = galmart.parse_product(items[1], "Овощи и фрукты / Овощи")
    assert w.is_weighted and w.size.per_kg and w.old_price is None


def test_galmart_requires_initial_data():
    import pytest

    from app.scrapers.http import ScrapeError
    with pytest.raises(ScrapeError):
        galmart.initial_data("<html>без данных</html>")


def test_new_stores_are_grocery():
    for code in ("carefood", "galmart", "toimart"):
        assert code in SCRAPERS and SCRAPERS[code].kind == "grocery"


# ---------------------------------------------------------------- Toimart: каталог скидок в PDF
F = toimart.Frag

# Фрагменты текстового слоя (x, y, кегль, текст) со страниц 1–3 каталога «03.12-16.12»: тени
# оформления повторяют надписи, цена — под подписями карточки, «-21%» и старая цена — над ценой.
TOIMART_PAGE = [
    F(458, 818, 14, "ГАСТРОНОМИЯ"),
    F(99, 800, 9, "DAN FOOD"), F(99, 800, 9, "DAN FOODDAN FOOD"),
    F(86, 789, 7, "Шұжық / колбаса"), F(86, 789, 7, "Шұжық / колбаса\n"),
    F(128, 781, 7, "600 г"), F(75, 774, 7, "СЕРВЕЛАТ КОНСКИЙ "),
    F(79, 633, 26, "1699"), F(78, 663, 12, "-21%"), F(115, 663, 12, " 2149"),
    F(213, 798, 9, "ПЕРВОМАЙСКИЕ "), F(227, 789, 9, "ДЕЛИКАТЕСЫ"),
    F(228, 772, 7, "Шұжык / колбаса"), F(225, 765, 7, " ДОКТОРСКАЯ ВАР"), F(237, 757, 7, "+ГОВЯЖЬЯ ВАР"),
    F(266, 749, 7, "1+1 шт"),
    F(220, 631, 26, "2499"), F(219, 662, 12, "-18%"), F(256, 662, 12, " 3049"),
    # процент на ценнике не сходится с ценами — позиция отбрасывается
    F(367, 800, 9, "ПАПА МОЖЕТ"), F(368, 789, 7, "Шұжық / колбаса"), F(411, 781, 7, "350 г"),
    F(361, 633, 26, "1449"), F(359, 663, 12, "-50%"), F(397, 663, 12, " 2125"),
    # «Хит цена»: значок из отдельных букв, старой цены нет
    F(108, 373, 9, "МРАМОРНЫЙ"), F(133, 363, 7, "Нан / хлеб"), F(159, 356, 7, "шт"),
    F(120, 300, 8, "ХХХ"), F(120, 290, 8, "иии"), F(120, 280, 8, "ЦенаЦенаЦена"),
    F(101, 246, 32.3, "255"),
    F(293, 29, 18, "3"),
]


def test_toimart_cards_by_position():
    cards, rejected, header = toimart.read_cards(toimart.dedupe(TOIMART_PAGE))
    got = {toimart.card_name(c): (c.price, c.old, c.pct) for c in cards}
    assert got == {
        "Колбаса DAN FOOD сервелат конский, 600 г": (1699, 2149, 21),
        "Колбаса Первомайские Деликатесы докторская вар +говяжья вар, 1+1 шт": (2499, 3049, 18),
        "Хлеб Мраморный, шт": (255, None, None),
    }
    assert rejected == 1 and header == "ГАСТРОНОМИЯ"
    sausage = next(c for c in cards if c.price == 1699)
    o = toimart.ToimartScraper._offer(sausage, "https://www.toimart.kz/x.pdf", 3, "Каталог скидок",
                                      date(2026, 12, 3), date(2026, 12, 16))
    assert o.size.value == 600 and o.discount_pct == 20.9 and o.brand == "DAN FOOD"
    assert map_category_slug(o.category_raw) == "deli" and o.url.endswith("#page=3")
    assert o.promo_ends == date(2026, 12, 16) and o.is_available is None


def test_toimart_cover_brand_is_not_a_header():
    # на обложке бренд набран крупно (15 pt), как заголовок раздела, но под ним вплотную подписи карточки
    frags = toimart.dedupe([
        F(152, 501, 15, "FANTA"), F(152, 501, 15, "FANTAFANTA"), F(126, 490, 9, "Сусын / напиток"),
        F(186, 480, 9, "2 л"), F(161, 471, 9, "ORANGE "),
        F(115, 344, 36.4, "685"), F(103, 387, 16.8, "-26%"), F(160, 387, 16.8, " 921"),
        F(38, 706, 14, "МЕНШІКТІ ӨНДІРІС / СОБСТВЕННОЕ ПРОИЗВОДСТВО"),
    ])
    cards, rejected, header = toimart.read_cards(frags)
    assert [toimart.card_name(c) for c in cards] == ["Напиток FANTA orange, 2 л"] and rejected == 0
    assert toimart.ru_part(header) == "СОБСТВЕННОЕ ПРОИЗВОДСТВО"


def test_toimart_catalog_list_and_period():
    html = """<li class="catalog-card"><a href="/catalogs/katalog-skidok">
        <p class="catalog-card__title title-l3">Каталог скидок</p>
        <p class="catalog-card__description">03.12-16.12</p></a>
        <a class="catalog-card__download button" href="/storage/catalogs/2026-12/abc.pdf" download>Скачать</a></li>"""
    assert toimart.parse_catalogs(html) == [("Каталог скидок", "03.12-16.12", "/storage/catalogs/2026-12/abc.pdf")]
    assert toimart.parse_period("03.12-16.12", date(2026, 12, 4)) == (date(2026, 12, 3), date(2026, 12, 16))
    assert toimart.parse_period("24.12-06.01", date(2026, 12, 25)) == (date(2026, 12, 24), date(2027, 1, 6))
    assert toimart.parse_period("24.12-06.01", date(2027, 1, 2)) == (date(2026, 12, 24), date(2027, 1, 6))
    assert toimart.parse_period("без дат", date(2026, 12, 4)) == (None, None)
    assert toimart.collapse("LOLOLO") == "LO" and toimart.collapse("КОМО") == "КОМО"
