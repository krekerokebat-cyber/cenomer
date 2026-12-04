"""Схема базы данных."""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .timeutil import utcnow


class Store(Base):
    """Магазин-источник данных. Строка создаётся автоматически для каждого зарегистрированного парсера."""

    __tablename__ = "stores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100))
    base_url: Mapped[str] = mapped_column(String(255))
    color: Mapped[str | None] = mapped_column(String(16))
    # Раздел сайта: grocery — продукты (главная, каталог), tech — техника (раздел «Техника»).
    # Товары разных разделов не сопоставляются между собой.
    kind: Mapped[str] = mapped_column(String(8), default="grocery")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    update_interval_minutes: Mapped[int] = mapped_column(Integer, default=60)

    last_run_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_run_finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_status: Mapped[str | None] = mapped_column(String(20))
    last_error: Mapped[str | None] = mapped_column(Text)

    # Блокировка, чтобы один магазин не парсился двумя процессами одновременно
    running_run_id: Mapped[int | None] = mapped_column(Integer)
    lock_expires_at: Mapped[datetime | None] = mapped_column(DateTime)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Category(Base):
    """Единые категории сайта (категории магазинов приводятся к ним)."""

    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    segment: Mapped[str] = mapped_column(String(8), default="grocery")  # grocery | tech, как Store.kind


class Product(Base):
    """Карточка товара на сайте: группа одинаковых товаров из разных магазинов."""

    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(500))
    brand: Mapped[str | None] = mapped_column(String(200))
    size_value: Mapped[float | None] = mapped_column(Float)
    size_unit: Mapped[str | None] = mapped_column(String(8))
    size_text: Mapped[str | None] = mapped_column(String(64))
    barcode: Mapped[str | None] = mapped_column(String(20), index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    image_url: Mapped[str | None] = mapped_column(String(1000))
    search_text: Mapped[str] = mapped_column(Text, default="")

    # Денормализованные агрегаты для быстрых списков и сортировок
    active_offers: Mapped[int] = mapped_column(Integer, default=0)
    best_price: Mapped[float | None] = mapped_column(Float, index=True)
    best_store_id: Mapped[int | None] = mapped_column(ForeignKey("stores.id"))
    max_price: Mapped[float | None] = mapped_column(Float)
    savings_abs: Mapped[float | None] = mapped_column(Float)
    savings_pct: Mapped[float | None] = mapped_column(Float, index=True)
    max_discount_pct: Mapped[float | None] = mapped_column(Float, index=True)
    best_unit_price: Mapped[float | None] = mapped_column(Float)
    unit_label: Mapped[str | None] = mapped_column(String(16))
    has_comparison: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # Как получено сравнение: None — один и тот же товар в разных магазинах;
    # "assortment" — акция «в ассортименте» сравнивается с конкретными вариантами в других магазинах;
    # "variant" — конкретный вариант сравнивается с акцией «в ассортименте» другого магазина
    compare_via: Mapped[str | None] = mapped_column(String(16))
    store_mask: Mapped[str] = mapped_column(String(200), default="")  # ",magnum,arbuz," — для фильтра
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    is_markdown: Mapped[bool] = mapped_column(Boolean, default=False)  # только уценённые предложения
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    merged_into_id: Mapped[int | None] = mapped_column(Integer)
    name_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    category_locked: Mapped[bool] = mapped_column(Boolean, default=False)

    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_price_change_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    offers: Mapped[list["StoreProduct"]] = relationship(back_populates="product")
    category: Mapped[Category | None] = relationship()


class StoreProduct(Base):
    """Предложение конкретного магазина: товар, как он представлен в магазине, и его текущая цена."""

    __tablename__ = "store_products"
    __table_args__ = (UniqueConstraint("store_id", "external_id", name="uq_store_external"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"), index=True)
    external_id: Mapped[str] = mapped_column(String(120))
    source_id: Mapped[str | None] = mapped_column(String(64))  # id записи в системе магазина
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), index=True)

    name: Mapped[str] = mapped_column(String(500))
    brand: Mapped[str | None] = mapped_column(String(200))
    manufacturer: Mapped[str | None] = mapped_column(String(200))
    country: Mapped[str | None] = mapped_column(String(100))
    category_raw: Mapped[str | None] = mapped_column(String(300))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    barcode: Mapped[str | None] = mapped_column(String(20), index=True)
    size_value: Mapped[float | None] = mapped_column(Float)
    size_unit: Mapped[str | None] = mapped_column(String(8))
    size_text: Mapped[str | None] = mapped_column(String(64))
    is_weighted: Mapped[bool] = mapped_column(Boolean, default=False)
    url: Mapped[str | None] = mapped_column(String(1000))
    image_url: Mapped[str | None] = mapped_column(String(1000))

    price: Mapped[float | None] = mapped_column(Float)
    old_price: Mapped[float | None] = mapped_column(Float)
    discount_pct: Mapped[float | None] = mapped_column(Float)
    unit_price: Mapped[float | None] = mapped_column(Float)
    unit_label: Mapped[str | None] = mapped_column(String(16))
    promo_label: Mapped[str | None] = mapped_column(String(200))
    promo_starts: Mapped[date | None] = mapped_column(Date)
    promo_ends: Mapped[date | None] = mapped_column(Date)
    is_markdown: Mapped[bool] = mapped_column(Boolean, default=False)  # уценка по сроку годности
    is_available: Mapped[bool | None] = mapped_column(Boolean)  # None — магазин не сообщает
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    missing_runs: Mapped[int] = mapped_column(Integer, default=0)
    # Отпечаток описательных полей (название, бренд, фасовка, ссылки...): при повторном сборе
    # неизменившиеся поля не перечитываются из базы — экономия трафика с удалённой базой
    content_hash: Mapped[str | None] = mapped_column(String(32))

    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_changed_at: Mapped[datetime | None] = mapped_column(DateTime)
    disappeared_at: Mapped[datetime | None] = mapped_column(DateTime)

    match_method: Mapped[str | None] = mapped_column(String(20))  # barcode | auto | manual
    match_score: Mapped[float | None] = mapped_column(Float)
    match_locked: Mapped[bool] = mapped_column(Boolean, default=False)

    # Состав и пищевая ценность на 100 г — если магазин их публикует (Arbuz); нужны для подбора аналогов
    ingredients: Mapped[str | None] = mapped_column(Text)
    kcal: Mapped[float | None] = mapped_column(Float)
    protein: Mapped[float | None] = mapped_column(Float)
    fat: Mapped[float | None] = mapped_column(Float)
    carbs: Mapped[float | None] = mapped_column(Float)

    store: Mapped[Store] = relationship()
    product: Mapped[Product | None] = relationship(back_populates="offers")


class PriceHistory(Base):
    """Точки истории цены. Запись добавляется при первом появлении и при каждом изменении."""

    __tablename__ = "price_history"
    __table_args__ = (Index("ix_price_history_sp_time", "store_product_id", "recorded_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_product_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    price: Mapped[float | None] = mapped_column(Float)
    old_price: Mapped[float | None] = mapped_column(Float)
    discount_pct: Mapped[float | None] = mapped_column(Float)
    is_available: Mapped[bool | None] = mapped_column(Boolean)
    event: Mapped[str] = mapped_column(String(20))  # initial|price|discount|availability|disappeared|reappeared


class DiscountEpisode(Base):
    """История скидок: период действия каждой скидки."""

    __tablename__ = "discount_history"
    __table_args__ = (Index("ix_discount_sp_start", "store_product_id", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_product_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    price: Mapped[float | None] = mapped_column(Float)
    old_price: Mapped[float | None] = mapped_column(Float)
    discount_pct: Mapped[float | None] = mapped_column(Float)
    label: Mapped[str | None] = mapped_column(String(200))
    valid_until: Mapped[date | None] = mapped_column(Date)


class ScrapeRun(Base):
    """Запуск парсера (по расписанию или вручную)."""

    __tablename__ = "scrape_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_id: Mapped[int] = mapped_column(ForeignKey("stores.id"), index=True)
    trigger: Mapped[str] = mapped_column(String(16))  # schedule | manual
    status: Mapped[str] = mapped_column(String(16), index=True)  # queued|running|success|partial|failed|skipped
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    pages_fetched: Mapped[int] = mapped_column(Integer, default=0)
    items_seen: Mapped[int] = mapped_column(Integer, default=0)
    items_new: Mapped[int] = mapped_column(Integer, default=0)
    items_updated: Mapped[int] = mapped_column(Integer, default=0)
    price_changes: Mapped[int] = mapped_column(Integer, default=0)
    items_disappeared: Mapped[int] = mapped_column(Integer, default=0)
    errors_count: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)

    store: Mapped[Store] = relationship()


class LogEntry(Base):
    """Журнал событий и ошибок."""

    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(10), index=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    run_id: Mapped[int | None] = mapped_column(Integer, index=True)
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[str | None] = mapped_column(Text)


class MatchBlock(Base):
    """Пары предложений, которые запрещено объединять (ручная правка администратора)."""

    __tablename__ = "match_blocks"
    __table_args__ = (UniqueConstraint("a_id", "b_id", name="uq_match_block"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    a_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"))
    b_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StoredImage(Base):
    """Фото, которые сервис хранит сам: у A-Store фото товара есть только внутри каталога-картинки,
    поэтому при сборе оно вырезается и хранится здесь. Ключ — хеш содержимого."""

    __tablename__ = "stored_images"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    mime: Mapped[str] = mapped_column(String(32))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AssortmentLink(Base):
    """Акция «в ассортименте» (магазин не указывает вкус или вид) ↔ конкретный товар того же бренда
    и фасовки в другом магазине. Строится заново при каждом сопоставлении."""

    __tablename__ = "assortment_links"
    __table_args__ = (UniqueConstraint("offer_id", "product_id", name="uq_assortment_link"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MatchSuggestion(Base):
    """Вероятные совпадения, которые алгоритм не решился объединить автоматически."""

    __tablename__ = "match_suggestions"
    __table_args__ = (UniqueConstraint("a_id", "b_id", name="uq_match_suggestion"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    a_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"))
    b_id: Mapped[int] = mapped_column(ForeignKey("store_products.id", ondelete="CASCADE"))
    score: Mapped[float] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class User(Base):
    """Посетитель с аккаунтом. Регистрация необязательна: без неё доступно всё, кроме избранного,
    уведомлений, рекомендаций и личного индекса цен. Пароль хранится только в виде хеша scrypt."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    # настройки сайта, общие для всех устройств (JSON: мои магазины, только в наличии, сортировка)
    prefs: Mapped[str | None] = mapped_column(Text)


class UserSession(Base):
    """Сессия входа. В cookie лежит случайный токен, в базе — только его хеш."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class Favorite(Base):
    """Товар в избранном. price_at_add — лучшая цена в момент добавления;
    was_available — наличие при последней проверке (для уведомления «снова в продаже»)."""

    __tablename__ = "favorites"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_favorite"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    price_at_add: Mapped[float | None] = mapped_column(Float)
    was_available: Mapped[bool] = mapped_column(Boolean, default=True)


class BasketItem(Base):
    """Товар в корзине пользователя с аккаунтом: одна корзина на всех его устройствах.
    Без аккаунта корзина хранится только в браузере."""

    __tablename__ = "basket_items"
    __table_args__ = (UniqueConstraint("user_id", "product_id", name="uq_basket_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"))
    qty: Mapped[int] = mapped_column(Integer, default=1)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    """Уведомление на сайте (колокольчик в шапке)."""

    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user_time", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20))  # restock
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)


class UserEvent(Base):
    """Действия пользователя с аккаунтом: заход на сайт, просмотр карточки, переход в магазин, поиск,
    добавление в корзину, избранное. Нужны для рекомендаций и админ-панели."""

    __tablename__ = "user_events"
    __table_args__ = (Index("ix_user_events_user_time", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # visit | view | store_click | search | basket_add | fav_add | fav_remove
    kind: Mapped[str] = mapped_column(String(20))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    store_id: Mapped[int | None] = mapped_column(ForeignKey("stores.id", ondelete="SET NULL"))
    query: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Visitor(Base):
    """Посетитель без аккаунта (гость) — для статистики в админ-панели. Браузер получает случайный
    номер в cookie ck_vid; в базе лежит только его SHA-256. Почта, IP и полный User-Agent не хранятся,
    только тип устройства (телефон, планшет, компьютер)."""

    __tablename__ = "visitors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    device: Mapped[str] = mapped_column(String(10), default="desktop")  # mobile | tablet | desktop
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class GuestEvent(Base):
    """Действия гостя: те же виды, что у UserEvent, кроме избранного (оно только с аккаунтом)."""

    __tablename__ = "guest_events"
    __table_args__ = (Index("ix_guest_events_visitor_time", "visitor_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    visitor_id: Mapped[int] = mapped_column(ForeignKey("visitors.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # visit | view | store_click | search | basket_add
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id", ondelete="SET NULL"), index=True)
    store_id: Mapped[int | None] = mapped_column(ForeignKey("stores.id", ondelete="SET NULL"))
    query: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ProductStat(Base):
    """Накопительные счётчики товара для админ-панели: открытия карточки на сайте (клики по товару
    в каталоге, поиске, на главной) и переходы на сайт магазина. Хранятся бессрочно: журнал действий
    (UserEvent, GuestEvent) удаляется через год, а эти строки не удаляются никогда. Внешнего ключа
    нет намеренно — счётчик переживает объединение или удаление карточки; name — последнее название."""

    __tablename__ = "product_stats"

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str | None] = mapped_column(String(500))
    card_clicks: Mapped[int] = mapped_column(Integer, default=0)
    store_clicks: Mapped[int] = mapped_column(Integer, default=0)
    first_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_card_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_store_at: Mapped[datetime | None] = mapped_column(DateTime)


class ProductStoreClick(Base):
    """Переходы с карточки товара на сайт конкретного магазина (бессрочно, см. ProductStat)."""

    __tablename__ = "product_store_clicks"

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    store_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    last_at: Mapped[datetime | None] = mapped_column(DateTime)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
