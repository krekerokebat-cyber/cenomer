"""Аккаунты посетителей: пароли, сессии, избранное и журнал действий.

Пароли хранятся только в виде хеша scrypt (стандартная библиотека Python) с солью.
Сессия — случайный токен в cookie (HttpOnly); в базе лежит только его SHA-256, поэтому
утечка базы не даёт войти под чужим аккаунтом.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..models import BasketItem, Favorite, Product, StoreProduct, User, UserEvent, UserSession
from ..timeutil import utcnow

SESSION_COOKIE = "ck_session"
SESSION_DAYS = 30
SEEN_EVERY = timedelta(minutes=10)     # как часто обновлять «был на сайте» (меньше записей в базу)
MAX_FAVORITES = 300
BASKET_MAX = 100                       # как в браузере (lib.js)
BASKET_QTY_MAX = 99
EVENT_KEEP_DAYS = 365                  # журнал действий хранится год
EVENT_DEDUP = timedelta(seconds=30)    # повтор того же действия чаще не записывается
PASSWORD_MIN = 8
PASSWORD_MAX = 200

_EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}")
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def normalize_email(email: str) -> str | None:
    e = (email or "").strip().lower()
    if len(e) > 254 or not _EMAIL_RE.fullmatch(e):
        return None
    return e


def password_problem(password: str) -> str | None:
    if len(password or "") < PASSWORD_MIN:
        return f"Пароль должен быть не короче {PASSWORD_MIN} символов"
    if len(password) > PASSWORD_MAX:
        return "Слишком длинный пароль"
    return None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), dklen=len(base64.b64decode(dk)),
                             n=int(n), r=int(r), p=int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, base64.b64decode(dk))


# Одинаковое время ответа для существующего и несуществующего email: иначе по задержке
# можно узнать, зарегистрирован ли адрес
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(session: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    now = utcnow()
    session.add(UserSession(user_id=user.id, token_hash=_token_hash(token), created_at=now,
                            expires_at=now + timedelta(days=SESSION_DAYS)))
    # заодно удаляются истёкшие сессии этого пользователя
    session.execute(delete(UserSession).where(UserSession.user_id == user.id, UserSession.expires_at < now))
    return token


def user_by_token(session: Session, token: str | None) -> User | None:
    if not token or len(token) > 100:
        return None
    now = utcnow()
    row = session.execute(select(User, UserSession).join(UserSession, UserSession.user_id == User.id)
                          .where(UserSession.token_hash == _token_hash(token))).first()
    if row is None:
        return None
    user, us = row
    if us.expires_at < now or not user.is_active:
        return None
    if user.last_seen_at is None or now - user.last_seen_at > SEEN_EVERY:
        user.last_seen_at = now
        session.commit()
    return user


def drop_session(session: Session, token: str | None) -> None:
    if token:
        session.execute(delete(UserSession).where(UserSession.token_hash == _token_hash(token)))
        session.commit()


def authenticate(session: Session, email: str, password: str) -> User | None:
    e = normalize_email(email)
    user = session.scalar(select(User).where(User.email == e)) if e else None
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    if not verify_password(password, user.password_hash) or not user.is_active:
        return None
    return user


# ---------------------------------------------------------------------------- избранное

def in_stock_condition():
    """Карточку можно купить хотя бы в одном магазине (как в подборках на главной).
    IN, а не коррелированный EXISTS: SQLite для EXISTS выбирал индекс по is_active и перебирал
    все предложения для каждой карточки (секунды на категорию); IN выполняется один раз."""
    return Product.id.in_(select(StoreProduct.product_id).where(
        StoreProduct.product_id.is_not(None), StoreProduct.is_active.is_(True), StoreProduct.price.is_not(None),
        (StoreProduct.is_available.is_(None)) | (StoreProduct.is_available.is_(True))))


def is_available(session: Session, product_id: int) -> bool:
    return bool(session.scalar(select(func.count()).select_from(Product)
                               .where(Product.id == product_id, Product.is_active.is_(True), in_stock_condition())))


def favorite_ids(session: Session, user_id: int) -> list[int]:
    return list(session.scalars(select(Favorite.product_id).where(Favorite.user_id == user_id)
                                .order_by(Favorite.created_at.desc())))


def add_favorite(session: Session, user: User, product: Product) -> bool:
    """True — добавлен, False — уже был в избранном."""
    if session.scalar(select(Favorite.id).where(Favorite.user_id == user.id, Favorite.product_id == product.id)):
        return False
    count = session.scalar(select(func.count()).select_from(Favorite).where(Favorite.user_id == user.id)) or 0
    if count >= MAX_FAVORITES:
        raise ValueError(f"В избранном может быть не больше {MAX_FAVORITES} товаров")
    session.add(Favorite(user_id=user.id, product_id=product.id, created_at=utcnow(),
                         price_at_add=product.best_price, was_available=is_available(session, product.id)))
    return True


def remove_favorite(session: Session, user: User, product_id: int) -> bool:
    res = session.execute(delete(Favorite).where(Favorite.user_id == user.id, Favorite.product_id == product_id))
    return res.rowcount > 0


# ---------------------------------------------------------------------------- корзина и настройки

def basket_items(session: Session, user_id: int) -> list[dict]:
    """Корзина в порядке добавления — в том же виде, что хранит браузер: [{id, qty}]."""
    rows = session.execute(select(BasketItem.product_id, BasketItem.qty).where(BasketItem.user_id == user_id)
                           .order_by(BasketItem.added_at, BasketItem.id))
    return [{"id": pid, "qty": qty} for pid, qty in rows]


def change_basket(session: Session, user: User, changes: list[tuple[int, int]]) -> None:
    """Правки с устройства: новое количество товара (0 — убрать из корзины). Количество задаётся
    целиком, а не прибавляется, поэтому повторная отправка тех же правок ничего не удваивает.
    Несуществующие товары и всё сверх BASKET_MAX позиций пропускаются."""
    rows = {b.product_id: b for b in session.scalars(select(BasketItem).where(BasketItem.user_id == user.id))}
    clamp = lambda q: max(0, min(BASKET_QTY_MAX, int(q)))  # noqa: E731
    # сначала считаем итоговую корзину, потом одним проходом приводим к ней базу
    want = {pid: b.qty for pid, b in rows.items()}
    for pid, qty in changes:
        want.pop(pid, None)
        if clamp(qty) > 0:
            want[pid] = clamp(qty)
    new_ids = [pid for pid in want if pid not in rows]
    known = set(session.scalars(select(Product.id).where(Product.id.in_(new_ids)))) if new_ids else set()
    room = BASKET_MAX - sum(1 for pid in want if pid in rows)
    now = utcnow()
    for pid, b in rows.items():
        if pid not in want:
            session.delete(b)
        elif b.qty != want[pid]:
            b.qty = want[pid]
    for pid in new_ids:
        if pid in known and room > 0:
            session.add(BasketItem(user_id=user.id, product_id=pid, qty=want[pid], added_at=now))
            room -= 1


def load_prefs(user: User) -> dict | None:
    """Настройки из аккаунта; None — ещё ни разу не сохранялись (тогда сайт берёт их с устройства)."""
    try:
        data = json.loads(user.prefs) if user.prefs else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def save_prefs(user: User, prefs: dict) -> None:
    user.prefs = json.dumps(prefs, ensure_ascii=False)


# ---------------------------------------------------------------------------- журнал действий

EVENT_KINDS = {"visit", "view", "store_click", "search", "basket_add", "fav_add", "fav_remove"}
CLIENT_KINDS = ("visit", "view", "store_click", "search", "basket_add")  # что может прислать сайт
VISIT_GAP = timedelta(minutes=30)  # новый заход — если перед ним полчаса не было никаких действий


def record_event(session: Session, model, owner_col, owner_id: int, kind: str, product_id: int | None = None,
                 store_id: int | None = None, query: str | None = None, now: datetime | None = None) -> bool:
    """Запись в журнал действий: UserEvent (owner_col — user_id) или GuestEvent (visitor_id).
    Повтор того же действия чаще раза в 30 секунд не пишется; заход — только после получаса тишины."""
    if kind not in EVENT_KINDS:
        return False
    now = now or utcnow()
    query = (query or "").strip()[:100] or None
    if kind == "visit":
        cond = [model.created_at >= now - VISIT_GAP]
    else:
        cond = [model.kind == kind, model.created_at >= now - EVENT_DEDUP,
                model.product_id.is_(None) if product_id is None else model.product_id == product_id,
                model.query.is_(None) if query is None else model.query == query]
        if kind == "store_click":  # переход в другой магазин с той же карточки — отдельное действие
            cond.append(model.store_id.is_(None) if store_id is None else model.store_id == store_id)
    if session.scalar(select(model.id).where(owner_col == owner_id, *cond).limit(1)):
        return False
    session.add(model(**{owner_col.key: owner_id}, kind=kind, product_id=product_id, store_id=store_id,
                      query=query, created_at=now))
    return True


def log_user_event(session: Session, user: User, kind: str, product_id: int | None = None,
                   store_id: int | None = None, query: str | None = None, now: datetime | None = None) -> bool:
    return record_event(session, UserEvent, UserEvent.user_id, user.id, kind, product_id, store_id, query, now)


def prune_events(session: Session, now: datetime | None = None) -> int:
    """Журнал старше года удаляется — и у аккаунтов, и у гостей (вместе с гостями, не заходившими год)."""
    from ..models import GuestEvent, Visitor

    now = now or utcnow()
    old = now - timedelta(days=EVENT_KEEP_DAYS)
    res = session.execute(delete(UserEvent).where(UserEvent.created_at < old)
                          .execution_options(synchronize_session=False))
    guests = session.execute(delete(GuestEvent).where(GuestEvent.created_at < old)
                             .execution_options(synchronize_session=False))
    stale = select(Visitor.id).where(Visitor.last_seen_at < old)
    session.execute(delete(GuestEvent).where(GuestEvent.visitor_id.in_(stale))
                    .execution_options(synchronize_session=False))
    session.execute(delete(Visitor).where(Visitor.last_seen_at < old).execution_options(synchronize_session=False))
    session.execute(delete(UserSession).where(UserSession.expires_at < now)
                    .execution_options(synchronize_session=False))
    return (res.rowcount or 0) + (guests.rowcount or 0)


def delete_account(session: Session, user: User) -> None:
    """Удаляет аккаунт и всё, что с ним связано (сессии, избранное, корзина, уведомления, журнал)."""
    from ..models import Notification

    for model in (UserSession, Favorite, BasketItem, Notification, UserEvent):
        session.execute(delete(model).where(model.user_id == user.id))
    session.delete(user)


def touch_login(session: Session, user: User) -> None:
    now = utcnow()
    session.execute(update(User).where(User.id == user.id).values(last_login_at=now, last_seen_at=now))
