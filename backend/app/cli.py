"""Командная строка.

python -m app.cli init              — создать таблицы и справочники
python -m app.cli run magnum        — выполнить сбор сейчас (синхронно)
python -m app.cli rematch           — пересопоставить все товары
python -m app.cli recategorize      — пересчитать единые категории
python -m app.cli stats             — краткая статистика базы
"""
from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy import func, select

from .config import settings
from .db import init_db, session_scope
from .models import PriceHistory, Product, ScrapeRun, Store, StoreProduct


def cmd_run(code: str) -> int:
    from .services.runner import enqueue_run, execute_run

    with session_scope() as s:
        store = s.scalar(select(Store).where(Store.code == code))
        if store is None:
            print(f"Магазин {code} не найден")
            return 1
        sid = store.id
    run_id = enqueue_run(sid, "manual")
    if run_id is None:
        with session_scope() as s:
            run = s.scalar(select(ScrapeRun).where(ScrapeRun.store_id == sid, ScrapeRun.status == "queued"))
            if run is None:
                print("Сбор уже выполняется")
                return 1
            run_id = run.id
    status = execute_run(run_id)
    print(f"Результат: {status}")
    return 0 if status in ("success", "partial") else 2


def cmd_rematch() -> int:
    from .services import products as product_service
    from .services.matching import run_matching

    with session_scope() as s:
        st = run_matching(s)
        product_service.recompute(s, None)
    print(st)
    return 0


def cmd_recategorize() -> int:
    """Пересчитать единые категории по сохранённым категориям магазинов (после правки правил)."""
    from .categories import OTHER_SLUG, category_ids_by_slug, map_category_slug
    from .services import products as product_service

    changed = 0
    with session_scope() as s:
        ids = category_ids_by_slug(s)
        kinds = {st.id: st.kind or "grocery" for st in s.scalars(select(Store))}
        for sp in s.scalars(select(StoreProduct)):
            seg = kinds.get(sp.store_id, "grocery")
            new_id = ids.get(map_category_slug(sp.category_raw, seg)) or ids.get(OTHER_SLUG.get(seg, "other"))
            if sp.category_id != new_id:
                sp.category_id = new_id
                changed += 1
        s.flush()
        product_service.recompute(s, None)
    print(f"Категорий изменено у предложений: {changed}")
    return 0


def cmd_stats() -> int:
    with session_scope() as s:
        for store in s.scalars(select(Store)):
            total = s.scalar(select(func.count()).select_from(StoreProduct).where(StoreProduct.store_id == store.id))
            active = s.scalar(select(func.count()).select_from(StoreProduct).where(
                StoreProduct.store_id == store.id, StoreProduct.is_active.is_(True)))
            print(f"{store.name}: предложений {total}, активных {active}, статус {store.last_status}, "
                  f"успех {store.last_success_at}")
        print("Карточек:", s.scalar(select(func.count()).select_from(Product).where(Product.is_active.is_(True))))
        print("Сравнимых (2+ магазина):", s.scalar(select(func.count()).select_from(Product).where(
            Product.has_comparison.is_(True))))
        print("Точек истории цен:", s.scalar(select(func.count()).select_from(PriceHistory)))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    r = sub.add_parser("run")
    r.add_argument("store")
    sub.add_parser("rematch")
    sub.add_parser("recategorize")
    sub.add_parser("stats")
    args = p.parse_args(argv)
    init_db()
    if args.cmd == "init":
        print("База готова:", settings.database_url.split("@")[-1])
        return 0
    if args.cmd == "run":
        return cmd_run(args.store)
    if args.cmd == "rematch":
        return cmd_rematch()
    if args.cmd == "recategorize":
        return cmd_recategorize()
    if args.cmd == "stats":
        return cmd_stats()
    return 1


if __name__ == "__main__":
    sys.exit(main())
