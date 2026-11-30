"""Журнал событий: пишет и в stdout, и в таблицу logs (отдельной транзакцией)."""
from __future__ import annotations

import logging

from ..db import SessionLocal
from ..models import LogEntry

log = logging.getLogger("pricekz")

_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR}


def log_event(level: str, source: str, message: str, details: str | None = None, run_id: int | None = None) -> None:
    level = level.lower()
    log.log(_LEVELS.get(level, logging.INFO), "[%s] %s%s", source, message, f" | {details[:500]}" if details else "")
    if level == "debug":
        return
    session = SessionLocal()
    try:
        session.add(LogEntry(level=level, source=source, message=message[:2000],
                             details=(details or None) and details[:8000], run_id=run_id))
        session.commit()
    except Exception as exc:  # журнал не должен ломать основной процесс
        session.rollback()
        log.error("Не удалось записать лог: %s", exc)
    finally:
        session.close()
