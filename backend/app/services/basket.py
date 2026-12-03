"""Умная корзина: стоимость списка товаров в каждом магазине и самый дешёвый вариант покупки.

Корзина хранится в браузере посетителя (список id товаров и количеств) и приходит в запросе;
на сервере ничего не сохраняется. Товар считается доступным в магазине, если предложение
активно, у него есть цена и магазин не сообщает, что товара нет в наличии.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product, Store, StoreProduct
from ..timeutil import iso
from . import assortment

MAX_ITEMS = 100
MAX_QTY = 99


def parse_items(raw: str) -> list[tuple[int, int]]:
    """'12:2,15,40:1' → [(12, 2), (15, 1), (40, 1)]; повторы складываются, мусор пропускается."""
    out: dict[int, int] = {}
    for part in (raw or "").split(","):
        m = re.fullmatch(r"\s*(\d{1,9})(?::(\d{1,3}))?\s*", part)
        if not m:
            continue
        pid, qty = int(m.group(1)), int(m.group(2) or 1)
        if qty < 1:
            continue
        out[pid] = min(MAX_QTY, out.get(pid, 0) + qty)
        if len(out) >= MAX_ITEMS:
            break
    return list(out.items())


def _resolve(session: Session, ids: list[int]) -> dict[int, Product]:
    """id из корзины → актуальная карточка (с учётом объединённых карточек)."""
    found = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(ids)))} if ids else {}
    out = {}
    for pid in ids:
        p = found.get(pid)
        hops = 0
        while p is not None and p.merged_into_id and hops < 5:
            p = session.get(Product, p.merged_into_id)
            hops += 1
        if p is not None and not p.is_hidden:
            out[pid] = p
    return out


def _available(o: StoreProduct, store_ids: set[int] | None = None) -> bool:
    return (o.is_active and o.price is not None and o.is_available is not False
            and (store_ids is None or o.store_id in store_ids))


def compute(session: Session, items: list[tuple[int, int]], store_ids: set[int] | None = None) -> dict:
    """store_ids — «Мои магазины» из настроек посетителя: остальные магазины не считаются
    ни в итогах по магазинам, ни в самом дешёвом варианте покупки. None — все магазины."""
    all_stores = list(session.scalars(select(Store).order_by(Store.id)))
    by_id = {s.id: s for s in all_stores}
    products = _resolve(session, [pid for pid, _ in items])
    real_ids = sorted({p.id for p in products.values()})
    offers: dict[int, list[StoreProduct]] = {}
    if real_ids:
        for sp in session.scalars(select(StoreProduct).where(StoreProduct.product_id.in_(real_ids))):
            offers.setdefault(sp.product_id, []).append(sp)
    # Магазины тех разделов (продукты, техника), к которым относятся товары корзины: в корзине
    # продуктов не нужны итоги по магазинам техники, где этих товаров не бывает, и наоборот
    kinds = {by_id[sp.store_id].kind or "grocery" for lst in offers.values() for sp in lst if sp.store_id in by_id}
    stores = [s for s in all_stores if (store_ids is None or s.id in store_ids)
              and (not kinds or (s.kind or "grocery") in kinds)]
    # Связи «в ассортименте» (как в карточках): учитываются, только если товар продаётся сам
    extras = assortment.load_extras(session, real_ids)

    totals = {s.id: {"total": 0.0, "available": 0, "missing": []} for s in stores}
    optimal = {"total": 0.0, "available": 0, "missing": [], "split": {}}
    out_items = []
    last_checked = None
    for req_id, qty in items:
        p = products.get(req_id)
        if p is None:
            out_items.append({"requested_id": req_id, "product_id": None, "qty": qty, "found": False})
            optimal["missing"].append(req_id)
            for t in totals.values():
                t["missing"].append(req_id)
            continue
        avail = [o for o in offers.get(p.id, []) if _available(o, store_ids)]
        links: dict[int, dict] = {}
        if avail:
            for e in extras.get(p.id, ()):
                if _available(e.offer, store_ids):
                    avail.append(e.offer)
                    links[e.offer.id] = ({"kind": "variants", "count": len(e.members)} if e.kind == assortment.VARIANTS
                                         else {"kind": "assortment", "product_id": e.offer.product_id})
        avail.sort(key=lambda o: (o.price, o.id))
        best = avail[0] if avail else None
        per_store = {}
        for o in avail:
            if o.store_id not in per_store:  # самое дешёвое предложение магазина
                per_store[o.store_id] = o
            if o.last_checked_at and (last_checked is None or o.last_checked_at > last_checked):
                last_checked = o.last_checked_at
        for sid, t in totals.items():
            o = per_store.get(sid)
            if o is None:
                t["missing"].append(req_id)
            else:
                t["total"] += o.price * qty
                t["available"] += 1
        if best is None:
            optimal["missing"].append(req_id)
        else:
            optimal["total"] += best.price * qty
            optimal["available"] += 1
            sp_ = optimal["split"].setdefault(best.store_id, {"count": 0, "total": 0.0})
            sp_["count"] += 1
            sp_["total"] += best.price * qty
        out_items.append({
            "requested_id": req_id, "product_id": p.id, "qty": qty, "found": True,
            "name": p.name, "image_url": p.image_url, "size_text": p.size_text,
            "best_store": by_id[best.store_id].code if best else None,
            "best_price": _r(best.price) if best else None,
            "line_total": _r(best.price * qty) if best else None,
            "best_link": links.get(best.id) if best else None,
            "offers": [{
                "store": by_id[o.store_id].code, "price": _r(o.price), "old_price": _r(o.old_price),
                "discount_pct": _r(o.discount_pct, 1), "promo_ends": iso(o.promo_ends),
                "is_available": o.is_available, "url": o.url, "link": links.get(o.id),
            } for o in sorted(per_store.values(), key=lambda o: (o.price, o.store_id))],
        })

    n = len(items)
    out_stores = []
    for s in stores:
        t = totals[s.id]
        out_stores.append({"code": s.code, "name": s.name, "color": s.color, "total": _r(t["total"]),
                           "available": t["available"], "missing": t["missing"],
                           "complete": n > 0 and t["available"] == n})
    complete = [s for s in out_stores if s["complete"]]
    best_single = min(complete, key=lambda s: s["total"]) if complete else None
    split = [{"store": by_id[sid].code, "count": v["count"], "total": _r(v["total"])}
             for sid, v in sorted(optimal["split"].items(), key=lambda kv: -kv[1]["total"])]
    savings = None
    if best_single and optimal["available"] == n:
        savings = _r(best_single["total"] - optimal["total"])
    return {
        "items": out_items,
        "stores": out_stores,
        "optimal": {"total": _r(optimal["total"]), "available": optimal["available"],
                    "missing": optimal["missing"], "split": split},
        "best_single": {"store": best_single["code"], "total": best_single["total"]} if best_single else None,
        "savings_vs_single": savings,
        "last_checked_at": iso(last_checked),
    }


def _r(v: float | None, nd: int = 2):
    if v is None:
        return None
    v = round(float(v), nd)
    return int(v) if v.is_integer() else v
