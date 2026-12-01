"""Уведомления «снова в продаже» для товаров из избранного.

После каждого сбора (services/runner.py → postprocess) наличие каждого товара из избранного
сравнивается с тем, что было при прошлой проверке (Favorite.was_available). Если товара не было
ни в одном магазине, а теперь он продаётся, пользователь получает уведомление на сайте.
Проверка читает только избранное — это несколько сотен строк, а не весь каталог.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Favorite, Notification, Product, Store
from ..timeutil import utcnow
from .users import in_stock_condition, prune_events


def _money(v: float | None) -> str:
    if v is None:
        return ""
    s = f"{v:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")
    return f"{s} ₸"


def check_restocks(session: Session) -> int:
    """Создаёт уведомления по товарам, которые снова появились в продаже. Возвращает их число."""
    now = utcnow()
    avail = in_stock_condition()
    rows = session.execute(
        select(Favorite, Product.name, Product.best_price, Product.best_store_id, Product.is_active, avail.label("ok"))
        .join(Product, Product.id == Favorite.product_id)).all()
    if not rows:
        return 0
    stores = {s.id: s.name for s in session.scalars(select(Store))}
    created = 0
    for fav, name, price, store_id, active, ok in rows:
        now_ok = bool(active and ok)
        if now_ok == fav.was_available:
            continue
        fav.was_available = now_ok
        if not now_ok:
            continue
        where = f" в {stores[store_id]}" if store_id in stores else ""
        session.add(Notification(
            user_id=fav.user_id, product_id=fav.product_id, kind="restock", created_at=now,
            title=f"Снова в продаже: {name}"[:300],
            body=f"Товар из избранного снова есть в каталоге{where}" + (f" — {_money(price)}" if price else "") + "."))
        created += 1
    return created


def after_scrape(session: Session) -> int:
    """Шаг после сбора: уведомления о наличии и чистка старого журнала действий."""
    n = check_restocks(session)
    prune_events(session)
    session.commit()
    return n
