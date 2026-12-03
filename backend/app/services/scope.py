"""«Мои магазины» и «Только в наличии»: каталог, подборки и корзина в пределах выбранных магазинов.

Выбор хранится в браузере посетителя (страница «Настройки») и приходит параметром
scope=magnum,arbuz. На сервере ничего не сохраняется.

Агрегаты карточки в базе (лучшая цена, экономия, скидка, цена за кг) посчитаны по всем
магазинам (services/products.py::_aggregate). Для выбранных магазинов они пересчитываются:
- в запросе — для фильтров и сортировки (подзапрос по предложениям выбранных магазинов);
- в ответе — для показа карточки (rescope_card, по тем же правилам, что и _aggregate).

Связи «в ассортименте» (services/assortment.py) в запросе учитываются только как признак
«есть с чем сравнить»: для сортировки по цене берутся собственные предложения карточки.
Для таких карточек сортировка «По экономии» использует экономию, посчитанную по всем магазинам.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import and_, case, false, func, or_, select
from sqlalchemy.orm import Session, aliased

from ..models import Product, Store, StoreProduct
from . import assortment


@dataclass
class Scope:
    ids: list[int]
    codes: set[str]


def parse(session: Session, raw: str | None, segment: str | None = None) -> Scope | None:
    """Коды магазинов через запятую → Scope. None — ограничения нет: параметр пустой,
    коды неизвестны или выбраны все магазины.
    segment — раздел сайта (grocery | tech): учитываются только магазины этого раздела, поэтому
    выбор «Моих магазинов» среди продуктовых не скрывает раздел «Техника», и наоборот."""
    codes = {c.strip() for c in (raw or "").split(",") if c.strip()}
    if not codes:
        return None
    stores = list(session.scalars(select(Store)))
    if segment:
        stores = [s for s in stores if (s.kind or "grocery") == segment]
    chosen = [s for s in stores if s.code in codes]
    if not chosen or len(chosen) == len(stores):
        return None
    return Scope(ids=[s.id for s in chosen], codes={s.code for s in chosen})


def store_ids_any_segment(session: Session, raw: str | None) -> set[int] | None:
    """«Мои магазины» для корзины, где могут быть и продукты, и техника: в каждом разделе
    учитывается выбор посетителя, а если в разделе ничего не выбрано — все его магазины.
    None — ограничения нет."""
    if not (raw or "").strip():
        return None
    stores = list(session.scalars(select(Store)))
    out: set[int] = set()
    limited = False
    for seg in {(s.kind or "grocery") for s in stores}:
        sc = parse(session, raw, seg)
        if sc is None:
            out |= {s.id for s in stores if (s.kind or "grocery") == seg}
        else:
            out |= set(sc.ids)
            limited = True
    return out if limited else None


def _available(o):
    return or_(o.is_available.is_(None), o.is_available.is_(True))


# Условия ниже — некоррелированные «id IN (подзапрос)»: подзапрос выполняется один раз.
# Коррелированный EXISTS SQLite выполнял через индекс is_active и перебирал предложения
# заново для каждой карточки — на полном каталоге это минуты вместо долей секунды.

def in_stock(scope: Scope | None):
    """Есть хотя бы одно действующее предложение с ценой, которое магазин не отметил как «нет в наличии»
    (в выбранных магазинах, если они заданы)."""
    sp = aliased(StoreProduct)
    conds = [sp.product_id.is_not(None), sp.is_active.is_(True), sp.price.is_not(None), _available(sp)]
    if scope is not None:
        conds.append(sp.store_id.in_(scope.ids))
    return Product.id.in_(select(sp.product_id).where(*conds))


def offers_subquery(scope: Scope):
    """Агрегаты по собственным предложениям карточки в выбранных магазинах. Как в _aggregate,
    цена берётся по предложениям в наличии, а если таких нет — по всем действующим."""
    sp = StoreProduct
    avail = _available(sp)
    return (select(sp.product_id.label("pid"),
                   func.coalesce(func.min(case((avail, sp.price))), func.min(sp.price)).label("lo"),
                   func.coalesce(func.max(case((avail, sp.price))), func.max(sp.price)).label("hi"),
                   func.max(sp.discount_pct).label("disc"),
                   func.min(sp.unit_price).label("unit"),
                   func.count(func.distinct(case((avail, sp.store_id)))).label("n"))
            .where(sp.product_id.is_not(None), sp.is_active.is_(True), sp.price.is_not(None),
                   sp.store_id.in_(scope.ids))
            .group_by(sp.product_id)
            .subquery("scoped"))


def linked_ids(session: Session, scope: Scope) -> list[int]:
    """Карточки, которые можно сравнить по связи «в ассортименте» с предложением выбранного магазина.
    Таблица связей небольшая (десятки строк), поэтому список считается в Python по тем же правилам,
    что и в карточке (assortment.load_extras). В SQL соединение связей с предложениями SQLite
    выполнял полным перебором пар предложений."""
    ids = set(scope.ids)
    return sorted(pid for pid, extras in assortment.load_extras(session).items()
                  if any(e.offer.store_id in ids and e.offer.is_available is not False for e in extras))


@dataclass
class Keys:
    """Выражения для фильтров и сортировки в пределах выбранных магазинов."""
    lo: object
    disc: object
    unit: object
    savings: object
    comparable: object


def keys(session: Session, sc, scope: Scope) -> Keys:
    lids = linked_ids(session, scope)
    linked = Product.id.in_(lids) if lids else false()
    own_pair = sc.c.n >= 2
    savings = case((own_pair, (sc.c.hi - sc.c.lo) * 100.0 / func.nullif(sc.c.hi, 0)),
                   (and_(sc.c.n >= 1, linked), Product.savings_pct), else_=None)
    return Keys(lo=sc.c.lo, disc=sc.c.disc, unit=sc.c.unit, savings=savings,
                comparable=or_(own_pair, and_(sc.c.n >= 1, linked)))


def _r(v: float | None, nd: int = 2):
    if v is None:
        return None
    v = round(float(v), nd)
    return int(v) if v.is_integer() else v


def rescope_card(card: dict, codes: set[str]) -> dict:
    """Карточка (api/serializers.py::product_card) только с предложениями выбранных магазинов;
    лучшая цена, экономия, скидка и цена за кг пересчитываются по правилам _aggregate."""
    offers = [o for o in card.get("offers") or [] if o.get("store") in codes]
    own = [o for o in offers if not o.get("link") and o.get("price") is not None]
    available = [o for o in own if o.get("is_available") is not False]
    pool = available or own
    linked = ([o for o in offers if o.get("link") and o.get("price") is not None and o.get("is_available") is not False]
              if available else [])
    price_pool = pool + linked
    card["offers"] = offers
    card["active_offers"] = len(own)
    if price_pool:
        best = min(price_pool, key=lambda o: (o["price"], o["id"]))
        card["best_price"], card["best_store"] = best["price"], best["store"]
        card["max_price"] = max(o["price"] for o in price_pool)
    else:
        card["best_price"] = card["best_store"] = card["max_price"] = None
    stores = {o["store"] for o in available} | {o["store"] for o in linked}
    if len(stores) >= 2:
        hi, lo = card["max_price"], card["best_price"]
        card["has_comparison"] = True
        card["savings_abs"] = _r(hi - lo)
        card["savings_pct"] = _r((hi - lo) / hi * 100, 1) if hi else None
    else:
        card["has_comparison"] = False
        card["savings_abs"] = card["savings_pct"] = None
    discounts = [o["discount_pct"] for o in pool if o.get("discount_pct")]
    card["max_discount_pct"] = max(discounts) if discounts else None
    units = [(o["unit_price"], o.get("unit_label")) for o in price_pool if o.get("unit_price")]
    if units:
        card["unit_price"], card["unit_label"] = min(units, key=lambda u: u[0])
    else:
        card["unit_price"] = card["unit_label"] = None
    return card
