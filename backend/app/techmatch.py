"""Сопоставление техники из разных магазинов — по модели, а не по фасовке и штрихкоду.

У магазинов техники в данных нет штрихкодов и фасовки, а одна и та же модель называется
по-разному: «Смартфон Samsung Galaxy A57 5G 8/256GB Awesome Navy» и «Смартфон Samsung
Galaxy A57 5G 8GB/256GB Awesome Navy (SM-A576BDBESKZ)». Поэтому из названия строится
подпись модели (signature):
- слова на кириллице — тип товара («Смартфон», «Абонентский терминал») — отбрасываются;
  названия цветов переводятся в один словарь (чёрный → black, Grey → gray);
- память приводится к объёму накопителя: «8/256GB», «8GB/256GB», «12GB RAM 512GB ROM» → 256gb / 512gb
  (оперативную память указывают не все магазины); хвост Технодома «/6.9/48» (диагональ, камера)
  отбрасывается;
- коды моделей (SM-A576BDBESKZ, MG6M4HX/A, TA-1704, UE55DU7100UXCE) хранятся отдельно от слов;
- служебные слова (Dual SIM, NFC, Wi-Fi, RAM, ROM) не учитываются.

Два товара разных магазинов считаются одной моделью, если:
1) совпали слова подписи (без кодов): слов не меньше трёх и среди них есть слово с цифрой
   (номер модели или память), а коды не противоречат друг другу (набор кодов одного товара
   входит в набор другого или у одного кодов нет); или
2) совпал код модели длиной от 6 знаков, бренды совместимы, память и основной цвет не противоречат,
   а других, более длинных несовпадающих кодов у товаров нет (иначе общий код — код серии ноутбуков
   вроде «15IRH11E», а артикулы конфигураций разные).
Подпись или код, которые в одном магазине встречаются у нескольких товаров, ненадёжны и не
используются. Остальное не объединяется: лучше не сравнить цены, чем сравнить разные модели.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

# Цвета: русские основы и английские синонимы → одно слово
_COLOR_RU = [
    (re.compile(r"^черн"), "black"), (re.compile(r"^бел(ый|ая|ое|ые|ого)$"), "white"),
    (re.compile(r"^син(ий|яя|ее|ие|его)$"), "blue"), (re.compile(r"^голуб"), "lightblue"),
    (re.compile(r"^серебр"), "silver"), (re.compile(r"^сер(ый|ая|ое|ые|ого)$"), "gray"),
    (re.compile(r"^золот"), "gold"), (re.compile(r"^зелен"), "green"), (re.compile(r"^красн"), "red"),
    (re.compile(r"^розов"), "pink"), (re.compile(r"^фиолет"), "purple"), (re.compile(r"^желт"), "yellow"),
    (re.compile(r"^оранж"), "orange"), (re.compile(r"^бежев"), "beige"), (re.compile(r"^коричн"), "brown"),
    (re.compile(r"^бордов"), "burgundy"), (re.compile(r"^графит"), "graphite"), (re.compile(r"^титан"), "titanium"),
    (re.compile(r"^лаванд"), "lavender"), (re.compile(r"^мятн"), "mint"), (re.compile(r"^бирюз"), "turquoise"),
]
_COLOR_EN = {"grey": "gray", "silvery": "silver", "golden": "gold", "violet": "purple"}
_STOP = {"ds", "dual", "sim", "dualsim", "nfc", "global", "esim", "nanosim", "wifi", "wi-fi", "ram", "rom",
         "gb", "tb", "ssd", "hdd", "and", "with", "for", "new", "eac", "kz", "ru", "gsm"}
# Кириллические буквы, похожие на латинские, — в кодах моделей («ХМ-4026» → «xm-4026»)
_LOOKALIKE = str.maketrans("авекмнорстух", "abekmhopctyx")

_MEM_PAIR = re.compile(r"(\d{1,3})\s*(?:gb|гб)?\s*[/+]\s*(\d{1,4})\s*(gb|гб|tb|тб)\b")
_MEM_ONE = re.compile(r"(\d{1,4})\s*(gb|гб|tb|тб)\b")
_TD_TAIL = re.compile(r"(\d\s*(?:gb|гб|tb|тб))((?:/[\d.,]+)+)")
# Технодом без единиц: «4/128/6,7/50» — оперативная/встроенная память, диагональ, камера
_TD_BARE = re.compile(r"\b(\d{1,2})\s*/\s*(\d{2,4})\s*/\s*\d{1,2}[.,]\d{1,2}\s*/\s*\d{1,3}\b")
_TOKEN = re.compile(r"[a-zа-я0-9]+(?:[-/.][a-zа-я0-9]+)*")


def _gb(value: str, unit: str) -> int:
    v = int(value)
    return v * 1024 if unit in ("tb", "тб") else v


@dataclass
class Signature:
    words: frozenset[str]                 # слова модели без кодов (в т. ч. «mem256», цвет)
    codes: frozenset[str] = frozenset()   # коды моделей без дефисов и косых черт
    brand: str | None = None
    memory: int | None = None             # объём накопителя, ГБ

    @property
    def strong(self) -> bool:
        """Подпись пригодна для автоматического объединения по словам."""
        return len(self.words) >= 3 and any(any(ch.isdigit() for ch in w) for w in self.words)


def _is_code(tok: str) -> bool:
    has_digit = any(ch.isdigit() for ch in tok)
    has_alpha = any(ch.isalpha() for ch in tok)
    if not (has_digit and has_alpha):
        return bool(has_digit and ("-" in tok or "/" in tok) and len(re.sub(r"[-/.]", "", tok)) >= 6)
    return len(re.sub(r"[-/.]", "", tok)) >= 6 or "-" in tok or "/" in tok


def signature(name: str, brand: str | None = None) -> Signature:
    s = name.lower().replace("ё", "е").replace('"', " ").replace("″", " ")
    s = _TD_BARE.sub(r"\1/\2gb", s)
    s = _TD_TAIL.sub(r"\1", s)
    s = re.sub(r"[()\[\],;]", " ", s)
    memory = None
    found: list[int] = []
    for m in _MEM_PAIR.finditer(s):
        found.append(_gb(m.group(2), m.group(3)))
    s = _MEM_PAIR.sub(" ", s)
    for m in _MEM_ONE.finditer(s):
        found.append(_gb(m.group(1), m.group(2)))
    s = _MEM_ONE.sub(" ", s)
    if found:
        memory = max(found)
    words: set[str] = set()
    codes: set[str] = set()
    first_latin = None
    for tok in _TOKEN.findall(s):
        if re.search(r"[а-я]", tok):
            if any(ch.isdigit() for ch in tok):
                tok = tok.translate(_LOOKALIKE)
                if re.search(r"[а-я]", tok):
                    continue
            else:
                for rx, color in _COLOR_RU:
                    if rx.search(tok):
                        words.add(color)
                        break
                continue
        tok = _COLOR_EN.get(tok, tok)
        if tok in _STOP:
            continue
        if _is_code(tok):
            codes.add(re.sub(r"[-/.]", "", tok))
            continue
        if first_latin is None and tok.isalpha():
            first_latin = tok
        words.add(tok)
    if memory:
        words.add(f"mem{memory}")
    b = (brand or "").lower().strip() or first_latin
    return Signature(frozenset(words), frozenset(codes), b, memory)


def _codes_ok(a: Signature, b: Signature) -> bool:
    return not a.codes or not b.codes or a.codes <= b.codes or b.codes <= a.codes


# Основные цвета (значения словаря выше): названия оттенков вроде Navy или Charcoal сюда не входят,
# потому что магазины переводят их по-разному («Синий» и «Awesome Navy» — один цвет)
_BASIC_COLORS = {color for _rx, color in _COLOR_RU}


def _colors_ok(a: Signature, b: Signature) -> bool:
    """Цвет не противоречит: у одного из товаров основной цвет не назван или названия пересекаются."""
    ca, cb = a.words & _BASIC_COLORS, b.words & _BASIC_COLORS
    return not ca or not cb or bool(ca & cb)


def _code_is_specific(code: str, a: Signature, b: Signature) -> bool:
    """Общий код — самый точный идентификатор у обоих товаров: несовпадающих кодов длиннее него нет.
    Иначе общий код — это код серии («Lenovo LOQ 15IRH11E»), а артикулы конфигураций разные."""
    return all(len(c) <= len(code) for c in a.codes ^ b.codes)


def _brands_ok(a: Signature, b: Signature) -> bool:
    return not a.brand or not b.brand or a.brand == b.brand or a.brand in b.words or b.brand in a.words


@dataclass
class _Index:
    by_words: dict = field(default_factory=lambda: defaultdict(list))
    by_code: dict = field(default_factory=lambda: defaultdict(list))


def model_pairs(offers: dict[int, tuple[int, str, str | None]]) -> list[tuple[int, int, str]]:
    """Пары предложений разных магазинов с одной моделью.

    offers: id предложения → (магазин, название, бренд). Возвращает (id, id, причина), id < id."""
    sigs = {i: signature(name, brand) for i, (_st, name, brand) in offers.items()}
    store = {i: st for i, (st, _n, _b) in offers.items()}
    idx = _Index()
    for i, sg in sigs.items():
        if sg.strong:
            idx.by_words[sg.words].append(i)
        for c in sg.codes:
            idx.by_code[c].append(i)

    def reliable(ids: list[int]) -> list[int]:
        """Убирает магазины, где ключ встречается у нескольких товаров."""
        per_store: dict[int, int] = defaultdict(int)
        for i in ids:
            per_store[store[i]] += 1
        return [i for i in ids if per_store[store[i]] == 1]

    pairs: dict[tuple[int, int], str] = {}
    for words, ids in idx.by_words.items():
        ids = reliable(ids)
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                x, y = ids[a], ids[b]
                if store[x] != store[y] and _codes_ok(sigs[x], sigs[y]):
                    pairs.setdefault((min(x, y), max(x, y)), "модель совпадает: " + " ".join(sorted(words))[:120])
    for code, ids in idx.by_code.items():
        if len(code) < 6:
            continue
        ids = reliable(ids)
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                x, y = ids[a], ids[b]
                sx, sy = sigs[x], sigs[y]
                if store[x] == store[y] or not _brands_ok(sx, sy):
                    continue
                if sx.memory and sy.memory and sx.memory != sy.memory:
                    continue
                if not _colors_ok(sx, sy) or not _code_is_specific(code, sx, sy):
                    continue
                pairs.setdefault((min(x, y), max(x, y)), f"код модели {code.upper()}")
    return [(x, y, reason) for (x, y), reason in sorted(pairs.items())]
