"""Бессрочные счётчики по товарам: клики по товару на сайте и переходы на сайт магазина.

Раздел «Клики и переходы» в админ-панели. Счётчик растёт вместе с записью в журнал действий
(api/account.py::event) и подчиняется тем же правилам: повтор того же действия в течение 30 секунд
не считается, боты и браузеры с «не отслеживать» не учитываются. Журнал удаляется через год,
счётчики — никогда (models.ProductStat, models.ProductStoreClick).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import AppSetting, GuestEvent, Product, ProductStat, ProductStoreClick, Store, UserEvent
from ..timeutil import iso, utcnow

BACKFILL_KEY = "clicks_backfilled_at"


def _upsert(session: Session, model, key: dict, inc: dict, values: dict, on_insert: dict | None = None) -> None:
    """Прибавить к счётчикам строки; если строки ещё нет — создать. Без диалект-зависимого UPSERT:
    UPDATE, затем INSERT в точке сохранения; при гонке двух запросов — повторный UPDATE."""
    cond = [getattr(model, k) == v for k, v in key.items()]
    upd = {k: getattr(model, k) + n for k, n in inc.items()} | values
    stmt = update(model).where(*cond).values(**upd).execution_options(synchronize_session=False)
    if session.execute(stmt).rowcount:
        return
    try:
        with session.begin_nested():
            session.add(model(**key, **inc, **values, **(on_insert or {})))
    except IntegrityError:
        session.execute(stmt)


def bump(session: Session, kind: str, product: Product, store_code: str | None = None,
         now: datetime | None = None) -> None:
    """kind: view — открыли карточку товара; store_click — перешли на сайт магазина."""
    now = now or utcnow()
    key = {"product_id": product.id}
    if kind == "view":
        _upsert(session, ProductStat, key, {"card_clicks": 1}, {"last_card_at": now, "name": product.name},
                {"first_at": now})
    elif kind == "store_click":
        _upsert(session, ProductStat, key, {"store_clicks": 1}, {"last_store_at": now, "name": product.name},
                {"first_at": now})
        if store_code:
            _upsert(session, ProductStoreClick, key | {"store_code": store_code}, {"clicks": 1}, {"last_at": now})


def backfill_once(session: Session) -> int:
    """Один раз переносит в счётчики то, что уже накоплено в журнале действий (за последний год),
    чтобы раздел не начинался с нуля. Повторно не выполняется (отметка в app_settings)."""
    if session.get(AppSetting, BACKFILL_KEY) is not None:
        return 0
    now = utcnow()
    codes = dict(session.execute(select(Store.id, Store.code)).all())
    stats: dict[int, dict] = {}
    per_store: dict[tuple[int, str], dict] = {}
    for model in (UserEvent, GuestEvent):
        rows = session.execute(
            select(model.product_id, model.kind, model.store_id, func.count(), func.min(model.created_at),
                   func.max(model.created_at))
            .where(model.product_id.is_not(None), model.kind.in_(("view", "store_click")))
            .group_by(model.product_id, model.kind, model.store_id))
        for pid, kind, sid, n, first, last in rows:
            st = stats.setdefault(pid, {"card_clicks": 0, "store_clicks": 0, "first_at": first,
                                        "last_card_at": None, "last_store_at": None})
            st["first_at"] = min(st["first_at"], first)
            if kind == "view":
                st["card_clicks"] += n
                st["last_card_at"] = max(filter(None, (st["last_card_at"], last)))
            else:
                st["store_clicks"] += n
                st["last_store_at"] = max(filter(None, (st["last_store_at"], last)))
                code = codes.get(sid)
                if code:
                    ps = per_store.setdefault((pid, code), {"clicks": 0, "last_at": last})
                    ps["clicks"] += n
                    ps["last_at"] = max(ps["last_at"], last)
    names = dict(session.execute(select(Product.id, Product.name).where(Product.id.in_(stats))).all()) if stats else {}
    have = set(session.scalars(select(ProductStat.product_id)))
    for pid, st in stats.items():
        if pid not in have:
            session.add(ProductStat(product_id=pid, name=names.get(pid), **st))
    have_ps = set(session.execute(select(ProductStoreClick.product_id, ProductStoreClick.store_code)).all())
    for (pid, code), ps in per_store.items():
        if (pid, code) not in have_ps:
            session.add(ProductStoreClick(product_id=pid, store_code=code, **ps))
    session.add(AppSetting(key=BACKFILL_KEY, value=iso(now)))
    session.flush()
    return len(stats)
