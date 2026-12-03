"""Фоновый планировщик сбора данных.

python -m app.worker         — постоянный процесс (сервер, Docker)
python -m app.worker --once  — один проход для внешнего расписания (GitHub Actions, cron):
                               выполняет всё, что пора собрать, и ручные запуски, затем завершается

Работает независимо от сайта: по расписанию каждого магазина ставит сбор в очередь,
выполняет ручные запуски из админ-панели, восстанавливает «зависшие» запуски.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import func, select

from .config import DEFAULT_MIN_INTERVAL, MIN_INTERVAL_MIN, TECH_RETRY_AFTER_FAILURE_MIN, settings
from .db import init_db, session_scope
from .models import AppSetting, ScrapeRun, Store
from .services import products as product_service
from .services.logs import log_event
from .services.matching import run_matching
from .services.runner import POSTPROCESS_LOCK, enqueue_run, execute_run
from .timeutil import iso, utcnow

log = logging.getLogger("pricekz.worker")
_stop = threading.Event()


def _set(key: str, value: str) -> None:
    with session_scope() as s:
        row = s.get(AppSetting, key)
        if row is None:
            s.add(AppSetting(key=key, value=value))
        else:
            row.value = value


def _get(key: str) -> str | None:
    with session_scope() as s:
        row = s.get(AppSetting, key)
        return row.value if row else None


def recover_stale() -> None:
    limit = utcnow() - timedelta(minutes=settings.stale_run_minutes)
    with session_scope() as s:
        stale = s.scalars(select(ScrapeRun).where(
            ScrapeRun.status == "running", ScrapeRun.heartbeat_at < limit)).all()
        for run in stale:
            run.status = "failed"
            run.finished_at = utcnow()
            run.message = (run.message or "") + " Прервано: нет сигнала от процесса (перезапуск или сбой)."
            store = s.get(Store, run.store_id)
            if store is not None and store.running_run_id == run.id:
                store.running_run_id = None
                store.lock_expires_at = None
                store.last_status = "failed"
            log_event("warning", "worker", f"Запуск #{run.id} помечен как прерванный")


def _interval(store: Store) -> int:
    floor = MIN_INTERVAL_MIN.get(store.code, DEFAULT_MIN_INTERVAL)
    return max(floor, int(store.update_interval_minutes or floor))


def schedule_due() -> None:
    now = utcnow()
    # Внешнее расписание срабатывает раз в N минут с опозданием в несколько минут: допуск в четверть
    # шага, чтобы интервал 60 мин означал «каждый проход», а не «каждый второй»
    grace = timedelta(minutes=settings.external_tick_minutes // 4) if settings.external_scheduler else timedelta(0)
    with session_scope() as s:
        stores = s.scalars(select(Store).where(Store.is_enabled.is_(True))).all()
        due = []
        for st in stores:
            if st.running_run_id is not None:
                continue
            interval = _interval(st)
            if st.last_status == "failed":
                retry = settings.retry_after_failure_min
                if st.kind == "tech":
                    retry = max(retry, TECH_RETRY_AFTER_FAILURE_MIN)
                interval = min(interval, retry)
            if st.last_run_started_at is None or st.last_run_started_at + timedelta(minutes=interval) - grace <= now:
                due.append(st.id)
    for sid in due:
        enqueue_run(sid, "schedule")


def _maybe_rematch() -> None:
    req = _get("rematch_requested")
    if not req:
        return
    _set("rematch_requested", "")
    log_event("info", "matching", "Пересопоставление по запросу администратора")
    with POSTPROCESS_LOCK:
        with session_scope() as s:
            st = run_matching(s)
            product_service.recompute(s, None)
    log_event("info", "matching",
              f"Готово: групп — {st.groups_multi} (штрихкод {st.barcode_links}, название {st.auto_links}, "
              f"модель {st.model_links}), "
              f"на проверку — {st.suggestions}")


def main() -> None:
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    init_db()
    log_event("info", "worker", "Планировщик запущен")
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scrape")
    running: dict[int, Future] = {}

    def _handle(sig, _frame):
        log.info("Получен сигнал %s, останавливаюсь", sig)
        _stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle)
        except (ValueError, OSError):
            pass

    loop(pool, running)
    pool.shutdown(wait=True, cancel_futures=False)
    log_event("info", "worker", "Планировщик остановлен")


def _tick(pool: ThreadPoolExecutor, running: dict[int, Future]) -> bool:
    """Один шаг планировщика. Возвращает True, если есть незавершённая работа."""
    _set("worker_heartbeat", iso(utcnow()))
    recover_stale()
    schedule_due()
    with session_scope() as s:
        queued = s.scalars(select(ScrapeRun).where(ScrapeRun.status == "queued")
                           .order_by(ScrapeRun.created_at)).all()
        jobs = [(r.id, r.store_id) for r in queued]
    for run_id, store_id in jobs:
        fut = running.get(store_id)
        if fut is not None and not fut.done():
            continue
        running[store_id] = pool.submit(_safe_execute, run_id)
    busy = any(f is not None and not f.done() for f in running.values())
    if not busy:
        _maybe_rematch()
    return busy or bool(jobs)


def loop(pool: ThreadPoolExecutor, running: dict[int, Future]) -> None:
    while not _stop.is_set():
        try:
            _tick(pool, running)
        except Exception as exc:
            log.exception("Ошибка цикла планировщика")
            try:
                log_event("error", "worker", "Ошибка цикла планировщика", repr(exc))
            except Exception:
                pass
        _stop.wait(settings.worker_poll_seconds)


def run_once(max_minutes: int = 45) -> int:
    """Один проход для внешнего расписания: собрать всё, что пора, выполнить ручные запуски
    и пересопоставление, дождаться окончания и выйти. Новые ручные запуски, поставленные
    во время прохода, тоже выполняются, пока не истечёт max_minutes."""
    init_db()
    log_event("info", "worker", "Проход по расписанию начат")
    deadline = time.monotonic() + max_minutes * 60
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scrape")
    running: dict[int, Future] = {}
    failed = False
    try:
        while True:
            try:
                busy = _tick(pool, running)
            except Exception as exc:
                failed = True
                log.exception("Ошибка прохода планировщика")
                log_event("error", "worker", "Ошибка прохода планировщика", repr(exc))
                break
            if not busy:
                with session_scope() as s:
                    left = s.scalar(select(func.count()).select_from(ScrapeRun)
                                    .where(ScrapeRun.status == "queued")) or 0
                    rematch = s.get(AppSetting, "rematch_requested")
                    pending_rematch = bool(rematch and rematch.value)
                if not left and not pending_rematch:
                    break
            if time.monotonic() > deadline and not any(not f.done() for f in running.values()):
                break
            time.sleep(min(settings.worker_poll_seconds, 10))
    finally:
        pool.shutdown(wait=True, cancel_futures=False)
        _set("worker_heartbeat", iso(utcnow()))
    with session_scope() as s:
        summary = [(st.name, st.last_status) for st in s.scalars(select(Store).order_by(Store.id))]
    log_event("info", "worker", "Проход по расписанию завершён: "
              + ", ".join(f"{name} — {status or 'ещё не запускался'}" for name, status in summary))
    return 1 if failed else 0


def _safe_execute(run_id: int) -> None:
    try:
        execute_run(run_id)
    except Exception as exc:
        log.exception("Сбой выполнения запуска %s", run_id)
        log_event("error", "worker", f"Сбой выполнения запуска #{run_id}", repr(exc), run_id=run_id)


def start_in_thread() -> threading.Thread:
    """Встроенный режим: планировщик в том же процессе, что и API (RUN_SCHEDULER_IN_API=true)."""
    def _run():
        pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scrape")
        log_event("info", "worker", "Планировщик запущен внутри API-процесса")
        loop(pool, {})

    t = threading.Thread(target=_run, name="scheduler", daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    _p = argparse.ArgumentParser(prog="app.worker")
    _p.add_argument("--once", action="store_true", help="один проход и выход (для GitHub Actions / cron)")
    _p.add_argument("--max-minutes", type=int, default=45)
    _args = _p.parse_args()
    if _args.once:
        logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        logging.getLogger("httpx").setLevel(logging.WARNING)
        sys.exit(run_once(_args.max_minutes))
    main()
