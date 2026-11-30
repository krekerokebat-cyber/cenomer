"""Сквозная проверка на временной базе: накопление истории, сопоставление, публичное API и админ-панель.

Записи ниже — тестовые данные для временной базы pytest, на сайт они не попадают.
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import DiscountEpisode, MatchSuggestion, PriceHistory, Product, Store, StoreProduct
from app.normalize import parse_size
from app.scrapers.base import ScrapedOffer, discount_from_prices
from app.services import products as product_service
from app.services.ingest import ingest_offers
from app.services.matching import run_matching

CSRF = {"X-Requested-With": "pricekz"}


def offer(ext, name, price, old=None, barcode=None, brand=None, cat="Бакалея", available=True):
    return ScrapedOffer(external_id=ext, name=name, price=price, old_price=old,
                        discount_pct=discount_from_prices(price, old), barcode=barcode, brand=brand,
                        category_raw=cat, size=parse_size(name), is_available=available,
                        url=f"https://example.test/{ext}")


def stores(db):
    return {s.code: s for s in db.scalars(select(Store))}


def ingest(db, store, offers, complete=True):
    st = ingest_offers(db, store, None, offers, complete)
    run_matching(db)
    product_service.recompute(db, None)
    db.commit()
    return st


def flour(store_code, price, old=None):
    if store_code == "magnum":
        return offer("ean:4870091002544", "МУКА «СУЛТАН» 2КГ", price, old, "4870091002544", "СУЛТАН")
    return offer("1001", "Мука Султан высший сорт, 2 кг", price, old, "4870091002544", "Султан")


def test_history_matching_and_disappearance(db):
    s = stores(db)
    ingest(db, s["magnum"], [flour("magnum", 599, 1039)])
    ingest(db, s["arbuz"], [flour("arbuz", 1095), offer("1002", "Рис Мистраль 900 г", 800, brand="Мистраль")])

    sp_m = db.scalar(select(StoreProduct).where(StoreProduct.store_id == s["magnum"].id))
    sp_a = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "1001"))
    assert sp_m.product_id == sp_a.product_id  # сопоставлены по штрихкоду
    p = db.get(Product, sp_m.product_id)
    assert p.has_comparison and p.best_store_id == s["magnum"].id
    assert p.savings_abs == 496 and p.best_price == 599
    assert db.scalar(select(func.count()).select_from(DiscountEpisode)) == 1

    # Повторный сбор без изменений — новых точек истории нет
    ingest(db, s["arbuz"], [flour("arbuz", 1095), offer("1002", "Рис Мистраль 900 г", 800, brand="Мистраль")])
    assert db.scalar(select(func.count()).select_from(PriceHistory).where(PriceHistory.store_product_id == sp_a.id)) == 1

    # Изменение цены фиксируется событием истории
    st = ingest(db, s["arbuz"], [flour("arbuz", 999), offer("1002", "Рис Мистраль 900 г", 800, brand="Мистраль")])
    assert st.price_changes == 1
    events = [h.event for h in db.scalars(select(PriceHistory).where(PriceHistory.store_product_id == sp_a.id)
                                          .order_by(PriceHistory.id))]
    assert events == ["initial", "price"]

    # Исчезновение — только после двух полных сборов без товара
    ingest(db, s["arbuz"], [flour("arbuz", 999)])
    rice = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "1002"))
    assert rice.is_active and rice.missing_runs == 1
    ingest(db, s["arbuz"], [flour("arbuz", 999)])
    db.refresh(rice)
    assert not rice.is_active and rice.disappeared_at is not None

    # Неполный сбор не помечает товары исчезнувшими
    ingest(db, s["magnum"], [], complete=False)
    db.refresh(sp_m)
    assert sp_m.is_active


def test_public_api(db):
    s = stores(db)
    ingest(db, s["magnum"], [flour("magnum", 599, 1039)])
    ingest(db, s["arbuz"], [flour("arbuz", 1095)])
    pid = db.scalar(select(StoreProduct.product_id).where(StoreProduct.external_id == "1001"))
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        assert c.get("/api/health").json()["status"] == "ok"
        meta = c.get("/api/meta").json()
        assert meta["totals"]["comparable"] == 1
        res = c.get("/api/products", params={"q": "мука султан"}).json()
        assert res["total"] == 1 and res["items"][0]["id"] == pid
        assert c.get("/api/products", params={"q": "muka sultan"}).json()["total"] == 1  # латиницей
        detail = c.get(f"/api/products/{pid}").json()
        assert len(detail["offers"]) == 2 and detail["savings_abs"] == 496
        hist = c.get(f"/api/products/{pid}/history", params={"days": 30}).json()
        assert {x["store"] for x in hist["series"]} == {"magnum", "arbuz"}
        deals = c.get("/api/deals", params={"kind": "cheaper_elsewhere"}).json()
        assert deals["items"][0]["id"] == pid
        assert c.get("/api/products/999999").status_code == 404


@pytest.fixture()
def admin_client(db):
    from app.main import app

    with TestClient(app) as c:
        yield c


def test_admin_requires_login_and_csrf(admin_client):
    c = admin_client
    assert c.get("/api/admin/dashboard").status_code == 401
    assert c.post("/api/admin/login", json={"password": "wrong"}).status_code == 401
    assert c.post("/api/admin/login", json={"password": "test-admin-password"}).status_code == 200
    assert c.get("/api/admin/dashboard").status_code == 200
    # без заголовка CSRF изменения запрещены
    assert c.patch("/api/admin/stores/magnum", json={"interval_minutes": 60}).status_code == 403
    assert c.patch("/api/admin/stores/magnum", json={"interval_minutes": 5}, headers=CSRF).status_code == 400
    r = c.patch("/api/admin/stores/magnum", json={"interval_minutes": 60}, headers=CSRF)
    assert r.status_code == 200 and r.json()["interval_minutes"] == 60
    assert c.post("/api/admin/stores/magnum/run", headers=CSRF).json()["status"] == "queued"
    assert c.post("/api/admin/stores/magnum/run", headers=CSRF).status_code == 409  # уже в очереди
    c.post("/api/admin/logout", headers=CSRF)
    assert c.get("/api/admin/dashboard").status_code == 401


def test_admin_unlink_link_and_suggestions(db, admin_client):
    s = stores(db)
    ingest(db, s["magnum"], [flour("magnum", 599, 1039)])
    ingest(db, s["arbuz"], [flour("arbuz", 1095)])
    sp_m = db.scalar(select(StoreProduct).where(StoreProduct.store_id == s["magnum"].id))
    sp_a = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "1001"))
    c = admin_client
    c.post("/api/admin/login", json={"password": "test-admin-password"})

    # Разъединить: предложение Arbuz получает свою карточку и больше не объединяется автоматически
    r = c.post("/api/admin/match/unlink", json={"offer_id": sp_a.id}, headers=CSRF)
    assert r.status_code == 200
    db.expire_all()
    assert db.get(StoreProduct, sp_a.id).product_id != db.get(StoreProduct, sp_m.id).product_id
    run_matching(db)
    db.commit()
    db.expire_all()
    assert db.get(StoreProduct, sp_a.id).product_id != db.get(StoreProduct, sp_m.id).product_id

    # Объединить вручную обратно
    target = db.get(StoreProduct, sp_m.id).product_id
    assert c.post("/api/admin/match/link", json={"offer_id": sp_a.id, "product_id": target}, headers=CSRF).status_code == 200
    db.expire_all()
    assert db.get(StoreProduct, sp_a.id).product_id == target

    # Предложение на проверку: принять и отклонить
    ingest(db, s["magnum"], [flour("magnum", 599, 1039),
                             offer("code:1", "ЧИПСЫ «LAYS» В АССОРТИМЕНТЕ 70 Г", 445, brand="LAYS", cat="Снеки")])
    ingest(db, s["arbuz"], [flour("arbuz", 1095), offer("2001", "Чипсы Lays шашлык, 70 г", 689, brand="Lays", cat="Снеки"),
                            offer("2002", "Чипсы Lays сыр, 70 г", 689, brand="Lays", cat="Снеки")])
    sugg = c.get("/api/admin/match/suggestions").json()
    assert sugg["total"] >= 2
    first, second = sugg["items"][0], sugg["items"][1]
    assert c.post(f"/api/admin/match/suggestions/{first['id']}/accept", headers=CSRF).status_code == 200
    db.expire_all()
    assert db.get(StoreProduct, first["a"]["id"]).product_id == db.get(StoreProduct, first["b"]["id"]).product_id
    if db.get(MatchSuggestion, second["id"]) is not None:
        assert c.post(f"/api/admin/match/suggestions/{second['id']}/reject", headers=CSRF).status_code == 200


def test_client_ip_ignores_spoofed_forwarded_for():
    from starlette.requests import Request

    from app.api.auth import client_ip

    def req(peer, xff):
        headers = [(b"x-forwarded-for", xff.encode())] if xff else []
        return Request({"type": "http", "headers": headers, "client": (peer, 1234)})

    assert client_ip(req("203.0.113.5", "1.2.3.4")) == "203.0.113.5"  # внешний клиент подделал заголовок
    assert client_ip(req("172.18.0.3", "1.2.3.4, 198.51.100.7")) == "198.51.100.7"  # через свой nginx
