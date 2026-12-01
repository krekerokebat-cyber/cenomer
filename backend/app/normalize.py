"""Нормализация названий товаров: размеры, штрихкоды, бренды, токены для сопоставления и поиска."""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass, field

# ---------------------------------------------------------------- текст

_CYR2LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    # казахские буквы
    "ә": "a", "ғ": "g", "қ": "k", "ң": "n", "ө": "o", "ұ": "u", "ү": "u", "һ": "h", "і": "i",
}


_LAT_HOMO = "AaBCcEeHKkMOoPpTXxYy"
_CYR_HOMO = "АаВСсЕеНКкМОоРрТХхУу"
_LAT2CYR = str.maketrans(_LAT_HOMO, _CYR_HOMO)
_CYR2LAT_HOMO = str.maketrans(_CYR_HOMO, _LAT_HOMO)
_CYR_CHARS = re.compile(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]")
_LAT_CHARS = re.compile(r"[A-Za-z]")


def _fix_homoglyphs(word: str) -> str:
    """«Cыр» (латинская C) → «Сыр»: выравниваем алфавит внутри слова."""
    cyr = len(_CYR_CHARS.findall(word))
    lat = len(_LAT_CHARS.findall(word))
    if not cyr or not lat:
        return word
    return word.translate(_LAT2CYR) if cyr >= lat else word.translate(_CYR2LAT_HOMO)


def clean(s: str | None) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("ё", "е").replace("Ё", "Е").replace(" ", " ")
    s = re.sub(r"[A-Za-zА-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]+", lambda m: _fix_homoglyphs(m.group(0)), s)
    return re.sub(r"\s+", " ", s).strip()


def norm_text(s: str | None) -> str:
    """Нижний регистр, без пунктуации (кроме десятичных разделителей и %)."""
    s = clean(s).lower()
    s = re.sub(r"[«»\"'`“”„*!?()\[\]{}:;/\\|+_#№=<>]", " ", s)
    s = re.sub(r"(?<!\d)[.,](?!\d)", " ", s)
    s = re.sub(r"[-–—](?!\d)|(?<!\d)[-–—]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def translit(s: str) -> str:
    return "".join(_CYR2LAT.get(ch, ch) for ch in s.lower())


def phonetic(s: str) -> str:
    """Ключ для сравнения слов в разных алфавитах: «Активиа» ≈ «Activia», «Нестле» ≈ «Nestle»."""
    t = translit(s)
    t = re.sub(r"[^a-z0-9]", "", t)
    for a, b in (("sch", "sh"), ("ch", "\x01"), ("ph", "f"), ("ck", "k"), ("kh", "h"), ("zh", "j"),
                 ("dj", "j"), ("c", "k"), ("q", "k"), ("w", "v"), ("x", "ks"), ("y", "i"), ("\x01", "ch")):
        t = t.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", t)  # двойные буквы


# ---------------------------------------------------------------- размеры

_UNIT_MAP = {
    "кг": ("g", 1000.0), "килограмм": ("g", 1000.0),
    "г": ("g", 1.0), "гр": ("g", 1.0), "грамм": ("g", 1.0), "g": ("g", 1.0), "kg": ("g", 1000.0),
    "л": ("ml", 1000.0), "литр": ("ml", 1000.0), "литра": ("ml", 1000.0), "l": ("ml", 1000.0),
    "мл": ("ml", 1.0), "ml": ("ml", 1.0),
    "шт": ("pcs", 1.0), "штук": ("pcs", 1.0), "штуки": ("pcs", 1.0),
    "пак": ("pcs", 1.0), "пакетиков": ("pcs", 1.0), "пакетика": ("pcs", 1.0), "пакетик": ("pcs", 1.0),
    "таб": ("pcs", 1.0), "табл": ("pcs", 1.0), "капсул": ("pcs", 1.0), "капс": ("pcs", 1.0),
}
_UNIT_RE = "|".join(sorted((re.escape(u) for u in _UNIT_MAP), key=len, reverse=True))
_NUM = r"\d+(?:[.,]\d+)?"

_RANGE_RE = re.compile(rf"(?<![\d.,])({_NUM})\s*[-–]\s*({_NUM})\s*({_UNIT_RE})(?![a-zа-я])", re.I)
_MULTI_RE = re.compile(rf"(?<![\d.,])(\d+)\s*[xх×*]\s*({_NUM})\s*({_UNIT_RE})(?![a-zа-я])", re.I)
_MULTI2_RE = re.compile(rf"(?<![\d.,])({_NUM})\s*({_UNIT_RE})\s*[xх×*]\s*(\d+)(?![\d])", re.I)
# Число не считается фасовкой, если оно часть дроби или артикула: «300/400 кг» (размер рыбы,
# цена за кг), «16/20», «1/8 шт» (упаковка в коробе), «U-10 кг» (калибр кальмара).
_SIZE_RE = re.compile(rf"(?<![\d.,])(?<!\d/)(?<!\d\s/)(?<![a-zа-я]-)({_NUM})\s*({_UNIT_RE})(?![a-zа-я])(?!\s*/\s*м)",
                      re.I)  # «200 г/м2» — плотность бумаги, не вес
_PERKG_RE = re.compile(r"(?:^|[\s,/])(кг|килограмм)\.?\s*$", re.I)
# «Тетрадь 48 л.», «Альбом 40 л.», «Тряпка 150 л/рул»: здесь «л» — листы, а не литры
_SHEETS_RE = re.compile(r"тетрад|альбом|блокнот|бумаг|раскраск|скетчбук|ежедневник|листов|тряпк|ролик для чистки|папка для", re.I)
# Больше 60 кг или 60 л в каталогах продуктов не бывает: это опечатка («гель 750 л») или артикул («74100G»)
MAX_SIZE = 60000.0
_PERCENT_RE = re.compile(rf"({_NUM})\s*%")


def _num(s: str) -> float:
    return float(s.replace(",", "."))


@dataclass
class Size:
    value: float | None = None  # в базовых единицах: граммы, миллилитры, штуки
    unit: str | None = None     # g | ml | pcs
    text: str | None = None
    is_range: bool = False
    per_kg: bool = False        # весовой товар, цена за 1 кг

    @property
    def known(self) -> bool:
        return self.value is not None and self.unit is not None and not self.is_range

    def key(self) -> tuple[str, float] | None:
        if not self.known:
            return None
        return (self.unit, round(self.value, 1))


def parse_size(name: str) -> Size:
    s = clean(name).lower()
    m = _RANGE_RE.search(s)
    if m:
        unit, mult = _UNIT_MAP[m.group(3).lower()]
        return Size(None, unit, m.group(0).strip(), is_range=True)
    m = _MULTI_RE.search(s)
    if m:
        unit, mult = _UNIT_MAP[m.group(3).lower()]
        total = int(m.group(1)) * _num(m.group(2)) * mult
        return Size(total, unit, m.group(0).strip())
    m = _MULTI2_RE.search(s)
    if m:
        unit, mult = _UNIT_MAP[m.group(2).lower()]
        total = int(m.group(3)) * _num(m.group(1)) * mult
        return Size(total, unit, m.group(0).strip())
    sheets = bool(_SHEETS_RE.search(s))
    matches = [m for m in _SIZE_RE.finditer(s) if not (sheets and m.group(2).lower() == "л")]
    if matches:
        m = matches[-1]  # объём/вес обычно в конце названия
        unit, mult = _UNIT_MAP[m.group(2).lower()]
        val = _num(m.group(1)) * mult
        if unit in ("g", "ml") and val > MAX_SIZE:
            return Size()
        if val > 0:
            return Size(val, unit, m.group(0).strip())
    if _PERKG_RE.search(s):
        return Size(1000.0, "g", "1 кг", per_kg=True)
    return Size()


def sizes_compatible(a: Size, b: Size, tol: float = 0.015) -> bool:
    if not (a.known and b.known) or a.unit != b.unit:
        return False
    if a.per_kg != b.per_kg:
        return False
    hi = max(a.value, b.value)
    return abs(a.value - b.value) <= hi * tol


def format_size(value: float | None, unit: str | None) -> str | None:
    if value is None or unit is None:
        return None
    if unit == "g":
        return f"{_fmt(value / 1000)} кг" if value >= 1000 else f"{_fmt(value)} г"
    if unit == "ml":
        return f"{_fmt(value / 1000)} л" if value >= 1000 else f"{_fmt(value)} мл"
    return f"{_fmt(value)} шт"


def _fmt(v: float) -> str:
    return (f"{v:.3f}".rstrip("0").rstrip(".")).replace(".", ",")


def unit_price(price: float | None, size: Size) -> tuple[float | None, str | None]:
    """Цена за кг / л / шт. У диапазона («1 шт, 0,7–0,9 кг») value задаётся, только если цена
    указана именно за этот вес (магазин считает штуку по максимальному весу) — тогда цена за кг верна."""
    if price is None or size.value is None or size.unit is None or size.value <= 0:
        return None, None
    if size.unit == "g":
        return round(price / size.value * 1000, 2), "кг"
    if size.unit == "ml":
        return round(price / size.value * 1000, 2), "л"
    if size.unit == "pcs" and size.value > 1:
        return round(price / size.value, 2), "шт"
    return None, None


def percents(name: str) -> set[float]:
    return {_num(m.group(1)) for m in _PERCENT_RE.finditer(clean(name))}


# ---------------------------------------------------------------- штрихкоды

def _gtin_ok(code: str) -> bool:
    if not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in code]
    check = digits.pop()
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return (10 - total % 10) % 10 == check


def normalize_gtin(raw: str | None) -> str | None:
    """Проверяет контрольную цифру и приводит к EAN-13 (EAN-8 оставляет как есть)."""
    if not raw:
        return None
    code = re.sub(r"\D", "", raw)
    if not code:
        return None
    candidates = [code]
    if len(code) == 11:  # UPC-A без ведущего нуля
        candidates.append("0" + code)
    for c in candidates:
        if _gtin_ok(c):
            if len(c) == 8:
                return c
            if len(c) == 12:
                return "0" + c
            if len(c) == 14:
                return c[1:] if c.startswith("0") and _gtin_ok(c[1:]) else c
            return c
    return None


def barcode_from_filename(filename: str | None) -> str | None:
    """EAN из имени файла картинки: «4780047502151_13f27d4a9c.jpg», «…-4870242980905_2_jpg.jpg»."""
    if not filename:
        return None
    base = filename.rsplit("/", 1)[-1].split("?", 1)[0]
    m = re.match(r"^(\d{8,14})(?:[_.\-]|$)", base)
    if m:
        return normalize_gtin(m.group(1))
    return None


def internal_code_from_filename(filename: str | None) -> str | None:
    if not filename:
        return None
    base = filename.rsplit("/", 1)[-1].split("?", 1)[0]
    m = re.match(r"^(\d{5,7})(?:[_.\-]|$)", base)
    return m.group(1) if m else None


# ---------------------------------------------------------------- бренды и токены

_STOP = {
    "в", "во", "на", "с", "со", "и", "для", "из", "по", "от", "до", "без", "или", "к", "у", "о",
    "ассортименте", "ассорт", "асс", "ассортимент", "упаковка", "уп", "пэт", "пл", "бут", "бутылка", "ст",
    "б", "жб", "ж", "пакет", "пак", "мягкая", "мягкой", "упаковке", "тп", "тетрапак", "шт", "кг", "г", "гр",
    "мл", "л", "вес", "весовой", "весовая", "весовые", "весу", "пачка", "коробка", "банка", "цена",
    "штук", "штуки", "the", "and", "of", "with", "new", "литр", "литра", "грамм", "дой", "пакетиков",
    "пакетика", "таб", "табл", "ту", "гост", "сорт", "кор",
}

_ASSORT_RE = re.compile(r"\bв\s+ассорт|\bассорти(мент)?\b|\bасс\.", re.I)


def extract_quoted_brands(name: str) -> list[str]:
    return [b.strip() for b in re.findall(r"«([^»]+)»", clean(name)) if b.strip()]


def brand_key(brand: str | None) -> str | None:
    if not brand:
        return None
    k = phonetic(brand)
    return k or None


def is_assortment(name: str) -> bool:
    return bool(_ASSORT_RE.search(clean(name)))


def _stem(tok: str) -> str:
    return tok[:5] if len(tok) > 5 else tok


def name_tokens(name: str, brands: list[str] | None = None) -> set[str]:
    """Информативные слова названия (без бренда, размеров, процентов и служебных слов)."""
    s = clean(name).lower()
    s = _RANGE_RE.sub(" ", s)
    s = _MULTI_RE.sub(" ", s)
    s = _SIZE_RE.sub(" ", s)
    s = _PERCENT_RE.sub(" ", s)
    s = norm_text(s)
    brand_parts: set[str] = set()
    for b in brands or []:
        for part in norm_text(b).split():
            brand_parts.add(phonetic(part))
    out: set[str] = set()
    for tok in s.split():
        if tok in _STOP or len(tok) < 2:
            continue
        if re.fullmatch(r"[\d.,]+", tok):
            continue
        ph = phonetic(tok)
        if not ph or ph in brand_parts:
            continue
        out.add(_stem(ph))
    return out


def _tok_close(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    if a.startswith(b) or b.startswith(a):
        return True
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    return False


def soft_overlap(a: set[str], b: set[str]) -> int:
    """Число совпадающих слов с учётом опечаток (одна буква) — каждое слово учитывается один раз."""
    small, big = (a, b) if len(a) <= len(b) else (b, a)
    used: set[str] = set()
    hits = 0
    for t in small:
        if t in big and t not in used:
            used.add(t)
            hits += 1
            continue
        for u in big:
            if u not in used and _tok_close(t, u):
                used.add(u)
                hits += 1
                break
    return hits


def standalone_numbers(name: str) -> set[str]:
    """Числа в названии, не относящиеся к размеру и процентам (например «3 в 1», «№2»)."""
    s = clean(name).lower()
    s = _RANGE_RE.sub(" ", s)
    s = _MULTI_RE.sub(" ", s)
    s = _SIZE_RE.sub(" ", s)
    s = _PERCENT_RE.sub(" ", s)
    return set(re.findall(r"(?<![\d.,])\d+(?:[.,]\d+)?(?![\d.,])", s))


def search_blob(*parts: str | None) -> str:
    """Строка для поиска: нормализованный текст + транслитерация + фонетические ключи."""
    base = norm_text(" ".join(p for p in parts if p))
    words = base.split()
    lat = " ".join(translit(w) for w in words)
    ph = " ".join(phonetic(w) for w in words)
    return f" {base} | {lat} | {ph} "


def query_variants(q: str) -> list[list[str]]:
    words = [w for w in norm_text(q).split() if w]
    if not words:
        return []
    return [words, [translit(w) for w in words], [phonetic(w) for w in words if phonetic(w)]]


_TAG_RE = re.compile(r"<[^>]+>")


def clean_ingredients(raw) -> str | None:
    """Состав из карточки магазина без HTML-разметки, не длиннее 1000 символов."""
    if not raw or not isinstance(raw, str):
        return None
    s = html.unescape(_TAG_RE.sub(" ", raw))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:1000] or None


def name_hash(name: str) -> str:
    return hashlib.sha1(norm_text(name).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- отображение

_UNIT_WORDS = {"КГ": "кг", "Г": "г", "ГР": "г", "Л": "л", "МЛ": "мл", "ШТ": "шт", "УП": "уп"}


def prettify_upper_name(name: str) -> str:
    """«ОГУРЦЫ «KUNDE» МАРИНОВАННЫЕ 720 МЛ» → «Огурцы «Kunde» маринованные 720 мл»."""
    s = clean(name)
    letters = [c for c in s if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.8:
        return s

    def brand_case(m: re.Match) -> str:
        words = []
        for w in m.group(1).split(" "):
            if len(w) <= 3 and not re.search(r"[а-яa-z]{4}", w.lower()):
                words.append(w)  # M&M, OK — оставляем
            else:
                words.append(w[:1].upper() + w[1:].lower())
        return "«" + " ".join(words) + "»"

    parts = re.split(r"(«[^»]*»)", s)
    out = []
    for p in parts:
        if p.startswith("«"):
            out.append(brand_case(re.match(r"«([^»]*)»", p)))
        else:
            low = p.lower()
            low = re.sub(r"(?<=\d)(кг|гр|г|мл|л|шт)\b", lambda mm: mm.group(1), low)
            out.append(low)
    res = "".join(out).strip()
    return res[:1].upper() + res[1:]


@dataclass
class Parsed:
    """Разобранные характеристики предложения для сопоставления."""
    size: Size
    brand_keys: set[str] = field(default_factory=set)
    tokens: set[str] = field(default_factory=set)
    percents: set[float] = field(default_factory=set)
    numbers: set[str] = field(default_factory=set)
    assortment: bool = False
    multi_brand: bool = False
