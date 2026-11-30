from app.categories import map_category_slug
from app.normalize import (
    brand_key,
    is_assortment,
    normalize_gtin,
    parse_size,
    percents,
    sizes_compatible,
    unit_price,
)


def test_parse_size_units_and_packs():
    s = parse_size("Молоко 3,2% 1 л")
    assert (s.value, s.unit) == (1000.0, "ml")
    assert parse_size("МУКА «СУЛТАН» 2КГ").value == 2000.0
    assert parse_size("МЫЛО «PALMOLIVE» 4+1 5*70ГР").value == 350.0  # мультипак
    assert parse_size("Чай 100 пакетиков").unit == "pcs"
    weighted = parse_size("Яблоки, кг")
    assert weighted.per_kg and weighted.value == 1000.0


def test_size_range_is_not_exact():
    s = parse_size("БАТОНЧИКИ «SNICKERS», «TWIX» 80-82 Г")
    assert s.is_range and not s.known


def test_sizes_compatible():
    assert sizes_compatible(parse_size("1,25 л"), parse_size("1250 мл"))
    assert not sizes_compatible(parse_size("1 л"), parse_size("0,9 л"))


def test_gtin_checksum():
    assert normalize_gtin("4870091002544") == "4870091002544"
    assert normalize_gtin("4870091002545") is None  # неверная контрольная цифра
    assert normalize_gtin("036000291452") == "0036000291452"  # UPC-A → EAN-13
    assert normalize_gtin("46204813") == "46204813"  # EAN-8
    assert normalize_gtin("abc") is None


def test_brand_keys_across_scripts_and_spelling():
    assert brand_key("Боржоми") == brand_key("Borjomi") == brand_key("БОРЖОМИ")
    assert brand_key("Пиала") == brand_key("Piala")
    assert brand_key("Махеевъ") == brand_key("Makheev")
    assert brand_key("Cелесте") == brand_key("Celeste")  # латинская «C» в кириллическом слове


def test_misc_helpers():
    assert is_assortment("ЧИПСЫ «LAYS» В АССОРТИМЕНТЕ 70 Г")
    assert percents("Молоко 3,2% 1 л") == {3.2}
    assert unit_price(599, parse_size("Мука 2 кг")) == (299.5, "кг")


def test_category_mapping():
    assert map_category_slug("Орехи, сухофрукты и снеки / Чипсы") == "snacks"  # не «фрукты»
    assert map_category_slug("Молоко, сыр и яйца / Сыр") == "dairy"
    assert map_category_slug("Из других стран / Европа / Печенье, вафли") == "sweets"
    assert map_category_slug("Книги / Детская литература") == "kids"
    assert map_category_slug("Книги / Художественная литература") == "books"
    assert map_category_slug("Чай, Кофе, Какао") == "tea-coffee"  # категория Magnum
    assert map_category_slug(None) == "other"
