"""Реестр парсеров. Чтобы подключить новый магазин, добавьте его класс в SCRAPERS."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Store
from .arbuz import ArbuzScraper
from .astore import AStoreScraper
from .base import BaseScraper
from .magnum import MagnumScraper

SCRAPERS: dict[str, type[BaseScraper]] = {
    MagnumScraper.code: MagnumScraper,
    ArbuzScraper.code: ArbuzScraper,
    AStoreScraper.code: AStoreScraper,
}

_ENV_INTERVALS = {
    "magnum": settings.magnum_interval_min,
    "arbuz": settings.arbuz_interval_min,
    "astore": settings.astore_interval_min,
}


def get_scraper_class(code: str) -> type[BaseScraper]:
    if code not in SCRAPERS:
        raise KeyError(f"Неизвестный магазин: {code}")
    return SCRAPERS[code]


def ensure_stores(session: Session) -> None:
    """Создаёт строки магазинов для зарегистрированных парсеров (интервал из .env — только при создании)."""
    existing = {s.code: s for s in session.scalars(select(Store))}
    for code, cls in SCRAPERS.items():
        store = existing.get(code)
        if store is None:
            session.add(Store(
                code=code,
                name=cls.name,
                base_url=cls.base_url,
                color=cls.color,
                is_enabled=True,
                update_interval_minutes=_ENV_INTERVALS.get(code, cls.default_interval_min),
            ))
        else:
            store.name = cls.name
            store.base_url = cls.base_url
            store.color = cls.color
    session.flush()
