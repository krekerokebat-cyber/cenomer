"""Конфигурация приложения из переменных окружения (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent

# .env ищем в корне проекта, затем в backend/
for candidate in (PROJECT_DIR / ".env", BACKEND_DIR / ".env"):
    if candidate.exists():
        load_dotenv(candidate, override=False)


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    try:
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        return default


# Города, которые поддерживают магазины. Идентификатор города Magnum
# дополнительно уточняется через их API по slug, здесь — запасное значение.
# astore_city — id города в каталоге акций A-Store (None — каталога для города нет).
CITIES: dict[str, dict] = {
    "almaty": {"name": "Алматы", "magnum_slug": "almaty", "magnum_city_id": 2, "arbuz_slug": "almaty",
               "astore_city": "almaty"},
    "astana": {"name": "Астана", "magnum_slug": "astana", "magnum_city_id": 3, "arbuz_slug": "astana",
               "astore_city": None},
}


def _default_db_url() -> str:
    data_dir = PROJECT_DIR / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(data_dir / 'prices.db').as_posix()}"


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL") or _default_db_url())
    city: str = field(default_factory=lambda: (os.getenv("CITY") or "almaty").strip().lower())

    admin_password: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD", ""))
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))
    cookie_secure: bool = field(default_factory=lambda: _bool("COOKIE_SECURE", False))
    admin_session_hours: int = field(default_factory=lambda: _int("ADMIN_SESSION_HOURS", 12))

    user_agent: str = field(default_factory=lambda: os.getenv(
        "SCRAPER_USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0 Safari/537.36",
    ))
    http_timeout: float = field(default_factory=lambda: _float("HTTP_TIMEOUT", 45.0))
    http_retries: int = field(default_factory=lambda: _int("HTTP_RETRIES", 4))

    magnum_interval_min: int = field(default_factory=lambda: _int("MAGNUM_INTERVAL_MIN", 30))
    arbuz_interval_min: int = field(default_factory=lambda: _int("ARBUZ_INTERVAL_MIN", 120))
    # Каталог акций A-Store меняется раз в две недели — чаще двух раз в сутки собирать незачем
    astore_interval_min: int = field(default_factory=lambda: _int("ASTORE_INTERVAL_MIN", 720))
    # Магазины техники (раздел «Техника»): цены меняются редко, страницы каталогов тяжёлые —
    # раз в сутки достаточно; пауза между запросами к одному сайту — не меньше 3 секунд
    tech_interval_min: int = field(default_factory=lambda: _int("TECH_INTERVAL_MIN", 1440))
    tech_request_delay: float = field(default_factory=lambda: max(3.0, _float("TECH_REQUEST_DELAY", 3.0)))
    magnum_request_delay: float = field(default_factory=lambda: _float("MAGNUM_REQUEST_DELAY", 1.0))
    arbuz_request_delay: float = field(default_factory=lambda: _float("ARBUZ_REQUEST_DELAY", 2.0))
    arbuz_max_pages_per_category: int = field(default_factory=lambda: _int("ARBUZ_MAX_PAGES_PER_CATEGORY", 150))

    worker_poll_seconds: int = field(default_factory=lambda: _int("WORKER_POLL_SECONDS", 10))
    retry_after_failure_min: int = field(default_factory=lambda: _int("RETRY_AFTER_FAILURE_MIN", 10))
    stale_run_minutes: int = field(default_factory=lambda: _int("STALE_RUN_MINUTES", 15))
    run_scheduler_in_api: bool = field(default_factory=lambda: _bool("RUN_SCHEDULER_IN_API", False))
    # worker — постоянный процесс (Docker/сервер); external — разовые проходы по внешнему
    # расписанию (GitHub Actions, cron): python -m app.worker --once
    scheduler_mode: str = field(default_factory=lambda: (os.getenv("SCHEDULER_MODE") or "worker").strip().lower())
    external_tick_minutes: int = field(default_factory=lambda: _int("EXTERNAL_TICK_MINUTES", 30))
    # Необязательно: запуск workflow GitHub Actions из админ-панели сразу, без ожидания расписания
    gh_dispatch_token: str = field(default_factory=lambda: os.getenv("GH_DISPATCH_TOKEN", ""))
    gh_repo: str = field(default_factory=lambda: os.getenv("GH_REPO", ""))
    gh_workflow: str = field(default_factory=lambda: os.getenv("GH_WORKFLOW", "scrape.yml"))
    gh_ref: str = field(default_factory=lambda: os.getenv("GH_REF", "main"))

    frontend_dir: str = field(default_factory=lambda: os.getenv("FRONTEND_DIR") or str(PROJECT_DIR / "frontend"))
    serve_frontend: bool = field(default_factory=lambda: _bool("SERVE_FRONTEND", True))
    cors_origins: list[str] = field(default_factory=lambda: [
        o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()
    ])
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").upper())

    @property
    def city_info(self) -> dict:
        return CITIES.get(self.city, CITIES["almaty"])

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def external_scheduler(self) -> bool:
        return self.scheduler_mode == "external"


settings = Settings()

# Минимальные интервалы, чтобы не перегружать магазины даже при ошибке в настройках.
MIN_INTERVAL_MIN = {"magnum": 10, "arbuz": 30, "astore": 60, "carefood": 180, "galmart": 180, "toimart": 180,
                    "technodom": 360, "sulpak": 360, "whitewind": 360, "evrika": 360}
DEFAULT_MIN_INTERVAL = 15
# Магазин техники после неудачного сбора (например, сайт показал проверку «вы не робот»)
# повторяется не раньше чем через 3 часа: часто стучаться в закрытый сайт нельзя
TECH_RETRY_AFTER_FAILURE_MIN = 180
