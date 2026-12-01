"""Весовые товары, которые продаются штуками, разбор фасовки с дробями и фото из каталога A-Store.

Названия и вес штук взяты из реальных данных Arbuz; записи живут только во временной базе pytest.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import Product, StoredImage, StoreProduct
from app.normalize import Size, parse_size, unit_price
from app.scrapers.arbuz import ArbuzScraper
from app.scrapers.astore import crop_photo, encode_photo, find_tags
from app.scrapers.base import ScrapedOffer, stored_image_url
from app.services import basket
from app.services.ingest import STORED_IMAGE_KEEP_DAYS
from app.timeutil import utcnow

from test_astore import _page
from test_pipeline_api import ingest, offer, stores


# ---------------------------------------------------------------- фасовка в названии

@pytest.mark.parametrize("name, value, per_kg", [
    ("Форель By Amiko свежемороженая 300/400 кг", 1000, True),    # 300/400 — размер рыбы, цена за кг
    ("Кальмар By Amiko замороженный филе U-10 кг", 1000, True),   # U-10 — калибр, а не 10 кг
    ("Хумус Sababa Чили пикантный 150 г 1/8 шт", 150, False),     # 1/8 шт — упаковка в коробе
    ("Креветки EliteFish 21/25 замороженные, 1.8 кг", 1800, False),
    ("Фарш KazBeef из мраморной говядины 80/20 охлажденный, 400 г", 400, False),
    ("Дезодорант MSS 24/7 Невидимая Защита антиперспирант спрей 150 мл", 150, False),
    # «л» у бумаги — листы, «г/м2» — плотность, больше 60 кг / 60 л — опечатка или артикул
    ("Тетрадь школьная ErichKrause Классика, А5+, 12 л., клетка", None, False),
    ("Тряпка Vash Gold Super тряпка, 150 л/рул", None, False),
    ("Папка для акварели Schoolformat, ГОЗНАК 200 г/м2, А3 10 л.", None, False),
    ("Гель Qasper чистящий для унитазов лимонная свежесть, 750 л", None, False),
    ("Радиоуправляемая машина Rastar 1:14 Mercedes-AMG GT3 Perfomance серая 74100G", None, False),
    ("Наполнитель Любимая кошка впитывающий 10 л", 10000, False),
    ("Мука Султан высший сорт, 50 кг", 50000, False),
])
def test_fractions_are_not_sizes(name, value, per_kg):
    s = parse_size(name)
    assert (s.value, s.per_kg) == (value, per_kg)


# ---------------------------------------------------------------- Arbuz: штука по максимальному весу

def arbuz_raw(name, price, weighted, measure, lo=0, hi=0, pid=273827):
    return {"id": pid, "name": name, "priceActual": price, "pricePrevious": 0, "isWeighted": weighted,
            "measure": measure, "pieceWeightMin": lo, "pieceWeightMax": hi, "sellByPiece": measure == "шт",
            "uri": f"/ru/almaty/catalog/item/{pid}", "isAvailable": True, "brandName": "By Amiko"}


def parse_arbuz(raw):
    return ArbuzScraper._parse_product(ArbuzScraper.__new__(ArbuzScraper), raw, "Рыба и морепродукты")


def test_arbuz_piece_priced_by_max_weight():
    o = parse_arbuz(arbuz_raw("Форель By Amiko свежемороженая 300/400 кг", 6633, True, "шт", 0.7, 0.9))
    assert o.size.text == "1 шт, 0,7–0,9 кг" and o.size.is_range and not o.size.known
    assert not o.is_weighted
    assert unit_price(o.price, o.size) == (7370.0, "кг")  # 6633 ₸ за штуку до 0,9 кг
    cheese = parse_arbuz(arbuz_raw("Сыр Савушкин полутвердый cливочный Березовский 50% 0.27 - 0.4 кг", 1732.824,
                                   True, "шт", 0.27, 0.328, pid=1))
    up, label = unit_price(cheese.price, cheese.size)  # цена хранится с точностью до 0,01 ₸
    assert label == "кг" and up == pytest.approx(5283, abs=0.02)
    same = parse_arbuz(arbuz_raw("Кальмары By Amiko замороженные кольца в панировке кг", 6370, True, "шт", 0.9, 0.9))
    assert same.size.text == "1 шт, 0,9 кг"


def test_arbuz_other_kinds():
    dorado = parse_arbuz(arbuz_raw("Дорадо By Amiko свежемороженая 300/400 кг", 10200, True, "кг", 1.3, 0))
    assert dorado.is_weighted and dorado.size.per_kg and unit_price(10200, dorado.size) == (10200.0, "кг")
    unknown = parse_arbuz(arbuz_raw("Капуста цветная, кг", 825.6, True, "шт"))  # вес штуки не сообщён
    assert unit_price(unknown.price, unknown.size) == (None, None) and not unknown.size.per_kg
    chips = parse_arbuz(arbuz_raw("Чипсы Lays сыр, 70 г", 689, False, "шт"))
    assert chips.size.value == 70 and unit_price(689, chips.size) == (9842.86, "кг")


def test_piece_item_not_matched_with_per_kg_price(db):
    s = stores(db)
    fish = parse_arbuz(arbuz_raw("Форель By Amiko свежемороженая 300/400 кг", 6633, True, "шт", 0.7, 0.9))
    ingest(db, s["arbuz"], [fish])
    per_kg = ScrapedOffer(external_id="code:forel", name="ФОРЕЛЬ BY AMIKO СВЕЖЕМОРОЖЕНАЯ КГ", price=7990,
                          brand="BY AMIKO", size=Size(1000.0, "g", "1 кг", per_kg=True), is_weighted=True,
                          category_raw="Рыба")
    ingest(db, s["magnum"], [per_kg])
    sp = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "273827"))
    assert (sp.size_value, sp.size_text, sp.unit_price, sp.unit_label) == (None, "1 шт, 0,7–0,9 кг", 7370.0, "кг")
    other = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "code:forel"))
    assert sp.product_id != other.product_id  # цена за штуку не сравнивается с ценой за кг
    p = db.get(Product, sp.product_id)
    assert (p.size_text, p.best_unit_price, p.has_comparison) == ("1 шт, 0,7–0,9 кг", 7370.0, False)


# ---------------------------------------------------------------- A-Store: фото из каталога

def _cell_with_photo():
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (500, 600), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((20, 10, 300, 22), fill="black")            # строка подписи
    d.rectangle((120, 150, 380, 520), fill=(40, 120, 200))  # фото товара
    return im


def test_crop_photo_finds_product():
    import numpy as np
    im = _cell_with_photo()
    photo = crop_photo(im, np.asarray(im, dtype=np.int16), (0, 0, 500, 600))
    assert photo is not None
    w, h = photo.size
    assert abs(w / h - 260 / 370) < 0.06 and max(w, h) <= 360  # пропорции фото, без подписи
    blank = __import__("PIL.Image", fromlist=["Image"]).new("RGB", (500, 600), "white")
    assert crop_photo(blank, np.asarray(blank, dtype=np.int16), (0, 0, 500, 600)) is None


def test_find_tags_cuts_photo_from_each_cell():
    from PIL import ImageDraw
    assert all(t.photo_img is None for t in find_tags(_page()))  # на пустой ячейке фото нет
    im = _page()
    d = ImageDraw.Draw(im)
    for y0 in (500, 1100):
        for c in range(3):
            d.rectangle((c * 500 + 80, y0 - 330, c * 500 + 330, y0 - 60), fill=(200, 60, 160))
    tags = find_tags(im)
    assert len(tags) == 6 and all(t.photo_img is not None for t in tags)
    assert encode_photo(tags[0].photo_img)[:4] == b"RIFF"  # WebP


def astore_offer(name, price, old, data):
    return ScrapedOffer(external_id=f"name:{name}", name=name, price=price, old_price=old, size=parse_size(name),
                        url="https://a-store.kz/catalog/almaty/08.webp", category_raw="Кефир",
                        image_url=stored_image_url(data, "webp"), image_data=data)


def test_stored_images_saved_served_and_pruned(db):
    from app.main import app
    s = stores(db)
    data = encode_photo(_cell_with_photo())
    o = astore_offer("Кефир «ЭМИЛЬ» 2,5% 450 мл", 455, 590, data)
    old = StoredImage(key="0" * 32, mime="image/webp", data=b"x", last_used_at=utcnow() - timedelta(days=STORED_IMAGE_KEEP_DAYS + 1))
    db.add(old)
    db.commit()
    ingest(db, s["astore"], [o])
    ingest(db, s["astore"], [o])  # повторный сбор не дублирует фото
    assert db.scalar(select(func.count()).select_from(StoredImage)) == 1  # старое удалено
    p = db.scalar(select(Product).where(Product.name.like("Кефир%")))
    assert p.image_url == o.image_url and p.image_url.startswith("/api/images/")
    with TestClient(app) as c:
        r = c.get(p.image_url)
        assert r.status_code == 200 and r.content == data and r.headers["content-type"] == "image/webp"
        assert "immutable" in r.headers["cache-control"]
        assert c.get("/api/images/" + "f" * 32 + ".webp").status_code == 404
        assert c.get("/api/images/..%2Fsecret").status_code == 404


def test_basket_offers_have_store_links(db):
    s = stores(db)
    ingest(db, s["arbuz"], [offer("1001", "Мука Султан высший сорт, 2 кг", 1100, barcode="4870091002544", brand="Султан")])
    ingest(db, s["magnum"], [offer("ean:4870091002544", "МУКА «СУЛТАН» 2КГ", 990, 1200, "4870091002544", "СУЛТАН")])
    pid = db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == "1001"))
    item = basket.compute(db, [(pid, 1)])["items"][0]
    best = next(o for o in item["offers"] if o["store"] == item["best_store"])
    assert item["best_store"] == "magnum" and best["url"] == "https://example.test/ean:4870091002544"
