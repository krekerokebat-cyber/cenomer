"""Общая часть парсеров магазинов техники (раздел сайта «Техника»).

Магазин техники собирается по списку разделов каталога (SECTIONS) — смартфоны, ноутбуки,
телевизоры и т. д. — с листанием страниц. Читаются только публичные страницы каталога,
которые видит посетитель и которые разрешены в robots.txt магазина; служебные API сайтов
не используются. Цены — для Алматы: каждый парсер проверяет город на странице.

Если сайт вместо каталога показывает проверку «вы не робот» (Cloudflare и т. п.) или
запрещает доступ, сбор останавливается до следующего запуска: защита не обходится
(см. http.BlockedError). Пауза между запросами к одному сайту — не меньше 3 секунд,
собирается не чаще раза в несколько часов (config.MIN_INTERVAL_MIN).
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from .base import BaseScraper, ScrapedOffer, ScrapeResult
from .http import BlockedError, ScrapeError, looks_like_challenge

# Предел страниц в одном разделе: защита от бесконечного листания при сбое вёрстки
MAX_PAGES = 80


@dataclass
class Section:
    name: str  # название раздела → категория раздела «Техника» (categories.TECH_CATEGORIES)
    path: str  # адрес раздела на сайте магазина


@dataclass
class Page:
    offers: list[ScrapedOffer] = field(default_factory=list)
    total_pages: int | None = None  # None — неизвестно: листать, пока появляются новые товары


class CityMismatch(ScrapeError):
    """Страница показывает цены другого города."""


def price_value(text: str | None) -> float | None:
    """«28 900 ₸», «1 069 890» → число; пустая строка или ноль → None."""
    if text is None:
        return None
    digits = re.sub(r"[^\d]", "", html_lib.unescape(str(text)))
    if not digits or len(digits) > 9:
        return None
    value = float(digits)
    return value if value > 0 else None


def text_of(fragment: str) -> str:
    """Видимый текст фрагмента HTML одной строкой."""
    s = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html_lib.unescape(s)).strip()


def absolute(base: str, href: str | None) -> str | None:
    if not href:
        return None
    href = html_lib.unescape(href.strip())
    if href.startswith("//"):
        return "https:" + href
    return urljoin(base, href)


class TechScraper(BaseScraper):
    kind = "tech"
    default_interval_min = 1440
    retry_forbidden = False  # 403 — не повторять: это запрет, а не сбой
    SECTIONS: list[Section] = []

    def __init__(self, ctx):
        self.request_delay = ctx.settings.tech_request_delay
        super().__init__(ctx)

    def extra_headers(self) -> dict:
        return {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Referer": self.base_url + "/"}

    # ------------------------------------------------------------------ для подклассов
    def page_url(self, section: Section, page: int) -> str:
        url = self.base_url + section.path
        return url if page == 1 else f"{url}{'&' if '?' in url else '?'}page={page}"

    def parse_page(self, html: str, section: Section, page: int) -> Page:  # pragma: no cover - абстрактный
        raise NotImplementedError

    # ------------------------------------------------------------------
    def scrape(self) -> ScrapeResult:
        if self.ctx.settings.city != "almaty":
            return ScrapeResult([], complete=False, notes=[f"{self.name}: магазины техники подключены только для Алматы"])
        offers: dict[str, ScrapedOffer] = {}
        pages = errors = 0
        complete = True
        notes: list[str] = []
        blocked: str | None = None
        for sec in self.SECTIONS:
            page, total = 1, None
            while page <= min(total or MAX_PAGES, MAX_PAGES):
                url = self.base_url + sec.path
                try:
                    url = self.page_url(sec, page)
                    text = self.http.get(url).text
                    if looks_like_challenge(text):
                        raise BlockedError(f"сайт показал проверку «вы не робот» для {url}")
                    res = self.parse_page(text, sec, page)
                except BlockedError as exc:
                    blocked = str(exc)
                    break
                except CityMismatch as exc:
                    errors += 1
                    complete = False
                    notes.append(str(exc))
                    self.ctx.log("error", f"{self.name}: цены не для Алматы — раздел «{sec.name}» пропущен", url)
                    break
                except (ScrapeError, ValueError, KeyError, TypeError) as exc:
                    errors += 1
                    complete = False
                    self.ctx.log("error", f"{self.name}: ошибка раздела «{sec.name}», страница {page}", f"{url}: {exc}")
                    break
                pages += 1
                if page == 1 and res.total_pages:
                    total = res.total_pages
                    if total > MAX_PAGES:
                        complete = False
                        notes.append(f"«{sec.name}»: {total} стр., собраны первые {MAX_PAGES}")
                if not res.offers:
                    if page == 1:
                        errors += 1
                        complete = False
                        self.ctx.log("warning", f"{self.name}: в разделе «{sec.name}» не найдено товаров — "
                                                f"возможно, изменилась вёрстка", url)
                    break
                new = 0
                for o in res.offers:
                    if o.external_id not in offers:  # товар из двух разделов учитывается в первом
                        offers[o.external_id] = o
                        new += 1
                self.ctx.heartbeat(pages, len(offers))
                if total is None and new == 0:
                    break  # страница повторяет уже полученные товары — листание закончилось
                page += 1
            if blocked:
                break
        if blocked:
            complete = False
            notes.append(f"сбор остановлен: {blocked}. Защита сайта не обходится — повтор при следующем запуске")
            self.ctx.log("warning", f"{self.name}: сайт ограничил доступ, сбор остановлен", blocked)
        if complete and not offers:
            complete = False
            notes.append("не получено ни одного товара — возможно, изменилась вёрстка")
        return ScrapeResult(list(offers.values()), complete=complete, pages=pages, errors=errors, notes=notes)
