"""API аккаунтов посетителей: регистрация (необязательная), вход, избранное, корзина и настройки
на всех устройствах, уведомления, журнал действий, персональные рекомендации и личный индекс инфляции."""
from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_session
from ..models import Favorite, Notification, Product, Store, User
from ..services import clicks, inflation, recommend, users, visitors
from ..services.logs import log_event
from ..timeutil import iso, utcnow
from . import auth
from .public import SORTS, _cards, _visible
from .serializers import Ctx

router = APIRouter(prefix="/api")

# ------------------------------------------------------------------ защита

_reg: dict[str, list[float]] = {}
_fails: dict[str, list[float]] = {}
_reg_lock = threading.Lock()
REG_PER_HOUR = 5
LOGIN_FAILS = 8          # неудачных входов с одного адреса за 10 минут
LOGIN_FAILS_TOTAL = 200  # со всех адресов (защита от перебора с многих адресов)
FAIL_WINDOW = 600


def _check_csrf(request: Request) -> None:
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "pricekz":
        raise HTTPException(403, "Запрос отклонён (CSRF)")


def current_user(request: Request, session: Session = Depends(get_session)) -> User | None:
    return users.user_by_token(session, request.cookies.get(users.SESSION_COOKIE))


def require_user(request: Request, user: User | None = Depends(current_user)) -> User:
    _check_csrf(request)
    if user is None:
        raise HTTPException(401, "Войдите в аккаунт")
    return user


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(users.SESSION_COOKIE, token, httponly=True, samesite="lax", secure=settings.cookie_secure,
                        max_age=users.SESSION_DAYS * 86400, path="/")


def _check_reg_rate(ip: str) -> None:
    now = time.time()
    with _reg_lock:
        hits = [t for t in _reg.get(ip, []) if now - t < 3600]
        if len(hits) >= REG_PER_HOUR:
            raise HTTPException(429, "Слишком много регистраций с этого адреса. Попробуйте через час.")
        hits.append(now)
        _reg[ip] = hits


def _check_login_rate(ip: str) -> None:
    """Свой счётчик неудачных входов: ошибки посетителей не блокируют вход администратора."""
    now = time.time()
    with _reg_lock:
        for key in (ip, "*"):
            _fails[key] = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
        if len(_fails[ip]) >= LOGIN_FAILS or len(_fails["*"]) >= LOGIN_FAILS_TOTAL:
            raise HTTPException(429, "Слишком много неудачных попыток. Попробуйте через 10 минут.")


def _login_failed(ip: str) -> None:
    with _reg_lock:
        now = time.time()
        _fails.setdefault(ip, []).append(now)
        _fails.setdefault("*", []).append(now)


def _me(session: Session, user: User | None) -> dict:
    if user is None:
        return {"user": None}
    unread = session.scalar(select(func.count()).select_from(Notification)
                            .where(Notification.user_id == user.id, Notification.read_at.is_(None))) or 0
    return {"user": {"id": user.id, "email": user.email, "created_at": iso(user.created_at)},
            "favorites": users.favorite_ids(session, user.id), "unread": unread,
            "basket": users.basket_items(session, user.id), "prefs": users.load_prefs(user)}


# ------------------------------------------------------------------ вход и регистрация

class Credentials(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=users.PASSWORD_MAX)


@router.get("/auth/me")
def me(session: Session = Depends(get_session), user: User | None = Depends(current_user)):
    return _me(session, user)


@router.post("/auth/register")
def register(body: Credentials, request: Request, response: Response, session: Session = Depends(get_session)):
    _check_csrf(request)
    email = users.normalize_email(body.email)
    if email is None:
        raise HTTPException(422, "Проверьте адрес электронной почты")
    problem = users.password_problem(body.password)
    if problem:
        raise HTTPException(422, problem)
    _check_reg_rate(auth.client_ip(request))
    if session.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "Этот адрес уже зарегистрирован. Войдите или используйте другой адрес.")
    now = utcnow()
    user = User(email=email, password_hash=users.hash_password(body.password), created_at=now,
                last_login_at=now, last_seen_at=now)
    session.add(user)
    session.flush()
    token = users.create_session(session, user)
    session.commit()
    _set_cookie(response, token)
    log_event("info", "users", "Новый пользователь зарегистрирован", f"id={user.id}")
    return _me(session, user)


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response, session: Session = Depends(get_session)):
    _check_csrf(request)
    ip = auth.client_ip(request)
    _check_login_rate(ip)
    user = users.authenticate(session, body.email, body.password)
    if user is None:
        _login_failed(ip)
        raise HTTPException(401, "Неверный адрес или пароль")
    with _reg_lock:
        _fails.pop(ip, None)
    token = users.create_session(session, user)
    users.touch_login(session, user)
    session.commit()
    _set_cookie(response, token)
    return _me(session, user)


@router.post("/auth/logout")
def logout(request: Request, response: Response, session: Session = Depends(get_session)):
    _check_csrf(request)
    users.drop_session(session, request.cookies.get(users.SESSION_COOKIE))
    response.delete_cookie(users.SESSION_COOKIE, path="/")
    return {"ok": True}


class DeleteIn(BaseModel):
    password: str = Field(..., min_length=1, max_length=users.PASSWORD_MAX)


@router.post("/auth/delete")
def delete_account(body: DeleteIn, response: Response, session: Session = Depends(get_session),
                   user: User = Depends(require_user)):
    """Удаление аккаунта со всеми данными (избранное, уведомления, журнал действий)."""
    if not users.verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Неверный пароль")
    users.delete_account(session, user)
    session.commit()
    response.delete_cookie(users.SESSION_COOKIE, path="/")
    log_event("info", "users", "Пользователь удалил аккаунт")
    return {"ok": True}


# ------------------------------------------------------------------ избранное

@router.get("/me/favorites")
def favorites(session: Session = Depends(get_session), user: User = Depends(require_user)):
    favs = list(session.scalars(select(Favorite).where(Favorite.user_id == user.id)
                                .order_by(Favorite.created_at.desc())))
    prods = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_([f.product_id for f in favs])))}
    rows = [prods[f.product_id] for f in favs if f.product_id in prods and not prods[f.product_id].is_hidden]
    cards = {c["id"]: c for c in _cards(session, rows, Ctx(session))}
    items = []
    for f in favs:
        c = cards.get(f.product_id)
        if c is None:
            continue
        p = prods[f.product_id]
        items.append(dict(c, favorite={
            "added_at": iso(f.created_at), "price_at_add": f.price_at_add,
            "available": bool(p.is_active and users.is_available(session, p.id)),
            "change_since_add_pct": round((p.best_price / f.price_at_add - 1) * 100, 1)
            if p.best_price and f.price_at_add else None}))
    return {"items": items}


@router.put("/me/favorites/{product_id}")
def add_favorite(product_id: int, session: Session = Depends(get_session), user: User = Depends(require_user)):
    p = session.get(Product, product_id)
    if p is None or p.is_hidden:
        raise HTTPException(404, "Товар не найден")
    while p.merged_into_id:  # карточка объединена с другой — в избранное идёт актуальная
        p = session.get(Product, p.merged_into_id)
    try:
        added = users.add_favorite(session, user, p)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if added:
        users.log_user_event(session, user, "fav_add", product_id=p.id)
    session.commit()
    return {"ok": True, "product_id": p.id, "favorites": users.favorite_ids(session, user.id)}


@router.delete("/me/favorites/{product_id}")
def remove_favorite(product_id: int, session: Session = Depends(get_session), user: User = Depends(require_user)):
    if users.remove_favorite(session, user, product_id):
        users.log_user_event(session, user, "fav_remove", product_id=product_id)
    session.commit()
    return {"ok": True, "favorites": users.favorite_ids(session, user.id)}


# ------------------------------------------------------------------ корзина и настройки на всех устройствах

class BasketLine(BaseModel):
    id: int = Field(..., ge=1)
    qty: int = Field(..., ge=0, le=999)


class BasketIn(BaseModel):
    changes: list[BasketLine] = Field(default_factory=list, max_length=200)


@router.post("/me/basket")
def basket_sync(body: BasketIn, session: Session = Depends(get_session), user: User = Depends(require_user)):
    """Правки корзины с устройства: [{id, qty}], qty 0 — убрать. Корзину, собранную до входа,
    сайт присылает так же (у совпадающих товаров — большее количество).
    Отвечает итоговой корзиной — её показывают все устройства этого аккаунта."""
    users.change_basket(session, user, [(x.id, x.qty) for x in body.changes])
    session.commit()
    return {"basket": users.basket_items(session, user.id)}


class PrefsIn(BaseModel):
    stores: list[str] | None = Field(None, max_length=50)
    inStock: bool = False
    sort: str = Field("relevance", max_length=20)


@router.put("/me/prefs")
def prefs_save(body: PrefsIn, session: Session = Depends(get_session), user: User = Depends(require_user)):
    """Настройки, общие для всех устройств: «Мои магазины», «Только в наличии», сортировка.
    Тема, размер шрифта, анимация и вид каталога остаются на каждом устройстве своими."""
    if body.sort not in SORTS:
        raise HTTPException(422, "Неизвестная сортировка")
    codes = set(session.scalars(select(Store.code)))
    stores = [c for c in dict.fromkeys(body.stores or []) if c in codes] or None
    users.save_prefs(user, {"stores": stores, "inStock": body.inStock, "sort": body.sort})
    session.commit()
    return {"prefs": users.load_prefs(user)}


# ------------------------------------------------------------------ уведомления

@router.get("/me/notifications")
def notifications(session: Session = Depends(get_session), user: User = Depends(require_user)):
    rows = list(session.scalars(select(Notification).where(Notification.user_id == user.id)
                                .order_by(Notification.created_at.desc(), Notification.id.desc()).limit(50)))
    return {"items": [{"id": n.id, "kind": n.kind, "product_id": n.product_id, "title": n.title, "body": n.body,
                       "created_at": iso(n.created_at), "read": n.read_at is not None} for n in rows]}


@router.post("/me/notifications/read")
def notifications_read(session: Session = Depends(get_session), user: User = Depends(require_user)):
    session.execute(update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
                    .values(read_at=utcnow()))
    session.commit()
    return {"ok": True}


# ------------------------------------------------------------------ журнал действий

class EventIn(BaseModel):
    kind: str = Field(..., max_length=20)
    product_id: int | None = Field(None, ge=1)
    store: str | None = Field(None, max_length=32)
    query: str | None = Field(None, max_length=100)


@router.post("/events", status_code=204)
def event(body: EventIn, request: Request, session: Session = Depends(get_session),
          user: User | None = Depends(current_user)):
    """Заходы, просмотры, переходы в магазины, поиски и добавления в корзину.
    Вошедшие — в журнал аккаунта (подборки «Для вас»). Гости — анонимно, по случайному номеру
    браузера в cookie ck_vid (см. services/visitors.py), только для статистики в админ-панели."""
    _check_csrf(request)
    done = Response(status_code=204)
    kind = body.kind
    if kind not in users.CLIENT_KINDS:
        return done
    product = session.get(Product, body.product_id) if body.product_id else None
    pid = product.id if product else None
    store_id = session.scalar(select(Store.id).where(Store.code == body.store)) if body.store else None
    store_code = body.store if store_id is not None else None
    query = (body.query or "").strip() if kind == "search" else None
    if (kind in ("view", "store_click", "basket_add") and pid is None) or (kind == "search" and not query):
        return done
    if kind == "visit":
        pid = store_id = None
    if user is not None:
        if users.log_user_event(session, user, kind, product_id=pid, store_id=store_id, query=query) and product:
            clicks.bump(session, kind, product, store_code)
        session.commit()
        return done

    if visitors.should_skip(request.headers):
        return done
    ip = auth.client_ip(request)
    if not visitors.allow(f"ev:{ip}", visitors.EVENTS_PER_MINUTE, 60):
        return done
    visitor = visitors.by_token(session, request.cookies.get(visitors.VISITOR_COOKIE))
    if visitor is None:
        if not visitors.allow(f"new:{ip}", visitors.NEW_PER_HOUR, 3600):
            return done
        visitor, token = visitors.create(session, request.headers.get("user-agent"))
        done.set_cookie(visitors.VISITOR_COOKIE, token, httponly=True, samesite="lax", secure=settings.cookie_secure,
                        max_age=visitors.VISITOR_DAYS * 86400, path="/")
    if visitors.log_guest_event(session, visitor, kind, product_id=pid, store_id=store_id, query=query) and product:
        clicks.bump(session, kind, product, store_code)
    session.commit()
    return done


# ------------------------------------------------------------------ рекомендации и индекс

@router.get("/me/recommendations")
def recommendations(session: Session = Depends(get_session), user: User = Depends(require_user)):
    data = recommend.for_user(session, user)
    ids = list(dict.fromkeys(it["product_id"] for s in data["sections"] for it in s["items"]))
    prods = list(session.scalars(select(Product).where(Product.id.in_(ids), _visible()))) if ids else []
    cards = {c["id"]: c for c in _cards(session, prods, Ctx(session))}
    sections = []
    for s in data["sections"]:
        items = [dict(cards[it["product_id"]], rec=it) for it in s["items"] if it["product_id"] in cards]
        if items:
            sections.append(dict(s, items=items))
    return {"sections": sections, "has_signals": data["has_signals"]}


@router.get("/me/inflation")
def my_inflation(days: int = Query(30), session: Session = Depends(get_session),
                 user: User = Depends(require_user)):
    if days not in inflation.PERIODS:
        raise HTTPException(400, "Период может быть 7, 30, 90 или 365 дней")
    ids = users.favorite_ids(session, user.id)
    return inflation.personal_index(session, ids, days)
