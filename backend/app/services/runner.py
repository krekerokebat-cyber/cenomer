"""Выполнение одного запуска парсера: блокировка магазина, сбор, приём данных, сопоставление, агрегаты."""
from __future__ import annotations

import threading
import time
import traceback
from datetime import timedelta

from sqlalchemy import or_, update

from ..config import settings
from ..db import SessionLocal, session_scope
from ..models import ScrapeRun, Store
from ..scrapers.base import ScrapeContext
from ..scrapers.registry import get_scraper_class
from ..timeutil import utcnow
from . import notify
from . import products as product_service
from .ingest import ingest_offers
from .logs import log_event
from .matching import run_matching

# Приём данных и сопоставление выполняются последовательно, даже если магазины парсятся параллельно
POSTPROCESS_LOCK = threading.Lock()
LOCK_MINUTES = 20


def _acquire(store_id: int, run_id: int) -> bool:
    now = utcnow()
    with session_scope() as s:
        res = s.execute(
            update(Store)
            .where(Store.id == store_id, or_(Store.running_run_id.is_(None), Store.lock_expires_at < now))
            .values(running_run_id=run_id, lock_expires_at=now + timedelta(minutes=LOCK_MINUTES))
        )
        return res.rowcount == 1


def _release(store_id: int, run_id: int) -> None:
    with session_scope() as s:
        s.execute(update(Store).where(Store.id == store_id, Store.running_run_id == run_id)
                  .values(running_run_id=None, lock_expires_at=None))


def execute_run(run_id: int) -> str:
    with session_scope() as s:
        run = s.get(ScrapeRun, run_id)
        if run is None or run.status not in ("queued",):
            return "skipped"
        store = s.get(Store, run.store_id)
        store_id, code, store_name = store.id, store.code, store.name

    if not _acquire(store_id, run_id):
        with session_scope() as s:
            run = s.get(ScrapeRun, run_id)
            run.status = "skipped"
            run.finished_at = utcnow()
            run.message = "Пропущено: для магазина уже выполняется сбор"
        return "skipped"

    started = utcnow()
    with session_scope() as s:
        run = s.get(ScrapeRun, run_id)
        run.status = "running"
        run.started_at = run.heartbeat_at = started
        store = s.get(Store, store_id)
        store.last_run_started_at = started
        store.last_status = "running"
    log_event("info", code, f"Запуск сбора {store_name} ({'вручную' if run.trigger == 'manual' else 'по расписанию'})",
              run_id=run_id)

    errors_logged = {"n": 0}
    last_beat = {"t": 0.0}

    def ctx_log(level: str, message: str, details: str | None = None) -> None:
        if level == "error":
            errors_logged["n"] += 1
        log_event(level, code, message, details, run_id=run_id)

    def heartbeat(pages: int, items: int) -> None:
        if time.monotonic() - last_beat["t"] < 5:
            return
        last_beat["t"] = time.monotonic()
        now = utcnow()
        try:
            with session_scope() as hs:
                hs.execute(update(ScrapeRun).where(ScrapeRun.id == run_id)
                           .values(heartbeat_at=now, pages_fetched=pages, items_seen=items))
                hs.execute(update(Store).where(Store.id == store_id, Store.running_run_id == run_id)
                           .values(lock_expires_at=now + timedelta(minutes=LOCK_MINUTES)))
        except Exception:
            pass

    status, message = "failed", None
    result = None
    scraper = None
    try:
        cls = get_scraper_class(code)
        scraper = cls(ScrapeContext(settings=settings, log=ctx_log, heartbeat=heartbeat))
        result = scraper.scrape()
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        log_event("error", code, f"Сбор {store_name} завершился ошибкой", traceback.format_exc(), run_id=run_id)
    finally:
        if scraper is not None:
            scraper.close()

    stats = None
    if result is not None and result.offers:
        try:
            with POSTPROCESS_LOCK:
                session = SessionLocal()
                try:
                    store = session.get(Store, store_id)
                    stats = ingest_offers(session, store, run_id, result.offers, result.complete)
                    session.commit()
                    mstats = postprocess(session, stats)
                finally:
                    session.close()
            if mstats is not None:
                log_event("info", "matching",
                          f"Сопоставление: групп из нескольких магазинов — {mstats.groups_multi} "
                          f"(по штрихкоду {mstats.barcode_links}, по названию {mstats.auto_links}, "
                          f"техника по модели {mstats.model_links}), "
                          f"на проверку — {mstats.suggestions}", run_id=run_id)
            status = "success" if result.complete and result.errors == 0 else "partial"
        except Exception as exc:
            status = "failed"
            message = f"Ошибка обработки данных: {type(exc).__name__}: {exc}"
            log_event("error", code, "Ошибка при сохранении результатов", traceback.format_exc(), run_id=run_id)
    elif result is not None:
        status = "failed"
        message = "; ".join(result.notes) or "Не получено ни одного товара"

    finished = utcnow()
    parts = []
    if result is not None:
        parts.extend(result.notes)
    if stats is not None and stats.note:
        parts.append(stats.note)
        log_event("warning", code, stats.note, run_id=run_id)
    if message:
        parts.insert(0, message)
    with session_scope() as s:
        run = s.get(ScrapeRun, run_id)
        run.status = status
        run.finished_at = finished
        run.heartbeat_at = finished
        run.message = "; ".join(parts) or None
        if result is not None:
            run.pages_fetched = result.pages
            run.errors_count = result.errors + (0 if status != "failed" or result.errors else 1)
        else:
            run.errors_count = max(1, errors_logged["n"])
        if stats is not None:
            run.items_seen = stats.seen
            run.items_new = stats.new
            run.items_updated = stats.updated
            run.price_changes = stats.price_changes
            run.items_disappeared = stats.disappeared
        store = s.get(Store, store_id)
        store.last_status = status
        store.last_run_finished_at = finished
        if status == "success":
            store.last_success_at = finished
            store.last_error = None
        elif status == "failed":
            store.last_error = run.message
        else:
            store.last_error = run.message
    _release(store_id, run_id)
    duration = (finished - started).total_seconds()
    log_event("info" if status == "success" else ("warning" if status == "partial" else "error"), code,
              f"Сбор {store_name}: {status}, {duration:.0f} с"
              + (f", товаров {stats.seen}, новых {stats.new}, изменений цен {stats.price_changes}, "
                 f"исчезло {stats.disappeared}" if stats else ""),
              run_id=run_id)
    return status


def postprocess(session, stats):
    """После приёма данных: пересопоставление, только если изменился состав или описания
    товаров, и пересчёт только затронутых карточек. Полный пересчёт каталога при каждом
    сборе не нужен и дорого обходится при удалённой базе. Возвращает итоги сопоставления или None."""
    mstats = None
    if stats.match_dirty:
        mstats = run_matching(session)
        session.commit()
    product_service.recompute(session, set(stats.affected_product_ids))
    session.commit()
    try:  # уведомления не должны ломать сбор цен
        restocked = notify.after_scrape(session)
        if restocked:
            log_event("info", "worker", f"Уведомления «снова в продаже»: {restocked}")
    except Exception:
        session.rollback()
        log_event("error", "worker", "Ошибка проверки наличия товаров из избранного", traceback.format_exc())
    return mstats


def enqueue_run(store_id: int, trigger: str) -> int | None:
    """Ставит запуск в очередь. Не создаёт дубль, если уже есть запуск в очереди или в работе."""
    with session_scope() as s:
        active = s.query(ScrapeRun).filter(
            ScrapeRun.store_id == store_id, ScrapeRun.status.in_(("queued", "running"))
        ).first()
        if active is not None:
            return None
        run = ScrapeRun(store_id=store_id, trigger=trigger, status="queued", created_at=utcnow())
        s.add(run)
        s.flush()
        return run.id
