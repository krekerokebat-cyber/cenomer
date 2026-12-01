"""Нечёткий поиск: опечатки, не та раскладка клавиатуры, русское и латинское написание.

Как это работает:
  * словарь — слова из названий и брендов товаров каталога (обновляется раз в 30 минут);
  * каждое слово сравнивается по «фонетическому ключу» (normalize.phonetic): «Активиа» и
    «Activia», «принглс» и «Pringles» дают близкие ключи;
  * запрос, набранный в другой раскладке («vjkjrj»), переводится в нужную («молоко»), если так
    в словаре находится больше слов;
  * слово, которого нет в словаре, заменяется ближайшими словами из словаря (расстояние
    Дамерау — Левенштейна по ключу: 1 ошибка для слов из 4–5 букв, 2 — для более длинных).
Слова, которые есть в каталоге, не исправляются — точный поиск всегда в приоритете.
"""
from __future__ import annotations

import bisect
import math
import re
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ..models import Product
from ..normalize import norm_text, phonetic, translit

VOCAB_TTL = 1800.0
MAX_ALTS = 3

_EN = "`qwertyuiop[]asdfghjkl;'zxcvbnm,."
_RU = "ёйцукенгшщзхъфывапролджэячсмитьбю"
_EN2RU = str.maketrans(_EN + _EN.upper(), _RU + _RU.upper())
_RU2EN = str.maketrans(_RU + _RU.upper(), _EN + _EN.upper())
_WORD_RE = re.compile(r"[a-zа-яәғқңөұүһі]{3,}")


def swap_layout(q: str) -> str:
    """Текст, набранный не в той раскладке: «vjkjrj» → «молоко», «дфны» → «lays»."""
    lat = sum(1 for c in q if c.isascii() and c.isalpha())
    cyr = sum(1 for c in q if c.isalpha() and not c.isascii())
    return q.translate(_EN2RU) if lat >= cyr else q.translate(_RU2EN)


def osa_distance(a: str, b: str, limit: int) -> int:
    """Расстояние Дамерау — Левенштейна (перестановка соседних букв = 1). Больше limit — limit + 1."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: list[int] | None = None
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
            best = min(best, v)
        if best > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


def _grams(key: str) -> set[str]:
    k = f"^{key}$"
    return {k[i:i + 3] for i in range(len(k) - 2)}


_SOFT = str.maketrans({"o": "a", "e": "i", "z": "s", "d": "t", "b": "p", "v": "f", "g": "k"})


def soft_key(k: str) -> str:
    """Ключ, нечувствительный к частым ошибкам: безударные о/а и е/и, звонкие и глухие
    согласные, «ей»/«ай» («малако» = «молоко», «хлеп» = «хлеб», «лейз» = «lays»)."""
    k = re.sub(r"[eao]i", "ai", k)
    return re.sub(r"(.)\1+", r"\1", k.translate(_SOFT))


class Vocab:
    def __init__(self, words: Counter):
        self.freq = words
        self.by_key: dict[str, str] = {}  # ключ → самое частое слово с этим ключом
        for w, _n in words.most_common():
            k = phonetic(w)
            if len(k) >= 3 and k not in self.by_key:
                self.by_key[k] = w
        self.sorted_keys = sorted(self.by_key)
        self.by_soft: dict[str, list[str]] = defaultdict(list)
        for k in self.by_key:
            self.by_soft[soft_key(k)].append(k)
        self.grams: dict[str, list[str]] = defaultdict(list)
        for sk in self.by_soft:
            for g in _grams(sk):
                self.grams[g].append(sk)

    def exact(self, word: str) -> bool:
        """Слово целиком есть в каталоге (в любом алфавите)."""
        return word in self.freq or phonetic(word) in self.by_key

    def known(self, word: str, min_prefix: int = 3) -> bool:
        """Слово (или его начало — посетитель ещё набирает) есть в каталоге. min_prefix=4 — строгая
        проверка для выбора раскладки: короткий фонетический ключ («ktqc» → «ktk») совпадает
        со случайными артикулами, поэтому засчитывается только слово целиком или начало от 4 букв."""
        k = phonetic(word)
        if word in self.freq or (min_prefix <= 3 and k in self.by_key):
            return True
        if len(k) < min_prefix:
            return bool(k) and min_prefix <= 3
        i = bisect.bisect_left(self.sorted_keys, k)
        return i < len(self.sorted_keys) and self.sorted_keys[i].startswith(k)

    def corrections(self, word: str) -> list[tuple[float, str]]:
        """Ближайшие слова каталога: [(оценка, слово)], меньше — лучше."""
        k = phonetic(word)
        if len(k) < 4:
            return []
        sk = soft_key(k)
        limit = 1 if len(k) <= 5 else 2
        counts: Counter = Counter()
        for g in _grams(sk):
            for cand in self.grams.get(g, ()):
                counts[cand] += 1
        scored: dict[str, float] = {}
        for cand_soft, _shared in counts.most_common(300):
            ds = osa_distance(sk, cand_soft, limit)
            if ds > limit and len(cand_soft) > len(sk) + 1:
                # посетитель ещё набирает: сравнение с началом длинного слова
                ds = osa_distance(sk, cand_soft[:len(sk)], limit) + 1
            if ds > limit:
                continue
            for cand in self.by_soft[cand_soft]:
                d = min(osa_distance(k, cand, limit + 1), ds + 0.4)
                w = self.by_key[cand]
                # частые в каталоге слова при равном расстоянии вероятнее редких
                score = d - 0.35 * math.log10(self.freq[w] + 1)
                if w not in scored or score < scored[w]:
                    scored[w] = score
        return sorted(((s, w) for w, s in scored.items()), key=lambda x: (x[0], x[1]))[:MAX_ALTS * 2]


_vocab: tuple[float, Vocab] | None = None
_lock = threading.Lock()


def _build(session: Session) -> Vocab:
    words: Counter = Counter()
    rows = session.execute(select(Product.name, Product.brand).where(
        and_(Product.is_active.is_(True), Product.is_hidden.is_(False), Product.merged_into_id.is_(None))))
    for name, brand in rows:
        for w in _WORD_RE.findall(norm_text(f"{name} {brand or ''}")):
            words[w] += 1
    return Vocab(words)


def vocab(session: Session) -> Vocab:
    global _vocab
    now = time.monotonic()
    if _vocab and _vocab[0] > now:
        return _vocab[1]
    with _lock:
        if _vocab and _vocab[0] > now:
            return _vocab[1]
        v = _build(session)
        _vocab = (now + VOCAB_TTL, v)
        return v


def reset() -> None:
    global _vocab
    _vocab = None


@dataclass
class Plan:
    words: list[str]               # слова запроса после исправлений (для сортировки по релевантности)
    alternatives: list[list[str]]  # для каждого слова — варианты для поиска в search_text
    corrected: str | None          # исправленный запрос, если он отличается от введённого
    word_start: object = None      # условие «каждое слово с начала слова» (задаёт API для сортировки)


def _alts(word: str, extra: list[str]) -> list[str]:
    out: list[str] = []
    for w in [word, translit(word), phonetic(word)] + [x for c in extra for x in (c, phonetic(c))]:
        if w and w not in out:
            out.append(w)
    return out


def plan(session: Session, q: str, has_results=None) -> Plan | None:
    """has_results(alternatives) -> bool — есть ли товары по такому набору вариантов; нужен, чтобы
    в запросе из нескольких слов выбрать исправление, которое встречается вместе с остальными словами."""
    words = [w for w in norm_text(q).split() if w]
    if not words:
        return None
    v = vocab(session)
    fuzzy = lambda w: bool(_WORD_RE.fullmatch(w))  # noqa: E731  числа и короткие слова не исправляются
    changed = False
    # Не та раскладка: берём вариант, в котором словарь узнаёт больше слов (начало слова — от 4 букв)
    swapped = [w for w in norm_text(swap_layout(q)).split() if w]
    if swapped and swapped != words:
        known_orig = sum(1 for w in words if fuzzy(w) and v.known(w, min_prefix=4))
        known_swap = sum(1 for w in swapped if fuzzy(w) and v.known(w, min_prefix=4))
        if known_swap > known_orig and known_swap * 2 >= len(swapped):
            words, changed = swapped, True
    fixes: list[list[str]] = []
    for w in words:
        cands = [] if not fuzzy(w) or v.known(w) else v.corrections(w)
        best = cands[0][0] if cands else 0.0
        fixes.append([c for s, c in cands if s <= best + 0.3][:MAX_ALTS])
    if has_results is not None and len(words) > 1:
        for i, fx in enumerate(fixes):
            if len(fx) < 1:
                continue
            base = [_alts(w, f) for w, f in zip(words, fixes)]
            ok = [c for c in fx if has_results(base[:i] + [_alts(words[i], [c])] + base[i + 1:])]
            if ok:
                fixes[i] = ok
    alternatives = [_alts(w, f) for w, f in zip(words, fixes)]
    shown = [f[0] if f else w for w, f in zip(words, fixes)]
    changed = changed or any(fixes)
    return Plan(words=shown, alternatives=alternatives, corrected=" ".join(shown) if changed else None)
