"""Посетители без аккаунта (гости) — анонимная статистика для админ-панели.

Браузер получает случайный номер в cookie ck_vid (HttpOnly, на год), в базе лежит только его SHA-256.
Почта, IP и полный User-Agent не хранятся — только тип устройства. Ничего не записывается, если
браузер просит не отслеживать (заголовки DNT: 1 или Sec-GPC: 1) или запрос похож на робота.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import GuestEvent, Visitor
from ..timeutil import utcnow
from .users import record_event

VISITOR_COOKIE = "ck_vid"
VISITOR_DAYS = 365
EVENTS_PER_MINUTE = 120      # действий гостей с одного IP в минуту — больше похоже на накрутку
NEW_PER_HOUR = 60            # новых гостей с одного IP в час (у мобильных операторов общий IP на многих)
DEVICES = ("mobile", "tablet", "desktop")

_BOT_RE = re.compile(r"bot|crawl|spider|slurp|headless|lighthouse|python|curl|wget|httpx|okhttp|java/|go-http",
                     re.I)
_hits: dict[str, list[float]] = {}
_lock = threading.Lock()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def device_of(user_agent: str | None) -> str:
    ua = user_agent or ""
    if re.search(r"iPad|Tablet|PlayBook|Silk|Kindle", ua) or ("Android" in ua and "Mobile" not in ua):
        return "tablet"
    if re.search(r"Mobi|iPhone|iPod|Android|Opera Mini", ua):
        return "mobile"
    return "desktop"


def should_skip(headers) -> bool:
    """Не записываем: браузер просит не отслеживать или запрос прислал робот."""
    if headers.get("dnt") == "1" or headers.get("sec-gpc") == "1":
        return True
    ua = headers.get("user-agent") or ""
    return not ua or bool(_BOT_RE.search(ua))


def allow(key: str, limit: int, window: float) -> bool:
    """Простой счётчик в памяти процесса: не больше limit событий за window секунд на ключ."""
    now = time.time()
    with _lock:
        if len(_hits) > 20000:  # чистка, чтобы словарь не рос бесконечно
            for k in [k for k, v in _hits.items() if not v or now - v[-1] > 3600]:
                _hits.pop(k, None)
        hits = [t for t in _hits.get(key, []) if now - t < window]
        ok = len(hits) < limit
        if ok:
            hits.append(now)
        _hits[key] = hits
        return ok


def reset_limits() -> None:
    with _lock:
        _hits.clear()


def by_token(session: Session, token: str | None) -> Visitor | None:
    if not token or len(token) > 100:
        return None
    return session.scalar(select(Visitor).where(Visitor.token_hash == _hash(token)))


def create(session: Session, user_agent: str | None, now: datetime | None = None) -> tuple[Visitor, str]:
    now = now or utcnow()
    token = secrets.token_urlsafe(24)
    v = Visitor(token_hash=_hash(token), device=device_of(user_agent), created_at=now, last_seen_at=now)
    session.add(v)
    session.flush()
    return v, token


def log_guest_event(session: Session, visitor: Visitor, kind: str, product_id: int | None = None,
                    store_id: int | None = None, query: str | None = None, now: datetime | None = None) -> bool:
    now = now or utcnow()
    ok = record_event(session, GuestEvent, GuestEvent.visitor_id, visitor.id, kind, product_id, store_id, query, now)
    if ok:
        visitor.last_seen_at = now
    return ok
