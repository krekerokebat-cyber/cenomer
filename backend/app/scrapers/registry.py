"""Реестр парсеров. Чтобы подключить новый магазин, добавьте его класс в SCRAPERS."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Store
from .arbuz import ArbuzScraper
from .astore import AStoreScraper
from .base import BaseScraper
from .carefood import CarefoodScraper
from .evrika import EvrikaScraper
from .galmart import GalmartScraper
from .magnum import MagnumScraper
from .sulpak import SulpakScraper
from .technodom import TechnodomScraper
from .toimart import ToimartScraper
from .whitewind import WhiteWindScraper

SCRAPERS: dict[str, type[BaseScraper]] = {
    MagnumScraper.code: MagnumScraper,
    ArbuzScraper.code: ArbuzScraper,
    AStoreScraper.code: AStoreScraper,
    CarefoodScraper.code: CarefoodScraper,
    GalmartScraper.code: GalmartScraper,
    ToimartScraper.code: ToimartScraper,
    # Раздел «Техника»
    TechnodomScraper.code: TechnodomScraper,
    SulpakScraper.code: SulpakScraper,
    WhiteWindScraper.code: WhiteWindScraper,
    EvrikaScraper.code: EvrikaScraper,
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


def _interval(code: str, cls: type[BaseScraper]) -> int:
    if code in _ENV_INTERVALS:
        return _ENV_INTERVALS[code]
    if cls.kind == "tech":
        return settings.tech_interval_min
    return cls.default_interval_min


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
                kind=cls.kind,
                is_enabled=True,
                update_interval_minutes=_interval(code, cls),
            ))
        else:
            store.name = cls.name
            store.base_url = cls.base_url
            store.color = cls.color
            store.kind = cls.kind
    session.flush()
