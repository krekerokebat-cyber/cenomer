"""Личный индекс инфляции: как изменилась стоимость товаров из избранного пользователя.

Метод (как индекс потребительских цен с постоянной корзиной):
  * корзина — по одной единице каждого товара из избранного;
  * цена товара в момент t — самая низкая цена среди магазинов, где он продавался в момент t
    (последняя известная точка истории не позже t; исчезнувшие из каталога предложения не считаются);
  * в расчёт входят товары, у которых есть цена и в начале периода, и сейчас;
  * индекс = стоимость корзины в момент t / стоимость в начале периода × 100.
Начало периода не раньше начала наблюдения: если история короче периода, это видно в ответе.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product, StoreProduct
from ..timeutil import iso, utcnow
from .discounts import load_points

PERIODS = (7, 30, 90, 365)


def _grid(base: datetime, now: datetime) -> list[datetime]:
    step = timedelta(hours=6) if now - base <= timedelta(days=3) else timedelta(days=1)
    pts, t = [], base
    while t < now - step / 4:
        pts.append(t)
        t += step
    pts.append(now)
    return pts


def _prices_on_grid(points: list, grid: list[datetime]) -> list[float | None]:
    """Цена предложения в каждой точке сетки (None — ещё не продавалось или исчезло)."""
    pts = sorted(points, key=lambda p: p.t)
    out, j, cur = [], 0, None
    for gt in grid:
        while j < len(pts) and pts[j].t <= gt:
            cur = None if pts[j].event == "disappeared" else pts[j].price
            j += 1
        out.append(cur)
    return out


def personal_index(session: Session, product_ids: list[int], days: int, now: datetime | None = None) -> dict:
    now = now or utcnow()
    since = now - timedelta(days=days)
    empty = {"days": days, "from": iso(since), "to": iso(now), "panel": 0, "points": [], "items": [],
             "change_pct": None, "cost_start": None, "cost_now": None, "observed_from": None}
    if not product_ids:
        return empty
    offers = defaultdict(list)
    for oid, pid in session.execute(select(StoreProduct.id, StoreProduct.product_id)
                                    .where(StoreProduct.product_id.in_(product_ids))):
        offers[pid].append(oid)
    points = load_points(session, [o for lst in offers.values() for o in lst])
    first = min((p.t for lst in points.values() for p in lst), default=None)
    if first is None:
        return empty
    base = max(since, first)
    grid = _grid(base, now)
    names = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(product_ids)))}
    series: dict[int, list[float | None]] = {}
    for pid in product_ids:
        per_offer = [_prices_on_grid(points.get(oid, []), grid) for oid in offers.get(pid, [])]
        if not per_offer:
            continue
        series[pid] = [min((v for v in col if v is not None), default=None) for col in zip(*per_offer)]
    panel = [pid for pid, s in series.items() if s[0] and s[-1]]
    items = []
    for pid in product_ids:
        p = names.get(pid)
        s = series.get(pid)
        start, cur = (s[0], s[-1]) if s else (None, None)
        items.append({"product_id": pid, "name": p.name if p else None, "image_url": p.image_url if p else None,
                      "size_text": p.size_text if p else None, "in_index": pid in panel,
                      "price_start": start, "price_now": cur,
                      "change_pct": round((cur / start - 1) * 100, 1) if start and cur else None})
    items.sort(key=lambda x: (not x["in_index"], -(x["change_pct"] or 0)))
    if not panel:
        return dict(empty, items=items, observed_from=iso(first), **{"from": iso(base)})
    costs = []
    for gi in range(len(grid)):
        # товар, у которого в момент t нет цены (временно исчез), берётся по последней известной цене
        total = 0.0
        for pid in panel:
            v = series[pid][gi]
            if v is None:
                v = next((x for x in reversed(series[pid][:gi]) if x is not None), series[pid][0])
            total += v
        costs.append(total)
    base_cost = costs[0]
    return {
        "days": days, "from": iso(base), "to": iso(now), "observed_from": iso(first),
        "period_clipped": base > since, "panel": len(panel),
        "points": [{"t": iso(t), "value": round(c / base_cost * 100, 3)} for t, c in zip(grid, costs)],
        "change_pct": round((costs[-1] / base_cost - 1) * 100, 2),
        "cost_start": round(base_cost, 2), "cost_now": round(costs[-1], 2), "items": items,
    }
