"""Похожие товары: аналоги (если нужного товара нет) и замена бренда (дешевле с похожими характеристиками).

Похожесть считается только по данным магазинов, без догадок:
  * вид товара — первые значимые слова названия без бренда («молоко», «чипсы», «масло сливочное»);
  * остальные слова названия (вкус, сорт, вид) с учётом опечаток и разных алфавитов;
  * фасовка — та же единица (г / мл / шт) и близкий объём;
  * проценты из названия (жирность, крепость);
  * состав и пищевая ценность на 100 г — если магазин их публикует (сейчас Arbuz).

Замена бренда сравнивает цену за кг / л / шт и пересчитывает её на фасовку исходного товара:
«тот же литр молока другого бренда дешевле на N ₸».
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ..models import Product, StoreProduct
from ..normalize import (_MULTI_RE, _PERCENT_RE, _RANGE_RE, _SIZE_RE, _STOP, _stem, brand_key, clean,
                         extract_quoted_brands, format_size, norm_text, percents, phonetic, soft_overlap)
from .users import in_stock_condition

CACHE_TTL = 600.0               # признаки товаров категории кэшируются на 10 минут
SUBST_MIN_SIM = 0.62            # порог похожести для замены бренда
ANALOG_MIN_SIM = 0.45           # порог для аналогов
SUBST_MIN_RATIO = 0.75          # фасовка не меньше 75% и не больше 133% исходной
MIN_SAVING_ABS = 10.0           # экономия меньше 10 ₸ или 3% не показывается
MIN_SAVING_PCT = 3.0
NUTRI = ("fat", "protein", "carbs")
# Слова, которыми маркируют имитацию: «сметанный продукт», «молочный напиток», «спред», «сырный
# продукт» — это другой товар (часто с растительными жирами), заменой обычного он не считается
IMITATION = {_stem(phonetic(w)) for w in ("продукт", "напиток", "изделие", "заменитель", "спред", "молокосодержащий")}


@dataclass
class Features:
    id: int
    name: str
    brand: str | None
    brand_key: str | None
    head: tuple[str, ...]          # вид товара: первые два значимых слова
    tokens: set[str]
    unit: str | None               # g | ml | pcs (весовой товар — 1000 g, цена за кг)
    size: float | None
    size_text: str | None
    pcts: set[float]
    price: float | None
    unit_price: float | None
    unit_label: str | None
    category_id: int | None
    comp: dict | None = field(default=None)


def _ordered_tokens(name: str, brands: list[str]) -> list[str]:
    """Значимые слова названия по порядку, без бренда, фасовки, процентов и служебных слов."""
    s = clean(name).lower()
    for rx in (_RANGE_RE, _MULTI_RE, _SIZE_RE, _PERCENT_RE):
        s = rx.sub(" ", s)
    s = norm_text(s)
    brand_parts = {phonetic(p) for b in brands for p in norm_text(b).split()}
    out: list[str] = []
    for tok in s.split():
        if tok in _STOP or len(tok) < 2 or re.fullmatch(r"[\d.,]+", tok):
            continue
        ph = phonetic(tok)
        if not ph or ph in brand_parts:
            continue
        st = _stem(ph)
        if st not in out:
            out.append(st)
    return out


def _brands(name: str, brand: str | None) -> list[str]:
    out = [brand] if brand else []
    out += extract_quoted_brands(name)
    return out


def features(pid: int, name: str, brand: str | None, size_value, size_unit, size_text, best_price, unit_price,
             unit_label, category_id) -> Features:
    brands = _brands(name, brand)
    toks = _ordered_tokens(name, brands)
    return Features(
        id=pid, name=name, brand=brand, brand_key=brand_key(brands[0]) if brands else None,
        head=tuple(toks[:2]), tokens=set(toks), unit=size_unit, size=size_value,
        size_text=size_text or format_size(size_value, size_unit), pcts=percents(name), price=best_price,
        unit_price=unit_price, unit_label=unit_label, category_id=category_id)


# ---------------------------------------------------------------------------- состав

def ingredient_keys(text: str | None) -> list[str]:
    """Первые компоненты состава как ключи для сравнения («молоко нормализованное» → «molok normalizo»)."""
    if not text:
        return []
    s = text.lower().split(":", 1)[-1] if ":" in text[:40] else text.lower()
    out: list[str] = []
    for part in re.split(r"[,;()\[\]]|\sи\s", s):
        words = [w for w in norm_text(part).split() if len(w) > 2 and not re.fullmatch(r"[\d.,%]+", w)][:2]
        if not words:
            continue
        key = " ".join(_stem(phonetic(w)) for w in words)
        if key and key not in out:
            out.append(key)
        if len(out) >= 8:
            break
    return out


def _comp_similarity(a: dict | None, b: dict | None) -> tuple[float | None, list[str]]:
    if not a or not b:
        return None, []
    sims, why = [], []
    common = [k for k in NUTRI if a.get(k) is not None and b.get(k) is not None]
    if len(common) >= 2:
        d = sum(abs(a[k] - b[k]) / max(a[k], b[k], 2.0) for k in common) / len(common)
        sn = max(0.0, 1.0 - d)
        sims.append(sn)
        if sn >= 0.8:
            why.append("похожая пищевая ценность")
    ia, ib = a.get("keys") or [], b.get("keys") or []
    if ia and ib:
        si = soft_overlap(set(ia), set(ib)) / max(len(ia), len(ib))
        sims.append(si)
        if si >= 0.5:
            why.append("похожий состав")
    if not sims:
        return None, []
    return sum(sims) / len(sims), why


def load_composition(session: Session, product_ids: list[int]) -> dict[int, dict]:
    """Состав и КБЖУ из предложений магазинов (берётся первое предложение, где они есть)."""
    out: dict[int, dict] = {}
    if not product_ids:
        return out
    rows = session.execute(select(StoreProduct.product_id, StoreProduct.ingredients, StoreProduct.kcal,
                                  StoreProduct.protein, StoreProduct.fat, StoreProduct.carbs)
                           .where(StoreProduct.product_id.in_(product_ids),
                                  (StoreProduct.ingredients.is_not(None)) | (StoreProduct.fat.is_not(None)))
                           .order_by(StoreProduct.id))
    for pid, ingr, kcal, protein, fat, carbs in rows:
        if pid in out:
            continue
        out[pid] = {"keys": ingredient_keys(ingr), "kcal": kcal, "protein": protein, "fat": fat, "carbs": carbs}
    return out


# ---------------------------------------------------------------------------- похожесть

def _size_ratio(a: Features, b: Features) -> float | None:
    if a.size is None or b.size is None or a.unit is None or a.unit != b.unit:
        return None
    hi = max(a.size, b.size)
    return min(a.size, b.size) / hi if hi > 0 else None


def _pct_similarity(a: Features, b: Features) -> float:
    if a.pcts and b.pcts:
        diff = min(abs(x - y) for x in a.pcts for y in b.pcts)
        return 1.0 if diff <= 0.5 else 0.6 if diff <= 1.5 else 0.15
    if a.pcts or b.pcts:
        return 0.7
    return 0.9


def _same_kind(a: Features, b: Features) -> bool:
    return bool(a.head and b.head and set(a.head) & set(b.head) and (a.head[0] in b.head or b.head[0] in a.head))


def similarity(a: Features, b: Features) -> tuple[float, list[str]]:
    """Похожесть b на a (0…1) и пояснения для посетителя."""
    if not _same_kind(a, b):
        return 0.0, []
    tok = soft_overlap(a.tokens, b.tokens) / max(len(a.tokens), len(b.tokens), 1)
    ratio = _size_ratio(a, b)
    size_sim = ratio if ratio is not None else (0.5 if a.unit is None or b.unit is None else 0.0)
    if a.unit and b.unit and a.unit != b.unit:
        return 0.0, []
    pct = _pct_similarity(a, b)
    comp, comp_why = _comp_similarity(a.comp, b.comp)
    if comp is None:
        score = 0.55 * tok + 0.25 * size_sim + 0.2 * pct
    else:
        score = 0.4 * tok + 0.2 * size_sim + 0.15 * pct + 0.25 * comp
    why = ["тот же вид товара"]
    if a.pcts and b.pcts and pct >= 1.0:
        common = sorted(x for x in b.pcts if any(abs(x - y) <= 0.5 for y in a.pcts))
        if common:
            why.append(f"{_fmt_pct(common[0])}%")
    if ratio is not None and ratio >= 0.999:
        why.append("та же фасовка")
    elif b.size_text:
        why.append(f"фасовка {b.size_text}")
    why += comp_why
    return round(score, 3), why


def _fmt_pct(v: float) -> str:
    return (f"{v:.1f}".rstrip("0").rstrip(".")).replace(".", ",")


# ---------------------------------------------------------------------------- кандидаты

_cache: dict[int | None, tuple[float, list[Features]]] = {}


def clear_cache() -> None:
    _cache.clear()


def _visible():
    return and_(Product.is_active.is_(True), Product.is_hidden.is_(False), Product.merged_into_id.is_(None))


_COLS = (Product.id, Product.name, Product.brand, Product.size_value, Product.size_unit, Product.size_text,
         Product.best_price, Product.best_unit_price, Product.unit_label, Product.category_id)


def _category_pool(session: Session, category_id: int | None) -> list[Features]:
    """Товары категории, которые сейчас можно купить (признаки кэшируются на 10 минут)."""
    hit = _cache.get(category_id)
    now = time.monotonic()
    if hit and hit[0] > now:
        return hit[1]
    q = select(*_COLS).where(_visible(), in_stock_condition(), Product.best_price.is_not(None))
    q = q.where(Product.category_id == category_id) if category_id is not None else q.where(Product.category_id.is_(None))
    pool = [features(*row) for row in session.execute(q)]
    _cache[category_id] = (now + CACHE_TTL, pool)
    return pool


def product_features(session: Session, p: Product) -> Features:
    f = features(p.id, p.name, p.brand, p.size_value, p.size_unit, p.size_text, p.best_price, p.best_unit_price,
                 p.unit_label, p.category_id)
    f.comp = load_composition(session, [p.id]).get(p.id)
    return f


def _shortlist(session: Session, base: Features, pool: list[Features], limit: int = 80) -> list[Features]:
    """Быстрый отбор по виду товара и словам, затем загрузка состава только для отобранных."""
    cands = []
    for c in pool:
        if c.id == base.id or not _same_kind(base, c):
            continue
        if base.unit and c.unit and base.unit != c.unit:
            continue
        tok = soft_overlap(base.tokens, c.tokens) / max(len(base.tokens), len(c.tokens), 1)
        cands.append((tok, c))
    cands.sort(key=lambda x: -x[0])
    out = [c for _t, c in cands[:limit]]
    comp = load_composition(session, [c.id for c in out])
    return [Features(**{**c.__dict__, "comp": comp.get(c.id)}) for c in out]


def _amount(f: Features) -> float | None:
    """Количество исходного товара в единицах цены за единицу (кг, л или штуки)."""
    if f.size is None or f.unit is None:
        return None
    return f.size / 1000.0 if f.unit in ("g", "ml") else f.size


def substitutes(session: Session, p: Product, limit: int = 6, base: Features | None = None) -> list[dict]:
    """Другие бренды с похожими характеристиками, которые дешевле в пересчёте на ту же фасовку."""
    base = base or product_features(session, p)
    if base.price is None:
        return []
    amount = _amount(base)
    out = []
    for c in _shortlist(session, base, _category_pool(session, p.category_id)):
        if base.brand_key and c.brand_key == base.brand_key:
            continue
        ratio = _size_ratio(base, c)
        if ratio is None or ratio < SUBST_MIN_RATIO:
            continue
        sim, why = similarity(base, c)
        if sim < SUBST_MIN_SIM:
            continue
        if base.pcts and c.pcts and _pct_similarity(base, c) < 1.0:
            continue  # другая жирность — уже не замена
        if bool(base.tokens & IMITATION) != bool(c.tokens & IMITATION):
            continue  # «сметанный продукт» — не замена сметане
        if ratio >= 0.999:
            equiv = c.price
        elif c.unit_price and amount and c.unit_label == base.unit_label:
            equiv = round(c.unit_price * amount, 2)
        else:
            continue
        saving = base.price - equiv
        if saving < MIN_SAVING_ABS or saving / base.price * 100 < MIN_SAVING_PCT:
            continue
        out.append({"product_id": c.id, "similarity": sim, "reasons": why, "equiv_price": round(equiv, 2),
                    "savings_abs": round(saving, 2), "savings_pct": round(saving / base.price * 100, 1),
                    "same_size": ratio >= 0.999, "base_size_text": base.size_text})
    out.sort(key=lambda x: (-round(x["similarity"], 1), -x["savings_abs"]))
    return out[:limit]


def analogues(session: Session, p: Product, limit: int = 8, base: Features | None = None) -> list[dict]:
    """Похожие товары, которые сейчас можно купить: сначала тот же бренд, затем другие."""
    base = base or product_features(session, p)
    out = []
    for c in _shortlist(session, base, _category_pool(session, p.category_id)):
        sim, why = similarity(base, c)
        same_brand = bool(base.brand_key and c.brand_key == base.brand_key)
        if same_brand:
            sim = min(1.0, sim + 0.1)
            why = ["тот же бренд"] + why
        if sim < ANALOG_MIN_SIM:
            continue
        out.append({"product_id": c.id, "similarity": round(sim, 3), "reasons": why, "same_brand": same_brand})
    out.sort(key=lambda x: -x["similarity"])
    return out[:limit]
