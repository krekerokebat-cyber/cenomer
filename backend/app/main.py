"""FastAPI-приложение. Запуск: uvicorn app.main:app"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import account, admin, public
from .config import settings
from .db import init_db

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if settings.run_scheduler_in_api:
        from .worker import start_in_thread
        start_in_thread()
    yield


app = FastAPI(title="PriceKZ API", version="1.0", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")

if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    elif request.url.path.startswith("/assets/"):
        # браузер перепроверяет файлы по ETag, поэтому обновления фронтенда видны сразу
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.exception_handler(Exception)
async def unhandled(_request: Request, exc: Exception):
    logging.getLogger("pricekz.api").exception("Необработанная ошибка: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "Внутренняя ошибка сервера"})


app.include_router(public.router)
app.include_router(account.router)
app.include_router(admin.router)

# Раздача фронтенда (в Docker это делает nginx; здесь — для простого запуска одним процессом)
FRONT = Path(settings.frontend_dir)
if settings.serve_frontend and (FRONT / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=FRONT / "assets"), name="assets")

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/{rest:path}", include_in_schema=False)
    def admin_page(rest: str = ""):
        return FileResponse(FRONT / "admin.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        return FileResponse(FRONT / "favicon.svg")

    @app.get("/{rest:path}", include_in_schema=False)
    def spa(rest: str = ""):
        if rest.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Не найдено"})
        return FileResponse(FRONT / "index.html", headers={"Cache-Control": "no-cache"})
