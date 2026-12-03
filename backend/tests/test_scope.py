"""«Мои магазины» и «Только в наличии»: каталог, сравнение, подборки и корзина в пределах выбранных магазинов.

Записи — тестовые данные временной базы pytest (фикстура market из test_market.py), на сайт они не попадают:
мука — Magnum 599 (было 1039) и Arbuz 999 (было 1095); рис — Magnum 900 (было 1000) и Arbuz 800 (было 1000);
сахар 450 (было 600), гречка 660 и соль 150 (нет в наличии) — только Arbuz.
"""
from fastapi.testclient import TestClient

from app.services import basket

from test_assortment import chips  # noqa: F401  (фикстура)
from test_market import market  # noqa: F401  (фикстура)


def _get(c, **params):
    return c.get("/api/products", params=params).json()


def test_catalog_scope(db, market):  # noqa: F811
    from app.main import app

    with TestClient(app) as c:
        everything = _get(c)
        assert everything["total"] == 5

        only_magnum = _get(c, scope="magnum", sort="price_asc")
        assert [p["id"] for p in only_magnum["items"]] == [market["1001"], market["1002"]]
        flour = only_magnum["items"][0]
        assert [o["store"] for o in flour["offers"]] == ["magnum"]
        assert flour["best_price"] == 599 and flour["best_store"] == "magnum"
        assert not flour["has_comparison"] and flour["savings_abs"] is None

        # выбраны все магазины — то же, что без ограничения; неизвестный код — тоже
        assert _get(c, scope="magnum,arbuz,astore")["total"] == 5
        assert _get(c, scope="nope")["total"] == 5

        # сравнение: в одном магазине сравнивать не с чем, в двух — мука и рис
        assert _get(c, scope="magnum", compare=1)["total"] == 0
        both = _get(c, scope="magnum,arbuz", compare=1, sort="savings")
        assert {p["id"] for p in both["items"]} == {market["1001"], market["1002"]}
        assert both["items"][0]["id"] == market["1001"]  # мука: 999 → 599, экономия больше

        # цена в фильтре и сортировке — по выбранным магазинам: в Arbuz мука стоит 999
        arbuz = _get(c, scope="arbuz", min_price=900, sort="price_desc")
        assert [p["id"] for p in arbuz["items"]] == [market["1001"]]
        assert arbuz["items"][0]["best_price"] == 999 and arbuz["items"][0]["max_discount_pct"] == 8.8

        # скидка — тоже по выбранным: от 30% есть только в Magnum (мука −42%), в Arbuz самая большая — 25% (сахар)
        assert [p["id"] for p in _get(c, scope="arbuz", min_discount=30)["items"]] == []
        assert [p["id"] for p in _get(c, scope="magnum", min_discount=30)["items"]] == [market["1001"]]
        assert [p["id"] for p in _get(c, scope="arbuz", min_discount=25)["items"]] == [market["1003"]]


def test_in_stock(db, market):  # noqa: F811
    from app.main import app

    with TestClient(app) as c:
        assert market["1005"] in {p["id"] for p in _get(c)["items"]}
        stock = _get(c, in_stock="true")
        assert stock["total"] == 4 and market["1005"] not in {p["id"] for p in stock["items"]}
        assert _get(c, in_stock="true", scope="magnum")["total"] == 2


def test_deals_scope(db, market):  # noqa: F811
    from app.main import app

    with TestClient(app) as c:
        cheaper = c.get("/api/deals", params={"kind": "cheaper_elsewhere"}).json()["items"]
        assert {p["id"] for p in cheaper} == {market["1001"], market["1002"]}
        assert c.get("/api/deals", params={"kind": "cheaper_elsewhere", "scope": "arbuz"}).json()["items"] == []

        disc = c.get("/api/deals", params={"kind": "discounts", "scope": "arbuz"}).json()["items"]
        assert disc[0]["id"] == market["1003"]  # сахар −25% — самая большая скидка в Arbuz
        assert all({o["store"] for o in p["offers"]} == {"arbuz"} for p in disc)


def test_basket_scope(db, market):  # noqa: F811
    res = basket.compute(db, [(market["1001"], 2), (market["1002"], 1)], store_ids=None)
    assert res["optimal"]["total"] == 599 * 2 + 800

    from app.models import Store
    from sqlalchemy import select
    arbuz_id = db.scalar(select(Store.id).where(Store.code == "arbuz"))
    res = basket.compute(db, [(market["1001"], 2), (market["1002"], 1)], store_ids={arbuz_id})
    assert [s["code"] for s in res["stores"]] == ["arbuz"]
    assert res["optimal"]["total"] == 999 * 2 + 800
    assert {x["store"] for x in res["optimal"]["split"]} == {"arbuz"}
    assert [o["store"] for o in res["items"][0]["offers"]] == ["arbuz"]

    from app.main import app
    with TestClient(app) as c:
        api = c.get("/api/basket", params={"items": f"{market['1001']}:2,{market['1002']}", "scope": "arbuz"}).json()
        assert api["optimal"]["total"] == 999 * 2 + 800 and [s["code"] for s in api["stores"]] == ["arbuz"]


def test_scope_with_assortment_links(db, chips):  # noqa: F811
    """Акция Magnum «в ассортименте» сравнивается с конкретными вкусами Arbuz (services/assortment.py)."""
    from app.main import app

    with TestClient(app) as c:
        both = _get(c, scope="magnum,arbuz", compare=1)
        assert {p["id"] for p in both["items"]} == {chips["group"]}
        group = both["items"][0]
        assert group["has_comparison"] and group["savings_abs"] == 244
        assert {o["store"] for o in group["offers"]} == {"magnum", "arbuz"}
        assert _get(c, scope="magnum", compare=1)["total"] == 0
        alone = _get(c, scope="magnum")["items"]
        assert [p["id"] for p in alone] == [chips["group"]] and not alone[0]["has_comparison"]
