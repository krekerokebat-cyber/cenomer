"""Подключение к базе данных (PostgreSQL в продакшене, SQLite для локального запуска)."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

log = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _make_engine():
    url = settings.database_url
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]

    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 60}, future=True)

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - инфраструктура
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=60000")
            cur.close()

        return eng
    return create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=10, future=True)


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _add_missing_columns() -> None:
    """Лёгкая миграция: добавляет в существующие таблицы колонки, появившиеся в моделях позже.

    Данные не удаляются и не перезаписываются; поддерживаются простые типы с NULL или DEFAULT.
    """
    from sqlalchemy import Boolean, inspect

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in tables:
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.default is not None and getattr(col.default, "is_scalar", False):
                    val = col.default.arg
                    if isinstance(col.type, Boolean):
                        default = f" DEFAULT {'TRUE' if val else 'FALSE'}" if engine.dialect.name == "postgresql" \
                            else f" DEFAULT {1 if val else 0}"
                    elif isinstance(val, (int, float)):
                        default = f" DEFAULT {val}"
                    elif isinstance(val, str):
                        default = " DEFAULT '" + val.replace("'", "''") + "'"
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl_type}{default}'))
                log.warning("Добавлена колонка %s.%s", table.name, col.name)


def init_db() -> None:
    """Создаёт таблицы, индексы и справочники. Идемпотентно."""
    from . import models  # noqa: F401  регистрация моделей
    from .categories import ensure_categories
    from .scrapers.registry import ensure_stores

    Base.metadata.create_all(engine)
    _add_missing_columns()
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            try:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_products_search_trgm "
                    "ON products USING gin (search_text gin_trgm_ops)"
                ))
            except Exception as exc:  # нет прав на расширение — поиск работает и без индекса
                log.warning("pg_trgm недоступен: %s", exc)
    with session_scope() as s:
        ensure_categories(s)
        ensure_stores(s)
    from .services.clicks import backfill_once
    try:
        with session_scope() as s:  # счётчики кликов: один раз переносятся из журнала действий
            backfill_once(s)
    except Exception as exc:  # сайт и сборщик стартовали одновременно — перенос уже сделал другой процесс
        log.warning("Перенос журнала в счётчики кликов пропущен: %s", exc)
