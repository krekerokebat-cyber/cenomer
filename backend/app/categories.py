"""Единые категории и правила приведения к ним категорий магазинов.

Категории двух разделов сайта (Category.segment): продукты (UNIFIED_CATEGORIES, grocery)
и техника (TECH_CATEGORIES, tech). Раздел категории магазина задаёт тип магазина
(Store.kind), поэтому товар магазина техники никогда не попадает в продуктовую
категорию, и наоборот.

Категория продуктового магазина приходит строкой уровней «Раздел / Подраздел / Группа».
Сначала раздел верхнего уровня ищется в явной таблице соответствий; для
смешанных разделов («Из других стран» и т. п.) и незнакомых названий
используются ключевые слова — от самого глубокого уровня к верхнему.
Ключевые слова сравниваются с началом слова, поэтому «сухофрукты» не
попадают во «фрукты». У магазина техники категория — название раздела каталога,
из которого собран товар («Смартфоны»); она определяется только по ключевым словам техники.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Category, Product

# slug, название, ключевые фрагменты (начало слова; порядок разделов важен)
UNIFIED_CATEGORIES: list[tuple[str, str, list[str]]] = [
    ("fruits-vegetables", "Овощи и фрукты", ["овощ", "фрукт", "зелень", "ягод", "гриб", "солень"]),
    ("dairy", "Молочные продукты и яйца", ["молок", "молоч", "сыр", "яйц", "кефир", "йогурт", "творог", "сметан"]),
    ("deli", "Колбасы и деликатесы", ["колбас", "деликатес", "гастроном", "сосиск", "сардельк"]),
    ("meat", "Мясо и птица", ["мясо", "мясн", "птиц", "курица", "индейк", "фарш"]),
    ("fish", "Рыба и морепродукты", ["рыб", "морепродукт", "икра"]),
    ("bakery", "Хлеб и выпечка", ["хлеб", "выпечк", "лаваш", "лепешк", "пекарн"]),
    ("frozen", "Замороженные продукты", ["заморож", "мороженое", "полуфабрикат", "пельмен"]),
    ("ready-food", "Готовая еда и кулинария", ["готов", "кулинар", "салат", "суп", "сэндвич"]),
    ("tea-coffee", "Чай, кофе, какао", ["чай", "кофе", "какао"]),
    ("sweets", "Сладости", ["кондитер", "сладост", "шоколад", "конфет", "печенье", "вафл", "мармелад",
                            "зефир", "варенье", "джем", "желе", "мед", "торт", "пирожн"]),
    ("snacks", "Снеки, орехи, сухофрукты", ["орех", "снек", "сухофрукт", "чипс", "сухарик", "закуск"]),
    ("drinks", "Вода и напитки", ["напит", "вода", "сок", "газировк", "лимонад", "энергетик", "морс"]),
    ("grocery", "Бакалея и консервы", ["бакале", "консерв", "круп", "макарон", "лапш", "соус", "специ",
                                       "сахар", "соль", "масло", "майонез", "кетчуп", "мука", "завтрак",
                                       "еда за 5", "органик"]),
    ("healthy", "Здоровое питание", ["здоров", "спортивн", "правильн", "коллаген"]),
    ("kids", "Детские товары и игрушки", ["дет", "малыш", "игрушк", "подгузник"]),
    ("household", "Бытовая химия и дом", ["быт", "для дома", "уборк", "стирк", "посуд", "праздник", "новогод"]),
    ("beauty", "Косметика и гигиена", ["космет", "гигиен", "уход", "макияж"]),
    ("pets", "Зоотовары", ["зоо", "животн", "корм для", "кошек", "собак"]),
    ("books", "Книги и канцелярия", ["книг", "литератур", "канцеляр", "тетрад", "ручк"]),
    ("other", "Другое", []),
]

SLUG_ORDER = {slug: i for i, (slug, _, _) in enumerate(UNIFIED_CATEGORIES)}

# Раздел «Техника» (магазины с kind="tech"): свои категории, товары не смешиваются с продуктами.
# Категория магазина техники — название раздела, из которого собран товар («Смартфоны»).
# Порядок важен: «Чехлы для смартфонов» — аксессуары, «Игровые ноутбуки» — ноутбуки.
TECH_CATEGORIES: list[tuple[str, str, list[str]]] = [
    ("tech-accessories", "Аксессуары", ["аксессуар", "чехл", "чехол", "защитн", "зарядн", "кабел", "адаптер",
                                        "переходник", "сумк", "рюкзак", "подставк", "ремешк", "карт памят"]),
    ("tech-phones", "Смартфоны и телефоны", ["смартфон", "телефон", "мобильн"]),
    ("tech-wearables", "Умные часы и браслеты", ["смарт-час", "смарт час", "умные час", "час", "фитнес", "браслет"]),
    ("tech-tablets", "Планшеты", ["планшет", "электронн"]),
    ("tech-laptops", "Ноутбуки и компьютеры", ["ноутбук", "компьютер", "моноблок", "монитор", "системн"]),
    ("tech-tv", "Телевизоры", ["телевизор", "тв"]),
    ("tech-audio", "Наушники и аудио", ["наушник", "гарнитур", "колонк", "акустик", "аудио", "саундбар"]),
    ("tech-gaming", "Игровые приставки", ["игров", "консол", "приставк", "геймпад"]),
    ("tech-large", "Крупная бытовая техника", ["холодильник", "морозильн", "стиральн", "сушильн", "посудомоечн",
                                               "плит", "духов", "варочн", "вытяжк"]),
    ("tech-kitchen", "Техника для кухни", ["микроволн", "свч", "мультиварк", "чайник", "кофемашин", "кофеварк",
                                           "блендер", "миксер", "мясорубк", "тостер", "кухон"]),
    ("tech-home", "Техника для дома", ["пылесос", "робот-пылесос", "утюг", "отпариват", "кондиционер",
                                       "обогреват", "вентилятор", "увлажнит", "очистител"]),
    ("tech-beauty", "Красота и здоровье", ["фен", "бритв", "эпилятор", "стайлер", "триммер", "зубн"]),
    ("tech-other", "Другая техника", []),
]
SEGMENTS = ("grocery", "tech")
OTHER_SLUG = {"grocery": "other", "tech": "tech-other"}

# Разделы верхнего уровня Arbuz и Magnum с однозначным соответствием.
TOP_LEVEL: dict[str, str] = {
    "овощи, фрукты, зелень": "fruits-vegetables", "фрукты, овощи": "fruits-vegetables",
    "молоко, сыр и яйца": "dairy", "молочные продукты": "dairy",
    "колбасы и деликатесы": "deli", "гастрономия": "deli",
    "мясо и птица": "meat", "мясо": "meat",
    "рыба и морепродукты": "fish", "рыба": "fish",
    "хлеб и выпечка": "bakery",
    "замороженные продукты": "frozen",
    "готовая еда": "ready-food", "собственное производство": "ready-food",
    "кофе, чай, какао": "tea-coffee", "чай, кофе, какао": "tea-coffee",
    "кондитерские изделия": "sweets",
    "орехи, сухофрукты и снеки": "snacks",
    "вода и напитки": "drinks", "безалкогольные напитки": "drinks",
    "бакалея": "grocery", "консервы": "grocery",
    "здоровое питание": "healthy",
    "для детей и их родителей": "kids", "детские товары": "kids", "игрушки и хобби": "kids",
    "все для дома": "household", "бытовая химия": "household", "новый год": "household",
    "косметика и средства личной гигиены": "beauty", "средства гигиены": "beauty",
    "зоомагазин": "pets", "зоотовары": "pets",
    "книги": "books", "канцелярия": "books",
}

# Уточнения по второму уровню внутри однозначных разделов.
SECOND_LEVEL: dict[tuple[str, str], str] = {
    ("книги", "детская литература"): "kids",
    ("бакалея", "мука и все для выпечки"): "grocery",
    ("бакалея", "сухие завтраки"): "grocery",
}

def _key_res(cats):
    return [(slug, re.compile(r"(?<![а-яa-z])(?:" + "|".join(re.escape(k) for k in keys) + ")"))
            for slug, _name, keys in cats if keys]


_KEY_RES = _key_res(UNIFIED_CATEGORIES)
_TECH_KEY_RES = _key_res(TECH_CATEGORIES)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().replace("ё", "е")).strip()


def _by_keywords(text: str, rules=_KEY_RES) -> str | None:
    for slug, rx in rules:
        if rx.search(text):
            return slug
    return None


def map_category_slug(raw: str | None, segment: str = "grocery") -> str:
    """Определяет единую категорию по названию категории магазина (segment — раздел магазина)."""
    if segment == "tech":
        levels = [_norm(x) for x in (raw or "").split(" / ") if x.strip()]
        for text in reversed(levels):
            slug = _by_keywords(text, _TECH_KEY_RES)
            if slug:
                return slug
        return "tech-other"
    if not raw:
        return "other"
    levels = [_norm(x) for x in raw.split(" / ") if x.strip()]
    if not levels:
        return "other"
    top = levels[0]
    if top in TOP_LEVEL:
        if len(levels) > 1 and (top, levels[1]) in SECOND_LEVEL:
            return SECOND_LEVEL[(top, levels[1])]
        return TOP_LEVEL[top]
    for text in reversed(levels):
        slug = _by_keywords(text)
        if slug:
            return slug
    return "other"


def ensure_categories(session: Session) -> None:
    existing = {c.slug: c for c in session.scalars(select(Category))}
    rows = [(i, slug, name, "grocery") for i, (slug, name, _k) in enumerate(UNIFIED_CATEGORIES)]
    rows += [(100 + i, slug, name, "tech") for i, (slug, name, _k) in enumerate(TECH_CATEGORIES)]
    for order, slug, name, segment in rows:
        cat = existing.get(slug)
        if cat is None:
            session.add(Category(slug=slug, name=name, sort_order=order, segment=segment))
        else:
            cat.name = name
            cat.sort_order = order
            cat.segment = segment
    session.flush()


def category_ids_by_slug(session: Session) -> dict[str, int]:
    return {c.slug: c.id for c in session.scalars(select(Category))}


def segment_of(value: str | None) -> str:
    """Раздел сайта из параметра запроса: неизвестное значение — продукты."""
    return value if value in SEGMENTS else "grocery"


def in_segment(segment: str):
    """Условие «карточка товара относится к разделу» (по категории карточки).
    Карточка без категории считается продуктом: так было до появления раздела «Техника»."""
    ids = select(Category.id).where(Category.segment == segment)
    if segment == "grocery":
        return Product.category_id.is_(None) | Product.category_id.in_(ids)
    return Product.category_id.in_(ids)
