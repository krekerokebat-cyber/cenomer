"""Парсер Toimart (toimart.kz): каталог скидок в PDF.

Источник — то, что сайт показывает посетителям: страница https://www.toimart.kz/catalogs со списком
каталогов (название, даты действия «03.12-16.12», ссылка «Скачать» на PDF). robots.txt сайта
разрешает и страницу, и файлы. Товаров с обычной ценой на сайте нет — только акционные позиции
каталога на время его действия, без штрихкодов, фото и наличия.

Как читается PDF. У страниц есть текстовый слой (pypdf). Каждая надпись в нём повторена 2–3 раза
(тени оформления), значок «Хит цена» разбит на отдельные буквы — повторы схлопываются, значок
отбрасывается. Карточка товара — группа мелких подписей (бренд, «вид на казахском / на русском»,
фасовка, вкус) и крупная цена под ними в той же колонке; над ценой — «-21%» и зачёркнутая старая
цена. Подписи и цены связываются по координатам на странице, а не по порядку текста: порядок
в PDF не совпадает с расположением карточек.

Проверка. Позиция публикуется, только если:
- над ценой ровно одна группа подписей, и эта группа не претендует на другую цену;
- если есть скидка — старая цена больше новой и процент на ценнике сходится с ценами
  (расхождение не больше PCT_TOLERANCE п.п., магазин округляет процент).
Иначе позиция пропускается — лучше не показать товар, чем показать чужую цену.
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO

from ..categories import map_category_slug
from ..normalize import Size, name_hash, parse_size
from ..timeutil import utcnow
from .base import BaseScraper, ScrapedOffer, ScrapeResult, discount_from_prices
from .http import ScrapeError

SITE = "https://www.toimart.kz"
CATALOGS = "/catalogs"
PCT_TOLERANCE = 1.5
MAX_PDF_BYTES = 40_000_000

_KZ = re.compile(r"[әғқңөұүһіӘҒҚҢӨҰҮҺІ]")
_SIZE = re.compile(r"(?:\d[\d.,*]*\s*(?:г|гр|кг|мл|л|шт|рул|лист\w*)\.?(?:\s|$|/))|^\s*(?:шт|кг)\.?\s*$", re.I)
_JUNK = re.compile(r"^(?:[ХXит!]+|Цена|Хит|ХИТ ЦЕНА|Хит цена)$")


# ---------------------------------------------------------------- чистые функции (покрыты тестами)

@dataclass
class Frag:
    x: float
    y: float
    fs: float
    text: str


@dataclass
class Card:
    labels: list[Frag]
    price: int | None = None
    old: int | None = None
    pct: int | None = None
    header: str | None = None
    claims: list = field(default_factory=list)

    @property
    def top(self) -> float:
        return max(f.y for f in self.labels)

    @property
    def bottom(self) -> float:
        return min(f.y for f in self.labels)

    @property
    def left(self) -> float:
        return min(f.x for f in self.labels)

    @property
    def right(self) -> float:
        return max(f.x for f in self.labels)


def parse_catalogs(html: str) -> list[tuple[str, str, str]]:
    """Каталоги со страницы /catalogs: (название, даты как на сайте, путь к PDF)."""
    out = []
    for li in re.findall(r"<li[^>]*>(.*?)</li>", html, re.S):
        pdf = re.search(r'href="([^"]+\.pdf)"', li)
        if not pdf:
            continue
        title = re.search(r'catalog-card__title[^>]*>(.*?)</p>', li, re.S)
        period = re.search(r'catalog-card__description[^>]*>(.*?)</p>', li, re.S)
        out.append((_strip(title.group(1)) if title else "Каталог скидок",
                    _strip(period.group(1)) if period else "", html_lib.unescape(pdf.group(1))))
    return out


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_period(text: str, today: date) -> tuple[date | None, date | None]:
    """«03.12-16.12» → даты действия; год — текущий (каталог через Новый год — конец в следующем)."""
    m = re.search(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\s*[-–—]\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", text or "")
    if not m:
        return None, None
    d1, m1, y1, d2, m2, y2 = m.groups()

    def year(y):
        return None if not y else (int(y) + 2000 if len(y) == 2 else int(y))
    try:
        start_year = year(y1) or today.year
        if not y1 and int(m1) == 12 and today.month == 1:
            start_year -= 1
        start = date(start_year, int(m1), int(d1))
        end = date(year(y2) or start.year, int(m2), int(d2))
        if end < start and not y2:
            end = date(start.year + 1, int(m2), int(d2))
    except ValueError:
        return None, None
    return start, end


def collapse(text: str) -> str:
    """«DAN FOODDAN FOOD» → «DAN FOOD»: повторы теней оформления."""
    t = text.replace("\n", " ")
    for k in (3, 2):
        n = len(t)
        if n % k == 0 and n // k >= 2 and t[: n // k] * k == t:
            t = t[: n // k]
            break
    return re.sub(r"\s+", " ", t).strip()


def page_fragments(page) -> list[Frag]:
    """Фрагменты текста страницы pypdf с координатами (y растёт вверх) и размером шрифта."""
    raw = []

    def visit(text, cm, tm, _font, size):
        if not text or not text.strip():
            return
        a, b, c, d, e, f = tm
        A, B, C, D, E, F = cm
        x = e * A + f * C + E
        y = e * B + f * D + F
        scale = abs(c * B + d * D) or 1.0
        raw.append(Frag(round(x, 1), round(y, 1), round(size * scale, 1), text))

    page.extract_text(visitor_text=visit)
    return dedupe(raw)


def dedupe(frags: list[Frag]) -> list[Frag]:
    """Схлопывает тени: на одном месте «LO» и «LOLO» (или «LOLOLO») — это одна надпись «LO»."""
    by_pos: dict[tuple, list[Frag]] = {}
    for f in frags:
        t = collapse(f.text)
        if t and not _JUNK.match(t):
            by_pos.setdefault((round(f.x), round(f.y)), []).append(Frag(f.x, f.y, f.fs, t))
    out = []
    for group in by_pos.values():
        texts = []
        for f in sorted(group, key=lambda f: len(f.text)):
            if any(f.text == u * (len(f.text) // len(u)) and len(f.text) % len(u) == 0 for u in texts):
                continue
            texts.append(f.text)
            out.append(f)
    return out


def _is_price(f: Frag) -> bool:
    return f.fs >= 20 and re.fullmatch(r"\d{2,6}", f.text) is not None


def _is_pct(f: Frag) -> bool:
    return 9 <= f.fs < 20 and re.fullmatch(r"-\s?\d{1,2}\s?%", f.text) is not None


def _is_small_num(f: Frag) -> bool:
    return 9 <= f.fs < 20 and re.fullmatch(r"\d{2,6}", f.text) is not None


def _is_label(f: Frag) -> bool:
    return 5.5 <= f.fs <= 11 and not _is_pct(f) and not _is_small_num(f)


def _is_big_text(f: Frag) -> bool:
    return 13 <= f.fs < 20 and not re.fullmatch(r"[\d\s%-]+", f.text) and len(f.text) >= 2


def split_big(frags: list[Frag]) -> tuple[list[Frag], list[Frag]]:
    """Крупные надписи: бренд карточки на обложке (под ним сразу мелкие подписи той же карточки)
    или заголовок раздела («ГАСТРОНОМИЯ», «ФРУКТЫ - ОВОЩИ»), под которым подписей вплотную нет."""
    small = [f for f in frags if _is_label(f)]
    brands, headers = [], []
    for f in frags:
        if not _is_big_text(f):
            continue
        if any(0 < f.y - s.y <= 14 and abs(f.x - s.x) <= 7 * f.fs for s in small):
            brands.append(f)
        elif len(f.text) >= 4:
            headers.append(f)
    return brands, headers


def _linked(a: Frag, b: Frag) -> bool:
    dy, dx, fs = abs(a.y - b.y), abs(a.x - b.x), max(a.fs, b.fs)
    if dy <= max(13, 1.5 * fs) and dx <= max(60, 7 * fs):
        return True
    return dy <= 20 and dx <= 15  # бренд в две строки над подписями, выровненными по левому краю


def cluster_labels(labels: list[Frag]) -> list[list[Frag]]:
    parent = list(range(len(labels)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, a in enumerate(labels):
        for j in range(i + 1, len(labels)):
            if _linked(a, labels[j]):
                parent[find(i)] = find(j)
    groups: dict[int, list[Frag]] = {}
    for i, f in enumerate(labels):
        groups.setdefault(find(i), []).append(f)
    return list(groups.values())


def read_cards(frags: list[Frag], header: str | None = None,
               debug: list | None = None) -> tuple[list[Card], int, str | None]:
    """Карточки страницы: подписи + цена. Возвращает (принятые, отклонено, последний заголовок раздела).
    debug — список, куда пишутся причины отказа (для разбора каталога вручную)."""
    def why(reason, *items):
        if debug is not None:
            debug.append((reason, *items))
    prices = [f for f in frags if _is_price(f)]
    pcts = [f for f in frags if _is_pct(f)]
    nums = [f for f in frags if _is_small_num(f)]
    brands, headers = split_big(frags)
    headers.sort(key=lambda f: -f.y)
    labels = [f for f in frags if _is_label(f)] + brands
    cards = [Card(sorted(g, key=lambda f: (-f.y, f.x))) for g in cluster_labels(labels)]

    # цена — под своей группой подписей, в той же колонке; берётся ближайшая группа над ценой
    for p in prices:
        cands = [c for c in cards if 40 <= c.bottom - p.y <= 230 and c.left - 60 <= p.x <= c.right + 60]
        if cands:
            min(cands, key=lambda c: (c.bottom - p.y, abs(c.left - p.x))).claims.append(p)
    orphans = [p for p in prices if not any(p in c.claims for c in cards)]
    for p in orphans:
        why("цена без подписей над ней", p.text, p.x, p.y)
    rejected = len(orphans)
    good = []
    for c in cards:
        if not c.claims:
            continue  # подписи без цены: заголовки, адреса, оформление
        if len(c.claims) > 1:
            why("на одну карточку претендуют несколько цен", [p.text for p in c.claims], [f.text for f in c.labels])
            rejected += len(c.claims)
            continue
        p = c.claims[0]
        c.price = int(p.text)
        # «-21%» и старая цена — чуть выше цены, в той же колонке
        near = [q for q in pcts if 0 < q.y - p.y <= 50 and abs(q.x - p.x) <= 45]
        if near:
            q = min(near, key=lambda q: q.y - p.y)
            c.pct = int(re.sub(r"\D", "", q.text))
            olds = [n for n in nums if abs(n.y - q.y) <= 3 and 0 < n.x - q.x <= 90]
            c.old = int(min(olds, key=lambda n: n.x - q.x).text) if olds else None
            if c.old is None or c.old <= c.price:
                why("нет старой цены рядом с процентом", c.price, c.pct, [f.text for f in c.labels])
                rejected += 1
                continue
            real = (c.old - c.price) / c.old * 100
            if abs(real - c.pct) > PCT_TOLERANCE:
                why("процент не сходится с ценами", c.price, c.old, c.pct, [f.text for f in c.labels])
                rejected += 1
                continue
        above = [h for h in headers if h.y > c.top]
        c.header = min(above, key=lambda h: h.y - c.top).text if above else header
        if not card_name(c):
            why("не собрать название", c.price, [f.text for f in c.labels])
            rejected += 1
            continue
        good.append(c)
    if headers:
        header = headers[-1].text
    return good, rejected, header


# Казахские названия видов товара без особых букв (ә, ғ, қ, ң, ө, ұ, ү, һ, і)
_KZ_WORDS = {"нан", "сусын", "шай", "су", "май", "ет", "кеспе", "шырын", "сыра", "шарап", "сабын", "тамақ",
             "жеміс", "сірне", "кофе", "ұн", "тұз"}


def _is_kz(text: str) -> bool:
    words = re.findall(r"[^\W\d_]+", text.lower())
    return bool(_KZ.search(text)) or bool(words and words[0] in _KZ_WORDS)


def ru_part(text: str) -> str:
    """«Шұжық / колбаса» → «колбаса»; «Горошек зеленый / кукуруза» остаётся как есть."""
    parts = [p.strip() for p in text.split("/")]
    if len(parts) >= 2 and parts[-1] and _is_kz(parts[0]):
        return parts[-1]
    return text.strip()


def _nice_brand(s: str) -> str:
    # бренд кириллицей капсом: «ПАПА МОЖЕТ» → «Папа Может», а длинное название
    # («ЯГОДНЫЙ С МЕРЕНГОЙ») — «Ягодный с меренгой»; латиница — как есть
    if not (re.search(r"[А-ЯЁ]", s) and s.upper() == s):
        return s
    return s.title() if len(s.split()) <= 2 else s[:1].upper() + s[1:].lower()


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def card_parts(c: Card) -> dict:
    """Бренд — подписи самым крупным шрифтом карточки; вид товара — «на казахском / на русском»
    (или первая строка под брендом); фасовка — строка с г, кг, мл, л, шт; остальное — вкус, вид."""
    big = max(f.fs for f in c.labels)
    has_brand = big - min(x.fs for x in c.labels) >= 1
    lines: list[Frag] = []
    for f in c.labels:  # перенос по дефису: «Филе цыпленка-» + «бройлера»
        if lines and lines[-1].text.endswith("-") and abs(lines[-1].fs - f.fs) < 0.5:
            prev = lines[-1]
            lines[-1] = Frag(prev.x, prev.y, prev.fs, prev.text + f.text.strip())
        else:
            lines.append(f)
    brand, kind, size, rest = [], None, [], []
    for f in lines:
        t = f.text.strip(" ,")
        if not t:
            continue
        if has_brand and f.fs >= big - 0.5:
            brand.append(t)
        elif kind is None and "/" in t and _is_kz(t.split("/")[0]):
            kind = ru_part(t)
        elif _SIZE.search(t + " "):
            size.append(t)
        else:
            rest.append(t)
    if kind is None and rest and size:
        kind = rest.pop(0)  # «Сыр плавленый» под брендом без перевода
        while kind.endswith("/") and rest:  # «Горошек зеленый /» + «кукуруза» — перенос строки
            kind = f"{kind} {rest.pop(0)}"
    return {"brand": " ".join(brand), "kind": kind, "size": " ".join(size), "rest": " ".join(rest)}


def card_name(c: Card) -> str | None:
    p = card_parts(c)
    brand = _nice_brand(p["brand"]) if p["brand"] else ""
    rest = re.sub(r"\s*/\s*$", "", p["rest"]).lower()
    kind = p["kind"]
    if kind and kind.upper() == kind and re.search(r"[А-ЯЁ]", kind):
        kind = kind.lower()
    words = [_cap(kind), brand, rest] if kind else [_cap(rest), brand]
    name = re.sub(r"\s+", " ", " ".join(w for w in words if w)).strip()
    if p["size"]:
        name = f"{name}, {re.sub(r'\s*/\s*$', '', p['size'])}"
    # без вида товара («Доброе, 3,2% 800 мл», «В ассортименте, 0,25 л») не понять, что это за товар
    if len(name) < 6 or not kind or kind.lower().startswith("в ассортимент"):
        return None
    return name


# ---------------------------------------------------------------- парсер

class ToimartScraper(BaseScraper):
    code = "toimart"
    name = "Toimart"
    base_url = SITE
    color = "#E15C8F"  # розовый: отличается от оранжевого Magnum и фиолетового Galmart
    default_interval_min = 720
    request_delay = 2.0
    retry_forbidden = False

    def scrape(self) -> ScrapeResult:
        try:
            from pypdf import PdfReader
        except ImportError:
            msg = "Toimart: не установлена библиотека pypdf (backend/requirements.txt)"
            self.ctx.log("error", msg, None)
            return ScrapeResult([], complete=False, errors=1, notes=[msg])
        try:
            catalogs = parse_catalogs(self.http.get(SITE + CATALOGS).text)
        except ScrapeError as exc:
            self.ctx.log("error", "Toimart: страница каталогов недоступна", str(exc))
            return ScrapeResult([], complete=False, errors=1, notes=["страница каталогов недоступна"])
        if not catalogs:
            msg = "Toimart: на странице каталогов нет ссылок на PDF — возможно, изменилась вёрстка"
            self.ctx.log("warning", msg, SITE + CATALOGS)
            return ScrapeResult([], complete=False, errors=1, notes=[msg])

        today = utcnow().date()
        offers: dict[str, ScrapedOffer] = {}
        notes, errors, pages_done, total_rejected = [], 0, 0, 0
        for title, period, path in catalogs:
            url = path if path.startswith("http") else SITE + path
            starts, ends = parse_period(period, today)
            if ends and ends < today:
                notes.append(f"{title} {period}: срок действия истёк, пропущен")
                continue
            try:
                data = self.http.get(url).content
                if len(data) > MAX_PDF_BYTES:
                    raise ScrapeError(f"файл больше {MAX_PDF_BYTES // 1_000_000} МБ")
                reader = PdfReader(BytesIO(data))
            except Exception as exc:  # битый PDF или ошибка сети — каталог пропускается
                errors += 1
                self.ctx.log("error", f"Toimart: каталог «{title} {period}» не прочитан", f"{url}: {exc}")
                continue
            header, accepted, rejected = None, 0, 0
            for n, page in enumerate(reader.pages, 1):
                try:
                    cards, rej, header = read_cards(page_fragments(page), header)
                except Exception as exc:
                    errors += 1
                    self.ctx.log("warning", f"Toimart: страница {n} каталога не разобрана", repr(exc))
                    continue
                pages_done += 1
                rejected += rej
                for c in cards:
                    offer = self._offer(c, url, n, title, starts, ends)
                    if offer.external_id not in offers:
                        offers[offer.external_id] = offer
                        accepted += 1
                self.ctx.heartbeat(pages_done, len(offers))
            total_rejected += rejected
            notes.append(f"{title} {period}: страниц {len(reader.pages)}, принято {accepted}, "
                         f"отклонено проверкой {rejected}")
        self.ctx.log("info", f"Toimart: принято {len(offers)} позиций каталога", "; ".join(notes))
        complete = errors == 0 and bool(offers)
        return ScrapeResult(list(offers.values()), complete=complete, pages=pages_done, errors=errors, notes=notes)

    @staticmethod
    def _offer(c: Card, url: str, page: int, title: str, starts, ends) -> ScrapedOffer:
        name = card_name(c) or ""
        parts = card_parts(c)
        size = parse_size(name)
        if not size.known and re.fullmatch(r"\s*кг\.?\s*", parts["size"] or ""):
            size = Size(1000.0, "g", "1 кг", per_kg=True)  # «кг» без числа — цена за килограмм
        header = ru_part(c.header) if c.header else None
        kind = parts["kind"].lower() if parts["kind"] else None
        # вид товара точнее раздела каталога: майонез в «Гастрономии» — это соусы, а не деликатесы;
        # раздел каталога — только если по виду категорию определить нельзя
        sectioned = " / ".join(x for x in (header, kind) if x) or None
        if kind and map_category_slug(kind) != "other":
            category = kind
        elif sectioned and map_category_slug(sectioned) != "other":
            category = sectioned
        elif map_category_slug(name) != "other":
            category = name
        else:
            category = sectioned
        return ScrapedOffer(
            external_id=f"name:{name_hash(name)}",
            name=name,
            price=float(c.price),
            old_price=float(c.old) if c.old else None,
            discount_pct=discount_from_prices(c.price, c.old),
            brand=_nice_brand(parts["brand"]) or None,
            category_raw=category,
            size=size,
            is_weighted=size.per_kg,
            url=f"{url}#page={page}",
            promo_label=title if c.old else f"{title} · Хит цена",
            promo_starts=starts,
            promo_ends=ends,
            is_available=None,  # каталог не сообщает наличие
        )
