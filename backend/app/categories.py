"""Единые категории и правила приведения к ним категорий магазинов.

Категория магазина приходит строкой уровней «Раздел / Подраздел / Группа».
Сначала раздел верхнего уровня ищется в явной таблице соответствий; для
смешанных разделов («Из других стран» и т. п.) и незнакомых названий
используются ключевые слова — от самого глубокого уровня к верхнему.
Ключевые слова сравниваются с началом слова, поэтому «сухофрукты» не
попадают во «фрукты».
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Category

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

_KEY_RES = [(slug, re.compile(r"(?<![а-яa-z])(?:" + "|".join(re.escape(k) for k in keys) + ")"))
            for slug, _name, keys in UNIFIED_CATEGORIES if keys]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().replace("ё", "е")).strip()


def _by_keywords(text: str) -> str | None:
    for slug, rx in _KEY_RES:
        if rx.search(text):
            return slug
    return None


def map_category_slug(raw: str | None) -> str:
    """Определяет единую категорию по названию категории магазина."""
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
    for i, (slug, name, _keys) in enumerate(UNIFIED_CATEGORIES):
        cat = existing.get(slug)
        if cat is None:
            session.add(Category(slug=slug, name=name, sort_order=i))
        else:
            cat.name = name
            cat.sort_order = i
    session.flush()


def category_ids_by_slug(session: Session) -> dict[str, int]:
    return {c.slug: c.id for c in session.scalars(select(Category))}
