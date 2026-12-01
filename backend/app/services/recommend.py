"""Персональные рекомендации для пользователя с аккаунтом.

Только факты из каталога, без «магии»:
  1. товары из избранного, на которые сейчас скидка;
  2. более дешёвая замена бренда для товаров из избранного (services/similar.py);
  3. скидки в категориях, которые пользователь чаще смотрит и добавляет в избранное.
Скидки, которые не прошли проверку по истории цен (цена не снизилась или скидка завышена,
services/discounts.py), в рекомендации не попадают.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ..models import Category, Favorite, Product, StoreProduct, User, UserEvent
from ..timeutil import utcnow
from . import discounts, similar
from .users import in_stock_condition

INTEREST_DAYS = 60
EVENT_WEIGHT = {"view": 1, "store_click": 2, "fav_add": 3}


def _visible():
    return and_(Product.is_active.is_(True), Product.is_hidden.is_(False), Product.merged_into_id.is_(None))


def _bad_discount(session: Session, product_ids: list[int]) -> set[int]:
    """Товары, у которых самая большая скидка не прошла проверку (no_drop / inflated)."""
    offers = list(session.scalars(select(StoreProduct).where(StoreProduct.product_id.in_(product_ids),
                                                             StoreProduct.is_active.is_(True))))
    checks = discounts.checks_for(session, offers)
    best: dict[int, tuple[float, str]] = {}
    for o in offers:
        res = checks.get(o.id)
        if res and (o.product_id not in best or (o.discount_pct or 0) > best[o.product_id][0]):
            best[o.product_id] = (o.discount_pct or 0, res["status"])
    return {pid for pid, (_d, status) in best.items() if status in (discounts.NO_DROP, discounts.INFLATED)}


def interest_categories(session: Session, user: User, fav_ids: list[int], limit: int = 3) -> list[int]:
    score: Counter = Counter()
    if fav_ids:
        for cid in session.scalars(select(Product.category_id).where(Product.id.in_(fav_ids))):
            if cid:
                score[cid] += 3
    since = utcnow() - timedelta(days=INTEREST_DAYS)
    rows = session.execute(select(UserEvent.kind, Product.category_id)
                           .join(Product, Product.id == UserEvent.product_id)
                           .where(UserEvent.user_id == user.id, UserEvent.created_at >= since,
                                  UserEvent.kind.in_(list(EVENT_WEIGHT))))
    for kind, cid in rows:
        if cid:
            score[cid] += EVENT_WEIGHT.get(kind, 0)
    return [cid for cid, _ in score.most_common(limit)]


def for_user(session: Session, user: User) -> dict:
    """Разделы рекомендаций: [{key, title, sub, items: [{product_id, reason, ...}]}]."""
    favs = list(session.scalars(select(Favorite).where(Favorite.user_id == user.id)
                                .order_by(Favorite.created_at.desc())))
    fav_ids = [f.product_id for f in favs]
    sections = []

    # 1. Избранное со скидкой
    if fav_ids:
        rows = list(session.scalars(select(Product).where(
            Product.id.in_(fav_ids), _visible(), in_stock_condition(), Product.max_discount_pct.is_not(None),
            Product.is_markdown.is_(False)).order_by(Product.max_discount_pct.desc())))
        bad = _bad_discount(session, [p.id for p in rows]) if rows else set()
        items = [{"product_id": p.id, "reason": f"В избранном · скидка −{round(p.max_discount_pct)}%"}
                 for p in rows if p.id not in bad]
        if items:
            sections.append({"key": "fav_discounts", "title": "Скидки на ваше избранное",
                             "sub": "Товары из избранного, которые сейчас продаются со скидкой", "items": items[:12]})

    # 2. Замена бренда для избранного
    if fav_ids:
        prods = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(fav_ids[:20]), _visible()))}
        items = []
        for pid in fav_ids[:20]:
            p = prods.get(pid)
            if p is None:
                continue
            subs = similar.substitutes(session, p, limit=1)
            if subs and subs[0]["product_id"] not in fav_ids:
                s = subs[0]
                items.append({"product_id": s["product_id"], "match": s, "instead_of": {"id": p.id, "name": p.name},
                              "reason": f"Вместо «{p.name}»: дешевле на {_money(s['savings_abs'])}"
                                        + ("" if s["same_size"] else f" в пересчёте на {s['base_size_text']}")})
        items.sort(key=lambda x: -x["match"]["savings_abs"])
        if items:
            sections.append({"key": "cheaper_brand", "title": "Можно сэкономить, сменив бренд",
                             "sub": "Похожие товары других брендов дешевле в пересчёте на ту же фасовку",
                             "items": items[:12]})

    # 3. Скидки в интересных категориях
    cats = interest_categories(session, user, fav_ids)
    if cats:
        names = {c.id: c.name for c in session.scalars(select(Category).where(Category.id.in_(cats)))}
        cand = list(session.scalars(select(Product).where(
            _visible(), in_stock_condition(), Product.category_id.in_(cats), Product.max_discount_pct >= 10,
            Product.is_markdown.is_(False), Product.id.not_in(fav_ids or [0]))
            .order_by(Product.has_comparison.desc(), Product.max_discount_pct.desc()).limit(60)))
        bad = _bad_discount(session, [p.id for p in cand]) if cand else set()
        per_cat: Counter = Counter()
        items = []
        for p in cand:
            if p.id in bad or per_cat[p.category_id] >= 4:
                continue
            per_cat[p.category_id] += 1
            items.append({"product_id": p.id,
                          "reason": f"Вы интересуетесь разделом «{names.get(p.category_id, '')}» · −{round(p.max_discount_pct)}%"})
        if items:
            sections.append({"key": "category_deals", "title": "Скидки в ваших разделах",
                             "sub": "По товарам, которые вы смотрите и добавляете в избранное",
                             "items": items[:12]})
    return {"sections": sections, "has_signals": bool(fav_ids or cats)}


def _money(v: float) -> str:
    """1234.5 → «1 234,5 ₸» (как на сайте: пробел между тысячами, запятая в дробной части)."""
    s = f"{v:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")
    return f"{s} ₸"
