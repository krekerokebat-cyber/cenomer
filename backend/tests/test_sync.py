"""Корзина и настройки в аккаунте: одинаковые на всех устройствах одного пользователя.

Два TestClient — два «устройства» со своими cookie, база общая. Все записи — тестовые данные
временной базы pytest, на сайт они не попадают.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import BasketItem, Store, StoreProduct
from app.normalize import parse_size
from app.scrapers.base import ScrapedOffer, discount_from_prices
from app.services import promos, search, similar, users
from app.services import products as product_service
from app.services.ingest import ingest_offers
from app.services.matching import run_matching

CSRF = {"X-Requested-With": "pricekz"}
PASSWORD = "correct horse battery"
EMAIL = "sync@example.test"


def offer(ext, name, price):
    return ScrapedOffer(external_id=ext, name=name, price=price, old_price=None,
                        discount_pct=discount_from_prices(price, None), brand=None, category_raw="Молочные продукты",
                        size=parse_size(name), is_available=True, url=f"https://example.test/{ext}")


@pytest.fixture()
def products(db):
    store = db.scalar(select(Store).where(Store.code == "arbuz"))
    ingest_offers(db, store, None, [offer("1", "Молоко Адал 2,5% 1 л", 600),
                                     offer("2", "Кефир Адал 2,5% 1 л", 650),
                                     offer("3", "Сметана Адал 20% 400 г", 900)], True)
    run_matching(db)
    product_service.recompute(db, None)
    db.commit()
    search.reset()
    similar.clear_cache()
    promos.clear_cache()
    return [db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == e)) for e in ("1", "2", "3")]


@pytest.fixture()
def devices(db):
    from app.api import account
    from app.main import app

    account._reg.clear()
    account._fails.clear()
    with TestClient(app) as computer:
        phone = TestClient(app)
        assert computer.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD},
                             headers=CSRF).status_code == 200
        assert phone.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD},
                          headers=CSRF).status_code == 200
        yield computer, phone


def send(c, changes):
    return c.post("/api/me/basket", headers=CSRF, json={"changes": [{"id": i, "qty": q} for i, q in changes]})


def test_basket_is_shared_between_devices(devices, products, db):
    computer, phone = devices
    milk, kefir, cream = products
    assert computer.get("/api/auth/me").json()["basket"] == []

    # с компьютера положили молоко — на телефоне оно тоже в корзине
    assert send(computer, [(milk, 2)]).json()["basket"] == [{"id": milk, "qty": 2}]
    assert phone.get("/api/auth/me").json()["basket"] == [{"id": milk, "qty": 2}]

    # телефон добавил кефир; повторная отправка тех же правок ничего не удваивает
    r = send(phone, [(kefir, 3)])
    assert r.json()["basket"] == [{"id": milk, "qty": 2}, {"id": kefir, "qty": 3}]
    assert send(phone, [(kefir, 3)]).json()["basket"] == r.json()["basket"]

    # правки: новое количество, удаление (0), новый товар; порядок — по времени добавления
    r = send(computer, [(milk, 0), (kefir, 5), (cream, 1)])
    assert r.json()["basket"] == [{"id": kefir, "qty": 5}, {"id": cream, "qty": 1}]
    assert phone.get("/api/auth/me").json()["basket"] == r.json()["basket"]

    # несуществующий товар пропускается, количество ограничено 99; повтор товара — последнее значение
    r = send(phone, [(999999, 1), (cream, 500), (milk, 1), (milk, 4)])
    assert r.json()["basket"] == [{"id": kefir, "qty": 5}, {"id": cream, "qty": 99}, {"id": milk, "qty": 4}]


def test_basket_limits_and_protection(devices, products, db, monkeypatch):
    computer, _ = devices
    milk, kefir, cream = products
    # без заголовка CSRF и без входа — отказ
    assert computer.post("/api/me/basket", json={"changes": [{"id": milk, "qty": 1}]}).status_code == 403
    from app.main import app
    assert TestClient(app).post("/api/me/basket", headers=CSRF, json={"changes": []}).status_code == 401
    assert computer.post("/api/me/basket", headers=CSRF, json={"changes": [{"id": milk, "qty": -1}]}).status_code == 422

    monkeypatch.setattr(users, "BASKET_MAX", 2)
    r = send(computer, [(milk, 1), (kefir, 1), (cream, 1)])
    assert [x["id"] for x in r.json()["basket"]] == [milk, kefir]  # сверх лимита — не добавляется
    # освободили место — можно добавить
    assert [x["id"] for x in send(computer, [(milk, 0), (cream, 1)]).json()["basket"]] == [kefir, cream]


def test_prefs_are_shared_between_devices(devices, products):
    computer, phone = devices
    assert computer.get("/api/auth/me").json()["prefs"] is None  # ещё не сохранялись

    r = computer.put("/api/me/prefs", headers=CSRF,
                     json={"stores": ["magnum", "arbuz", "magnum", "no-such-store"], "inStock": True, "sort": "price_asc"})
    assert r.status_code == 200
    saved = {"stores": ["magnum", "arbuz"], "inStock": True, "sort": "price_asc"}
    assert r.json()["prefs"] == saved
    assert phone.get("/api/auth/me").json()["prefs"] == saved

    # «все магазины» — null
    assert phone.put("/api/me/prefs", headers=CSRF, json={"stores": None, "inStock": False, "sort": "relevance"}) \
        .json()["prefs"] == {"stores": None, "inStock": False, "sort": "relevance"}
    assert computer.put("/api/me/prefs", headers=CSRF, json={"sort": "rocket"}).status_code == 422
    assert computer.put("/api/me/prefs", json={"sort": "relevance"}).status_code == 403


def test_logout_and_delete_keep_others_clean(devices, products, db):
    computer, phone = devices
    milk, kefir, _ = products
    send(computer, [(milk, 1), (kefir, 1)])
    # выход на одном устройстве не трогает корзину в аккаунте
    computer.post("/api/auth/logout", headers=CSRF)
    assert computer.get("/api/auth/me").json() == {"user": None}
    assert len(phone.get("/api/auth/me").json()["basket"]) == 2
    # удаление аккаунта удаляет и корзину
    assert phone.post("/api/auth/delete", json={"password": PASSWORD}, headers=CSRF).status_code == 200
    assert db.scalar(select(func.count()).select_from(BasketItem)) == 0
