"""Гости без аккаунта: анонимный учёт действий и раздел «Пользователи» в админке
(вкладки «Вместе», «Зарегистрированные», «Гости»).

Все записи — тестовые данные временной базы pytest, на сайт они не попадают.
"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import GuestEvent, Store, StoreProduct, UserEvent, Visitor
from app.normalize import parse_size
from app.scrapers.base import ScrapedOffer, discount_from_prices
from app.services import promos, search, similar, users, visitors
from app.services import products as product_service
from app.services.ingest import ingest_offers
from app.services.matching import run_matching
from app.timeutil import utcnow

CSRF = {"X-Requested-With": "pricekz"}
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"


def offer(ext, name, price):
    return ScrapedOffer(external_id=ext, name=name, price=price, old_price=None,
                        discount_pct=discount_from_prices(price, None), brand=None, category_raw="Молочные продукты",
                        size=parse_size(name), is_available=True, url=f"https://example.test/{ext}")


@pytest.fixture()
def products(db):
    store = db.scalar(select(Store).where(Store.code == "arbuz"))
    ingest_offers(db, store, None, [offer("1", "Молоко Адал 2,5% 1 л", 600), offer("2", "Кефир Адал 2,5% 1 л", 650)],
                  True)
    run_matching(db)
    product_service.recompute(db, None)
    db.commit()
    search.reset()
    similar.clear_cache()
    promos.clear_cache()
    return [db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == e)) for e in ("1", "2")]


@pytest.fixture()
def make_client(db):
    from app.api import account
    from app.main import app

    account._reg.clear()
    account._fails.clear()
    visitors.reset_limits()
    opened = []

    def make(**headers):
        c = TestClient(app, headers=headers)
        c.__enter__()
        opened.append(c)
        return c

    yield make
    for c in opened:
        c.__exit__(None, None, None)


def ev(c, kind, **data):
    return c.post("/api/events", json={"kind": kind, **data}, headers=CSRF)


def count(db, model):
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model))


def test_guest_actions_recorded_anonymously(make_client, db, products):
    milk, kefir = products
    c = make_client()
    r = ev(c, "visit")
    assert r.status_code == 204
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("ck_vid=") and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert ev(c, "visit").status_code == 204          # второй заход в течение получаса — тот же заход
    for _ in range(3):
        ev(c, "view", product_id=milk)                 # повтор за 30 секунд не дублируется
    ev(c, "store_click", product_id=milk, store="arbuz")
    ev(c, "search", query="  Молоко ")
    ev(c, "basket_add", product_id=kefir)
    ev(c, "fav_add", product_id=milk)                  # избранное — только с аккаунтом
    ev(c, "view", product_id=999999)                   # несуществующий товар
    ev(c, "search", query="   ")                       # пустой поиск
    assert "set-cookie" not in ev(c, "view", product_id=kefir).headers  # номер уже выдан

    assert count(db, Visitor) == 1 and count(db, UserEvent) == 0
    rows = db.execute(select(GuestEvent.kind, GuestEvent.product_id, GuestEvent.query).order_by(GuestEvent.id)).all()
    assert rows == [("visit", None, None), ("view", milk, None), ("store_click", milk, None),
                    ("search", None, "Молоко"), ("basket_add", kefir, None), ("view", kefir, None)]
    v = db.scalar(select(Visitor))
    assert v.device == "desktop" and len(v.token_hash) == 64 and v.token_hash not in cookie

    phone = make_client(**{"User-Agent": IPHONE})
    ev(phone, "visit")
    assert db.scalar(select(Visitor.device).order_by(Visitor.id.desc()).limit(1)) == "mobile"


def test_guest_privacy_and_protection(make_client, db, products, monkeypatch):
    milk, _ = products
    assert make_client().post("/api/events", json={"kind": "visit"}).status_code == 403  # без CSRF-заголовка
    for headers in ({"DNT": "1"}, {"Sec-GPC": "1"}, {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"},
                    {"User-Agent": "python-requests/2.31"}):
        r = ev(make_client(**headers), "view", product_id=milk)
        assert r.status_code == 204 and "set-cookie" not in r.headers
    assert count(db, Visitor) == 0 and count(db, GuestEvent) == 0

    # новых гостей с одного IP не больше NEW_PER_HOUR в час, действий — не больше EVENTS_PER_MINUTE
    monkeypatch.setattr(visitors, "NEW_PER_HOUR", 2)
    for _ in range(4):
        ev(make_client(), "visit")
    assert count(db, Visitor) == 2
    monkeypatch.setattr(visitors, "EVENTS_PER_MINUTE", 3)
    visitors.reset_limits()
    c = make_client()
    for q in ("а", "б", "в", "г", "д"):
        ev(c, "search", query=q)
    assert db.scalar(select(func.count()).select_from(GuestEvent).where(GuestEvent.kind == "search")) == 3


def test_account_and_guest_are_kept_apart(make_client, db, products):
    milk, kefir = products
    c = make_client()
    ev(c, "view", product_id=milk)                     # гость
    c.post("/api/auth/register", json={"email": "guest-then-user@example.test", "password": "correct horse battery"},
           headers=CSRF)
    ev(c, "visit")
    ev(c, "basket_add", product_id=kefir)              # уже с аккаунтом — в журнал аккаунта
    assert sorted(db.scalars(select(UserEvent.kind))) == ["basket_add", "visit"]
    assert count(db, GuestEvent) == 1
    c.post("/api/auth/logout", headers=CSRF)
    ev(c, "store_click", product_id=kefir, store="arbuz")  # снова гость — тот же номер браузера
    assert count(db, Visitor) == 1 and count(db, GuestEvent) == 2


def test_admin_users_section(make_client, db, products):
    milk, kefir = products
    g1 = make_client(**{"User-Agent": IPHONE})
    ev(g1, "visit")
    ev(g1, "view", product_id=milk)
    ev(g1, "search", query="Молоко")
    g2 = make_client()
    ev(g2, "visit")
    ev(g2, "store_click", product_id=milk, store="arbuz")
    u = make_client()
    u.post("/api/auth/register", json={"email": "buyer@example.test", "password": "correct horse battery"},
           headers=CSRF)
    ev(u, "visit")
    ev(u, "view", product_id=milk)
    ev(u, "view", product_id=kefir)
    ev(u, "search", query="молоко")

    admin = make_client()
    assert admin.get("/api/admin/guests").status_code == 401
    assert admin.get("/api/admin/audience").status_code == 401
    admin.post("/api/admin/login", json={"password": "test-admin-password"})

    a = admin.get("/api/admin/audience?days=7").json()
    m = a["metrics"]
    assert m["people"] == {"guests": 2, "users": 1}
    assert m["visit"] == {"guests": 2, "users": 1}
    assert m["view"] == {"guests": 1, "users": 2} and m["store_click"] == {"guests": 1, "users": 0}
    assert a["new"] == {"guests": 2, "users": 1}
    assert len(a["by_day"]) == 7 and a["by_day"][-1] == {**a["by_day"][-1], "guests": 2, "users": 1}
    assert sum(d["guests"] + d["users"] for d in a["by_day"][:-1]) == 0
    top = a["top_products"][0]
    assert top["product_id"] == milk and top["name"].startswith("Молоко")
    assert top["guests"] == {"views": 1, "clicks": 1, "basket": 0} and top["users"]["views"] == 1
    assert a["top_searches"] == [{"query": "молоко", "guests": 1, "users": 1}]  # регистр объединён
    assert a["guest_devices"] == {"mobile": 1, "tablet": 0, "desktop": 1}
    assert admin.get("/api/admin/audience?days=5").status_code == 400

    lst = admin.get("/api/admin/guests").json()
    assert lst["total"] == 2 and lst["totals"]["active_30d"] == 2 and lst["totals"]["new_30d"] == 2
    assert lst["totals"]["devices_30d"]["mobile"] == 1
    phone = admin.get("/api/admin/guests?device=mobile").json()["items"]
    assert len(phone) == 1 and phone[0]["view_30d"] == 1 and phone[0]["search_30d"] == 1
    assert admin.get("/api/admin/guests?device=watch").status_code == 422
    d = admin.get(f"/api/admin/guests/{phone[0]['id']}").json()
    assert d["guest"]["device"] == "mobile" and d["counts"] == {"visit": 1, "view": 1, "search": 1}
    assert d["tracked"][0]["product_id"] == milk and d["searches"][0]["query"] == "Молоко"
    assert [e["label"] for e in d["events"]][-1] == "Заход на сайт"
    assert admin.get("/api/admin/guests/999").status_code == 404

    reg = admin.get("/api/admin/users").json()["items"][0]
    assert reg["visits_30d"] == 1 and reg["events_30d"] == 3  # заходы считаются отдельно от действий
    ud = admin.get(f"/api/admin/users/{reg['id']}").json()
    assert ud["counts"]["visit"] == 1 and {t["product_id"] for t in ud["tracked"]} == {milk, kefir}


def test_old_guest_data_is_pruned(db, products):
    milk, _ = products
    now = utcnow()
    old, _ = visitors.create(db, "testclient", now=now - timedelta(days=400))
    fresh, _ = visitors.create(db, "testclient", now=now)
    visitors.log_guest_event(db, old, "view", product_id=milk, now=now - timedelta(days=400))
    visitors.log_guest_event(db, fresh, "view", product_id=milk, now=now - timedelta(days=400))
    visitors.log_guest_event(db, fresh, "visit", now=now)
    db.commit()
    assert users.prune_events(db, now) == 2
    db.commit()
    assert [v.id for v in db.scalars(select(Visitor))] == [fresh.id]
    assert list(db.scalars(select(GuestEvent.kind))) == ["visit"]


def test_click_counters_are_permanent(make_client, db, products):
    milk, kefir = products
    g = make_client()
    for _ in range(3):
        ev(g, "view", product_id=milk)                          # повтор за 30 секунд — один клик
    ev(g, "store_click", product_id=milk, store="arbuz")
    ev(g, "store_click", product_id=milk, store="magnum")       # другой магазин — отдельный переход
    ev(g, "store_click", product_id=milk, store="arbuz")        # повтор того же — не считается
    ev(g, "basket_add", product_id=kefir)                       # корзина — не клик
    u = make_client()
    u.post("/api/auth/register", json={"email": "clicker@example.test", "password": "correct horse battery"},
           headers=CSRF)
    ev(u, "view", product_id=milk)
    ev(u, "view", product_id=kefir)
    ev(make_client(DNT="1"), "view", product_id=kefir)          # «не отслеживать» — не учитывается

    # журнал действий старше года удаляется, а счётчики остаются
    users.prune_events(db, utcnow() + timedelta(days=400))
    db.commit()
    assert count(db, GuestEvent) == 0 and count(db, UserEvent) == 0

    admin = make_client()
    assert admin.get("/api/admin/clicks").status_code == 401
    admin.post("/api/admin/login", json={"password": "test-admin-password"})
    res = admin.get("/api/admin/clicks?only=clicked").json()
    assert res["total"] == 2 and res["totals"]["card_clicks"] == 3 and res["totals"]["store_clicks"] == 2
    top = res["items"][0]
    assert top["id"] == milk and top["card_clicks"] == 2 and top["store_clicks"] == 2
    assert {s["store"]: s["clicks"] for s in top["stores"]} == {"arbuz": 1, "magnum": 1}
    assert {s["store"]: s["clicks"] for s in res["stores"]} == {"arbuz": 1, "magnum": 1}
    k = admin.get("/api/admin/clicks?q=кефир&sort=store").json()["items"]
    assert [(p["id"], p["card_clicks"], p["store_clicks"]) for p in k] == [(kefir, 1, 0)]
    assert admin.get("/api/admin/clicks?segment=tech&only=clicked").json()["total"] == 0


def test_click_counters_backfill_from_journal(db, products):
    from app.models import AppSetting, ProductStat, ProductStoreClick
    from app.services import clicks

    milk, kefir = products
    db.delete(db.get(AppSetting, clicks.BACKFILL_KEY))
    now = utcnow()
    v, _ = visitors.create(db, "testclient", now=now)
    arbuz = db.scalar(select(Store.id).where(Store.code == "arbuz"))
    visitors.log_guest_event(db, v, "view", product_id=milk, now=now - timedelta(days=3))
    visitors.log_guest_event(db, v, "view", product_id=milk, now=now - timedelta(days=1))
    visitors.log_guest_event(db, v, "store_click", product_id=milk, store_id=arbuz, now=now)
    visitors.log_guest_event(db, v, "search", query="кефир", now=now)
    db.commit()
    assert clicks.backfill_once(db) == 1
    assert clicks.backfill_once(db) == 0                          # повторно не выполняется
    db.commit()
    st = db.get(ProductStat, milk)
    assert (st.card_clicks, st.store_clicks) == (2, 1) and st.name.startswith("Молоко")
    assert db.get(ProductStoreClick, (milk, "arbuz")).clicks == 1
    assert db.get(ProductStat, kefir) is None


def test_device_detection():
    assert visitors.device_of(IPHONE) == "mobile"
    assert visitors.device_of("Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile Safari/537.36") == "mobile"
    assert visitors.device_of("Mozilla/5.0 (Linux; Android 13; SM-X200) Safari/537.36") == "tablet"
    assert visitors.device_of("Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)") == "tablet"
    assert visitors.device_of("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0") == "desktop"
