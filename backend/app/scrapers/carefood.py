"""Парсер Carefood (carefood.kz) — гипермаркет Carefood в Алматы.

Источник — публичные HTML-страницы каталога доставки для Алматы
(/almaty/carefood-delivery/<раздел>_<id>/<подраздел>_<id>/). Подраздел целиком умещается
на одной странице, листания нет. Каждая карточка (div.ddish) содержит:
- data-id — id товара на сайте;
- data-modifiers — JSON с ценой (price, в десятитысячных долях тенге) и ценой до скидки (priceBefore);
- название, ссылку и фото; имя файла фото — штрихкод товара (ecotabys.kz/p/car/4605627003104.png).

robots.txt у сайта нет. Пункт 9.3 оферты (carefood.kz/terms) запрещает извлекать информацию
с сайта автоматическим способом без разрешения правообладателя: магазин подключён по разрешению,
о котором сообщил владелец проекта (см. README, раздел «Источники»). Если сайт ограничит
доступ (403, проверка «вы не робот»), сбор останавливается — защита не обходится.
"""
from __future__ import annotations

import html as html_lib
import json
import re

from ..normalize import Size, barcode_from_filename, clean, parse_size
from .base import BaseScraper, ScrapedOffer, ScrapeResult, discount_from_prices
from .http import BlockedError, ScrapeError, looks_like_challenge

SITE = "https://carefood.kz"
START = "/almaty/carefood-delivery/"
# Разделы, которые не обходим: товары с ограничениями продажи
EXCLUDE_SLUGS = ("alkogol", "tabak", "sigaret")

_SECTION_RE = re.compile(
    r'<a[^>]+class="cnav__section(?:\s[^"]*)?"[^>]*href="(/almaty/carefood-delivery/[a-z0-9-]+_\d+/[a-z0-9-]+_\d+/)"'
    r'[^>]*>(.*?)</a>|'
    r'<a[^>]+href="(/almaty/carefood-delivery/[a-z0-9-]+_\d+/[a-z0-9-]+_\d+/)"[^>]*class="cnav__section(?:\s[^"]*)?"'
    r'[^>]*>(.*?)</a>', re.S)
_TAB_RE = re.compile(r'class="sect__tab[^"]*"\s+href="(/almaty/carefood-delivery/[a-z0-9-]+_\d+/[a-z0-9-]+_\d+/)"'
                     r'[^>]*>(.*?)</a>', re.S)
_CARD_START = re.compile(r'<div class="ddish(?: [^"]*)?" data-id="(\d+)"')


def _text(fragment: str) -> str:
    return clean(html_lib.unescape(re.sub(r"<[^>]+>", " ", fragment)))


def _top_path(path: str) -> str:
    """/almaty/carefood-delivery/moloko_987/yogurty_826/ → /almaty/carefood-delivery/moloko_987/"""
    return path.rsplit("/", 2)[0] + "/"


def parse_sections(html: str) -> list[tuple[str, str]]:
    """Разделы верхнего уровня из меню каталога: [(название, адрес первого подраздела)]."""
    out, seen = [], set()
    for m in _SECTION_RE.finditer(html):
        path = m.group(1) or m.group(3)
        name = _text(m.group(2) or m.group(4) or "")
        top = _top_path(path)
        if name and top not in seen:
            seen.add(top)
            out.append((name, path))
    return out


def parse_tabs(html: str, top_path: str) -> list[tuple[str, str]]:
    """Подразделы раздела (вкладки над списком товаров): [(название, адрес)]."""
    out, seen = [], set()
    for path, label in _TAB_RE.findall(html):
        if _top_path(path) == top_path and path not in seen:
            seen.add(path)
            out.append((_text(label), path))
    return out


def _price(v) -> float | None:
    """Цена в data-modifiers хранится в десятитысячных долях тенге: 2990000 → 299 ₸."""
    try:
        value = float(v) / 10000
    except (TypeError, ValueError):
        return None
    return round(value, 2) if value > 0 else None


_WEIGHT_RANGE = re.compile(r"\d+\s*[-–]\s*\d+\s*кг\b")
_WEIGHT_WORD = re.compile(r"(?:^|[\s,])(?:1\s*)?кг\.?$|\bвес\b")


def _weighted_by_name(name: str) -> bool:
    """«Томаты Вес», «Козинаки вес», «… 1 кг» продаются на развес.
    Диапазон «9-13 кг» у подгузников — вес ребёнка, а «таблица мер весов» — не фасовка."""
    low = name.lower()
    return not _WEIGHT_RANGE.search(low) and bool(_WEIGHT_WORD.search(low))


def parse_cards(html: str, category_raw: str) -> list[ScrapedOffer]:
    starts = list(_CARD_START.finditer(html))
    offers = []
    for i, m in enumerate(starts):
        card = html[m.start(): starts[i + 1].start() if i + 1 < len(starts) else m.start() + 20000]
        offer = _parse_card(m.group(1), card, category_raw)
        if offer is not None:
            offers.append(offer)
    return offers


def _parse_card(pid: str, card: str, category_raw: str) -> ScrapedOffer | None:
    mods = re.search(r"data-modifiers='([^']*)'", card)
    if not mods:
        return None
    try:
        options = json.loads(html_lib.unescape(mods.group(1)))[0]["options"]
        opt = options[0]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    price = _price(opt.get("price"))
    link = re.search(r'<a href="([^"]+)" class="ddish__url">(.*?)</a>', card, re.S)
    if price is None or not link:
        return None
    name = _text(link.group(2))
    if not name:
        return None
    old_price = _price(opt.get("priceBefore"))
    if old_price is not None and old_price <= price:
        old_price = None
    img = re.search(r'data-src="([^"]+)"', card)
    image = html_lib.unescape(img.group(1)) if img else None
    size_text = _text((re.search(r'<span class="ddish__size">(.*?)</span>', card, re.S) or [None, ""])[1])

    weighted = bool(opt.get("isPartial")) or _weighted_by_name(name)
    if weighted and not parse_size(name).known:
        size = Size(1000.0, "g", "1 кг", per_kg=True)
    else:
        size = parse_size(f"{name} {size_text}".strip())
        weighted = weighted and size.per_kg
    return ScrapedOffer(
        external_id=pid,
        source_id=pid,
        name=name,
        price=price,
        old_price=old_price,
        discount_pct=discount_from_prices(price, old_price),
        category_raw=category_raw,
        barcode=barcode_from_filename(image),
        size=size,
        is_weighted=weighted,
        url=SITE + link.group(1) if link.group(1).startswith("/") else link.group(1),
        image_url=image,
        is_available=None if "ddish--disabled" not in card[:300] else False,
    )


class CarefoodScraper(BaseScraper):
    code = "carefood"
    name = "Carefood"
    base_url = SITE
    color = "#C98500"
    default_interval_min = 720  # ~250 страниц за проход: дважды в сутки достаточно
    request_delay = 2.0
    retry_forbidden = False  # 403 — запрет, а не сбой: не повторять

    def extra_headers(self) -> dict:
        return {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": SITE + "/"}

    def _get(self, path: str) -> str:
        text = self.http.get(SITE + path).text
        if looks_like_challenge(text):
            raise BlockedError(f"сайт показал проверку «вы не робот» для {SITE + path}")
        return text

    def scrape(self) -> ScrapeResult:
        if self.ctx.settings.city != "almaty":
            return ScrapeResult([], complete=False, notes=["Carefood работает только в Алматы"])
        offers: dict[str, ScrapedOffer] = {}
        pages = errors = 0
        complete = True
        notes: list[str] = []
        try:
            sections = parse_sections(self._get(START))
            pages += 1
        except ScrapeError as exc:
            return ScrapeResult([], complete=False, pages=pages, errors=1, notes=[str(exc)])
        sections = [(n, p) for n, p in sections if not any(x in p for x in EXCLUDE_SLUGS)]
        if not sections:
            return ScrapeResult([], complete=False, pages=pages, errors=1,
                                notes=["в меню каталога не найдено разделов — возможно, изменилась вёрстка"])
        self.ctx.log("info", f"Carefood: разделов для обхода — {len(sections)}", ", ".join(n for n, _ in sections))

        blocked = None
        for top_name, first_path in sections:
            top = _top_path(first_path)
            queue: list[tuple[str, str]] = [("", first_path)]
            done: set[str] = set()
            while queue:
                sub_name, path = queue.pop(0)
                if path in done or any(x in path for x in EXCLUDE_SLUGS):
                    continue
                done.add(path)
                try:
                    text = self._get(path)
                except BlockedError as exc:
                    blocked = str(exc)
                    break
                except ScrapeError as exc:
                    errors += 1
                    complete = False
                    self.ctx.log("error", f"Carefood: ошибка раздела «{top_name}»", f"{path}: {exc}")
                    continue
                pages += 1
                tabs = parse_tabs(text, top)
                if not sub_name:
                    sub_name = next((n for n, p in tabs if p == path), "")
                    queue.extend((n, p) for n, p in tabs if p not in done)
                cat = f"{top_name} / {sub_name}" if sub_name else top_name
                found = parse_cards(text, cat)
                if not found and "ddish" not in text:
                    self.ctx.log("warning", f"Carefood: в подразделе «{cat}» нет товаров", path)
                for o in found:
                    offers.setdefault(o.external_id, o)  # товар из двух подразделов учитывается в первом
                self.ctx.heartbeat(pages, len(offers))
            if blocked:
                break
        if blocked:
            complete = False
            notes.append(f"сбор остановлен: {blocked}. Защита сайта не обходится — повтор при следующем запуске")
            self.ctx.log("warning", "Carefood: сайт ограничил доступ, сбор остановлен", blocked)
        notes.insert(0, f"разделов: {len(sections)}")
        if complete and not offers:
            complete = False
            notes.append("не получено ни одного товара — возможно, изменилась вёрстка")
        return ScrapeResult(list(offers.values()), complete=complete, pages=pages, errors=errors, notes=notes)
