"""Акции «в ассортименте»: сравнение с конкретными вариантами в других магазинах.

Magnum публикует акции вида «Чипсы Lays в ассортименте 70 г»: цена действует на несколько
вкусов или видов, но на какие именно, магазин не указывает. Объединять такую акцию с одним
вкусом из другого магазина нельзя — это был бы случайный выбор. Поэтому строятся связи
«акция → конкретные товары другого магазина», если:

  * у товара тот же бренд и та же фасовка;
  * все слова названия акции (кроме бренда, фасовки и «в ассортименте») есть в названии
    товара: «Чипсы Lays в ассортименте 70 г» → «Чипсы Lays сыр, 70 г», но не «Курт 70 г»;
  * проценты и прочие числа в названиях не противоречат друг другу;
  * товар не уценён и сам не «в ассортименте» и не «ассорти».

Цены показываются как есть, с пометкой: в карточке акции — варианты другого магазина «от»
самой низкой цены; в карточке варианта — цена акции, вариант в которой магазин не уточняет.
Для экономии берётся самый дешёвый вариант, поэтому выгода акции не завышается.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AssortmentLink, StoreProduct
from ..normalize import clean, sizes_compatible, soft_overlap
from ..timeutil import utcnow

ANY_VARIANT_RE = re.compile(r"\bв\s+ассорт", re.I)  # «в ассортименте», «(цвет в ассортименте)»

ASSORTMENT = "assortment"  # в карточке варианта: акция «в ассортименте» другого магазина
VARIANTS = "variants"      # в карточке акции: конкретные варианты другого магазина


def is_any_variant(name: str | None) -> bool:
    return bool(name) and bool(ANY_VARIANT_RE.search(clean(name)))


# ---------------------------------------------------------------------------- построение связей

def find_links(items: Iterable, brands_ok: Callable) -> set[tuple[int, int]]:
    """Пары (id акции «в ассортименте», id карточки варианта). items — Item из matching.py."""
    sources = []
    by_size: dict[tuple, list] = defaultdict(list)
    for it in items:
        sp = it.sp
        key = it.parsed.size.key()
        if sp.is_markdown or sp.product_id is None or key is None:
            continue
        if is_any_variant(sp.name):
            if not it.parsed.multi_brand:
                sources.append(it)
        elif not it.parsed.assortment and not it.parsed.multi_brand:
            by_size[(key, it.parsed.size.per_kg)].append(it)
    out: set[tuple[int, int]] = set()
    for a in sources:
        pa = a.parsed
        words = pa.tokens - a.brand_parts
        if not words:
            continue  # «Chupa Chups в ассортименте» — непонятно, что именно сравнивать
        for b in by_size.get((pa.size.key(), pa.size.per_kg), ()):
            pb = b.parsed
            if b.store_id == a.store_id or b.sp.product_id == a.sp.product_id:
                continue
            if soft_overlap(words, pb.tokens - a.brand_parts) < len(words):
                continue
            if not sizes_compatible(pa.size, pb.size):
                continue
            if pa.percents and pb.percents and pa.percents != pb.percents:
                continue
            if pa.numbers and pb.numbers and pa.numbers != pb.numbers:
                continue
            if brands_ok(a, b) is not True:
                continue
            out.add((a.sp.id, b.sp.product_id))
    return out


def sync_links(session: Session, items: dict, brands_ok: Callable) -> set[int]:
    """Приводит таблицу связей к актуальному состоянию. Возвращает карточки, которые надо пересчитать."""
    want = find_links(items.values(), brands_ok)
    product_of = {i: it.sp.product_id for i, it in items.items()}
    touched: set[int] = set()
    have = {(link.offer_id, link.product_id): link for link in session.scalars(select(AssortmentLink))}
    for key, link in have.items():
        if key not in want:
            session.delete(link)
            touched.update((key[1], product_of.get(key[0])))
    now = utcnow()
    for key in want - set(have):
        session.add(AssortmentLink(offer_id=key[0], product_id=key[1], created_at=now))
        touched.update((key[1], product_of.get(key[0])))
    touched.discard(None)
    session.flush()
    return touched


# ---------------------------------------------------------------------------- использование связей

@dataclass
class Extra:
    """Предложение другого магазина, которое учитывается в карточке через связь «в ассортименте»."""
    kind: str                      # ASSORTMENT или VARIANTS
    offer: StoreProduct            # акция или самый дешёвый вариант магазина
    members: list[StoreProduct] = field(default_factory=list)  # для VARIANTS — все варианты магазина


def _link_rows(session: Session) -> list[tuple[int, int, int | None]]:
    """(id акции, карточка варианта, карточка акции). Таблица небольшая — читается целиком."""
    return list(session.execute(
        select(AssortmentLink.offer_id, AssortmentLink.product_id, StoreProduct.product_id)
        .join(StoreProduct, StoreProduct.id == AssortmentLink.offer_id)).all())


def expand_ids(session: Session, product_ids: set[int]) -> set[int]:
    """Добавляет к карточкам связанные с ними: при изменении цены варианта пересчитывается
    карточка акции, и наоборот."""
    out = set(product_ids)
    for _oid, variant_pid, group_pid in _link_rows(session):
        if variant_pid in product_ids or group_pid in product_ids:
            out.add(variant_pid)
            if group_pid:
                out.add(group_pid)
    return out


def _usable(o: StoreProduct) -> bool:
    return o.is_active and o.price is not None and not o.is_markdown


def load_extras(session: Session, product_ids: Iterable[int] | None = None) -> dict[int, list[Extra]]:
    """Предложения других магазинов по связям «в ассортименте» для карточек (None — для всех).

    Магазин, в котором у карточки уже есть своё предложение, не добавляется: точное совпадение
    всегда важнее связи «в ассортименте»."""
    want = set(product_ids) if product_ids is not None else None
    if want is not None and not want:
        return {}
    rows = [r for r in _link_rows(session) if want is None or r[1] in want or r[2] in want]
    if not rows:
        return {}
    offers = {o.id: o for o in session.scalars(
        select(StoreProduct).where(StoreProduct.id.in_({r[0] for r in rows})))}
    pids = {r[1] for r in rows} | {r[2] for r in rows if r[2]}
    own: dict[int, list[StoreProduct]] = defaultdict(list)
    for o in session.scalars(select(StoreProduct).where(StoreProduct.product_id.in_(pids))):
        own[o.product_id].append(o)

    def own_stores(pid: int) -> set[int]:
        return {o.store_id for o in own.get(pid, []) if _usable(o)}

    by_variant: dict[int, list[StoreProduct]] = defaultdict(list)
    by_group: dict[int, list[tuple[StoreProduct, int]]] = defaultdict(list)
    for oid, variant_pid, group_pid in rows:
        a = offers.get(oid)
        if a is None or not _usable(a):
            continue
        by_variant[variant_pid].append(a)
        if group_pid:
            by_group[group_pid].append((a, variant_pid))

    out: dict[int, list[Extra]] = defaultdict(list)
    # Карточка варианта: акция другого магазина (если акций одного магазина несколько — самая дешёвая)
    for pid, lst in by_variant.items():
        if want is not None and pid not in want:
            continue
        have, taken = own_stores(pid), set()
        for a in sorted(lst, key=lambda o: (o.price, o.id)):
            if a.store_id in have or a.store_id in taken:
                continue
            taken.add(a.store_id)
            out[pid].append(Extra(ASSORTMENT, a, [a]))
    # Карточка акции: варианты других магазинов, по магазину — от самого дешёвого
    for pid, lst in by_group.items():
        if want is not None and pid not in want:
            continue
        have = own_stores(pid)
        per_store: dict[int, dict[int, StoreProduct]] = defaultdict(dict)
        for a, variant_pid in lst:
            for o in own.get(variant_pid, []):
                if _usable(o) and o.store_id != a.store_id and o.store_id not in have:
                    per_store[o.store_id][o.id] = o
        for members in per_store.values():
            ms = sorted(members.values(), key=lambda o: (o.is_available is False, o.price, o.id))
            out[pid].append(Extra(VARIANTS, ms[0], ms))
    return dict(out)
