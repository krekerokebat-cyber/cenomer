"""Проверка честности скидок.

Магазин пишет старую цену сам, и она не всегда была настоящей. Поэтому скидка сверяется
с ценами, которые сервис сам видел до начала акции: опорная цена — самая низкая цена
товара в этом магазине за 30 дней до начала акции (так же считают в Евросоюзе по директиве
Omnibus). Акции, начавшиеся до начала наблюдения, проверить нельзя — так и сообщается.

Итог проверки:
  real        — цена действительно ниже, чем до акции, примерно на заявленный процент;
  inflated    — цена снизилась, но заметно меньше, чем обещает ярлык (старая цена завышена);
  no_drop     — цена не стала ниже, чем была в течение 30 дней до акции;
  unverified  — не с чем сравнить: товар появился уже со скидкой или наблюдали меньше суток.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import PriceHistory, StoreProduct
from ..timeutil import iso, utcnow

LOOKBACK = timedelta(days=30)        # окно перед акцией, в котором ищется опорная цена
MIN_COVERAGE = timedelta(hours=24)   # сколько нужно наблюдать товар до акции, чтобы судить
TOLERANCE_PP = 3.0                   # допуск на округление процента на ярлыке, п.п.
MIN_REAL_DROP = 1.0                  # снижение меньше 1% не считается снижением

REAL, INFLATED, NO_DROP, UNVERIFIED = "real", "inflated", "no_drop", "unverified"
STATUSES = (REAL, INFLATED, NO_DROP, UNVERIFIED)


@dataclass(frozen=True)
class HistPoint:
    t: datetime
    price: float | None
    old_price: float | None
    event: str


def is_discounted(price: float | None, old_price: float | None) -> bool:
    return bool(price) and bool(old_price) and old_price > price + 0.005


def check_discount(points: Iterable[HistPoint], price: float | None, old_price: float | None,
                   now: datetime) -> dict | None:
    """Проверяет текущую скидку предложения по его истории цен. None — скидки сейчас нет."""
    if not is_discounted(price, old_price):
        return None
    pts = sorted(points, key=lambda p: p.t)
    claimed = (old_price - price) / old_price * 100

    # Отрезки истории: цена держится до следующей точки (последняя — до текущего момента).
    segs = []
    for i, p in enumerate(pts):
        end = pts[i + 1].t if i + 1 < len(pts) else now
        known = p.event != "disappeared" and p.price is not None
        segs.append((p.t, max(end, p.t), p.price, p.old_price is not None, known))

    # Начало текущей акции — начало непрерывного отрезка со скидкой в конце истории.
    start = None
    i = len(segs) - 1
    while i >= 0 and segs[i][4] and segs[i][3]:
        start = segs[i][0]
        i -= 1
    if start is None:
        start = now  # в истории ещё нет точки со скидкой — акция только что началась

    win_from = start - LOOKBACK
    reference = None
    coverage = timedelta(0)
    for t0, t1, seg_price, _disc, known in segs:
        if not known or t0 >= start:
            continue
        a, b = max(t0, win_from), min(t1, start)
        if b <= a:
            continue
        coverage += b - a
        reference = seg_price if reference is None else min(reference, seg_price)

    info = {
        "claimed_pct": round(claimed, 1),
        "promo_start": iso(start),
        "window_days": LOOKBACK.days,
        "observed_days": round(coverage / timedelta(days=1), 1),
    }
    if reference is None or coverage < MIN_COVERAGE:
        first = pts[0].t if pts else None
        info["status"] = UNVERIFIED
        info["reason"] = "since_start" if first is None or first >= start else "short"
        return info

    real = (reference - price) / reference * 100
    info["reference_price"] = round(reference, 2)
    info["real_pct"] = round(real, 1)
    if real < MIN_REAL_DROP:
        info["status"] = NO_DROP
    elif real + TOLERANCE_PP < claimed:
        info["status"] = INFLATED
    else:
        info["status"] = REAL
    return info


def _chunks(seq: list, size: int = 900):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def load_points(session: Session, offer_ids: list[int]) -> dict[int, list[HistPoint]]:
    """История цен предложений (только нужные поля, частями — для длинных списков)."""
    out: dict[int, list[HistPoint]] = defaultdict(list)
    for chunk in _chunks(list(offer_ids)):
        rows = session.execute(
            select(PriceHistory.store_product_id, PriceHistory.recorded_at, PriceHistory.price,
                   PriceHistory.old_price, PriceHistory.event)
            .where(PriceHistory.store_product_id.in_(chunk)))
        for sid, t, price, old, event in rows:
            out[sid].append(HistPoint(t, price, old, event))
    return out


def checks_for(session: Session, offers: Iterable[StoreProduct], now: datetime | None = None) -> dict[int, dict]:
    """Проверки для всех предложений со скидкой из списка: {id предложения: результат}."""
    now = now or utcnow()
    disc = [o for o in offers if o.is_active and is_discounted(o.price, o.old_price)]
    if not disc:
        return {}
    points = load_points(session, [o.id for o in disc])
    out = {}
    for o in disc:
        res = check_discount(points.get(o.id, []), o.price, o.old_price, now)
        if res:
            out[o.id] = res
    return out
