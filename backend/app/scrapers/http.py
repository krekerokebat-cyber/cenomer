"""HTTP-клиент для парсеров: ограничение частоты, повторы с экспоненциальной задержкой, Retry-After."""
from __future__ import annotations

import random
import threading
import time
from typing import Callable

import httpx

RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


class ScrapeError(Exception):
    pass


class BlockedError(ScrapeError):
    """Сайт ответил проверкой «вы не робот» (Cloudflare и т. п.) или запретом доступа.
    Такие проверки не обходятся: сбор магазина останавливается до следующего запуска."""


# Признаки страницы проверки вместо содержимого. Скрипт «challenge-platform» Cloudflare вставляет
# и в обычные страницы, поэтому он признаком не считается — только сама страница проверки.
_CHALLENGE_MARKERS = ("cf_chl_opt", "<title>Just a moment...</title>", "Attention Required! | Cloudflare",
                      "captcha-delivery.com", "<title>Проверка браузера", "<title>DDoS-Guard")


def looks_like_challenge(text: str) -> bool:
    head = text[:30000]
    return any(m in head for m in _CHALLENGE_MARKERS)


class HttpClient:
    def __init__(
        self,
        *,
        user_agent: str,
        min_delay: float,
        timeout: float,
        retries: int,
        extra_headers: dict | None = None,
        on_retry: Callable[[str, str], None] | None = None,
        retry_forbidden: bool = True,
    ) -> None:
        headers = {
            "User-Agent": user_agent,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.6",
            "Accept-Encoding": "gzip, deflate",
        }
        headers.update(extra_headers or {})
        self.client = httpx.Client(headers=headers, timeout=timeout, follow_redirects=True)
        self.min_delay = max(0.0, min_delay)
        self.retries = max(0, retries)
        self.on_retry = on_retry
        self.retry_forbidden = retry_forbidden
        self._last = 0.0
        self._lock = threading.Lock()
        self.requests_made = 0

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last + self.min_delay + random.uniform(0, self.min_delay * 0.3) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def get(self, url: str, *, params: dict | None = None, headers: dict | None = None) -> httpx.Response:
        last_err = ""
        for attempt in range(self.retries + 1):
            self._throttle()
            try:
                resp = self.client.get(url, params=params, headers=headers)
                self.requests_made += 1
            except httpx.TransportError as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                self._backoff(attempt, url, last_err)
                continue
            if not self.retry_forbidden and (resp.status_code == 403 or (
                    resp.status_code in (429, 503) and looks_like_challenge(resp.text))):
                kind = "проверку «вы не робот»" if looks_like_challenge(resp.text) else "запрет доступа"
                raise BlockedError(f"HTTP {resp.status_code}: сайт показал {kind} для {url}")
            if resp.status_code in RETRY_STATUSES or resp.status_code == 403:
                last_err = f"HTTP {resp.status_code}"
                retry_after = resp.headers.get("Retry-After")
                extra = 0.0
                if retry_after and retry_after.isdigit():
                    extra = min(float(retry_after), 120.0)
                if resp.status_code == 403:
                    extra = max(extra, 20.0)  # возможна защита от ботов — ждём дольше
                if attempt < self.retries:
                    self._backoff(attempt, url, last_err, extra)
                    continue
                break
            if resp.status_code >= 400:
                raise ScrapeError(f"HTTP {resp.status_code} для {url}")
            return resp
        raise ScrapeError(f"Не удалось получить {url}: {last_err}")

    def _backoff(self, attempt: int, url: str, err: str, extra: float = 0.0) -> None:
        if attempt >= self.retries:
            return
        delay = min(60.0, 2.0 * (2 ** attempt)) + random.uniform(0, 1.5) + extra
        if self.on_retry:
            self.on_retry(url, f"{err}; повтор через {delay:.0f} с (попытка {attempt + 2})")
        time.sleep(delay)

    def close(self) -> None:
        self.client.close()
