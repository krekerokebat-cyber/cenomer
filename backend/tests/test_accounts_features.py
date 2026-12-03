"""Аккаунты посетителей и функции на их основе: регистрация, избранное, уведомления о наличии,
журнал действий, рекомендации, личный индекс цен, вкладка «Пользователи» в админке; а также
нечёткий поиск, аналоги и замена бренда, архив акций, состав товара из Arbuz.

Все записи ниже — тестовые данные для временной базы pytest, на сайт они не попадают.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import DiscountEpisode, Favorite, PriceHistory, Store, StoreProduct, User, UserEvent, UserSession
from app.normalize import parse_size
from app.scrapers.base import ScrapedOffer, discount_from_prices
from app.services import inflation, notify, promos, search, similar, users
from app.services import products as product_service
from app.services.ingest import ingest_offers
from app.services.matching import run_matching

CSRF = {"X-Requested-With": "pricekz"}
PASSWORD = "correct horse battery"


def offer(ext, name, price, old=None, brand=None, cat="Молочные продукты", available=True, **kw):
    return ScrapedOffer(external_id=ext, name=name, price=price, old_price=old,
                        discount_pct=discount_from_prices(price, old), brand=brand, category_raw=cat,
                        size=parse_size(name), is_available=available, url=f"https://example.test/{ext}", **kw)


def stores(db):
    return {s.code: s for s in db.scalars(select(Store))}


def ingest(db, store, offers, complete=True):
    ingest_offers(db, store, None, offers, complete)
    run_matching(db)
    product_service.recompute(db, None)
    db.commit()
    search.reset()
    similar.clear_cache()
    promos.clear_cache()


def pid_of(db, ext):
    return db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == ext))


@pytest.fixture()
def client(db):
    from app.api import account
    from app.main import app

    account._reg.clear()
    account._fails.clear()
    with TestClient(app) as c:
        yield c


def register(c, email="buyer@example.test", password=PASSWORD):
    return c.post("/api/auth/register", json={"email": email, "password": password}, headers=CSRF)


# ---------------------------------------------------------------------------- аккаунты

def test_register_login_logout(client, db):
    c = client
    assert c.get("/api/auth/me").json() == {"user": None}
    # без заголовка CSRF — отказ
    assert c.post("/api/auth/register", json={"email": "a@example.test", "password": PASSWORD}).status_code == 403
    assert register(c, password="short").status_code == 422
    assert register(c, email="not-an-email").status_code == 422

    r = register(c, email="Buyer@Example.TEST")
    assert r.status_code == 200 and r.json()["user"]["email"] == "buyer@example.test"
    cookie = r.headers["set-cookie"]
    assert "ck_session=" in cookie and "httponly" in cookie.lower()
    token = c.cookies.get("ck_session")
    # в базе — только хеш токена и хеш пароля
    us = db.scalar(select(UserSession))
    assert us.token_hash != token and len(us.token_hash) == 64
    assert db.scalar(select(User.password_hash)).startswith("scrypt$")
    assert c.get("/api/auth/me").json()["user"]["email"] == "buyer@example.test"

    assert register(c).status_code == 409  # такой адрес уже есть
    assert c.post("/api/auth/logout", headers=CSRF).status_code == 200
    assert c.get("/api/auth/me").json()["user"] is None
    assert db.scalar(select(func.count()).select_from(UserSession)) == 0

    assert c.post("/api/auth/login", json={"email": "buyer@example.test", "password": "wrong-pass"},
                  headers=CSRF).status_code == 401
    r = c.post("/api/auth/login", json={"email": "BUYER@example.test", "password": PASSWORD}, headers=CSRF)
    assert r.status_code == 200 and c.get("/api/auth/me").json()["user"] is not None


def test_login_and_register_rate_limits(client):
    c = client
    register(c)
    c.post("/api/auth/logout", headers=CSRF)
    codes = [c.post("/api/auth/login", json={"email": "buyer@example.test", "password": "nope-nope"},
                    headers=CSRF).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    # даже верный пароль не принимается, пока действует блокировка
    assert c.post("/api/auth/login", json={"email": "buyer@example.test", "password": PASSWORD},
                  headers=CSRF).status_code == 429
    # вход администратора считается отдельно
    assert c.post("/api/admin/login", json={"password": "test-admin-password"}).status_code == 200

    codes = [register(c, email=f"u{i}@example.test").status_code for i in range(5)]
    assert codes[-1] == 429  # одна регистрация уже была, лимит — 5 в час с адреса


def test_delete_account_removes_data(client, db):
    s = stores(db)
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 600, brand="Адал")])
    c = client
    register(c)
    pid = pid_of(db, "1")
    assert c.put(f"/api/me/favorites/{pid}", headers=CSRF).status_code == 200
    assert c.post("/api/auth/delete", json={"password": "wrong-pass"}, headers=CSRF).status_code == 401
    assert c.post("/api/auth/delete", json={"password": PASSWORD}, headers=CSRF).status_code == 200
    assert db.scalar(select(func.count()).select_from(User)) == 0
    assert db.scalar(select(func.count()).select_from(Favorite)) == 0
    assert c.get("/api/auth/me").json()["user"] is None


# ---------------------------------------------------------------------------- избранное и уведомления

def test_favorites_and_restock_notification(client, db):
    s = stores(db)
    ingest(db, s["arbuz"], [offer("1", "Кефир Адал 1% 1 л", 500, brand="Адал", available=False),
                            offer("2", "Молоко Адал 2,5% 1 л", 600, brand="Адал")])
    kefir, milk = pid_of(db, "1"), pid_of(db, "2")
    c = client
    assert c.put(f"/api/me/favorites/{milk}", headers=CSRF).status_code == 401  # без входа
    register(c)
    assert c.put(f"/api/me/favorites/{milk}").status_code == 403  # без CSRF
    r = c.put(f"/api/me/favorites/{kefir}", headers=CSRF)
    assert r.status_code == 200 and r.json()["favorites"] == [kefir]
    c.put(f"/api/me/favorites/{milk}", headers=CSRF)
    assert c.put("/api/me/favorites/999999", headers=CSRF).status_code == 404

    favs = {x["id"]: x["favorite"] for x in c.get("/api/me/favorites").json()["items"]}
    assert favs[milk]["available"] is True and favs[milk]["price_at_add"] == 600
    assert favs[kefir]["available"] is False
    assert set(c.get("/api/auth/me").json()["favorites"]) == {kefir, milk}

    # следующий сбор: кефир снова в наличии → одно уведомление, повторная проверка его не дублирует
    ingest(db, s["arbuz"], [offer("1", "Кефир Адал 1% 1 л", 520, brand="Адал"),
                            offer("2", "Молоко Адал 2,5% 1 л", 600, brand="Адал")])
    assert notify.after_scrape(db) == 1
    assert notify.after_scrape(db) == 0
    me = c.get("/api/auth/me").json()
    assert me["unread"] == 1
    n = c.get("/api/me/notifications").json()["items"]
    assert len(n) == 1 and n[0]["product_id"] == kefir and "Снова в продаже" in n[0]["title"] and "520" in n[0]["body"]
    c.post("/api/me/notifications/read", headers=CSRF)
    assert c.get("/api/auth/me").json()["unread"] == 0

    assert c.delete(f"/api/me/favorites/{kefir}", headers=CSRF).json()["favorites"] == [milk]


# ---------------------------------------------------------------------------- журнал действий и админка

def test_account_events_and_admin_users_tab(client, db):
    s = stores(db)
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 600, brand="Адал")])
    pid = pid_of(db, "1")
    c = client
    # без аккаунта действие уходит в анонимную статистику гостей (tests/test_guests.py), не в журнал аккаунтов
    assert c.post("/api/events", json={"kind": "view", "product_id": pid}, headers=CSRF).status_code == 204
    assert db.scalar(select(func.count()).select_from(UserEvent)) == 0

    register(c)
    for _ in range(3):  # повтор в течение 30 секунд не дублируется
        assert c.post("/api/events", json={"kind": "view", "product_id": pid}, headers=CSRF).status_code == 204
    c.post("/api/events", json={"kind": "store_click", "product_id": pid, "store": "arbuz"}, headers=CSRF)
    c.post("/api/events", json={"kind": "search", "query": "молоко"}, headers=CSRF)
    c.post("/api/events", json={"kind": "fav_add", "product_id": pid}, headers=CSRF)  # не принимается извне
    c.put(f"/api/me/favorites/{pid}", headers=CSRF)
    kinds = sorted(db.scalars(select(UserEvent.kind)))
    assert kinds == ["fav_add", "search", "store_click", "view"]

    assert c.get("/api/admin/users").status_code == 401
    c.post("/api/admin/login", json={"password": "test-admin-password"})
    lst = c.get("/api/admin/users").json()
    assert lst["totals"]["users"] == 1 and lst["items"][0]["favorites"] == 1
    assert lst["items"][0]["store_clicks_30d"] == 1
    assert lst["top_favorites"][0]["product_id"] == pid
    uid = lst["items"][0]["id"]
    d = c.get(f"/api/admin/users/{uid}").json()
    assert d["favorites"][0]["product_id"] == pid
    assert d["tracked"][0] == {**d["tracked"][0], "product_id": pid, "views": 1, "clicks": 1}
    assert d["searches"][0]["query"] == "молоко"
    assert {e["kind"] for e in d["events"]} == {"view", "store_click", "search", "fav_add"}
    assert c.get("/api/admin/users/999").status_code == 404


# ---------------------------------------------------------------------------- нечёткий поиск

@pytest.fixture()
def catalog(db):
    s = stores(db)
    ingest(db, s["arbuz"], [
        offer("1", "Молоко Простоквашино 2,5% 930 мл", 650, brand="Простоквашино"),
        offer("2", "Молоко Адал 2,5% 1 л", 600, brand="Адал"),
        offer("3", "Кефир Адал 1% 1 л", 520, brand="Адал"),
        offer("4", "Чипсы Lay's сметана и зелень 140 г", 990, brand="Lay's", cat="Снеки"),
        offer("5", "Шоколад Alpen Gold молочный 85 г", 450, brand="Alpen Gold", cat="Сладости"),
    ])
    return s


def test_fuzzy_search(client, catalog):
    c = client

    def q(text):
        return c.get("/api/products", params={"q": text}).json()

    exact = q("молоко")
    assert exact["total"] == 2 and exact["corrected"] is None  # точный запрос не исправляется
    layout = q("vjkjrj")  # «молоко» в английской раскладке
    assert layout["total"] == 2 and layout["corrected"] == "молоко"
    typo = q("малако")
    assert typo["total"] == 2 and typo["corrected"] == "молоко"
    assert q("кефер")["corrected"] == "кефир" and q("кефер")["total"] == 1
    assert q("шоколат")["items"][0]["name"].startswith("Шоколад")
    lays = q("лейс")  # русское написание латинского бренда
    assert lays["total"] == 1 and "Lay" in lays["items"][0]["name"]
    assert q("чипсы лейз")["total"] == 1
    assert q("абракадабра")["total"] == 0
    sug = c.get("/api/suggest", params={"q": "vjkjrj"}).json()
    assert sug["corrected"] == "молоко" and len(sug["items"]) == 2


def test_search_helpers():
    assert search.swap_layout("vjkjrj") == "молоко"
    assert search.swap_layout("дфны") == "lays"
    assert search.osa_distance("молоко", "молкоо", 2) == 1  # перестановка соседних букв
    assert search.osa_distance("abc", "xyz", 1) == 2  # больше предела — limit + 1


# ---------------------------------------------------------------------------- аналоги и замена бренда

def test_substitutes_and_analogues(client, db):
    s = stores(db)
    ingest(db, s["arbuz"], [
        offer("1", "Молоко Адал 2,5% 1 л", 600, brand="Адал"),
        offer("2", "Молоко Простоквашино 2,5% 1 л", 450, brand="Простоквашино"),
        offer("3", "Молоко Зеленая долина 3,2% 1 л", 400, brand="Зеленая долина"),
        offer("4", "Молочный продукт Деревенский 2,5% 1 л", 300, brand="Деревенский"),
        offer("5", "Молоко Lactel 2,5% 1 л", 590, brand="Lactel"),
        offer("6", "Молоко Адал 2,5% 0,5 л", 350, brand="Адал", available=False),
    ])
    adal, prosto = pid_of(db, "1"), pid_of(db, "2")
    imitation, fat32, small = pid_of(db, "4"), pid_of(db, "3"), pid_of(db, "6")
    d = client.get(f"/api/products/{adal}/similar").json()
    subs = {x["id"]: x["match"] for x in d["substitutes"]}
    assert prosto in subs and subs[prosto]["savings_abs"] == 150 and subs[prosto]["same_size"]
    assert imitation not in subs  # «молочный продукт» не замена молоку
    assert fat32 not in subs  # другая жирность
    assert pid_of(db, "5") not in subs  # экономия меньше 3%
    assert d["available"] is True and d["has_composition"] is False

    # товара нет в продаже — аналоги из тех, что продаются, тот же бренд выше
    d = client.get(f"/api/products/{small}/similar").json()
    assert d["available"] is False and d["substitutes"] == []
    an = [x["id"] for x in d["analogues"]]
    assert an and an[0] == adal and small not in an

    sub = client.get("/api/substitutes", params={"ids": f"{adal}:2,{prosto}"}).json()["items"]
    assert sub[str(adal)]["id"] == prosto and str(prosto) not in sub


def test_similarity_rules():
    f = similar.features
    a = f(1, "Сметана Адал 20% 400 г", "Адал", 400, "g", "400 г", 900, 2250, "кг", 1)
    b = f(2, "Сметана Простоквашино 20% 350 г", "Простоквашино", 350, "g", "350 г", 700, 2000, "кг", 1)
    c = f(3, "Сметанный продукт Деревенский 20% 400 г", "Деревенский", 400, "g", "400 г", 500, 1250, "кг", 1)
    score, reasons = similar.similarity(a, b)
    assert score >= 0.62 and "20%" in " ".join(reasons)
    assert similar.similarity(a, c)[0] < similar.similarity(a, b)[0]


# ---------------------------------------------------------------------------- архив акций

def shift(db, model, field, delta):
    for row in db.scalars(select(model)):
        if getattr(row, field) is not None:
            setattr(row, field, getattr(row, field) - delta)
    db.commit()


def test_promo_archive(client, db):
    s = stores(db)
    # время в базе — с точностью до секунды: сборы разносим по дням, как в жизни
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 500, old=600, brand="Адал")])
    shift(db, DiscountEpisode, "started_at", timedelta(days=10))
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 600, brand="Адал")])  # акция закончилась
    shift(db, DiscountEpisode, "ended_at", timedelta(days=7))
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 480, old=600, brand="Адал")])  # и началась снова
    pid = pid_of(db, "1")
    assert db.scalar(select(func.count()).select_from(DiscountEpisode)) == 2

    ar = client.get("/api/promos/archive").json()
    assert ar["total"] == 1
    it = ar["items"][0]
    assert it["product_id"] == pid and it["price"] == 500 and it["old_price"] == 600
    assert it["store"] == "arbuz" and it["promos_total"] == 2 and it["running_again"] is True
    assert client.get("/api/promos/archive", params={"store": "magnum"}).json()["total"] == 0
    assert client.get("/api/promos/archive", params={"q": "малако"}).json()["total"] == 1

    sm = client.get("/api/promos/summary", params={"days": 30}).json()
    arbuz = next(x for x in sm["stores"] if x["code"] == "arbuz")
    # первая акция шла уже при первом сборе — её начала мы не видели, «началась» только вторая
    assert arbuz["ended"] == 1 and arbuz["started"] == 1 and arbuz["active_now"] == 1
    assert arbuz["repeated_items"] == 1 and arbuz["repeat_share_pct"] == 100
    assert sm["top_repeated"][0]["product_id"] == pid and sm["top_repeated"][0]["promos"] == 2
    assert client.get("/api/promos/summary", params={"days": 12}).status_code == 400


# ---------------------------------------------------------------------------- индекс цен и подборки

def test_personal_inflation_index(client, db):
    s = stores(db)
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 500, brand="Адал"),
                            offer("2", "Кефир Адал 1% 1 л", 500, brand="Адал")])
    # первая цена — 10 дней назад
    for h in db.scalars(select(PriceHistory)):
        h.recorded_at = h.recorded_at - timedelta(days=10)
    for sp in db.scalars(select(StoreProduct)):
        sp.first_seen_at = sp.first_seen_at - timedelta(days=10)
    db.commit()
    ingest(db, s["arbuz"], [offer("1", "Молоко Адал 2,5% 1 л", 600, brand="Адал"),
                            offer("2", "Кефир Адал 1% 1 л", 500, brand="Адал")])
    ids = [pid_of(db, "1"), pid_of(db, "2")]
    d = inflation.personal_index(db, ids, 30)
    assert d["panel"] == 2 and d["cost_start"] == 1000 and d["cost_now"] == 1100
    assert d["change_pct"] == 10 and d["period_clipped"] is True
    assert d["points"][0]["value"] == 100 and d["points"][-1]["value"] == 110
    week = inflation.personal_index(db, ids, 7)  # 10 дней назад цена тоже была 500 — начало недели = 500
    assert week["change_pct"] == 10 and week["period_clipped"] is False

    register(client)
    for pid in ids:
        client.put(f"/api/me/favorites/{pid}", headers=CSRF)
    api = client.get("/api/me/inflation", params={"days": 30}).json()
    assert api["change_pct"] == 10 and {x["product_id"] for x in api["items"]} == set(ids)
    assert client.get("/api/me/inflation", params={"days": 14}).status_code == 400


def test_recommendations(client, db):
    s = stores(db)
    ingest(db, s["arbuz"], [
        offer("1", "Молоко Адал 2,5% 1 л", 600, brand="Адал"),
        offer("2", "Молоко Простоквашино 2,5% 1 л", 450, brand="Простоквашино"),
        offer("3", "Кефир Адал 1% 1 л", 400, old=520, brand="Адал"),
        offer("4", "Ряженка Адал 4% 0,5 л", 300, old=400, brand="Адал"),
    ])
    register(client)
    assert client.get("/api/me/recommendations").json() == {"sections": [], "has_signals": False}
    for ext in ("1", "3"):
        client.put(f"/api/me/favorites/{pid_of(db, ext)}", headers=CSRF)
    rec = client.get("/api/me/recommendations").json()
    sec = {x["key"]: x for x in rec["sections"]}
    assert rec["has_signals"] is True
    assert [x["id"] for x in sec["fav_discounts"]["items"]] == [pid_of(db, "3")]
    assert sec["cheaper_brand"]["items"][0]["id"] == pid_of(db, "2")
    assert "Вместо" in sec["cheaper_brand"]["items"][0]["rec"]["reason"]
    assert pid_of(db, "4") in [x["id"] for x in sec["category_deals"]["items"]]


# ---------------------------------------------------------------------------- состав товара (Arbuz)

def test_composition_is_stored(db):
    s = stores(db)
    ingest(db, s["arbuz"], [offer("1", "Сметана Адал 20% 400 г", 900, brand="Адал",
                                  ingredients="Сливки нормализованные, закваска",
                                  nutrition={"kcal": 206, "protein": 2.8, "fat": 20, "carbs": 3.2})])
    sp = db.scalar(select(StoreProduct))
    assert sp.ingredients.startswith("Сливки") and sp.fat == 20 and sp.kcal == 206
    ingest(db, s["arbuz"], [offer("1", "Сметана Адал 20% 400 г", 900, brand="Адал")])
    db.refresh(sp)
    assert sp.ingredients is None and sp.fat is None  # магазин убрал состав — убираем и мы


def test_money_format_matches_site():
    from app.services import recommend

    assert recommend._money(121.22) == "121,22 ₸" and recommend._money(1234.5) == "1 234,5 ₸"
    assert notify._money(1500) == "1 500 ₸"


def test_password_rules():
    assert users.password_problem("1234567") and users.password_problem("12345678") is None
    assert users.normalize_email(" Buyer@Example.TEST ") == "buyer@example.test"
    assert users.normalize_email("no-at-sign") is None
    h = users.hash_password(PASSWORD)
    assert users.verify_password(PASSWORD, h) and not users.verify_password("other-pass", h)
