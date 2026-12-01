"""Парсер A-Store (a-store.kz): каталог акций, опубликованный картинками.

Источник — то, что сайт показывает посетителям: https://a-store.kz/data/catalog.json
(города, даты действия каталога, число страниц) и страницы-картинки
https://a-store.kz/catalog/<город>/NN.webp. Текстового слоя нет, поэтому ценники
распознаются (см. ocr.py).

Как читается страница. Ценник каждой позиции — жёлтая полоса с крупной ценой и красная
плашка, на которой белым написаны процент скидки и зачёркнутая старая цена. Плашки
находятся по цвету; из каждой вырезаются только пиксели нужного цвета (чёрные цифры на
жёлтом, белые на красном), поэтому фон и линия зачёркивания почти не мешают. Название —
текст над картинкой товара в той же колонке.

Проверка. Позиция публикуется, только если:
- новая цена прочитана дважды (по маске цвета и по исходным пикселям) с одинаковым результатом;
- новая цена, старая цена и процент на плашке сходятся: (старая − новая) / старая
  отличается от процента не больше чем на PCT_TOLERANCE п.п.
Иначе позиция пропускается — лучше не показать товар, чем показать неверную цену.

Ограничения источника: только акционные товары на время действия каталога, без
обычных цен, штрихкодов и наличия.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO

from ..normalize import clean, extract_quoted_brands, name_hash, parse_size
from ..timeutil import parse_date
from .base import BaseScraper, ScrapedOffer, ScrapeResult, discount_from_prices, stored_image_url
from .http import ScrapeError
from .ocr import OcrEngine, OcrLine, OcrUnavailable, get_engine

SITE = "https://a-store.kz"
# Магазин округляет процент на плашке, поэтому расхождение до ~0,5 п.п. нормально.
# Ошибка распознавания в одной цифре цены почти всегда даёт расхождение больше 0,75 п.п.
PCT_TOLERANCE = 0.75


# ---------------------------------------------------------------- чистые функции (покрыты тестами)

_DIGIT_FIX = str.maketrans({
    "O": "0", "o": "0", "О": "0", "о": "0", "D": "0", "Q": "0",
    "З": "3", "з": "3", "б": "6", "l": "1", "I": "1", "|": "1", "i": "1", "!": "1",
    "S": "5", "s": "5", "B": "8", "В": "8", "g": "9", "Z": "2", "z": "2",
})


def parse_int(text: str | None, *, percent: bool = False) -> int | None:
    """Число из распознанной строки. Для процента знак % часто читается как «0/0»."""
    if not text:
        return None
    t = text.strip().translate(_DIGIT_FIX)
    if percent:
        t = re.sub(r"\s*(?:%|0\s*/\s*0|°\s*/\s*0|0\s*/\s*о)\s*$", "", t)
    digits = re.sub(r"\D", "", t)
    if not digits or len(digits) > 6:
        return None
    return int(digits)


def check_prices(price: int | None, pct: int | None, old: int | None) -> bool:
    """Новая цена, старая цена и процент скидки на плашке должны сходиться."""
    if price is None or old is None or pct is None:
        return False
    if not (50 <= price <= 500_000) or not (1 <= pct <= 95) or not (price < old <= price * 20):
        return False
    real = (old - price) / old * 100
    return abs(real - pct) <= PCT_TOLERANCE


_QUOTES = "\"”“„″«»"


def clean_name(text: str) -> str:
    s = text
    # кавычки любого вида → «»
    s = re.sub(rf"[{_QUOTES}]\s*([^{_QUOTES}]+?)\s*[{_QUOTES}]", r"«\1»", s)
    s = re.sub(r"[\"”“„″]", "", s)  # непарные кавычки
    # знак % распознаётся как «0/0»: «45 0/0», «450/0100 гр»
    s = re.sub(r"(\d{1,2})\s?[0оo°]\s?/\s?[0оo]", r"\1%", s)
    s = re.sub(r"%(?=\d)", "% ", s)
    s = re.sub(r"\s+/\s*$", "", s)
    s = re.sub(r"(?<=\w)«", " «", s)
    s = re.sub(r"»(?=\w)", "» ", s)
    # «ЗОО гр» → «300 гр»: буквы З и О на месте цифр перед единицей измерения
    s = re.sub(r"(?<![\wА-Яа-я])([\dЗОзо]{2,4})(?=\s*(?:гр|г|мл|л|кг|шт|см|м)\b)",
               lambda m: m.group(1).translate(str.maketrans("ЗОзо", "3030")), s)
    # латиница в верхнем регистре: «NlVEA» → «NIVEA», «GOLDEN MILk» → «GOLDEN MILK»
    def _upper_latin(m: re.Match) -> str:
        w = m.group(0)
        letters = [ch for ch in w if ch.isalpha()]
        if len(letters) >= 3 and sum(ch.isupper() for ch in letters) >= len(letters) * 0.6:
            return w.replace("l", "I").upper()
        return w
    s = re.sub(r"[A-Za-z][A-Za-z.&'-]*[A-Za-z]", _upper_latin, s)
    return clean(s)


def merge_rows(lines: list[OcrLine]) -> list[OcrLine]:
    """Склеивает куски одной строки (движок иногда делит строку на части)."""
    rows: list[OcrLine] = []
    for ln in sorted((ln for ln in lines if ln.text.strip()), key=lambda ln: (ln.y, ln.x)):
        for r in rows:
            mid_a, mid_b = r.y + r.h / 2, ln.y + ln.h / 2
            if abs(mid_a - mid_b) <= max(r.h, ln.h) * 0.5:
                parts = sorted([(r.x, r.text), (ln.x, ln.text)])
                x0, y0 = min(r.x, ln.x), min(r.y, ln.y)
                x1, y1 = max(r.x + r.w, ln.x + ln.w), max(r.y + r.h, ln.y + ln.h)
                r.text, r.x, r.y, r.w, r.h = " ".join(p[1] for p in parts), x0, y0, x1 - x0, y1 - y0
                break
        else:
            rows.append(OcrLine(ln.text.strip(), ln.x, ln.y, ln.w, ln.h))
    rows.sort(key=lambda ln: ln.y)
    return rows


_JUNK = re.compile(r"[•{}\[\]|;@#$^*_=<>~]")
_JUNK_OUTSIDE = re.compile(r"[а-яё][А-ЯЁ]|[A-Za-zА-Яа-яЁё][!'’]|[!'’][A-Za-zА-Яа-яЁё]")

# Частые заголовки разделов на казахском, которые иногда склеиваются с названием.
# Сравнение идёт по упрощённому написанию (см. _kz_key): казахские и похожие латинские
# буквы приводятся к русским, потому что распознавание путает их по-разному.
_KZ_HEADERS = {
    "сусын", "салкын шаи", "тис пастасы", "шаи", "кеспе", "шырын", "су", "макта", "корпе", "шаш бояуы",
    "езбе", "сут", "иримшик", "шужык", "нан", "ет", "тауык", "балык", "кампит", "жемис", "кокенис",
    "кокорис", "ун", "куриш", "журмыртка", "сусабын", "сабын", "кагаз", "ыдыс", "жуу", "балмуздак",
}
_KZ_MAP = str.maketrans({
    "ә": "а", "ғ": "г", "қ": "к", "ң": "н", "ө": "о", "ұ": "у", "ү": "у", "һ": "х", "і": "и", "й": "и",
    "a": "а", "c": "с", "e": "е", "o": "о", "p": "р", "x": "х", "y": "у", "i": "и", "t": "т", "k": "к",
    "m": "м", "h": "н", "b": "в", "ё": "е",
})


def _kz_key(s: str) -> str:
    return re.sub(r"[^а-я ]", "", s.lower().translate(_KZ_MAP)).strip()


def _strip_kz_header(name: str) -> str:
    words = name.split()
    for n in (2, 1):
        if len(words) > n + 1 and _kz_key(" ".join(words[:n])) in _KZ_HEADERS:
            rest = " ".join(words[n:])
            return rest[:1].upper() + rest[1:]
    return name


def _outside_quotes(s: str) -> str:
    return re.sub(r"«[^»]*»", " ", s)


def _junk_line(text: str) -> bool:
    """Строка похожа на надпись с упаковки или ошибку распознавания."""
    t = clean_name(text)
    return bool(_JUNK.search(t)) or bool(_JUNK_OUTSIDE.search(_outside_quotes(t)))


def looks_like_name(name: str) -> bool:
    if not (6 <= len(name) <= 160) or _JUNK.search(name):
        return False
    if len(re.findall(r"[A-Za-zА-Яа-яЁё]{2,}", name)) < 2:
        return False
    outside = _outside_quotes(name)
    if len(re.findall(r"[а-яё]", outside)) < 3 or _JUNK_OUTSIDE.search(outside):
        return False
    return bool(re.search(r"«[^»]{2,}»", name)) or bool(re.match(r"[А-ЯЁ][а-яё]{2,}", name))


def name_from_lines(lines: list[OcrLine], crop_height: int | None = None) -> str | None:
    """Первый сплошной блок текста в колонке: заголовок раздела на казахском, название, вес."""
    rows = [ln for ln in merge_rows(lines) if 12 <= ln.h <= 45]
    if not rows:
        return None
    if crop_height and rows[0].y > crop_height * 0.45:
        return None  # текст не сверху ячейки — значит, это не подпись товара
    block = [rows[0]]
    for ln in rows[1:]:
        prev = block[-1]
        if ln.y - (prev.y + prev.h) > max(14, prev.h * 0.9) or _junk_line(ln.text):
            break
        block.append(ln)
    first = clean_name(block[0].text)
    header = None
    if len(block) >= 2:
        rest = clean_name(" ".join(ln.text for ln in block[1:]))
        bigger = block[0].h >= 1.15 * min(ln.h for ln in block[1:])
        short = len(first.split()) <= 2 and not re.search(rf"[\d{_QUOTES}]", first)
        # Заголовок раздела на казахском («Ірімшік», «Майонез») набран крупнее названия.
        # Казахские буквы распознаются с ошибками, поэтому заголовок не проверяется на «мусор».
        if bigger or (short and (rest[:1] == "«" or rest[:1].islower())):
            header = first
            block = block[1:]
    if header is None and _junk_line(block[0].text):
        return None
    name = clean_name(" ".join(ln.text for ln in block))
    if header and name.startswith("«") and len(header.split()) == 1 and not _junk_line(header):
        # «“3 ЖЕЛАНИЯ” провансаль» под заголовком «Майонез»: тип товара есть только в заголовке
        name = f"{header} {name}"
    elif name[:1].islower():
        name = name[:1].upper() + name[1:]
    name = _strip_kz_header(name)
    return name if looks_like_name(name) else None


# ---------------------------------------------------------------- разбор страницы

@dataclass
class Tag:
    price_img: object
    price_raw_img: object
    pct_img: object
    old_img: object
    old_thin_img: object
    name_img: object
    box: tuple[int, int, int, int] = (0, 0, 0, 0)  # область ценника на странице (для проверки глазами)
    photo_img: object = None                       # фото товара из той же ячейки


def _runs(flags, min_len: int = 1, max_gap: int = 0) -> list[tuple[int, int]]:
    import numpy as np
    idx = np.flatnonzero(flags)
    if idx.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(idx) > max_gap + 1)
    starts = np.r_[idx[0], idx[breaks + 1]]
    ends = np.r_[idx[breaks], idx[-1]] + 1
    return [(int(s), int(e)) for s, e in zip(starts, ends) if e - s >= min_len]


def _mask_image(mask, pad: int = 16, scale: float = 1.0, thicken: bool = False):
    """Маска → чёрный текст на белом, обрезанный по содержимому."""
    import numpy as np
    from PIL import Image, ImageFilter
    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return None
    m = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    im = Image.fromarray(np.where(m, 0, 255).astype(np.uint8), "L")
    if scale != 1.0:
        im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS)
    if thicken:  # тонкий шрифт старой цены: утолщаем штрихи
        im = im.filter(ImageFilter.MinFilter(3))
    canvas = Image.new("L", (im.width + 2 * pad, im.height + 2 * pad), 255)
    canvas.paste(im, (pad, pad))
    return canvas


def find_tags(img) -> list[Tag]:
    """Находит ценники на странице каталога по цветам жёлтой полосы и красной плашки."""
    import numpy as np
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    R, G, B = a[..., 0], a[..., 1], a[..., 2]
    H, W = R.shape
    yellow = (R > 200) & (G > 165) & (B < 140) & ((R - B) > 100)
    red = (R > 170) & (G < 110) & (B < 110) & ((R - G) > 90)
    white = (R > 205) & (G > 205) & (B > 205)
    dark = (R + G + B) < 270

    bars = _runs(yellow.sum(axis=1) > W * 0.12, min_len=max(20, int(H * 0.02)), max_gap=3)
    if not bars:
        return []
    y0s = [b[0] for b in bars]
    pitch = int(np.median(np.diff(y0s))) if len(bars) > 1 else int(H * 0.23)

    tags: list[Tag] = []
    for bi, (y0, y1) in enumerate(bars):
        bh = y1 - y0
        cell_top = bars[bi - 1][1] if bi > 0 else max(0, y0 - pitch + bh)
        col_red = red[y0:y1].sum(axis=0) > bh * 0.25
        badges = _runs(col_red, min_len=max(30, int(W * 0.04)), max_gap=4)
        cell_left = 0
        for x0, x1 in badges:
            bx0, bx1 = max(0, x0 - 30), min(W, x1 + 60)
            # верх плашки: сплошной участок красного, который доходит до полосы
            ys = max(0, y0 - 2 * bh)
            rows = red[ys:y1, bx0:bx1].sum(axis=1) > (x1 - x0) * 0.15
            top = y0
            for s, e in _runs(rows, min_len=3, max_gap=2):
                if s + ys <= y0 < e + ys:
                    top = s + ys
                    break
            sub_red = red[top:y1, bx0:bx1]
            inside = np.zeros_like(sub_red)
            for r in range(sub_red.shape[0]):
                xs = np.flatnonzero(sub_red[r])
                if xs.size:
                    inside[r, xs[0]:xs[-1] + 1] = True
            text = white[top:y1, bx0:bx1] & inside
            # Линия зачёркивания режет цифры старой цены: пиксели линии, над и под которыми
            # рядом есть цифра, возвращаются в цифру.
            strike = inside & ~white[top:y1, bx0:bx1] & ~sub_red  # линия и её сглаженные края
            above = np.zeros_like(text)
            below = np.zeros_like(text)
            for d in range(1, 6):
                above[d:] |= text[:-d]
                below[:-d] |= text[d:]
            text = text | (strike & above & below)
            bands = _runs(text.sum(axis=1) > 0, min_len=4, max_gap=2)
            pct_img = old_img = old_thin_img = None
            if len(bands) >= 2:
                upper = [b for b in bands[:-1]]
                ps, pe = max(upper, key=lambda b: b[1] - b[0])
                os_, oe = bands[-1]
                pct_img = _mask_image(text[ps:pe])
                old_img = _mask_image(text[os_:oe], scale=2.0, thicken=True)
                old_thin_img = _mask_image(text[os_:oe], scale=2.0)
            price_mask = dark[y0:y1, cell_left:x0]
            price_img = _mask_image(price_mask)
            price_raw_img = None
            pys, pxs = np.nonzero(price_mask)
            if pys.size:
                from PIL import ImageOps
                box = (cell_left + int(pxs.min()) - 6, y0 + int(pys.min()) - 6,
                       cell_left + int(pxs.max()) + 7, y0 + int(pys.max()) + 7)
                price_raw_img = ImageOps.autocontrast(img.convert("L").crop(box))
            name_bottom = min(y0 - 10, cell_top + int(pitch * 0.27))
            name_img = None
            if name_bottom - cell_top > 20:
                region = img.convert("L").crop((cell_left, cell_top, min(W, x1 + 25), name_bottom))
                name_img = region
            photo = crop_photo(img, a, (cell_left, name_bottom, min(W, x1 + 25), min(top, y0) - 2))
            tags.append(Tag(price_img, price_raw_img, pct_img, old_img, old_thin_img, name_img,
                            (cell_left, top, bx1, y1), photo))
            cell_left = min(W, x1 + 25)
    return tags


PHOTO_MAX_SIDE = 360


def crop_photo(img, a, box):
    """Фото товара в ячейке между подписью и ценником: всё, что не белый фон ячейки
    и не жёлтый фон страницы. Возвращает картинку или None, если фото не найдено."""
    import numpy as np
    x0, y0, x1, y1 = box
    if x1 - x0 < 80 or y1 - y0 < 80:
        return None
    sub = a[y0:y1, x0:x1]
    R, G, B = sub[..., 0], sub[..., 1], sub[..., 2]
    background = ((R > 232) & (G > 232) & (B > 232)) | ((R > 200) & (G > 165) & (B < 140) & ((R - B) > 100))
    fg = ~background
    h, w = fg.shape
    # фото — самый высокий сплошной блок строк; строки текста подписи короче и отделены промежутком
    rows = _runs(fg.sum(axis=1) > max(3, int(w * 0.02)), min_len=1, max_gap=6)
    if not rows:
        return None
    r0, r1 = max(rows, key=lambda r: r[1] - r[0])
    cols = _runs(fg[r0:r1].sum(axis=0) > max(2, int((r1 - r0) * 0.02)), min_len=1, max_gap=10)
    if not cols:
        return None
    c0, c1 = cols[0][0], cols[-1][1]
    if r1 - r0 < 60 or c1 - c0 < 60 or (r1 - r0) * (c1 - c0) < 0.12 * w * h:
        return None  # слишком мелко для фото товара
    pad = 6
    crop = img.convert("RGB").crop((x0 + max(0, c0 - pad), y0 + max(0, r0 - pad),
                                    x0 + min(w, c1 + pad), y0 + min(h, r1 + pad)))
    crop.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
    return crop


@dataclass
class PageItem:
    name: str | None
    price: int | None
    price_check: int | None
    pct: int | None
    old: int | None
    old_check: int | None = None
    photo: object = None

    @property
    def valid(self) -> bool:
        return (bool(self.name) and self.price == self.price_check and self.old == self.old_check
                and check_prices(self.price, self.pct, self.old))


def read_page(img, engine: OcrEngine) -> list[PageItem]:
    tags = find_tags(img)
    if not tags:
        return []
    from PIL import Image
    blank = Image.new("L", (60, 60), 255)
    digit_imgs = []
    for t in tags:
        digit_imgs += [t.price_img or blank, t.price_raw_img or blank, t.pct_img or blank,
                       t.old_img or blank, t.old_thin_img or blank]
    digits = engine.digits(digit_imgs)
    names = engine.lines([t.name_img or blank for t in tags])
    items = []
    for i, t in enumerate(tags):
        p, p2, c, o, o2 = digits[5 * i: 5 * i + 5]
        items.append(PageItem(
            name=name_from_lines(names[i], t.name_img.height) if t.name_img is not None else None,
            price=parse_int(p) if t.price_img is not None else None,
            price_check=parse_int(p2) if t.price_raw_img is not None else None,
            pct=parse_int(c, percent=True) if t.pct_img is not None else None,
            old=parse_int(o) if t.old_img is not None else None,
            old_check=parse_int(o2) if t.old_thin_img is not None else None,
            photo=t.photo_img,
        ))
    return items


def encode_photo(photo) -> bytes | None:
    if photo is None:
        return None
    buf = BytesIO()
    photo.save(buf, "WEBP", quality=80, method=6)
    return buf.getvalue()


# ---------------------------------------------------------------- парсер

class AStoreScraper(BaseScraper):
    code = "astore"
    name = "A-Store"
    base_url = SITE
    color = "#009E73"  # проверено на различимость при дальтонизме с цветами Magnum и Arbuz (тёмный фон)
    default_interval_min = 720
    request_delay = 2.0

    def extra_headers(self) -> dict:
        return {"Referer": SITE + "/"}

    def scrape(self) -> ScrapeResult:
        try:
            import numpy  # noqa: F401
            from PIL import Image
        except ImportError:
            msg = "A-Store: не установлены Pillow и numpy (backend/requirements-ocr.txt)"
            self.ctx.log("error", msg, None)
            return ScrapeResult([], complete=False, errors=1, notes=[msg])
        try:
            engine = get_engine()
        except OcrUnavailable as exc:
            self.ctx.log("error", "A-Store: распознавание недоступно", str(exc))
            return ScrapeResult([], complete=False, errors=1, notes=[str(exc)])

        city_id = self.ctx.settings.city_info.get("astore_city")
        if not city_id:
            msg = "У A-Store нет каталога для выбранного города"
            self.ctx.log("warning", msg, self.ctx.settings.city)
            return ScrapeResult([], complete=False, errors=1, notes=[msg])
        try:
            meta = self.http.get(f"{SITE}/data/catalog.json").json()
            city = next(c for c in meta.get("cities") or [] if c.get("id") == city_id)
            pages = int(city["pages"])
            folder = str(city["dir"]).strip("/")
        except (ScrapeError, ValueError, KeyError, StopIteration) as exc:
            self.ctx.log("error", "A-Store: не удалось прочитать описание каталога", str(exc))
            return ScrapeResult([], complete=False, errors=1, notes=["нет описания каталога"])
        starts, ends = parse_date(city.get("from")), parse_date(city.get("to"))

        offers: dict[str, ScrapedOffer] = {}
        seen_tags = rejected = errors = done_pages = 0
        for n in range(1, pages + 1):
            url = f"{SITE}/{folder}/{n:02d}.webp"
            try:
                img = Image.open(BytesIO(self.http.get(url).content))
                img.load()
                items = read_page(img, engine)
            except (ScrapeError, OSError, OcrUnavailable) as exc:
                errors += 1
                self.ctx.log("error", f"A-Store: страница {n} не обработана", f"{url}: {exc}")
                continue
            done_pages += 1
            for it in items:
                seen_tags += 1
                if not it.valid:
                    rejected += 1
                    continue
                offer = self._offer(it, url, starts, ends)
                offers.setdefault(offer.external_id, offer)
            self.ctx.heartbeat(done_pages, len(offers))

        notes = [f"движок: {engine.name}; каталог {city.get('from')} – {city.get('to')}, страниц {pages}",
                 f"ценников найдено {seen_tags}, принято {len(offers)}, отклонено проверкой {rejected}"]
        self.ctx.log("info", f"A-Store: принято {len(offers)} из {seen_tags} ценников", notes[0])
        complete = errors == 0 and bool(offers)
        return ScrapeResult(list(offers.values()), complete=complete, pages=done_pages, errors=errors, notes=notes)

    @staticmethod
    def _offer(it: PageItem, url: str, starts, ends) -> ScrapedOffer:
        name = it.name or ""
        size = parse_size(name)
        brands = extract_quoted_brands(name)
        first_word = re.split(r"[\s«]", name, maxsplit=1)[0]
        data = encode_photo(it.photo)
        return ScrapedOffer(
            external_id=f"name:{name_hash(name)}",
            name=name,
            price=float(it.price),
            old_price=float(it.old),
            discount_pct=discount_from_prices(it.price, it.old),
            brand=", ".join(brands) if brands else None,
            category_raw=first_word or None,
            size=size,
            is_weighted=size.per_kg,
            url=url,
            image_url=stored_image_url(data, "webp") if data else None,
            image_data=data,
            promo_label="Каталог акций",
            promo_starts=starts,
            promo_ends=ends,
            is_available=None,  # каталог не сообщает наличие
        )
