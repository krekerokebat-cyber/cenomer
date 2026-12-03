"""Базовый интерфейс парсера. Новый магазин = новый подкласс + регистрация в registry.py."""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from ..config import Settings
from ..normalize import Size
from .http import HttpClient


@dataclass
class ScrapedOffer:
    external_id: str              # стабильный идентификатор товара в магазине
    name: str
    price: float
    source_id: str | None = None  # id записи в системе магазина (может меняться)
    brand: str | None = None
    manufacturer: str | None = None
    country: str | None = None
    category_raw: str | None = None
    barcode: str | None = None
    size: Size = field(default_factory=Size)
    is_weighted: bool = False
    url: str | None = None
    image_url: str | None = None
    old_price: float | None = None
    discount_pct: float | None = None
    promo_label: str | None = None
    promo_starts: date | None = None
    promo_ends: date | None = None
    is_available: bool | None = None
    is_markdown: bool = False
    # Фото, которое сервис хранит сам (например, вырезанное из каталога-картинки);
    # image_url тогда указывает на /api/images/<ключ>
    image_data: bytes | None = None
    # Состав и пищевая ценность на 100 г, если магазин их публикует
    ingredients: str | None = None
    nutrition: dict | None = None  # {"kcal", "protein", "fat", "carbs"}: float


IMAGES_PATH = "/api/images/"


def stored_image_url(data: bytes, ext: str) -> str:
    """Адрес хранимого фото: ключ — хеш содержимого, поэтому одно фото хранится один раз."""
    return f"{IMAGES_PATH}{hashlib.sha256(data).hexdigest()[:32]}.{ext}"


@dataclass
class ScrapeResult:
    offers: list[ScrapedOffer]
    complete: bool               # все страницы получены без ошибок
    pages: int = 0
    errors: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass
class ScrapeContext:
    settings: Settings
    log: Callable[[str, str, str | None], None]          # (level, message, details)
    heartbeat: Callable[[int, int], None]                # (pages, items)


class BaseScraper(ABC):
    code: str = ""
    name: str = ""
    base_url: str = ""
    color: str = "#888888"
    kind: str = "grocery"  # раздел сайта: grocery — продукты, tech — техника (см. Store.kind)
    default_interval_min: int = 60
    request_delay: float = 1.0
    retry_forbidden: bool = True  # повторять ли запрос после ответа 403

    def __init__(self, ctx: ScrapeContext) -> None:
        self.ctx = ctx
        self.http = HttpClient(
            user_agent=ctx.settings.user_agent,
            min_delay=self.request_delay,
            timeout=ctx.settings.http_timeout,
            retries=ctx.settings.http_retries,
            extra_headers=self.extra_headers(),
            on_retry=lambda url, msg: ctx.log("warning", f"Повтор запроса: {msg}", url),
            retry_forbidden=self.retry_forbidden,
        )

    def extra_headers(self) -> dict:
        return {}

    @abstractmethod
    def scrape(self) -> ScrapeResult:
        ...

    def close(self) -> None:
        self.http.close()


def discount_from_prices(price: float | None, old: float | None) -> float | None:
    if price is None or old is None or old <= 0 or old <= price:
        return None
    return round((old - price) / old * 100, 1)
