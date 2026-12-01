"""Акции «в ассортименте»: связи с конкретными вариантами, цены, корзина и API.

Записи ниже — тестовые данные для временной базы pytest, на сайт они не попадают.
"""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import AssortmentLink, Product, StoreProduct
from app.services import basket
from app.services import products as product_service
from app.services.assortment import is_any_variant
from app.services.ingest import ingest_offers

from test_pipeline_api import ingest, offer, stores


@pytest.mark.parametrize("name, expected", [
    ("ЧИПСЫ «LAYS» В АССОРТИМЕНТ 70 Г", True),
    ("Йогурт Fruttis клубника 8% 115 г (в ассортименте)", True),
    ("Зубная щетка Biomed детская, 1 шт (цвет в ассортименте)", True),
    ("Конфеты Merci ассорти из молочного шоколада 250 г", False),  # «ассорти» — сам товар, а не выбор вкуса
    ("Чипсы Lays сыр, 70 г", False),
])
def test_is_any_variant(name, expected):
    assert is_any_variant(name) is expected


def magnum_lays(price=445, old=655, barcode=None):
    return offer("code:lays70", "ЧИПСЫ «LAYS» В АССОРТИМЕНТЕ 70 Г", price, old, barcode, "LAYS", cat="Снеки")


def arbuz_chips(cheese=689, crab=699):
    return [
        offer("3001", "Чипсы Lays сыр, 70 г", cheese, barcode="4690388120931", brand="Lays", cat="Снеки"),
        offer("3002", "Чипсы Lays краб, 70 г", crab, barcode="4690388120948", brand="Lays", cat="Снеки"),
        offer("3003", "Чипсы Lays из печи сыр, 81 г", 900, barcode="4690388120955", brand="Lays", cat="Снеки"),
        offer("3004", "Чипсы Pringles сыр, 70 г", 1029, barcode="5053990101573", brand="Pringles", cat="Снеки"),
        offer("3005", "Курт Айс плюс нежирный соленый 70 г", 629, brand="Айс плюс", cat="Снеки"),
        replace(offer("3006", "Дисконт: Чипсы Lays шашлык, 70 г", 345, barcode="4690388120962", brand="Lays",
                      cat="Снеки"), is_markdown=True),
    ]


def pid(db, ext):
    return db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == ext))


def refresh(db, store, offers):
    """Как обычный сбор без изменения состава: пересчёт только затронутых карточек."""
    st = ingest_offers(db, store, None, offers, True)
    product_service.recompute(db, set(st.affected_product_ids))
    db.commit()


@pytest.fixture()
def chips(db):
    s = stores(db)
    ingest(db, s["arbuz"], arbuz_chips())
    ingest(db, s["magnum"], [magnum_lays()])
    return {"group": pid(db, "code:lays70"), "cheese": pid(db, "3001"), "crab": pid(db, "3002"),
            "baked": pid(db, "3003"), "pringles": pid(db, "3004"), "kurt": pid(db, "3005"), "markdown": pid(db, "3006")}


def test_links_only_same_brand_and_size(db, chips):
    linked = set(db.scalars(select(AssortmentLink.product_id)))
    # другой вес, другой бренд, другой товар и уценка не связываются
    assert linked == {chips["cheese"], chips["crab"]}
    # сама акция ни с каким вкусом не объединена
    assert len({chips["group"], chips["cheese"], chips["crab"]}) == 3


def test_prices_and_savings(db, chips):
    g = db.get(Product, chips["group"])
    assert g.has_comparison and g.compare_via == "assortment"
    assert (g.best_price, g.max_price, g.savings_abs) == (445, 689, 244)  # с самым дешёвым вариантом
    cheese = db.get(Product, chips["cheese"])
    assert cheese.has_comparison and cheese.compare_via == "variant"
    assert (cheese.best_price, cheese.savings_abs) == (445, 244)
    assert cheese.max_discount_pct is None  # акция Magnum не делает вкус Arbuz акционным
    assert cheese.store_mask == ",arbuz,"   # фильтр по магазину — только по своим предложениям
    for key in ("baked", "pringles", "kurt", "markdown"):
        assert not db.get(Product, chips[key]).has_comparison


def test_price_changes_propagate(db, chips):
    s = stores(db)
    # сыр в Arbuz подешевел ниже акции — меняется и карточка акции (хотя её предложения не менялись)
    refresh(db, s["arbuz"], arbuz_chips(cheese=400))
    db.expire_all()
    g = db.get(Product, chips["group"])
    assert (g.best_price, g.best_store_id, g.max_price, g.savings_abs) == (400, s["arbuz"].id, 445, 45)
    # акция Magnum закончилась — у вариантов пропадает сравнение
    refresh(db, s["magnum"], [])
    refresh(db, s["magnum"], [])
    db.expire_all()
    cheese = db.get(Product, chips["cheese"])
    assert not cheese.has_comparison and cheese.compare_via is None and cheese.best_price == 400
    assert not db.get(Product, chips["group"]).is_active


def test_exact_match_wins_over_assortment(db):
    # фото акции Magnum со штрихкодом вкуса «сыр» — акция объединена с сыром по штрихкоду
    s = stores(db)
    ingest(db, s["arbuz"], arbuz_chips())
    ingest(db, s["magnum"], [magnum_lays(barcode="4690388120931")])
    cheese = db.get(Product, pid(db, "3001"))
    assert pid(db, "code:lays70") == cheese.id
    assert cheese.compare_via is None and cheese.best_price == 445  # обычное сравнение, без второй цены Magnum
    crab = db.get(Product, pid(db, "3002"))
    assert crab.compare_via == "variant" and crab.best_price == 445


def test_basket_uses_links(db, chips):
    res = basket.compute(db, [(chips["cheese"], 2), (chips["group"], 1)])
    totals = {x["code"]: x for x in res["stores"]}
    assert totals["magnum"]["complete"] and totals["magnum"]["total"] == 445 * 3
    assert totals["arbuz"]["complete"] and totals["arbuz"]["total"] == 689 * 2 + 689
    cheese, group = res["items"]
    assert cheese["best_store"] == "magnum" and cheese["best_link"] == {"kind": "assortment", "product_id": chips["group"]}
    arb = next(o for o in group["offers"] if o["store"] == "arbuz")
    assert arb["price"] == 689 and arb["link"] == {"kind": "variants", "count": 2}


def test_api(db, chips):
    from app.main import app

    with TestClient(app) as c:
        compare = c.get("/api/products", params={"compare": "true"}).json()
        assert [x["id"] for x in compare["items"]] == [chips["group"]]  # одна карточка на акцию, без дублей вкусов
        assert c.get("/api/meta").json()["totals"]["comparable"] == 1
        deals = c.get("/api/deals", params={"kind": "cheaper_elsewhere"}).json()
        assert [x["id"] for x in deals["items"]] == [chips["group"]]

        cheese = c.get(f"/api/products/{chips['cheese']}").json()
        mag = next(o for o in cheese["offers"] if o["store"] == "magnum")
        assert mag["price"] == 445 and mag["link"] == {"kind": "assortment", "product_id": chips["group"]}
        assert mag["discount_check"]["status"] == "unverified"

        group = c.get(f"/api/products/{chips['group']}").json()
        arb = next(o for o in group["offers_all"] if o["store"] == "arbuz")
        assert arb["link"]["kind"] == "variants" and arb["link"]["count"] == 2
        assert [v["product_id"] for v in arb["link"]["items"]] == [chips["cheese"], chips["crab"]]
        card = next(x for x in c.get("/api/products", params={"q": "lays"}).json()["items"] if x["id"] == chips["group"])
        assert {o["store"]: (o.get("link") or {}).get("kind") for o in card["offers"]} == {"magnum": None, "arbuz": "variants"}
    assert db.scalar(select(func.count()).select_from(AssortmentLink)) == 2
