"""Сопоставление одинаковых товаров из разных магазинов.

Порядок принятия решений:
1. Штрихкод EAN/GTIN (из данных магазина или имени файла фото). Одинаковый код + совместимый
   размер → один товар. Разные коды → точно разные товары. Код, встречающийся у нескольких
   товаров одного магазина, считается ненадёжным и не используется.
2. Нечёткое сравнение — только если размер (вес/объём/штук) совпадает, бренды совместимы,
   проценты (жирность и т.п.) и прочие числа не противоречат друг другу. Оценка — по
   совпадению значимых слов названия (с учётом транслитерации и опечаток).
3. Спорные случаи (товар «в ассортименте», неизвестный бренд, несколько равных кандидатов)
   не объединяются, а попадают в список предложений для проверки администратором.
4. Ручные решения администратора (match_locked и запреты MatchBlock) имеют приоритет.

Так сопоставляются продукты. Техника (магазины с Store.kind = "tech") сопоставляется только между
магазинами техники и по модели — бренд, модель, память, цвет, код модели (см. techmatch.py);
продукты и техника никогда не попадают в одну карточку.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, load_only

from .. import techmatch
from ..models import MatchBlock, MatchSuggestion, Product, Store, StoreProduct
from ..normalize import (
    Parsed,
    Size,
    brand_key,
    extract_quoted_brands,
    is_assortment,
    name_tokens,
    norm_text,
    parse_size,
    percents,
    phonetic,
    sizes_compatible,
    soft_overlap,
    standalone_numbers,
)
from ..timeutil import utcnow
from . import assortment
from . import products as product_service

AUTO_THRESHOLD = 0.75
SUGGEST_THRESHOLD = 0.45
AMBIGUITY_GAP = 0.05
MAX_SUGGESTIONS = 1000

# Поля предложения, которые использует сопоставление
_MATCH_COLUMNS = (
    StoreProduct.id, StoreProduct.store_id, StoreProduct.product_id, StoreProduct.name, StoreProduct.brand,
    StoreProduct.barcode, StoreProduct.is_weighted, StoreProduct.is_markdown, StoreProduct.is_active,
    StoreProduct.size_value, StoreProduct.size_text,
    StoreProduct.match_locked, StoreProduct.match_method, StoreProduct.match_score,
)


@dataclass
class Item:
    sp: StoreProduct
    store_id: int
    parsed: Parsed
    barcode: str | None
    brand_parts: set[str] = field(default_factory=set)
    name_ph: str = ""


def _parse(sp: StoreProduct) -> tuple[Parsed, set[str], str]:
    quoted = extract_quoted_brands(sp.name)
    brands = [sp.brand] if sp.brand else quoted
    multi = len(quoted) > 1 or (sp.brand is not None and "," in sp.brand)
    if sp.is_weighted:
        size = Size(1000.0, "g", "1 кг", per_kg=True)
    elif sp.size_value is None and sp.size_text:
        # магазин сообщил диапазон (например, штука 0,7–0,9 кг) — точной фасовки нет
        size = Size(None, None, sp.size_text, is_range=True)
    else:
        size = parse_size(sp.name)
    keys = {k for k in (brand_key(b) for b in brands) if k}
    parts = {phonetic(w)[:5] for b in brands for w in norm_text(b).split() if phonetic(w)}
    parsed = Parsed(
        size=size,
        brand_keys=keys,
        tokens=name_tokens(sp.name, brands),
        percents=percents(sp.name),
        numbers=standalone_numbers(sp.name),
        assortment=is_assortment(sp.name),
        multi_brand=multi,
    )
    name_ph = " ".join(phonetic(w) for w in norm_text(sp.name).split())
    return parsed, parts, name_ph


def _brands(a: Item, b: Item) -> bool | None:
    """True — бренды совпадают, False — точно разные, None — сравнить нельзя."""
    ka, kb = a.parsed.brand_keys, b.parsed.brand_keys
    if ka and kb:
        for x in ka:
            for y in kb:
                if x == y:
                    return True
                if min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)):
                    return True
                if SequenceMatcher(None, x, y).ratio() >= 0.85:
                    return True
        return False
    if ka or kb:
        keys, other = (ka, b) if ka else (kb, a)
        hay = other.name_ph.replace(" ", "")
        if any(len(k) >= 3 and k in hay for k in keys):
            return True
        return None
    return None


def score_pair(a: Item, b: Item) -> tuple[float, str, str] | None:
    if a.sp.is_markdown or b.sp.is_markdown:
        return None
    pa, pb = a.parsed, b.parsed
    if a.barcode and b.barcode:
        if a.barcode != b.barcode:
            return None
        if pa.size.per_kg != pb.size.per_kg:
            return None
        if pa.size.known and pb.size.known and not sizes_compatible(pa.size, pb.size, tol=0.03):
            return None
        return 1.0, "barcode", f"штрихкод {a.barcode}"

    if not sizes_compatible(pa.size, pb.size):
        return None
    if pa.multi_brand or pb.multi_brand:
        return None
    brand_ok = _brands(a, b)
    if brand_ok is False:
        return None
    if pa.percents and pb.percents and pa.percents != pb.percents:
        return None
    if pa.numbers and pb.numbers and pa.numbers != pb.numbers:
        return None
    ta = pa.tokens - b.brand_parts
    tb = pb.tokens - a.brand_parts
    if not ta or not tb:
        return None
    inter = soft_overlap(ta, tb)
    if inter == 0:
        return None
    containment = inter / min(len(ta), len(tb))
    jaccard = inter / (len(ta) + len(tb) - inter)
    score = 0.6 * containment + 0.4 * jaccard
    reasons = [f"слова {inter}/{min(len(ta), len(tb))}", "размер совпадает"]
    if brand_ok is None:
        score -= 0.15
        reasons.append("бренд не подтверждён")
    else:
        reasons.append("бренд совпадает")
    if pa.assortment or pb.assortment:
        score = min(score, AUTO_THRESHOLD - 0.01)
        reasons.append("товар «в ассортименте»")
    return round(max(score, 0.0), 3), "auto", ", ".join(reasons)


class _DSU:
    def __init__(self, items: list[int], store_of: dict[int, int]):
        self.parent = {i: i for i in items}
        self.stores = {i: {store_of[i]} for i in items}
        self.members = {i: {i} for i in items}

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def can_union(self, a: int, b: int, blocks: set[tuple[int, int]]) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb or self.stores[ra] & self.stores[rb]:
            return False
        for x in self.members[ra]:
            for y in self.members[rb]:
                if (min(x, y), max(x, y)) in blocks:
                    return False
        return True

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.stores[ra] |= self.stores.pop(rb)
        self.members[ra] |= self.members.pop(rb)


@dataclass
class MatchStats:
    offers: int = 0
    groups_multi: int = 0
    barcode_links: int = 0
    auto_links: int = 0
    model_links: int = 0  # техника: совпадение модели (techmatch.py)
    manual_groups: int = 0
    suggestions: int = 0
    moved: int = 0


def run_matching(session: Session) -> MatchStats:
    stats = MatchStats()
    session.flush()
    # Только поля, нужные для сопоставления: меньше трафика с удалённой базой
    sps = list(session.scalars(
        select(StoreProduct).options(load_only(*_MATCH_COLUMNS)).execution_options(populate_existing=True)))
    stats.offers = len(sps)
    if not sps:
        return stats
    store_rows = list(session.scalars(select(Store)))
    codes = {s.id: s.code for s in store_rows}
    tech_stores = {s.id for s in store_rows if s.kind == "tech"}
    by_id = {sp.id: sp for sp in sps}

    # Ненадёжные штрихкоды: один код у нескольких товаров одного магазина
    bc_count = Counter((sp.store_id, sp.barcode) for sp in sps if sp.barcode)
    items: dict[int, Item] = {}
    for sp in sps:
        parsed, parts, name_ph = _parse(sp)
        bc = sp.barcode if sp.barcode and bc_count[(sp.store_id, sp.barcode)] == 1 else None
        items[sp.id] = Item(sp=sp, store_id=sp.store_id, parsed=parsed, barcode=bc, brand_parts=parts, name_ph=name_ph)

    blocks = {(min(b.a_id, b.b_id), max(b.a_id, b.b_id)) for b in session.scalars(select(MatchBlock))}
    store_of = {i: it.store_id for i, it in items.items()}
    dsu = _DSU(list(items), store_of)

    # 1) Ручные группы администратора неизменны
    locked = {i for i, it in items.items() if it.sp.match_locked}
    locked_by_product: dict[int, list[int]] = defaultdict(list)
    for i in locked:
        if items[i].sp.product_id:
            locked_by_product[items[i].sp.product_id].append(i)
    for members in locked_by_product.values():
        for x in members[1:]:
            if dsu.can_union(members[0], x, blocks):
                dsu.union(members[0], x)
        if len(members) > 1:
            stats.manual_groups += 1

    # Техника (раздел «Техника») сопоставляется только между магазинами техники и по модели
    # (techmatch.py), продукты — только между продуктовыми магазинами по штрихкоду и названию
    tech_ids = {i for i, it in items.items() if it.store_id in tech_stores}

    # 2) Кандидаты: по штрихкоду и по размеру
    candidates: set[tuple[int, int]] = set()
    by_bc: dict[str, list[int]] = defaultdict(list)
    by_size: dict[tuple, list[int]] = defaultdict(list)
    for i, it in items.items():
        if i in locked or it.sp.is_markdown or i in tech_ids:
            continue
        if it.barcode:
            by_bc[it.barcode].append(i)
        key = it.parsed.size.key()
        if key is not None:
            by_size[(key, it.parsed.size.per_kg)].append(i)
    for group in by_bc.values():
        for x in group:
            for y in group:
                if x < y and store_of[x] != store_of[y]:
                    candidates.add((x, y))
    for group in by_size.values():
        per_store: dict[int, list[int]] = defaultdict(list)
        for i in group:
            per_store[store_of[i]].append(i)
        stores = sorted(per_store)
        for si in range(len(stores)):
            for sj in range(si + 1, len(stores)):
                for x in per_store[stores[si]]:
                    for y in per_store[stores[sj]]:
                        candidates.add((min(x, y), max(x, y)))

    edges: list[tuple[float, int, int, str, str]] = []
    for x, y in candidates:
        if (x, y) in blocks:
            continue
        res = score_pair(items[x], items[y])
        if res is None or res[0] < SUGGEST_THRESHOLD:
            continue
        edges.append((res[0], x, y, res[1], res[2]))
    tech_offers = {i: (items[i].store_id, items[i].sp.name, items[i].sp.brand) for i in tech_ids
                   if i not in locked and not items[i].sp.is_markdown}
    for x, y, reason in techmatch.model_pairs(tech_offers):
        if (x, y) not in blocks:
            edges.append((1.0, x, y, "model", reason))

    # Неоднозначность: у товара несколько почти равных кандидатов из одного магазина
    best_for: dict[tuple[int, int], list[float]] = defaultdict(list)
    for score, x, y, method, _ in edges:
        if method == "auto":
            best_for[(x, store_of[y])].append(score)
            best_for[(y, store_of[x])].append(score)

    def ambiguous(score: float, x: int, y: int) -> bool:
        for key in ((x, store_of[y]), (y, store_of[x])):
            scores = sorted(best_for.get(key, []), reverse=True)
            if len(scores) >= 2 and scores[0] - scores[1] < AMBIGUITY_GAP and score >= scores[1] - 1e-9:
                return True
        return False

    def active_bonus(x: int, y: int) -> float:
        return 0.001 * (items[x].sp.is_active + items[y].sp.is_active)

    edges.sort(key=lambda e: (e[0] + active_bonus(e[1], e[2])), reverse=True)
    link_info: dict[int, tuple[str, float]] = {}
    pending_suggestions: list[tuple[float, int, int, str]] = []
    for score, x, y, method, reason in edges:
        auto_ok = method in ("barcode", "model") or (score >= AUTO_THRESHOLD and not ambiguous(score, x, y))
        if auto_ok and dsu.can_union(x, y, blocks):
            dsu.union(x, y)
            for i in (x, y):
                prev = link_info.get(i)
                if prev is None or prev[1] < score:
                    link_info[i] = (method, score)
            if method == "barcode":
                stats.barcode_links += 1
            elif method == "model":
                stats.model_links += 1
            else:
                stats.auto_links += 1
        elif dsu.find(x) != dsu.find(y):
            pending_suggestions.append((score, x, y, reason))

    # 3) Применяем группы к карточкам товаров, сохраняя id карточек, где возможно
    components: dict[int, list[int]] = defaultdict(list)
    for i in items:
        components[dsu.find(i)].append(i)
    comps = sorted(components.values(), key=lambda m: (-len(m), min(m)))
    used: set[int] = set()
    touched: set[int] = set()
    orphan_check: set[int] = set()
    now = utcnow()
    new_products: list[tuple[Product, list[int]]] = []
    for members in comps:
        pids = Counter(by_id[i].product_id for i in members if by_id[i].product_id)
        target = None
        for pid, _cnt in sorted(pids.items(), key=lambda kv: (-kv[1], kv[0])):
            if pid not in used:
                target = pid
                break
        if target is None:
            p = Product(name=by_id[members[0]].name, search_text="")
            session.add(p)
            new_products.append((p, members))
        else:
            used.add(target)
            _assign(members, target, by_id, items, link_info, touched, orphan_check, stats)
        if len(members) > 1:
            stats.groups_multi += 1
    if new_products:
        session.flush()
        for p, members in new_products:
            used.add(p.id)
            _assign(members, p.id, by_id, items, link_info, touched, orphan_check, stats)

    # Акции «в ассортименте» ↔ конкретные варианты других магазинов (после того, как карточки определены)
    touched |= assortment.sync_links(session, {i: it for i, it in items.items() if i not in tech_ids}, _brands)

    # Карточки, оставшиеся без предложений, — помечаем объединёнными (для переадресации старых ссылок)
    if orphan_check:
        alive = {sp.product_id for sp in sps}
        for pid in orphan_check - alive:
            p = session.get(Product, pid)
            if p is not None and p.is_active:
                p.is_active = False
                p.active_offers = 0
                p.has_comparison = False
        moved_to: dict[int, int] = {}
        for sp in sps:
            old = getattr(sp, "_old_product_id", None)
            if old and old not in alive:
                moved_to.setdefault(old, sp.product_id)
        for old, new in moved_to.items():
            p = session.get(Product, old)
            if p is not None:
                p.merged_into_id = new

    # 4) Предложения для ручной проверки
    session.execute(delete(MatchSuggestion))
    seen_pairs: set[tuple[int, int]] = set()
    best_per_item: Counter = Counter()
    pending_suggestions.sort(reverse=True)
    for score, x, y, reason in pending_suggestions:
        if dsu.find(x) == dsu.find(y) or not dsu.can_union(x, y, blocks):
            continue
        if best_per_item[x] >= 2 or best_per_item[y] >= 2:
            continue
        pair = (min(x, y), max(x, y))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        best_per_item[x] += 1
        best_per_item[y] += 1
        session.add(MatchSuggestion(a_id=pair[0], b_id=pair[1], score=score, reason=reason[:300], created_at=now))
        stats.suggestions += 1
        if stats.suggestions >= MAX_SUGGESTIONS:
            break
    session.flush()
    product_service.recompute(session, touched | orphan_check if touched or orphan_check else set())
    return stats


def _assign(members, target, by_id, items, link_info, touched, orphan_check, stats) -> None:
    multi = len(members) > 1
    for i in members:
        sp = by_id[i]
        if sp.product_id != target:
            if sp.product_id:
                orphan_check.add(sp.product_id)
                sp._old_product_id = sp.product_id  # type: ignore[attr-defined]
            sp.product_id = target
            stats.moved += 1
            touched.add(target)
        if sp.match_locked:
            sp.match_method = "manual" if multi else None
            sp.match_score = None
        elif multi:
            method, score = link_info.get(i, ("auto", None))
            if sp.match_method != method or sp.match_score != score:
                touched.add(target)
            sp.match_method, sp.match_score = method, score
        else:
            sp.match_method, sp.match_score = None, None
