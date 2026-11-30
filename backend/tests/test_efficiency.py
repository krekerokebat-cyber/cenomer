"""Повторный сбор должен быть дешёвым для удалённой базы (бесплатные тарифы с лимитом трафика):
без чтения товаров по одному, без чтения описательных полей и без полного пересчёта каталога.

Записи ниже — тестовые данные для временной базы pytest.
"""
from sqlalchemy import event, select

from app.db import engine
from app.models import AppSetting, Product, Store, StoreProduct
from app.normalize import parse_size
from app.scrapers.base import ScrapedOffer, discount_from_prices
from app.services.ingest import ingest_offers
from app.services.runner import postprocess


def offer(ext, name, price, old=None, brand="Тестбренд"):
    return ScrapedOffer(external_id=ext, name=name, price=price, old_price=old,
                        discount_pct=discount_from_prices(price, old), brand=brand, category_raw="Бакалея",
                        size=parse_size(name), is_available=True, url=f"https://example.test/{ext}",
                        image_url=f"https://example.test/img/{ext}.jpg")


def _catalog(n=150):
    return [offer(str(5000 + i), f"Тестовый товар номер {i} 500 г", 100 + i) for i in range(n)]


def test_repeat_run_reads_little_and_recomputes_only_changes(db):
    arbuz = db.scalar(select(Store).where(Store.code == "arbuz"))
    first = ingest_offers(db, arbuz, None, _catalog(), True)
    db.commit()
    assert first.new == 150 and first.match_dirty
    postprocess(db, first)
    db.expire_all()

    statements: list[str] = []

    def _record(_conn, _cursor, statement, _params, _context, _executemany):
        statements.append(" ".join(statement.split()))

    changed = _catalog()
    changed[0] = offer("5000", "Тестовый товар номер 0 500 г", 55)  # цена изменилась у одного товара
    event.listen(engine, "before_cursor_execute", _record)
    try:
        second = ingest_offers(db, arbuz, None, changed, True)
        db.commit()
        mstats = postprocess(db, second)
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert second.price_changes == 1 and second.content_changed == 0
    assert not second.match_dirty and mstats is None  # состав не менялся — сопоставление не нужно
    sp = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "5000"))
    assert second.affected_product_ids == {sp.product_id}

    selects = [s for s in statements if s.upper().startswith("SELECT")]
    assert len(selects) < 15, f"слишком много SELECT (вероятно, чтение по одной записи): {len(selects)}"
    ingest_select = next(s for s in selects if "store_products.content_hash" in s)
    for heavy in ("store_products.image_url", "store_products.url", "store_products.category_raw",
                  "store_products.name"):
        assert heavy not in ingest_select
    assert not any(s.startswith("SELECT products.") and "WHERE" not in s for s in selects), \
        "карточки не должны читаться целиком"

    # Цена пересчитана у изменённой карточки, время проверки обновлено у всех
    p = db.get(Product, sp.product_id)
    assert p.best_price == 55
    checked = {x.last_checked_at for x in db.scalars(select(Product).where(Product.is_active.is_(True)))}
    assert len(checked) == 1


def test_description_change_triggers_rematch(db):
    arbuz = db.scalar(select(Store).where(Store.code == "arbuz"))
    st = ingest_offers(db, arbuz, None, _catalog(5), True)
    db.commit()
    postprocess(db, st)
    renamed = _catalog(5)
    renamed[2] = offer("5002", "Тестовый товар номер 2 новое название 500 г", 102)
    st2 = ingest_offers(db, arbuz, None, renamed, True)
    db.commit()
    assert st2.content_changed == 1 and st2.match_dirty
    postprocess(db, st2)
    sp = db.scalar(select(StoreProduct).where(StoreProduct.external_id == "5002"))
    assert "новое название" in sp.name
    assert "новое название" in db.get(Product, sp.product_id).name.lower()


def test_run_once_without_due_stores_exits(db):
    from app.worker import run_once

    for st in db.scalars(select(Store)):
        st.is_enabled = False  # без обращений к настоящим сайтам
    db.commit()
    assert run_once(max_minutes=1) == 0
    db.expire_all()
    assert db.get(AppSetting, "worker_heartbeat").value
