"""Проверка честности скидок, умная корзина и аналитика рынка.

Записи ниже — тестовые данные для временной базы pytest, на сайт они не попадают.
"""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import PriceHistory, Product, StoreProduct
from app.services import analytics, basket
from app.services.discounts import (INFLATED, NO_DROP, REAL, UNVERIFIED, HistPoint, check_discount)
from app.timeutil import utcnow

from test_pipeline_api import flour, ingest, offer, stores

T0 = datetime(2026, 1, 1, 12, 0, 0)


def pt(days, price, old=None, event="price"):
    return HistPoint(T0 + timedelta(days=days), price, old, event)


# ---------------------------------------------------------------------------- проверка скидки

def test_no_discount_gives_no_check():
    assert check_discount([pt(0, 1000, event="initial")], 1000, None, T0 + timedelta(days=1)) is None
    assert check_discount([], 1000, 1000, T0) is None


def test_real_discount():
    res = check_discount([pt(0, 1000, event="initial"), pt(5, 800, 1000)], 800, 1000, T0 + timedelta(days=6))
    assert res["status"] == REAL
    assert res["reference_price"] == 1000 and res["real_pct"] == 20.0 and res["claimed_pct"] == 20.0
    assert res["promo_start"] == "2026-01-06T12:00:00Z" and res["observed_days"] == 5.0


def test_inflated_old_price():
    # ярлык обещает 40%, а до акции товар стоил 1000, а не 1500
    res = check_discount([pt(0, 1000, event="initial"), pt(5, 900, 1500)], 900, 1500, T0 + timedelta(days=6))
    assert res["status"] == INFLATED and res["real_pct"] == 10.0 and res["claimed_pct"] == 40.0


def test_label_without_price_drop():
    res = check_discount([pt(0, 1000, event="initial"), pt(5, 1000, 1300, "discount")], 1000, 1300,
                         T0 + timedelta(days=6))
    assert res["status"] == NO_DROP and res["real_pct"] == 0.0


def test_raise_then_discount_is_not_a_drop():
    # перед акцией цену подняли, затем «снизили» обратно до прежней
    pts = [pt(0, 1000, event="initial"), pt(3, 1300), pt(5, 1000, 1300)]
    res = check_discount(pts, 1000, 1300, T0 + timedelta(days=6))
    assert res["status"] == NO_DROP and res["reference_price"] == 1000


def test_tolerance_for_rounding():
    near = check_discount([pt(0, 970, event="initial"), pt(5, 800, 1000)], 800, 1000, T0 + timedelta(days=6))
    assert near["status"] == REAL  # 17,5% вместо 20% — в пределах допуска 3 п.п.
    far = check_discount([pt(0, 950, event="initial"), pt(5, 800, 1000)], 800, 1000, T0 + timedelta(days=6))
    assert far["status"] == INFLATED  # 15,8% вместо 20%


def test_unverified_when_seen_only_with_discount():
    res = check_discount([pt(0, 800, 1000, "initial")], 800, 1000, T0 + timedelta(days=3))
    assert res["status"] == UNVERIFIED and res["reason"] == "since_start"
    assert "reference_price" not in res


def test_unverified_when_observed_too_short():
    pts = [HistPoint(T0, 1000, None, "initial"), HistPoint(T0 + timedelta(hours=10), 800, 1000, "price")]
    res = check_discount(pts, 800, 1000, T0 + timedelta(days=1))
    assert res["status"] == UNVERIFIED and res["reason"] == "short"


def test_reference_only_from_30_days_before_promo():
    # 700 было 40 дней назад — за пределами окна; в окне цена 1000
    pts = [pt(0, 700, event="initial"), pt(20, 1000), pt(60, 800, 1000)]
    res = check_discount(pts, 800, 1000, T0 + timedelta(days=61))
    assert res["status"] == REAL and res["reference_price"] == 1000


def test_promo_start_is_start_of_continuous_discount():
    pts = [pt(0, 1000, event="initial"), pt(5, 900, 1000), pt(7, 800, 1000)]
    res = check_discount(pts, 800, 1000, T0 + timedelta(days=8))
    assert res["promo_start"] == "2026-01-06T12:00:00Z" and res["reference_price"] == 1000
    assert res["status"] == REAL


def test_time_out_of_catalog_is_not_reference():
    pts = [pt(0, 1000, event="initial"), pt(2, 1000, None, "disappeared"), pt(20, 800, 1000, "reappeared")]
    res = check_discount(pts, 800, 1000, T0 + timedelta(days=21))
    assert res["status"] == REAL and res["observed_days"] == 2.0


# ---------------------------------------------------------------------------- разбор корзины

@pytest.mark.parametrize("raw, expected", [
    ("12:2,15,40:1", [(12, 2), (15, 1), (40, 1)]),
    ("5:2, 5:3", [(5, 5)]),
    ("abc,7:0,8:x,,9", [(9, 1)]),
    ("1:99,1:5", [(1, 99)]),
    ("", []),
])
def test_parse_items(raw, expected):
    assert basket.parse_items(raw) == expected


def test_parse_items_limit():
    assert len(basket.parse_items(",".join(str(i) for i in range(1, 150)))) == basket.MAX_ITEMS


# ---------------------------------------------------------------------------- база: корзина и аналитика

def rice(store_code, price, old=None):
    if store_code == "magnum":
        return offer("ean:4870000000011", "РИС «МИСТРАЛЬ» 900 Г", price, old, "4870000000011", "МИСТРАЛЬ")
    return offer("1002", "Рис Мистраль 900 г", price, old, "4870000000011", "Мистраль")


def arbuz_rest(sugar_price, sugar_old, buck_price):
    return [offer("1003", "Сахар Кант 1 кг", sugar_price, sugar_old, "4870000000028", "Кант"),
            offer("1004", "Гречка Националь 800 г", buck_price, None, "4870000000035", "Националь"),
            offer("1005", "Соль Илецкая 1 кг", 150, None, "4870000000042", "Илецкая", available=False)]


def shift_history(db, delta):
    for h in db.scalars(select(PriceHistory)):
        h.recorded_at = h.recorded_at - delta
    db.commit()


@pytest.fixture()
def market(db):
    """Arbuz наблюдается 10 дней, затем часть цен меняется; Magnum появился только что, уже со скидками."""
    s = stores(db)
    ingest(db, s["arbuz"], [flour("arbuz", 1095), rice("arbuz", 800)] + arbuz_rest(500, None, 600))
    shift_history(db, timedelta(days=10))
    ingest(db, s["arbuz"], [flour("arbuz", 999, 1095), rice("arbuz", 800, 1000)] + arbuz_rest(450, 600, 660))
    ingest(db, s["magnum"], [flour("magnum", 599, 1039), rice("magnum", 900, 1000)])
    ids = {}
    for ext in ("1001", "1002", "1003", "1004", "1005"):
        ids[ext] = db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == ext))
    analytics.clear_cache()
    return ids


def test_basket_split_vs_single_store(db, market):
    res = basket.compute(db, [(market["1001"], 2), (market["1002"], 1)])
    totals = {s["code"]: s for s in res["stores"]}
    assert totals["arbuz"]["total"] == 999 * 2 + 800 and totals["arbuz"]["complete"]
    assert totals["magnum"]["total"] == 599 * 2 + 900 and totals["magnum"]["complete"]
    assert totals["astore"]["available"] == 0 and not totals["astore"]["complete"]
    assert res["best_single"] == {"store": "magnum", "total": 2098}
    assert res["optimal"]["total"] == 599 * 2 + 800 and res["optimal"]["available"] == 2
    assert {(x["store"], x["count"], x["total"]) for x in res["optimal"]["split"]} == {("magnum", 1, 1198), ("arbuz", 1, 800)}
    assert res["savings_vs_single"] == 100
    flour_item = res["items"][0]
    assert flour_item["best_store"] == "magnum" and flour_item["line_total"] == 1198
    assert [o["store"] for o in flour_item["offers"]] == ["magnum", "arbuz"]


def test_basket_missing_unavailable_and_merged(db, market):
    # карточка, объединённая с мукой, приводит к муке; скрытая и несуществующая — «не найдено»
    dup = Product(name="Мука (дубль)", search_text="", merged_into_id=market["1001"])
    hidden = Product(name="Скрытая карточка", search_text="", is_hidden=True)
    db.add_all([dup, hidden])
    db.commit()
    res = basket.compute(db, [(dup.id, 1), (market["1005"], 1), (hidden.id, 1), (999999, 1)])
    items = res["items"]
    assert items[0]["found"] and items[0]["product_id"] == market["1001"]
    assert items[1]["found"] and items[1]["best_store"] is None  # соли нет в наличии
    assert not items[2]["found"] and not items[3]["found"]
    assert res["optimal"]["available"] == 1
    assert res["optimal"]["missing"] == [market["1005"], hidden.id, 999999]
    assert res["best_single"] is None and res["savings_vs_single"] is None


def test_analytics_overview(db, market):
    now = utcnow() + timedelta(minutes=1)
    data = analytics.overview(db, 7, now=now, use_cache=False)
    st = {s["code"]: s for s in data["stores"]}
    arb, mag = st["arbuz"], st["magnum"]

    # снижения и повышения: мука и сахар подешевели (начало акций), гречка подорожала;
    # у риса изменился только ярлык — это не изменение цены
    m = arb["moves"]
    assert (m["drops"], m["rises"], m["items_down"], m["items_up"]) == (2, 1, 2, 1)
    assert (m["promo_starts"], m["promo_ends"]) == (2, 0)
    assert m["avg_drop_pct"] == 9.4 and m["avg_rise_pct"] == 10.0

    # регулярная цена (старая, если идёт акция): рис 800→1000, сахар 500→600, гречка 600→660
    assert arb["regular"]["panel"] == 5 and arb["regular"]["up"] == 3 and arb["regular"]["down"] == 0
    assert [r["product_id"] for r in data["risers"]] == [market["1002"], market["1003"], market["1004"]]
    assert sum(c["panel"] for c in data["categories"]) == 5

    # индекс стоимости: (999/1095 − 1 + 0 + 450/500 − 1 + 660/600 − 1 + 0) / 5 = −1,75%
    idx = arb["index"]
    assert idx["panel"] == 5 and idx["changed"] == 4
    assert idx["points"][0]["value"] == 100 and idx["change_pct"] == -1.75

    # проверка скидок: мука — настоящая, сахар — завышенная старая цена, рис — цена не снизилась
    d = arb["discounts"]
    assert (d["discounted"], d["real"], d["inflated"], d["no_drop"], d["unverified"]) == (3, 1, 1, 1, 0)
    assert (d["compared"], d["cheapest"]) == (2, 1)
    assert data["real_discounts"] == [market["1001"]]

    # Magnum наблюдается меньше 6 часов — периода для сравнения нет, скидки проверить нельзя
    assert mag["period_from"] is None and mag["index"] is None and mag["regular"] is None
    assert mag["discounts"]["discounted"] == 2 and mag["discounts"]["unverified"] == 2
    assert (mag["discounts"]["compared"], mag["discounts"]["cheapest"]) == (2, 1)


def test_analytics_cache(db, market):
    now = utcnow()
    first = analytics.overview(db, 30, now=now)
    assert analytics.overview(db, 30, now=now + timedelta(minutes=5)) is first
    assert analytics.overview(db, 30, now=now + timedelta(minutes=25)) is not first


def test_market_api(db, market):
    from app.main import app

    with TestClient(app) as c:
        assert c.get("/api/analytics", params={"days": 5}).status_code == 400
        data = c.get("/api/analytics", params={"days": 7}).json()
        assert [x["id"] for x in data["real_discounts"]] == [market["1001"]]
        card = data["real_discounts"][0]
        checks = {o["store"]: o.get("discount_check") for o in card["offers"]}
        assert checks["arbuz"]["status"] == REAL and checks["magnum"]["status"] == UNVERIFIED

        detail = c.get(f"/api/products/{market['1003']}").json()
        assert detail["offers"][0]["discount_check"]["status"] == INFLATED

        res = c.get("/api/basket", params={"items": f"{market['1001']}:2,{market['1002']}"}).json()
        assert res["optimal"]["total"] == 1998 and res["savings_vs_single"] == 100
        empty = c.get("/api/basket").json()
        assert empty["items"] == [] and empty["best_single"] is None
        assert c.get("/api/basket", params={"items": "1" * 2001}).status_code == 422
