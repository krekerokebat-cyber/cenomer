"""Тесты работают на временной SQLite-базе; рабочая база data/prices.db не затрагивается.

Переменные окружения задаются до импорта приложения (настройки читаются при импорте).
"""
import os
import shutil
import tempfile

import pytest

_TMP = tempfile.mkdtemp(prefix="cenomer-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP}/test.db"
os.environ["ADMIN_PASSWORD"] = "test-admin-password"
os.environ["SECRET_KEY"] = "test-secret-key-only-for-pytest"
os.environ["SERVE_FRONTEND"] = "false"
os.environ["RUN_SCHEDULER_IN_API"] = "false"
os.environ["LOG_LEVEL"] = "WARNING"


@pytest.fixture()
def db():
    """Чистая база для каждого теста."""
    from app.db import Base, SessionLocal, engine, init_db
    from app.services import promos, search, similar

    Base.metadata.drop_all(engine)
    init_db()
    # кэши в памяти процесса (словарь поиска, похожие товары, архив акций) — от прошлой базы
    search.reset()
    similar.clear_cache()
    promos.clear_cache()
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def pytest_sessionfinish(session, exitstatus):
    from app.db import engine

    engine.dispose()
    shutil.rmtree(_TMP, ignore_errors=True)
