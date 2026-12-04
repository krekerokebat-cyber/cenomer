"""API административной панели."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, delete, func, or_, select
from sqlalchemy.orm import Session

from ..config import DEFAULT_MIN_INTERVAL, MIN_INTERVAL_MIN, settings
from ..db import get_session
from ..models import (
    AppSetting,
    Category,
    DiscountEpisode,
    Favorite,
    GuestEvent,
    LogEntry,
    MatchBlock,
    MatchSuggestion,
    PriceHistory,
    Product,
    ProductStat,
    ProductStoreClick,
    ScrapeRun,
    Store,
    StoreProduct,
    User,
    UserEvent,
    Visitor,
)
from ..normalize import query_variants
from ..services import products as product_service
from ..services import visitors
from ..services.logs import log_event
from ..services.runner import enqueue_run
from ..timeutil import iso, local_midnight_utc, to_local, utcnow
from . import auth
from .serializers import Ctx, offer_json, r

router = APIRouter(prefix="/api/admin")
guard = [Depends(auth.require_admin)]


# ------------------------------------------------------------------ вход
class LoginIn(BaseModel):
    password: str = Field(..., min_length=1, max_length=200)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    if not auth.admin_configured():
        raise HTTPException(503, "Админ-панель не настроена: задайте ADMIN_PASSWORD в .env")
    ip = auth.client_ip(request)
    auth.check_rate(ip)
    if not auth.password_ok(body.password):
        auth.register_fail(ip)
        log_event("warning", "admin", "Неудачная попытка входа в админ-панель", f"ip={ip}")
        raise HTTPException(401, "Неверный пароль")
    auth.reset_fails(ip)
    response.set_cookie(auth.COOKIE, auth.make_token(), httponly=True, samesite="strict",
                        secure=settings.cookie_secure, max_age=settings.admin_session_hours * 3600, path="/")
    log_event("info", "admin", "Вход в админ-панель", f"ip={ip}")
    return {"ok": True}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request):
    return {"configured": auth.admin_configured(), "authenticated": auth.verify_token(request.cookies.get(auth.COOKIE))}


# ------------------------------------------------------------------ сводка
def _count(session: Session, model, *where) -> int:
    return session.scalar(select(func.count()).select_from(model).where(*where)) or 0


@router.get("/dashboard", dependencies=guard)
def dashboard(session: Session = Depends(get_session)):
    now = utcnow()
    day = now - timedelta(hours=24)
    hb_row = session.get(AppSetting, "worker_heartbeat")
    hb = None
    if hb_row and hb_row.value:
        try:
            hb = datetime.fromisoformat(hb_row.value.rstrip("Z"))
        except ValueError:
            hb = None
    if settings.external_scheduler:
        # проходы по внешнему расписанию раз в N минут; GitHub Actions может запаздывать
        alive_window = settings.external_tick_minutes * 60 * 2 + 15 * 60
    else:
        alive_window = settings.worker_poll_seconds * 3 + 90
    worker_alive = hb is not None and (now - hb).total_seconds() < alive_window

    stores = []
    for st in session.scalars(select(Store).order_by(Store.id)):
        cur = session.scalar(select(ScrapeRun).where(ScrapeRun.store_id == st.id, ScrapeRun.status.in_(("running", "queued")))
                             .order_by(ScrapeRun.id.desc()).limit(1))
        recent = list(session.scalars(select(ScrapeRun).where(
            ScrapeRun.store_id == st.id, ScrapeRun.status.in_(("success", "partial")),
            ScrapeRun.finished_at.is_not(None)).order_by(ScrapeRun.id.desc()).limit(10)))
        durations = [(x.finished_at - x.started_at).total_seconds() for x in recent if x.started_at]
        stores.append({
            "code": st.code, "name": st.name, "color": st.color, "is_enabled": st.is_enabled,
            "kind": st.kind or "grocery",
            "interval_minutes": st.update_interval_minutes,
            "min_interval_minutes": MIN_INTERVAL_MIN.get(st.code, DEFAULT_MIN_INTERVAL),
            "last_status": st.last_status, "last_error": st.last_error,
            "last_run_started_at": iso(st.last_run_started_at), "last_run_finished_at": iso(st.last_run_finished_at),
            "last_success_at": iso(st.last_success_at),
            "next_run_at": iso(st.last_run_started_at + timedelta(minutes=st.update_interval_minutes))
            if st.last_run_started_at and st.is_enabled else None,
            "current_run": _run_json(cur) if cur else None,
            "offers_total": _count(session, StoreProduct, StoreProduct.store_id == st.id),
            "offers_active": _count(session, StoreProduct, StoreProduct.store_id == st.id, StoreProduct.is_active.is_(True)),
            "errors_24h": _count(session, LogEntry, LogEntry.source == st.code, LogEntry.level == "error",
                                 LogEntry.created_at >= day),
            "runs_24h": _count(session, ScrapeRun, ScrapeRun.store_id == st.id, ScrapeRun.created_at >= day),
            "avg_duration_s": round(sum(durations) / len(durations)) if durations else None,
        })

    totals = {
        "products_active": _count(session, Product, Product.is_active.is_(True), Product.merged_into_id.is_(None)),
        "products_total": _count(session, Product, Product.merged_into_id.is_(None)),
        "comparable": _count(session, Product, Product.has_comparison.is_(True)),
        "offers_total": _count(session, StoreProduct),
        "offers_active": _count(session, StoreProduct, StoreProduct.is_active.is_(True)),
        "matched_offers": _count(session, StoreProduct, StoreProduct.match_method.is_not(None)),
        "price_points": _count(session, PriceHistory),
        "price_changes_24h": _count(session, PriceHistory, PriceHistory.event == "price", PriceHistory.recorded_at >= day),
        "discount_episodes": _count(session, DiscountEpisode),
        "suggestions": _count(session, MatchSuggestion),
        "errors_24h": _count(session, LogEntry, LogEntry.level == "error", LogEntry.created_at >= day),
        "errors_total": _count(session, LogEntry, LogEntry.level == "error"),
        "warnings_24h": _count(session, LogEntry, LogEntry.level == "warning", LogEntry.created_at >= day),
        "runs_24h": _count(session, ScrapeRun, ScrapeRun.created_at >= day),
        "runs_failed_24h": _count(session, ScrapeRun, ScrapeRun.created_at >= day, ScrapeRun.status == "failed"),
        "runs_total": _count(session, ScrapeRun),
    }
    # Запуски по местным дням за 14 дней
    since = local_midnight_utc(13)
    by_day: dict[str, dict] = {}
    for run in session.scalars(select(ScrapeRun).where(ScrapeRun.created_at >= since)):
        key = to_local(run.created_at).date().isoformat()
        d = by_day.setdefault(key, {"success": 0, "partial": 0, "failed": 0, "other": 0})
        d[run.status if run.status in d else "other"] += 1
    days = []
    first_day = to_local(since).date()
    for i in range(14):
        key = (first_day + timedelta(days=i)).isoformat()
        days.append({"date": key, **by_day.get(key, {"success": 0, "partial": 0, "failed": 0, "other": 0})})
    rematch = session.get(AppSetting, "rematch_requested")
    return {
        "now": iso(now),
        "worker": {"alive": worker_alive, "heartbeat_at": iso(hb), "poll_seconds": settings.worker_poll_seconds,
                   "mode": "external" if settings.external_scheduler else "worker",
                   "tick_minutes": settings.external_tick_minutes,
                   "dispatch": bool(settings.gh_dispatch_token and settings.gh_repo)},
        "rematch_pending": bool(rematch and rematch.value),
        "stores": stores, "totals": totals, "runs_by_day": days,
        "database": "postgresql" if not settings.is_sqlite else "sqlite", "city": settings.city_info["name"],
    }


def _run_json(run: ScrapeRun) -> dict:
    dur = None
    if run.started_at:
        dur = ((run.finished_at or utcnow()) - run.started_at).total_seconds()
    return {
        "id": run.id, "store_id": run.store_id, "trigger": run.trigger, "status": run.status,
        "created_at": iso(run.created_at), "started_at": iso(run.started_at), "finished_at": iso(run.finished_at),
        "heartbeat_at": iso(run.heartbeat_at), "duration_s": round(dur) if dur is not None else None,
        "pages_fetched": run.pages_fetched, "items_seen": run.items_seen, "items_new": run.items_new,
        "items_updated": run.items_updated, "price_changes": run.price_changes,
        "items_disappeared": run.items_disappeared, "errors_count": run.errors_count, "message": run.message,
    }


# ------------------------------------------------------------------ магазины и запуски
def _store(session: Session, code: str) -> Store:
    st = session.scalar(select(Store).where(Store.code == code))
    if st is None:
        raise HTTPException(404, "Магазин не найден")
    return st


def _dispatch_external() -> str:
    """Внешнее расписание: просит GitHub Actions выполнить проход сейчас, не дожидаясь таймера.

    Возвращает "ok", "failed" или "off" (не настроено — запуск выполнится в ближайший проход)."""
    if not (settings.external_scheduler and settings.gh_dispatch_token and settings.gh_repo):
        return "off"
    import httpx

    url = f"https://api.github.com/repos/{settings.gh_repo}/actions/workflows/{settings.gh_workflow}/dispatches"
    try:
        resp = httpx.post(url, json={"ref": settings.gh_ref}, timeout=10, headers={
            "Authorization": f"Bearer {settings.gh_dispatch_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
    except httpx.HTTPError as exc:
        log_event("warning", "admin", "Не удалось запустить GitHub Actions", repr(exc))
        return "failed"
    if resp.status_code != 204:
        log_event("warning", "admin", f"GitHub Actions отклонил запуск: HTTP {resp.status_code}", resp.text[:500])
        return "failed"
    return "ok"


@router.post("/stores/{code}/run", dependencies=guard)
def run_now(code: str, session: Session = Depends(get_session)):
    st = _store(session, code)
    run_id = enqueue_run(st.id, "manual")
    if run_id is None:
        raise HTTPException(409, "Сбор уже выполняется или стоит в очереди")
    log_event("info", "admin", f"Ручной запуск сбора {st.name}", run_id=run_id)
    return {"run_id": run_id, "status": "queued", "dispatch": _dispatch_external()}


class StoreUpdate(BaseModel):
    interval_minutes: int | None = Field(None, ge=1, le=10080)
    is_enabled: bool | None = None


@router.patch("/stores/{code}", dependencies=guard)
def update_store(code: str, body: StoreUpdate, session: Session = Depends(get_session)):
    st = _store(session, code)
    if body.interval_minutes is not None:
        floor = MIN_INTERVAL_MIN.get(st.code, DEFAULT_MIN_INTERVAL)
        if body.interval_minutes < floor:
            raise HTTPException(400, f"Минимальный интервал для {st.name} — {floor} мин (ограничение нагрузки на магазин)")
        st.update_interval_minutes = body.interval_minutes
    if body.is_enabled is not None:
        st.is_enabled = body.is_enabled
    session.commit()
    log_event("info", "admin", f"Настройки {st.name}: интервал {st.update_interval_minutes} мин, "
                               f"{'включён' if st.is_enabled else 'выключен'}")
    return {"ok": True, "interval_minutes": st.update_interval_minutes, "is_enabled": st.is_enabled}


@router.get("/runs", dependencies=guard)
def runs(store: str | None = None, status: str | None = None, limit: int = Query(50, ge=1, le=200),
         offset: int = Query(0, ge=0), session: Session = Depends(get_session)):
    stmt = select(ScrapeRun)
    if store:
        stmt = stmt.where(ScrapeRun.store_id == _store(session, store).id)
    if status:
        stmt = stmt.where(ScrapeRun.status == status)
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    ctx = Ctx(session)
    items = []
    for run in session.scalars(stmt.order_by(ScrapeRun.id.desc()).offset(offset).limit(limit)):
        d = _run_json(run)
        d["store"] = ctx.store_code(run.store_id)
        items.append(d)
    return {"items": items, "total": total}


@router.get("/logs", dependencies=guard)
def logs(level: str | None = None, source: str | None = None, run_id: int | None = None, q: str | None = None,
         limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), session: Session = Depends(get_session)):
    stmt = select(LogEntry)
    if level:
        stmt = stmt.where(LogEntry.level.in_([x for x in level.split(",") if x]))
    if source:
        stmt = stmt.where(LogEntry.source == source)
    if run_id:
        stmt = stmt.where(LogEntry.run_id == run_id)
    if q:
        stmt = stmt.where(or_(LogEntry.message.contains(q), LogEntry.details.contains(q)))
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    items = [{"id": x.id, "created_at": iso(x.created_at), "level": x.level, "source": x.source,
              "run_id": x.run_id, "message": x.message, "details": x.details}
             for x in session.scalars(stmt.order_by(LogEntry.id.desc()).offset(offset).limit(limit))]
    return {"items": items, "total": total}


# ------------------------------------------------------------------ товары и сопоставления
@router.get("/offers", dependencies=guard)
def offers(q: str | None = None, store: str | None = None, matched: str | None = None,
           active: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100),
           session: Session = Depends(get_session)):
    stmt = select(StoreProduct)
    if q:
        q = q.strip()
        if q.isdigit():
            stmt = stmt.where(or_(StoreProduct.barcode == q, StoreProduct.id == int(q),
                                  StoreProduct.product_id == int(q), StoreProduct.external_id.contains(q)))
        else:
            conds = []
            for words in query_variants(q)[:1]:
                conds.append(and_(*[func.lower(StoreProduct.name).contains(w) for w in words]))
            stmt = stmt.where(or_(*conds)) if conds else stmt
    if store:
        stmt = stmt.where(StoreProduct.store_id == _store(session, store).id)
    if matched == "yes":
        stmt = stmt.where(StoreProduct.match_method.is_not(None))
    elif matched == "no":
        stmt = stmt.where(StoreProduct.match_method.is_(None))
    elif matched == "manual":
        stmt = stmt.where(StoreProduct.match_locked.is_(True))
    if active == "yes":
        stmt = stmt.where(StoreProduct.is_active.is_(True))
    elif active == "no":
        stmt = stmt.where(StoreProduct.is_active.is_(False))
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    ctx = Ctx(session)
    rows = list(session.scalars(stmt.order_by(StoreProduct.id.desc()).offset((page - 1) * page_size).limit(page_size)))
    items = []
    for sp in rows:
        d = offer_json(sp, ctx, full=True)
        d["product_id"] = sp.product_id
        items.append(d)
    return {"items": items, "total": total, "page": page, "pages": (total + page_size - 1) // page_size}


CLICK_SORTS = {"card", "store", "recent", "name"}


@router.get("/clicks", dependencies=guard)
def product_clicks(q: str | None = None, segment: str | None = None, only: str | None = None,
                   sort: str = "card", page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                   session: Session = Depends(get_session)):
    """Все товары с бессрочными счётчиками: клики по товару на сайте и переходы в магазины
    (services/clicks.py). Объединённые карточки показываются, только если по ним были клики."""
    card = func.coalesce(ProductStat.card_clicks, 0)
    out = func.coalesce(ProductStat.store_clicks, 0)
    stmt = (select(Product.id, Product.name, Product.is_active, Product.merged_into_id, Product.best_price,
                   Category.name, Category.segment, card.label("card"), out.label("store"),
                   ProductStat.last_card_at, ProductStat.last_store_at, ProductStat.first_at)
            .select_from(Product)
            .outerjoin(ProductStat, ProductStat.product_id == Product.id)
            .outerjoin(Category, Category.id == Product.category_id)
            .where(or_(Product.merged_into_id.is_(None), ProductStat.product_id.is_not(None))))
    if q and q.strip():
        q = q.strip()
        if q.isdigit():
            stmt = stmt.where(or_(Product.id == int(q), Product.barcode == q))
        else:
            # search_text — нормализованный текст карточки (нижний регистр, ё→е), как в поиске на сайте
            words = (query_variants(q) or [[q.lower()]])[0]
            stmt = stmt.where(and_(*[Product.search_text.contains(w) for w in words]))
    if segment == "tech":
        stmt = stmt.where(Category.segment == "tech")
    elif segment == "grocery":
        stmt = stmt.where(or_(Category.segment.is_(None), Category.segment != "tech"))
    if only == "clicked":
        stmt = stmt.where(or_(card > 0, out > 0))
    total = session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    last = func.coalesce(ProductStat.last_store_at, ProductStat.last_card_at)
    order = {
        "card": (card.desc(), out.desc(), Product.id),
        "store": (out.desc(), card.desc(), Product.id),
        "recent": (last.is_(None), last.desc(), Product.id),
        "name": (Product.name, Product.id),
    }[sort if sort in CLICK_SORTS else "card"]
    rows = session.execute(stmt.order_by(*order).offset((page - 1) * page_size).limit(page_size)).all()
    ids = [row[0] for row in rows]
    by_store: dict[int, list] = {}
    if ids:
        for pid, code, n in session.execute(
                select(ProductStoreClick.product_id, ProductStoreClick.store_code, ProductStoreClick.clicks)
                .where(ProductStoreClick.product_id.in_(ids)).order_by(ProductStoreClick.clicks.desc())):
            by_store.setdefault(pid, []).append({"store": code, "clicks": n})
    items = [{
        "id": pid, "name": name, "is_active": active, "merged_into_id": merged, "best_price": r(best),
        "category": cat, "segment": seg or "grocery", "card_clicks": int(c or 0), "store_clicks": int(s or 0),
        "last_card_at": iso(lc), "last_store_at": iso(ls), "first_at": iso(fa), "stores": by_store.get(pid, []),
    } for pid, name, active, merged, best, cat, seg, c, s, lc, ls, fa in rows]

    sums = session.execute(select(func.coalesce(func.sum(ProductStat.card_clicks), 0),
                                  func.coalesce(func.sum(ProductStat.store_clicks), 0),
                                  func.count(), func.min(ProductStat.first_at))).one()
    stores = [{"store": code, "clicks": int(n)} for code, n in session.execute(
        select(ProductStoreClick.store_code, func.sum(ProductStoreClick.clicks))
        .group_by(ProductStoreClick.store_code).order_by(func.sum(ProductStoreClick.clicks).desc()))]
    backfill = session.get(AppSetting, "clicks_backfilled_at")
    return {
        "items": items, "total": total, "page": page, "pages": (total + page_size - 1) // page_size,
        "totals": {"card_clicks": int(sums[0]), "store_clicks": int(sums[1]), "products": int(sums[2]),
                   "since": iso(sums[3]), "counting_since": backfill.value if backfill else None},
        "stores": stores,
    }


@router.get("/products/{product_id}", dependencies=guard)
def admin_product(product_id: int, session: Session = Depends(get_session)):
    p = session.get(Product, product_id)
    if p is None:
        raise HTTPException(404, "Карточка не найдена")
    ctx = Ctx(session)
    offers_ = list(session.scalars(select(StoreProduct).where(StoreProduct.product_id == p.id)))
    cat = ctx.categories.get(p.category_id) if p.category_id else None
    return {
        "id": p.id, "name": p.name, "brand": p.brand, "size_text": p.size_text, "image_url": p.image_url,
        "category": cat.slug if cat else None, "is_hidden": p.is_hidden, "is_active": p.is_active,
        "name_locked": p.name_locked, "category_locked": p.category_locked, "merged_into_id": p.merged_into_id,
        "best_price": r(p.best_price), "has_comparison": p.has_comparison,
        "offers": [offer_json(o, ctx, full=True) for o in offers_],
        "categories": [{"slug": c.slug, "name": c.name} for c in sorted(ctx.categories.values(), key=lambda c: c.sort_order)],
    }


class ProductUpdate(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=500)
    category: str | None = None
    is_hidden: bool | None = None
    unlock_name: bool = False


@router.patch("/products/{product_id}", dependencies=guard)
def update_product(product_id: int, body: ProductUpdate, session: Session = Depends(get_session)):
    p = session.get(Product, product_id)
    if p is None:
        raise HTTPException(404, "Карточка не найдена")
    if body.name is not None:
        p.name = body.name.strip()
        p.name_locked = True
    if body.unlock_name:
        p.name_locked = False
    if body.category is not None:
        cat = session.scalar(select(Category).where(Category.slug == body.category))
        if cat is None:
            raise HTTPException(400, "Нет такой категории")
        p.category_id = cat.id
        p.category_locked = True
    if body.is_hidden is not None:
        p.is_hidden = body.is_hidden
    product_service.recompute(session, {p.id})
    session.commit()
    log_event("info", "admin", f"Изменена карточка #{p.id}", body.model_dump_json(exclude_none=True))
    return {"ok": True}


class UnlinkIn(BaseModel):
    offer_id: int


@router.post("/match/unlink", dependencies=guard)
def unlink(body: UnlinkIn, session: Session = Depends(get_session)):
    sp = session.get(StoreProduct, body.offer_id)
    if sp is None:
        raise HTTPException(404, "Предложение не найдено")
    old_pid = sp.product_id
    siblings = list(session.scalars(select(StoreProduct).where(
        StoreProduct.product_id == old_pid, StoreProduct.id != sp.id))) if old_pid else []
    if not siblings:
        raise HTTPException(400, "Предложение и так не объединено с другими")
    for other in siblings:
        a, b = sorted((sp.id, other.id))
        if session.scalar(select(MatchBlock).where(MatchBlock.a_id == a, MatchBlock.b_id == b)) is None:
            session.add(MatchBlock(a_id=a, b_id=b))
    new = Product(name=sp.name, search_text="")
    session.add(new)
    session.flush()
    sp.product_id = new.id
    sp.match_locked = True
    sp.match_method = None
    sp.match_score = None
    if len(siblings) == 1:
        siblings[0].match_method = None
        siblings[0].match_score = None
    product_service.recompute(session, {new.id, old_pid})
    session.commit()
    log_event("info", "admin", f"Разъединено: предложение #{sp.id} отделено от карточки #{old_pid}",
              f"новая карточка #{new.id}")
    return {"ok": True, "new_product_id": new.id}


class LinkIn(BaseModel):
    offer_id: int
    product_id: int


def _link(session: Session, sp: StoreProduct, target: Product) -> int | None:
    members = list(session.scalars(select(StoreProduct).where(StoreProduct.product_id == target.id)))
    if any(m.store_id == sp.store_id and m.id != sp.id for m in members):
        raise HTTPException(409, "В этой карточке уже есть предложение того же магазина")
    old_pid = sp.product_id
    for m in members:
        a, b = sorted((sp.id, m.id))
        session.execute(delete(MatchBlock).where(MatchBlock.a_id == a, MatchBlock.b_id == b))
    sp.product_id = target.id
    for m in members + [sp]:
        m.match_locked = True
        m.match_method = "manual"
        m.match_score = None
    session.execute(delete(MatchSuggestion).where(or_(MatchSuggestion.a_id == sp.id, MatchSuggestion.b_id == sp.id)))
    session.flush()
    if old_pid and old_pid != target.id:
        left = session.scalar(select(func.count()).select_from(StoreProduct).where(StoreProduct.product_id == old_pid))
        if not left:
            old = session.get(Product, old_pid)
            if old is not None:
                old.merged_into_id = target.id
                old.is_active = False
    product_service.recompute(session, {target.id} | ({old_pid} if old_pid else set()))
    return old_pid


@router.post("/match/link", dependencies=guard)
def link(body: LinkIn, session: Session = Depends(get_session)):
    sp = session.get(StoreProduct, body.offer_id)
    target = session.get(Product, body.product_id)
    if sp is None or target is None:
        raise HTTPException(404, "Предложение или карточка не найдены")
    if sp.product_id == target.id:
        raise HTTPException(400, "Предложение уже в этой карточке")
    old = _link(session, sp, target)
    session.commit()
    log_event("info", "admin", f"Объединено вручную: предложение #{sp.id} → карточка #{target.id}", f"из #{old}")
    return {"ok": True}


@router.post("/match/{offer_id}/unlock", dependencies=guard)
def unlock(offer_id: int, session: Session = Depends(get_session)):
    sp = session.get(StoreProduct, offer_id)
    if sp is None:
        raise HTTPException(404, "Предложение не найдено")
    sp.match_locked = False
    session.execute(delete(MatchBlock).where(or_(MatchBlock.a_id == sp.id, MatchBlock.b_id == sp.id)))
    _request_rematch(session)
    session.commit()
    log_event("info", "admin", f"Снята ручная фиксация с предложения #{sp.id}")
    return {"ok": True}


@router.get("/match/suggestions", dependencies=guard)
def suggestions(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
                session: Session = Depends(get_session)):
    total = _count(session, MatchSuggestion)
    ctx = Ctx(session)
    items = []
    for s in session.scalars(select(MatchSuggestion).order_by(MatchSuggestion.score.desc(), MatchSuggestion.id)
                             .offset(offset).limit(limit)):
        a, b = session.get(StoreProduct, s.a_id), session.get(StoreProduct, s.b_id)
        if a is None or b is None:
            continue
        da, db_ = offer_json(a, ctx, full=True), offer_json(b, ctx, full=True)
        da["product_id"], db_["product_id"] = a.product_id, b.product_id
        items.append({"id": s.id, "score": r(s.score, 3), "reason": s.reason, "a": da, "b": db_})
    return {"items": items, "total": total}


@router.post("/match/suggestions/{sid}/accept", dependencies=guard)
def accept_suggestion(sid: int, session: Session = Depends(get_session)):
    s = session.get(MatchSuggestion, sid)
    if s is None:
        raise HTTPException(404, "Предложение уже обработано")
    a, b = session.get(StoreProduct, s.a_id), session.get(StoreProduct, s.b_id)
    # Переносим предложение не из «основного» магазина в карточку другого
    keep, move = (a, b)
    target = session.get(Product, keep.product_id)
    if target is None:
        raise HTTPException(409, "Карточка не найдена")
    _link(session, move, target)
    session.execute(delete(MatchSuggestion).where(MatchSuggestion.id == sid))
    session.commit()
    log_event("info", "admin", f"Подтверждено совпадение #{a.id} + #{b.id}", f"карточка #{target.id}")
    return {"ok": True, "product_id": target.id}


@router.post("/match/suggestions/{sid}/reject", dependencies=guard)
def reject_suggestion(sid: int, session: Session = Depends(get_session)):
    s = session.get(MatchSuggestion, sid)
    if s is None:
        raise HTTPException(404, "Предложение уже обработано")
    a, b = sorted((s.a_id, s.b_id))
    if session.scalar(select(MatchBlock).where(MatchBlock.a_id == a, MatchBlock.b_id == b)) is None:
        session.add(MatchBlock(a_id=a, b_id=b))
    session.delete(s)
    session.commit()
    log_event("info", "admin", f"Отклонено совпадение #{a} + #{b}")
    return {"ok": True}


def _request_rematch(session: Session) -> None:
    row = session.get(AppSetting, "rematch_requested")
    if row is None:
        session.add(AppSetting(key="rematch_requested", value=iso(utcnow())))
    else:
        row.value = iso(utcnow())


@router.post("/match/rematch", dependencies=guard)
def rematch(session: Session = Depends(get_session)):
    _request_rematch(session)
    session.commit()
    log_event("info", "admin", "Запрошено пересопоставление всех товаров")
    return {"ok": True, "queued": True, "dispatch": _dispatch_external()}


# ------------------------------------------------------------------ пользователи и гости
EVENT_LABELS = {"visit": "Заход на сайт", "view": "Просмотр карточки", "store_click": "Переход в магазин",
                "search": "Поиск", "basket_add": "Добавление в корзину",
                "fav_add": "Добавление в избранное", "fav_remove": "Удаление из избранного"}
ACT_KINDS = ("visit", "view", "store_click", "search", "basket_add")  # общие для гостей и аккаунтов


def _kind_sums(model) -> list:
    return [func.sum(case((model.kind == k, 1), else_=0)).label(k) for k in ACT_KINDS]


def _activity(session: Session, model, owner_col, owner_id: int) -> dict:
    """Действия одного посетителя (аккаунта или гостя): счётчики, товары, поиски, лента."""
    ctx = Ctx(session)
    tracked = session.execute(
        select(model.product_id, Product.name, func.count().label("n"),
               func.sum(case((model.kind == "view", 1), else_=0)),
               func.sum(case((model.kind == "store_click", 1), else_=0)),
               func.sum(case((model.kind == "basket_add", 1), else_=0)),
               func.max(model.created_at))
        .join(Product, Product.id == model.product_id)
        .where(owner_col == owner_id, model.kind.in_(("view", "store_click", "basket_add")))
        .group_by(model.product_id, Product.name).order_by(func.count().desc()).limit(20)).all()
    searches = session.execute(
        select(model.query, func.count(), func.max(model.created_at))
        .where(owner_col == owner_id, model.kind == "search")
        .group_by(model.query).order_by(func.count().desc()).limit(15)).all()
    events = session.execute(
        select(model, Product.name).outerjoin(Product, Product.id == model.product_id)
        .where(owner_col == owner_id).order_by(model.created_at.desc(), model.id.desc()).limit(150)).all()
    by_kind = dict(session.execute(select(model.kind, func.count()).where(owner_col == owner_id)
                                   .group_by(model.kind)).all())
    return {
        "counts": {k: int(v) for k, v in by_kind.items()},
        "tracked": [{"product_id": pid, "name": name, "total": int(n), "views": int(v or 0), "clicks": int(c or 0),
                     "basket": int(b or 0), "last_at": iso(t)} for pid, name, n, v, c, b, t in tracked],
        "searches": [{"query": qq, "count": int(n), "last_at": iso(t)} for qq, n, t in searches],
        "events": [{"kind": e.kind, "label": EVENT_LABELS.get(e.kind, e.kind), "product_id": e.product_id,
                    "product_name": name, "store": ctx.store_code(e.store_id), "query": e.query,
                    "created_at": iso(e.created_at)} for e, name in events],
    }


@router.get("/users", dependencies=guard)
def users_list(q: str | None = Query(None, max_length=100), page: int = Query(1, ge=1, le=10000),
               page_size: int = Query(30, ge=1, le=100), session: Session = Depends(get_session)):
    since = utcnow() - timedelta(days=30)
    favs = select(Favorite.user_id, func.count().label("n")).group_by(Favorite.user_id).subquery()
    evs = (select(UserEvent.user_id, func.sum(case((UserEvent.kind != "visit", 1), else_=0)).label("n"),
                  func.sum(case((UserEvent.kind == "store_click", 1), else_=0)).label("clicks"),
                  func.sum(case((UserEvent.kind == "visit", 1), else_=0)).label("visits"))
           .where(UserEvent.created_at >= since).group_by(UserEvent.user_id).subquery())
    stmt = select(User, favs.c.n, evs.c.n, evs.c.clicks, evs.c.visits).outerjoin(favs, favs.c.user_id == User.id) \
        .outerjoin(evs, evs.c.user_id == User.id)
    if q and q.strip():
        stmt = stmt.where(User.email.like(f"%{q.strip().lower()}%"))
    total = session.scalar(select(func.count()).select_from(User).where(
        User.email.like(f"%{q.strip().lower()}%") if q and q.strip() else True)) or 0
    rows = session.execute(stmt.order_by(func.coalesce(User.last_seen_at, User.created_at).desc(), User.id.desc())
                           .offset((page - 1) * page_size).limit(page_size)).all()
    top = session.execute(
        select(Favorite.product_id, Product.name, func.count().label("n"))
        .join(Product, Product.id == Favorite.product_id).group_by(Favorite.product_id, Product.name)
        .order_by(func.count().desc(), Favorite.product_id).limit(10)).all()
    return {
        "items": [{"id": u.id, "email": u.email, "created_at": iso(u.created_at), "last_seen_at": iso(u.last_seen_at),
                   "is_active": u.is_active, "favorites": int(nf or 0), "events_30d": int(ne or 0),
                   "store_clicks_30d": int(nc or 0), "visits_30d": int(nv or 0)} for u, nf, ne, nc, nv in rows],
        "total": total, "page": page, "page_size": page_size,
        "totals": {"users": session.scalar(select(func.count()).select_from(User)) or 0,
                   "active_30d": session.scalar(select(func.count()).select_from(User)
                                                .where(User.last_seen_at >= since)) or 0,
                   "favorites": session.scalar(select(func.count()).select_from(Favorite)) or 0},
        "top_favorites": [{"product_id": pid, "name": name, "users": int(n)} for pid, name, n in top],
    }


@router.get("/users/{user_id}", dependencies=guard)
def user_detail(user_id: int, session: Session = Depends(get_session)):
    u = session.get(User, user_id)
    if u is None:
        raise HTTPException(404, "Пользователь не найден")
    favs = session.execute(
        select(Favorite, Product.name, Product.best_price, Product.is_active)
        .join(Product, Product.id == Favorite.product_id).where(Favorite.user_id == u.id)
        .order_by(Favorite.created_at.desc())).all()
    return {
        "user": {"id": u.id, "email": u.email, "created_at": iso(u.created_at), "last_login_at": iso(u.last_login_at),
                 "last_seen_at": iso(u.last_seen_at), "is_active": u.is_active},
        "favorites": [{"product_id": f.product_id, "name": name, "added_at": iso(f.created_at),
                       "price_at_add": r(f.price_at_add), "price_now": r(price), "is_active": bool(active)}
                      for f, name, price, active in favs],
        **_activity(session, UserEvent, UserEvent.user_id, u.id),
    }


@router.get("/guests", dependencies=guard)
def guests_list(device: str | None = Query(None, pattern="^(mobile|tablet|desktop)$"),
                page: int = Query(1, ge=1, le=10000), page_size: int = Query(30, ge=1, le=100),
                session: Session = Depends(get_session)):
    """Гости — посетители без аккаунта (анонимно, по случайному номеру браузера)."""
    since = utcnow() - timedelta(days=30)
    evs = (select(GuestEvent.visitor_id, *_kind_sums(GuestEvent))
           .where(GuestEvent.created_at >= since).group_by(GuestEvent.visitor_id).subquery())
    cond = [Visitor.device == device] if device else []
    rows = session.execute(
        select(Visitor, *[evs.c[k] for k in ACT_KINDS]).outerjoin(evs, evs.c.visitor_id == Visitor.id).where(*cond)
        .order_by(Visitor.last_seen_at.desc(), Visitor.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    devices = dict(session.execute(select(Visitor.device, func.count()).where(Visitor.last_seen_at >= since)
                                   .group_by(Visitor.device)).all())
    return {
        "items": [{"id": v.id, "device": v.device, "created_at": iso(v.created_at), "last_seen_at": iso(v.last_seen_at),
                   **{f"{k}_30d": int(n or 0) for k, n in zip(ACT_KINDS, rest)}} for v, *rest in rows],
        "total": session.scalar(select(func.count()).select_from(Visitor).where(*cond)) or 0,
        "page": page, "page_size": page_size,
        "totals": {"guests": session.scalar(select(func.count()).select_from(Visitor)) or 0,
                   "active_30d": sum(devices.values()),
                   "new_30d": session.scalar(select(func.count()).select_from(Visitor)
                                             .where(Visitor.created_at >= since)) or 0,
                   "devices_30d": {d: int(devices.get(d, 0)) for d in visitors.DEVICES}},
    }


@router.get("/guests/{visitor_id}", dependencies=guard)
def guest_detail(visitor_id: int, session: Session = Depends(get_session)):
    v = session.get(Visitor, visitor_id)
    if v is None:
        raise HTTPException(404, "Гость не найден")
    return {"guest": {"id": v.id, "device": v.device, "created_at": iso(v.created_at),
                      "last_seen_at": iso(v.last_seen_at)},
            **_activity(session, GuestEvent, GuestEvent.visitor_id, v.id)}


AUDIENCE_DAYS = (7, 30, 90)


@router.get("/audience", dependencies=guard)
def audience(days: int = Query(30), session: Session = Depends(get_session)):
    """Гости и зарегистрированные вместе: сколько их, что делают, что смотрят и ищут — с разбивкой."""
    if days not in AUDIENCE_DAYS:
        raise HTTPException(400, "Период может быть 7, 30 или 90 дней")
    since = local_midnight_utc(days - 1)
    sides = {"guests": (GuestEvent, GuestEvent.visitor_id), "users": (UserEvent, UserEvent.user_id)}

    metrics = {"people": {}, **{k: {} for k in ACT_KINDS}}
    first_day = to_local(since).date()
    by_day = {(first_day + timedelta(days=i)).isoformat(): {"guests": set(), "users": set()} for i in range(days)}
    products: dict[int, dict] = {}
    searches: dict[str, dict] = {}
    for side, (model, owner) in sides.items():
        period = model.created_at >= since
        metrics["people"][side] = session.scalar(select(func.count(owner.distinct())).where(period)) or 0
        kinds = dict(session.execute(select(model.kind, func.count()).where(period).group_by(model.kind)).all())
        for k in ACT_KINDS:
            metrics[k][side] = int(kinds.get(k, 0))
        # уникальные посетители по местным дням (в Python: одинаково для SQLite и PostgreSQL)
        for oid, at in session.execute(select(owner, model.created_at).where(period)
                                       .execution_options(yield_per=5000)):
            day = by_day.get(to_local(at).date().isoformat())
            if day is not None:
                day[side].add(oid)
        for pid, v, c, b in session.execute(
                select(model.product_id, *[func.sum(case((model.kind == k, 1), else_=0))
                                           for k in ("view", "store_click", "basket_add")])
                .where(period, model.product_id.is_not(None), model.kind.in_(("view", "store_click", "basket_add")))
                .group_by(model.product_id)):
            p = products.setdefault(pid, {"product_id": pid})
            p[side] = {"views": int(v or 0), "clicks": int(c or 0), "basket": int(b or 0)}
        for qq, n in session.execute(select(model.query, func.count())
                                     .where(period, model.kind == "search", model.query.is_not(None))
                                     .group_by(model.query)):
            key = qq.lower()  # «Молоко» и «молоко» — один запрос (lower() в SQLite не знает кириллицу)
            searches.setdefault(key, {"query": key, "guests": 0, "users": 0})[side] += int(n)

    empty = {"views": 0, "clicks": 0, "basket": 0}
    for p in products.values():
        p.setdefault("guests", dict(empty))
        p.setdefault("users", dict(empty))
        p["total"] = sum(p["guests"].values()) + sum(p["users"].values())
    top = sorted(products.values(), key=lambda x: (-x["total"], x["product_id"]))[:15]
    names = dict(session.execute(select(Product.id, Product.name)
                                 .where(Product.id.in_([p["product_id"] for p in top]))).all()) if top else {}
    for p in top:
        p["name"] = names.get(p["product_id"])
    devices = dict(session.execute(select(Visitor.device, func.count()).where(Visitor.last_seen_at >= since)
                                   .group_by(Visitor.device)).all())
    return {
        "days": days, "since": iso(since),
        "metrics": {k: {"guests": int(v.get("guests", 0)), "users": int(v.get("users", 0))}
                    for k, v in metrics.items()},
        "new": {"guests": session.scalar(select(func.count()).select_from(Visitor)
                                         .where(Visitor.created_at >= since)) or 0,
                "users": session.scalar(select(func.count()).select_from(User).where(User.created_at >= since)) or 0},
        "by_day": [{"date": d, "guests": len(x["guests"]), "users": len(x["users"])} for d, x in by_day.items()],
        "top_products": top,
        "top_searches": sorted(searches.values(), key=lambda x: (-(x["guests"] + x["users"]), x["query"]))[:20],
        "guest_devices": {d: int(devices.get(d, 0)) for d in visitors.DEVICES},
    }
