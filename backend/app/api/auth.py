"""Авторизация администратора: пароль из .env, подписанная cookie, защита от CSRF и перебора."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import threading
import time

from fastapi import HTTPException, Request

from ..config import settings

log = logging.getLogger(__name__)
COOKIE = "pk_admin"

_secret = settings.secret_key
if not _secret:
    _secret = secrets.token_hex(32)
    log.warning("SECRET_KEY не задан — сгенерирован временный ключ, сессии сбросятся при перезапуске")
_SECRET = _secret.encode()

_attempts: dict[str, list[float]] = {}
_attempts_lock = threading.Lock()
MAX_FAILS = 5
WINDOW = 600  # секунд


def admin_configured() -> bool:
    return bool(settings.admin_password)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token() -> str:
    payload = _b64(json.dumps({"exp": int(time.time()) + settings.admin_session_hours * 3600,
                               "n": secrets.token_hex(8)}).encode())
    sig = _b64(hmac.new(_SECRET, payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def verify_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    payload, sig = token.rsplit(".", 1)
    expected = _b64(hmac.new(_SECRET, payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return False
    try:
        data = json.loads(_unb64(payload))
    except (ValueError, json.JSONDecodeError):
        return False
    return int(data.get("exp", 0)) > time.time()


_INTERNAL_NETS = [ipaddress.ip_network(n) for n in
                  ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7")]


def _is_internal(host: str) -> bool:
    """Адрес своего прокси: loopback или локальная сеть (RFC 1918 / ULA), как у nginx в Docker."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in net for net in _INTERNAL_NETS)


def client_ip(request: Request) -> str:
    """IP клиента. X-Forwarded-For учитывается, только если запрос пришёл от своего
    прокси (адрес внутренней сети, например nginx в Docker), и берётся последняя
    запись — её добавил наш прокси, а не клиент. Иначе заголовок можно подделать
    и обойти ограничение попыток входа."""
    peer = request.client.host if request.client else "unknown"
    fwd = request.headers.get("x-forwarded-for")
    if fwd and _is_internal(peer):
        last = fwd.split(",")[-1].strip()
        if last:
            return last
    return peer


GLOBAL_KEY = "*"
GLOBAL_MAX_FAILS = 30  # общий предел неудачных входов со всех адресов за окно


def check_rate(ip: str) -> None:
    now = time.time()
    with _attempts_lock:
        for key in (ip, GLOBAL_KEY):
            _attempts[key] = [t for t in _attempts.get(key, []) if now - t < WINDOW]
        if len(_attempts[ip]) >= MAX_FAILS or len(_attempts[GLOBAL_KEY]) >= GLOBAL_MAX_FAILS:
            raise HTTPException(429, "Слишком много неудачных попыток. Попробуйте через 10 минут.")


def register_fail(ip: str) -> None:
    with _attempts_lock:
        now = time.time()
        _attempts.setdefault(ip, []).append(now)
        _attempts.setdefault(GLOBAL_KEY, []).append(now)


def reset_fails(ip: str) -> None:
    with _attempts_lock:
        _attempts.pop(ip, None)


def password_ok(password: str) -> bool:
    return admin_configured() and hmac.compare_digest(password.encode(), settings.admin_password.encode())


def require_admin(request: Request) -> None:
    if not admin_configured():
        raise HTTPException(503, "Админ-панель не настроена: задайте ADMIN_PASSWORD в .env")
    if not verify_token(request.cookies.get(COOKIE)):
        raise HTTPException(401, "Требуется вход администратора")
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "pricekz":
        raise HTTPException(403, "Запрос отклонён (CSRF)")
