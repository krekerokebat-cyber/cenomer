"""Раздел «Техника»: парсеры магазинов техники, остановка при защите от ботов, категории,
сопоставление по модели и отдельный каталог.

Фрагменты страниц повторяют разметку сайтов магазинов (сверено с их страницами), но товары,
артикулы и цены в них — тестовые данные для временной базы pytest, на сайт они не попадают.
"""
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import techmatch
from app.categories import map_category_slug
from app.config import settings
from app.models import Category, Product, StoreProduct
from app.scrapers import evrika, sulpak, technodom, whitewind
from app.scrapers.base import ScrapeContext, ScrapedOffer
from app.scrapers.http import BlockedError, HttpClient, looks_like_challenge
from app.scrapers.tech import CityMismatch, Page, Section, TechScraper
from app.services import basket, scope as scope_service

from test_pipeline_api import flour, ingest, stores


def ctx(logs=None):
    logs = [] if logs is None else logs
    return ScrapeContext(settings=settings, log=lambda lvl, msg, det=None: logs.append((lvl, msg)),
                         heartbeat=lambda pages, items: None)


# ---------------------------------------------------------------------------- Технодом

def technodom_page(city="almaty", pages=3):
    items = [
        {"sku": "290001", "title": "Смартфон Samsung Galaxy A18 6/128/6,7/50 Black (SM-A185FZKLSKZ)",
         "price": 149990, "oldPrice": 169990, "brand": "Samsung", "uri": "smartfon-samsung-galaxy-a18-black",
         "images": ["img290001"]},
        {"sku": "290002", "title": "Смартфон Apple iPhone 17 8/256GB/6.3/48 Black",
         "payment": {"price": 599990}, "brand_info": {"title": "Apple"}, "uri": "smartfon-apple-iphone-17"},
        {"sku": "290003", "title": "Смартфон без цены"},
    ]
    state = {"core": {"currentCity": {"slug": city}},
             "productList": {"items": items, "paginationData": {"totalPages": pages}}}
    data = json.dumps({"props": {"pageProps": {"initialState": state}}}, ensure_ascii=False)
    return f'<html><body><div id="__next"></div><script id="__NEXT_DATA__" type="application/json">{data}</script></body></html>'


def test_technodom_listing():
    page = technodom.parse_listing(technodom_page(), "Смартфоны")
    assert page.total_pages == 3
    assert [o.external_id for o in page.offers] == ["290001", "290002"]  # товар без цены пропущен
    a, b = page.offers
    assert a.price == 149990 and a.old_price == 169990 and a.discount_pct == pytest.approx(11.8, abs=0.1)
    assert a.brand == "Samsung" and a.category_raw == "Смартфоны" and a.is_available is None
    assert a.url == "https://www.technodom.kz/p/smartfon-samsung-galaxy-a18-black"
    assert a.image_url == f"{technodom.IMAGES}/img290001.jpg"
    assert b.price == 599990 and b.old_price is None and b.brand == "Apple" and b.image_url is None


def test_technodom_other_city_rejected():
    with pytest.raises(CityMismatch):
        technodom.parse_listing(technodom_page(city="astana"), "Смартфоны")


# ---------------------------------------------------------------------------- Sulpak

def sulpak_page(city="Алматы"):
    return f"""
    <span id="totalGoodsCountTitle">45</span>
    <div class="product__item product__item-js product__item-tile" data-code="00510" data-name="Смартфон Apple iPhone 17 8/256GB Black"
         data-price="599990" data-brand="Apple">
      <a href="/g/smartfon_apple_iphone_17_8_256gb_black"><img data-src="https://static.sulpak.kz/goods/510.webp" alt=""></a>
      <div class="product__item-price-old">649 990 ₸</div>
      <div class="product__item-showcase"><span>Есть в наличии</span></div>
      <button class="button" data-city-title="{city}">Купить</button>
    </div>
    <div class="product__item product__item-js product__item-tile" data-code="00511" data-name="Смартфон Honor X5e s 4/64GB Midnight black"
         data-price="74 990" data-brand="Honor">
      <a href="/g/smartfon_honor_x5e_s"><img src="https://static.sulpak.kz/goods/511.jpg"></a>
      <div class="product__item-showcase">Нет в наличии</div>
      <button class="button" data-city-title="{city}">Купить</button>
    </div>"""


def test_sulpak_listing():
    page = sulpak.parse_listing(sulpak_page(), "Смартфоны")
    assert page.total_pages == 23  # 45 товаров по 2 на странице
    a, b = page.offers
    assert (a.external_id, a.price, a.old_price, a.brand) == ("00510", 599990, 649990, "Apple")
    assert a.url == "https://www.sulpak.kz/g/smartfon_apple_iphone_17_8_256gb_black"
    assert a.image_url == "https://static.sulpak.kz/goods/510.webp" and a.is_available is True
    assert b.price == 74990 and b.old_price is None and b.is_available is False


def test_sulpak_other_city_rejected():
    with pytest.raises(CityMismatch):
        sulpak.parse_listing(sulpak_page(city="Астана"), "Смартфоны")


# ---------------------------------------------------------------------------- Белый Ветер

def whitewind_page(city="almaty"):
    first = json.dumps({"item_id": "170001", "product_id": "55001", "item_name": "Смартфон Honor X5e s 4/64GB Midnight Black",
                        "price": "74990", "image": "/upload/iblock/170001.jpg", "dimension3": "available",
                        "item_brand": "Honor"}, ensure_ascii=False)
    second = json.dumps({"item_id": "170002", "product_id": "55002", "item_name": "Смартфон Apple iPhone 15 128GB Black уценённый",
                         "price": "350000", "dimension3": "not_available"}, ensure_ascii=False)
    return f"""<link rel="canonical" href="https://shop.kz/{city}/offers/smartfony/">
    <div class="bx_catalog_item" data-product='{first}'><link itemprop="url" href="/offer/smartfon-honor-x5e-s/"></div>
    <div class="bx_catalog_item" data-product='{second}'><a href="/offer/smartfon-apple-iphone-15-utsenennyy/">…</a></div>
    <div class="pagination"><a href="/{city}/offers/smartfony/?PAGEN_2=2">2</a><a href="/{city}/offers/smartfony/?PAGEN_2=7">7</a></div>"""


def test_whitewind_listing_and_paging():
    page, param = whitewind.parse_listing(whitewind_page(), "Смартфоны")
    assert param == "PAGEN_2" and page.total_pages == 7
    a, b = page.offers
    assert (a.external_id, a.source_id, a.price, a.brand, a.is_available) == ("170001", "55001", 74990, "Honor", True)
    assert a.url == "https://shop.kz/offer/smartfon-honor-x5e-s/" and a.image_url == "https://shop.kz/upload/iblock/170001.jpg"
    assert not a.is_markdown
    assert b.is_markdown and b.is_available is False  # уценённый товар в сравнение не попадает

    scraper = whitewind.WhiteWindScraper(ctx())
    try:
        sec = scraper.SECTIONS[0]
        scraper.parse_page(whitewind_page(), sec, 1)
        assert scraper.page_url(sec, 1) == "https://shop.kz/almaty/offers/smartfony/"
        assert scraper.page_url(sec, 3) == "https://shop.kz/almaty/offers/smartfony/?PAGEN_2=3"
    finally:
        scraper.close()


def test_whitewind_other_city_rejected():
    # в каталоге Астаны тоже есть ссылки на Алматы (выбор города) — город проверяется по адресу страницы
    html = whitewind_page(city="astana") + '<a href="/almaty/offers/smartfony/">Алматы</a>'
    with pytest.raises(CityMismatch):
        whitewind.parse_listing(html, "Смартфоны")


# ---------------------------------------------------------------------------- Evrika

def evrika_page(city="Алматы"):
    ld = {"@context": "https://schema.org", "@type": "Product", "name": "Смартфоны",
          "offers": {"@type": "AggregateOffer", "offerCount": 120, "offers": [
              {"@type": "Offer", "name": "Смартфон Samsung Galaxy A57 5G 256GB Awesome Navy (SM-A576BDBFSKZ)",
               "price": "279890", "url": "https://evrika.com/catalog/smartfon-samsung-galaxy-a57/p46900",
               "image": "https://cdn.evrika.com/46900.webp", "availability": "https://schema.org/InStock",
               "areaServed": {"@type": "City", "name": city}},
              {"@type": "Offer", "name": "Смартфон OPPO A6c 4/64GB Feather White", "price": "99990",
               "url": "https://evrika.com/catalog/smartfon-oppo-a6c/p49290", "availability": "https://schema.org/OutOfStock",
               "areaServed": {"@type": "City", "name": city}},
          ]}}
    return f"""<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>
    <div class="productCard-ui"><a href="/catalog/smartfon-samsung-galaxy-a57/p46900">…</a>
      <span class="productCard-ui__oldPrice">309 990 ₸</span><span class="productCard-ui__price">279 890 ₸</span></div>
    <div class="productCard-ui"><a href="/catalog/smartfon-oppo-a6c/p49290">…</a></div>"""


def test_evrika_listing():
    page = evrika.parse_listing(evrika_page(), "Смартфоны")
    assert page.total_pages == 60  # 120 товаров по 2 на странице
    a, b = page.offers
    assert (a.external_id, a.price, a.old_price, a.is_available) == ("46900", 279890, 309990, True)
    assert a.image_url == "https://cdn.evrika.com/46900.webp"
    assert (b.external_id, b.old_price, b.is_available) == ("49290", None, False)


def test_evrika_other_city_rejected():
    with pytest.raises(CityMismatch):
        evrika.parse_listing(evrika_page(city="Астана"), "Смартфоны")


# ---------------------------------------------------------------------------- защита от ботов не обходится

def test_challenge_pages_are_recognized():
    assert looks_like_challenge("<html><head><title>Just a moment...</title></head></html>")
    assert looks_like_challenge("<script>window._cf_chl_opt={}</script>")
    # скрипт Cloudflare на обычной странице каталога — не проверка
    assert not looks_like_challenge('<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script><div>Смартфоны</div>')


def _client(handler):
    c = HttpClient(user_agent="test", min_delay=0, timeout=5, retries=2, retry_forbidden=False)
    c.client = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def test_forbidden_is_not_retried():
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(403, text="Forbidden")

    c = _client(handler)
    with pytest.raises(BlockedError):
        c.get("https://shop.example.test/catalog")
    assert len(calls) == 1  # запрет не повторяется

    c = _client(lambda r: httpx.Response(503, text="<title>Just a moment...</title>"))
    with pytest.raises(BlockedError):
        c.get("https://shop.example.test/catalog")


class _FakeHttp:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def get(self, url):
        self.urls.append(url)
        body = self.pages[url]
        if isinstance(body, Exception):
            raise body
        return type("Resp", (), {"text": body})()

    def close(self):
        pass


class _Shop(TechScraper):
    code = "shop-test"
    name = "Тестовый магазин"
    base_url = "https://shop.example.test"
    SECTIONS = [Section("Смартфоны", "/phones"), Section("Ноутбуки", "/laptops"), Section("Телевизоры", "/tv")]

    def parse_page(self, html, section, page):
        if html.startswith("city:"):
            raise CityMismatch("цены другого города")
        ids = html.split(",")
        return Page([ScrapedOffer(external_id=i, name=f"Товар {i}", price=1000, category_raw=section.name) for i in ids],
                    total_pages=2)


def _shop(pages, logs=None):
    s = _Shop(ctx(logs))
    s.http.close()
    s.http = _FakeHttp(pages)
    return s


def test_scrape_stops_when_site_blocks():
    s = _shop({
        "https://shop.example.test/phones": "1,2",
        "https://shop.example.test/phones?page=2": "2,3",  # товар 2 повторяется — учитывается один раз
        "https://shop.example.test/laptops": "<html><title>Just a moment...</title></html>",
        "https://shop.example.test/tv": "9",
    })
    res = s.scrape()
    assert sorted(o.external_id for o in res.offers) == ["1", "2", "3"]
    assert not res.complete and res.pages == 2
    assert any("Защита сайта не обходится" in n for n in res.notes)
    assert "https://shop.example.test/tv" not in s.http.urls  # после блокировки запросов больше нет


def test_scrape_skips_section_of_other_city():
    logs = []
    s = _shop({
        "https://shop.example.test/phones": "city:astana",
        "https://shop.example.test/laptops": "5",
        "https://shop.example.test/laptops?page=2": "6",
        "https://shop.example.test/tv": "7",
        "https://shop.example.test/tv?page=2": "8",
    }, logs)
    res = s.scrape()
    assert sorted(o.external_id for o in res.offers) == ["5", "6", "7", "8"]
    assert not res.complete and res.errors == 1
    assert any(lvl == "error" and "не для Алматы" in msg for lvl, msg in logs)


# ---------------------------------------------------------------------------- категории

EXPECTED_CATEGORY = {
    "Смартфоны": "tech-phones", "Ноутбуки": "tech-laptops", "Планшеты": "tech-tablets", "Телевизоры": "tech-tv",
    "Наушники": "tech-audio", "Смарт-часы": "tech-wearables", "Игровые приставки": "tech-gaming",
    "Холодильники": "tech-large", "Стиральные машины": "tech-large", "Пылесосы": "tech-home",
    "Микроволновые печи": "tech-kitchen",
}


@pytest.mark.parametrize("scraper", [technodom.TechnodomScraper, sulpak.SulpakScraper,
                                     whitewind.WhiteWindScraper, evrika.EvrikaScraper])
def test_every_section_has_its_category(scraper):
    assert scraper.kind == "tech" and scraper.retry_forbidden is False
    for sec in scraper.SECTIONS:
        assert map_category_slug(sec.name, "tech") == EXPECTED_CATEGORY[sec.name], sec.name
        assert sec.path.startswith("/")


def test_tech_categories_never_fall_into_grocery():
    assert map_category_slug("Чехлы для смартфонов", "tech") == "tech-accessories"
    assert map_category_slug("Что-то новое", "tech") == "tech-other"
    assert map_category_slug(None, "tech") == "tech-other"
    assert map_category_slug("Бакалея", "grocery") == "grocery"


# ---------------------------------------------------------------------------- сопоставление по модели

def test_signature_normalizes_store_spellings():
    td = techmatch.signature("Смартфон GSM Samsung Galaxy A07s 4/128/6,7/50 Black (SM-A077FZKGSKZ)")
    assert td.memory == 128 and "mem128" in td.words and "gsm" not in td.words
    assert td.codes == {"sma077fzkgskz"} and td.brand == "samsung" and td.strong
    hw = techmatch.signature("Абонентский терминал Huawei Nova 16s EMA-LX9 12GB RAM 512GB ROM Starry Black")
    assert hw.memory == 512 and {"huawei", "nova", "16s", "starry", "black"} <= hw.words
    ru = techmatch.signature("Смартфон Huawei Nova Y74 8/128GB/6.67/50 Черный")
    assert "black" in ru.words and ru.memory == 128


def _pairs(*offers):
    return {(x, y) for x, y, _ in techmatch.model_pairs({i: o for i, o in enumerate(offers, 1)})}


def test_same_model_in_different_stores_matches():
    assert _pairs(
        (1, "Смартфон Apple iPhone 17 8/256GB/6.3/48 Black", "Apple"),
        (2, "Смартфон Apple iPhone 17 8/256GB Black", "Apple"),
        (4, "Смартфон Apple iPhone 17 256GB Black MG6J4HX/A", None),
    ) == {(1, 2), (1, 3), (2, 3)}
    # разные слова цвета, но один и тот же код модели
    assert _pairs(
        (1, "Смартфон GSM Samsung Galaxy A37 8/256GB/6.7/50, Лавандовый (SM-A376ELVGSKZ)", "Samsung"),
        (4, "Смартфон Samsung Galaxy A37 5G 256GB Awesome Lavender (SM-A376ELVGSKZ)", None),
    ) == {(1, 2)}


def test_different_memory_color_or_model_do_not_match():
    assert _pairs((1, "Смартфон Apple iPhone 17 8/256GB Black", None),
                  (2, "Смартфон Apple iPhone 17 8/512GB Black", None)) == set()
    assert _pairs((1, "Смартфон Apple iPhone 17 8/256GB Black", None),
                  (2, "Смартфон Apple iPhone 17 8/256GB White", None)) == set()
    assert _pairs((1, "Смартфон Apple iPhone 17 Pro 256GB Black", None),
                  (2, "Смартфон Apple iPhone 17 256GB Black", None)) == set()
    # код совпал, а память — нет: не объединяется
    assert _pairs((1, "Смартфон Samsung Galaxy A18 128GB Black (SM-A185FZKLSKZ)", None),
                  (2, "Смартфон Samsung Galaxy A18 256GB Black (SM-A185FZKLSKZ)", None)) == set()
    # один магазин — никогда
    assert _pairs((1, "Смартфон Apple iPhone 17 256GB Black", None),
                  (1, "Смартфон Apple iPhone 17 256GB Black", None)) == set()


def test_shared_code_is_not_enough():
    # один код серии планшета, но разные цвета — разные товары
    assert _pairs((4, "Планшет HUAWEI MatePad SE 11” 8/128G (Inbox pencil) Crystal Blue (Agassi6-W19DP)", None),
                  (1, "Планшет HUAWEI MatePad SE 11 (inbox pencil) 8GB/128GB WiFi Nebula Gray Agassi6-W19DP", None)) == set()
    # общий код серии ноутбуков, а артикулы конфигураций разные
    assert _pairs((2, "Ноутбук Lenovo LOQ 15IRH11E intel i5 8GB / SSD 512GB / GeForce RTX 3050 4GB / Win 11 / 83Y90001RK", None),
                  (3, "Ноутбук Lenovo LOQ 15IRH11E (83Y9001HRK)", None)) == set()
    # лишний код той же длины (артикул магазина) не мешает
    assert _pairs((4, "Смарт-часы Huawei Watch GT 7 Pro (46mm) Green Fluoroelastomer Strap (Atum-B49C) (55020JUL)", None),
                  (2, "Смарт Часы Huawei WATCH GT 7 Pro Green Atum-B49C", None)) == {(1, 2)}


def test_ambiguous_signature_in_one_store_is_not_used():
    # в магазине 1 два товара с одинаковой подписью — непонятно, с каким из них объединять
    assert _pairs((1, "Смартфон Apple iPhone 16 128GB Black", None),
                  (1, "Смартфон Apple iPhone 16 128GB Black eSIM", None),
                  (2, "Смартфон Apple iPhone 16 128GB Black", None)) == set()


# ---------------------------------------------------------------------------- каталог «Техника»

def tech_offer(ext, name, price, old=None, cat="Смартфоны", brand=None, available=True):
    from app.scrapers.base import discount_from_prices
    return ScrapedOffer(external_id=ext, name=name, price=price, old_price=old, discount_pct=discount_from_prices(price, old),
                        brand=brand, category_raw=cat, is_available=available, url=f"https://example.test/{ext}")


@pytest.fixture()
def tech_market(db):
    s = stores(db)
    ingest(db, s["magnum"], [flour("magnum", 599, 1039)])
    ingest(db, s["arbuz"], [flour("arbuz", 999)])
    ingest(db, s["technodom"], [
        tech_offer("td1", "Смартфон Samsung Galaxy A18 6/128/6,7/50 Black (SM-A185FZKLSKZ)", 149990, 169990, brand="Samsung"),
        tech_offer("td2", "Ноутбук Apple MacBook Air 13 M4 16/512GB Midnight", 799990, cat="Ноутбуки", brand="Apple"),
    ])
    ingest(db, s["sulpak"], [
        tech_offer("sp1", "Смартфон Samsung Galaxy A18 6/128GB Black", 139990, brand="Samsung"),
        tech_offer("sp2", "Смартфон Samsung Galaxy A18 6/128GB Silver", 149890, brand="Samsung"),
    ])
    db.commit()
    return s


def _card_of(db, store, ext):
    sp = db.scalar(select(StoreProduct).where(StoreProduct.store_id == store.id, StoreProduct.external_id == ext))
    return db.get(Product, sp.product_id), sp


def test_tech_matching_and_segments(db, tech_market):
    s = tech_market
    a18, sp_td = _card_of(db, s["technodom"], "td1")
    a18_sp, sp_sp = _card_of(db, s["sulpak"], "sp1")
    silver, _ = _card_of(db, s["sulpak"], "sp2")
    assert a18.id == a18_sp.id and a18.has_comparison  # одна модель в двух магазинах
    assert {sp_td.match_method, sp_sp.match_method} & {"model"}
    assert silver.id != a18.id  # другой цвет — другой товар
    assert a18.best_store_id == s["sulpak"].id and a18.savings_abs == 10000
    cat = db.get(Category, a18.category_id)
    assert cat.slug == "tech-phones" and cat.segment == "tech"
    flour_card, _ = _card_of(db, s["magnum"], "ean:4870091002544")
    assert db.get(Category, flour_card.category_id).segment == "grocery"

    from app.main import app
    with TestClient(app) as c:
        grocery = c.get("/api/products").json()
        assert {p["id"] for p in grocery["items"]} == {flour_card.id}
        tech = c.get("/api/products", params={"segment": "tech", "sort": "price_asc"}).json()
        assert tech["total"] == 3 and all(p["segment"] == "tech" for p in tech["items"])
        assert c.get("/api/products", params={"segment": "tech", "compare": 1}).json()["total"] == 1
        assert c.get("/api/products", params={"segment": "tech", "category": "tech-laptops"}).json()["total"] == 1

        meta = c.get("/api/meta").json()
        kinds = {st["code"]: st["kind"] for st in meta["stores"]}
        assert kinds["magnum"] == "grocery" and kinds["technodom"] == "tech" and kinds["evrika"] == "tech"
        assert {c_["segment"] for c_ in meta["categories"]} == {"grocery", "tech"}
        assert meta["totals"]["products"] == 1 and meta["tech_totals"] == {"products": 3, "comparable": 1, "offers": 4}

        assert c.get("/api/suggest", params={"q": "galaxy"}).json()["items"] == []
        assert len(c.get("/api/suggest", params={"q": "galaxy", "segment": "tech"}).json()["items"]) == 2

        deals = c.get("/api/deals", params={"kind": "cheaper_elsewhere"}).json()["items"]
        assert {p["id"] for p in deals} == {flour_card.id}  # подборки главной — только продукты
        tech_deals = c.get("/api/deals", params={"kind": "cheaper_elsewhere", "segment": "tech"}).json()["items"]
        assert {p["id"] for p in tech_deals} == {a18.id}

        # «Мои магазины» у разделов независимы: выбор среди продуктовых не скрывает технику
        assert c.get("/api/products", params={"segment": "tech", "scope": "magnum"}).json()["total"] == 3
        only_td = c.get("/api/products", params={"segment": "tech", "scope": "magnum,technodom"}).json()
        assert only_td["total"] == 2 and all({o["store"] for o in p["offers"]} == {"technodom"} for p in only_td["items"])

        # аналитика и архив акций — только по продуктовым магазинам
        an = c.get("/api/analytics", params={"days": 30}).json()
        assert {st["code"] for st in an["stores"]} <= {"magnum", "arbuz", "astore", "carefood", "galmart", "toimart"}


def test_basket_counts_stores_of_its_section(db, tech_market):
    s = tech_market
    a18, _ = _card_of(db, s["technodom"], "td1")
    flour_card, _ = _card_of(db, s["magnum"], "ean:4870091002544")
    only_tech = basket.compute(db, [(a18.id, 1)])
    assert {st["code"] for st in only_tech["stores"]} == {"technodom", "sulpak", "whitewind", "evrika"}
    assert only_tech["optimal"]["total"] == 139990
    mixed = basket.compute(db, [(a18.id, 1), (flour_card.id, 1)])
    assert {"magnum", "technodom"} <= {st["code"] for st in mixed["stores"]}

    # «Мои магазины» в корзине: в разделе, где ничего не выбрано, учитываются все его магазины
    ids = scope_service.store_ids_any_segment(db, "magnum")
    assert s["magnum"].id in ids and s["arbuz"].id not in ids and s["sulpak"].id in ids
    assert scope_service.store_ids_any_segment(db, "magnum,arbuz,astore,carefood,galmart,toimart") is None
    assert scope_service.parse(db, "magnum,technodom", "tech").codes == {"technodom"}
