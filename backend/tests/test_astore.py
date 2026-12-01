"""A-Store: разбор каталога-картинки без настоящего распознавания (движок подменяется)."""
import pytest

from app.scrapers.astore import (
    PageItem,
    check_prices,
    clean_name,
    find_tags,
    looks_like_name,
    name_from_lines,
    parse_int,
    read_page,
)
from app.scrapers.ocr import OcrEngine, OcrLine

pytest.importorskip("numpy")
PIL = pytest.importorskip("PIL")


def test_parse_int_and_percent():
    assert parse_int("1 075") == 1075
    assert parse_int("!125") == 1125           # единица, разрезанная линией зачёркивания
    assert parse_int("26%", percent=True) == 26
    assert parse_int("260/0", percent=True) == 26  # знак % прочитан как «0/0»
    assert parse_int("100/0", percent=True) == 10
    assert parse_int("") is None
    assert parse_int("abc") is None


def test_check_prices_tolerance():
    assert check_prices(1185, 20, 1480)       # 19,9 % при плашке 20 %
    assert not check_prices(1185, 20, 1460)   # ошибка в одной цифре старой цены
    assert not check_prices(1185, 20, None)
    assert not check_prices(1480, 20, 1185)   # старая меньше новой
    assert not check_prices(20, 20, 25)       # слишком маленькая цена


def test_clean_name():
    assert clean_name('Сыр ”BONFESTO” моцарелла 450/0100 гр') == "Сыр «BONFESTO» моцарелла 45% 100 гр"
    assert clean_name('Творог "GOLDEN MILk" 5% ЗОО гр') == "Творог «GOLDEN MILK» 5% 300 гр"
    assert clean_name('Напиток"ЧЕРНОГОЛОВКА” кола') == "Напиток «ЧЕРНОГОЛОВКА» кола"
    assert clean_name("Гель «NlVEA» для душа") == "Гель «NIVEA» для душа"


def test_looks_like_name():
    assert looks_like_name("Сыр «КОМО» сливочный 50% 200 гр")
    assert looks_like_name("Пельмени домашние говядина 100 гр")
    assert not looks_like_name("tandau")
    assert not looks_like_name("ЧеркЕзоВо Черк;зоВо")
    assert not looks_like_name("80 гр")


def L(text, y, h, x=10):
    return OcrLine(text, x, y, 300, h)


def test_name_from_lines_drops_kazakh_header():
    lines = [L("Ірімшік", 18, 27), L('Сыр ”КОМО” сливочный 50%', 50, 22), L("200 гр", 78, 18)]
    assert name_from_lines(lines, 150) == "Сыр «КОМО» сливочный 50% 200 гр"


def test_name_from_lines_header_with_ocr_errors_and_brand_first():
    lines = [L("Майонез", 18, 27), L("”3 ЖЕЛАНИЯ” провансаль", 50, 22), L("50,5% 800 гр", 78, 21)]
    assert name_from_lines(lines, 150) == "Майонез «3 ЖЕЛАНИЯ» провансаль 50,5% 800 гр"
    lines = [L("ШашКа арналЕан лак", 23, 27), L('Лак для волос ”TAFT” объем', 54, 20), L("250 мл", 82, 22)]
    assert name_from_lines(lines, 150) == "Лак для волос «TAFT» объем 250 мл"


def test_name_from_lines_without_header_and_packaging_noise():
    lines = [L("Картошка", 15, 21), L("80 гр", 43, 21), L("ТАХТА", 110, 28)]
    assert name_from_lines(lines, 150) == "Картошка 80 гр"
    assert name_from_lines([L("Nesqtj!", 72, 40)], 150) is None   # не сверху ячейки


# ---------------------------------------------------------------- страница целиком

def _page():
    """Синтетическая страница: 2 ряда по 3 ценника (жёлтая полоса + красная плашка с белым текстом)."""
    from PIL import Image, ImageDraw
    W, H = 1500, 1300
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    for y0 in (500, 1100):
        d.rectangle((0, y0, W, y0 + 90), fill=(247, 220, 40))           # жёлтая полоса
        for c in range(3):
            x = c * 500
            d.rectangle((x + 60, y0 + 20, x + 200, y0 + 70), fill="black")   # «новая цена»
            d.rectangle((x + 260, y0 - 30, x + 470, y0 + 90), fill=(230, 40, 40))  # плашка
            d.rectangle((x + 300, y0 - 20, x + 420, y0 + 20), fill="white")    # «процент»
            d.rectangle((x + 310, y0 + 45, x + 410, y0 + 70), fill="white")    # «старая цена»
            d.rectangle((x + 20, y0 - 420, x + 300, y0 - 395), fill="black")   # «название»
    return im


class FakeEngine(OcrEngine):
    name = "fake"

    def __init__(self, digits, names):
        self._digits, self._names = digits, names

    def digits(self, images):
        assert len(images) == len(self._digits)
        return list(self._digits)

    def lines(self, images):
        assert len(images) == len(self._names)
        return [[OcrLine(n, 10, 30, 200, 22)] for n in self._names]


def test_find_tags_on_synthetic_page():
    tags = find_tags(_page())
    assert len(tags) == 6
    for t in tags:
        assert t.price_img is not None and t.price_raw_img is not None
        assert t.pct_img is not None and t.old_img is not None and t.name_img is not None


def test_read_page_validates_each_item():
    digits = []
    for price, check, pct, old, old2 in [("945", "945", "16%", "1125", "1125"),    # верно
                                         ("1185", "1185", "20%", "1460", "1460"),  # старая цена с ошибкой
                                         ("915", "916", "26%", "1240", "1240"),    # прочтения цены разошлись
                                         ("665", "665", "49%", "1295", "1293"),    # прочтения старой разошлись
                                         ("2715", "2715", "25%", "3620", "3620"),
                                         ("3389", "3389", "20%", "4240", "4240")]:
        digits += [price, check, pct, old, old2]
    names = ["Яйцо перепелиное «SALEM QUS» 20 шт", "Сыр «КОМО» сливочный 200 гр", "Сыр «BONFESTO» 100 гр",
             "Драже «ALBO» 200 гр", "Сыр «HOCHLAND» 400 гр", "Шпикачки «ПАПА МОЖЕТ» 1 кг"]
    items = read_page(_page(), FakeEngine(digits, names))
    assert [it.valid for it in items] == [True, False, False, False, True, True]
    assert items[0] == PageItem("Яйцо перепелиное «SALEM QUS» 20 шт", 945, 945, 16, 1125, 1125)
