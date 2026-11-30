"""Работа со временем. В базе всё хранится в UTC без tzinfo."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

# Местное время для группировки по дням. С 1 марта 2024 года весь Казахстан
# живёт по UTC+5; смещение можно изменить переменной LOCAL_UTC_OFFSET_HOURS.
try:
    _OFFSET = float(os.getenv("LOCAL_UTC_OFFSET_HOURS", "5"))
except ValueError:
    _OFFSET = 5.0
LOCAL_TZ = timezone(timedelta(hours=_OFFSET))


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def to_local(dt: datetime) -> datetime:
    """UTC без tzinfo → местное время без tzinfo."""
    return (dt.replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ)).replace(tzinfo=None)


def local_midnight_utc(days_ago: int = 0) -> datetime:
    """Начало местных суток (days_ago дней назад) в UTC без tzinfo."""
    local_now = to_local(utcnow())
    start = (local_now - timedelta(days=days_ago)).replace(hour=0, minute=0, second=0)
    return (start.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc)).replace(tzinfo=None)


def iso(dt: datetime | date | None) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt.isoformat(timespec="seconds") + "Z"
    return dt.isoformat()


def parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
