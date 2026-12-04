// TomenBaga — клиентское приложение (главная, каталог, карточка товара, аналитика, корзина).
import {
  api, esc, money, pct, unitPrice, dateTime, dateShort, dateYear, relTime, plural, debounce, icons, num,
  basketQty, setBasketQty, basketCount, discountCheckInfo, auth, loadAuth, track,
} from './lib.js';
import { renderPriceChart, historyTable } from './chart.js';
import { viewAnalytics } from './analytics.js';
import { viewBasket } from './basket.js';
import { viewAccount, renderHeaderAccount, syncFavButtons } from './account.js';
import { viewPromos } from './promos.js';
import {
  viewSettings, applyTheme, applyAccess, prefs, setPrefs, scopeCodes, kindStores, SORT_LABELS,
} from './settings.js';
import './sync.js';  // корзина и настройки в аккаунте — до первого ответа /api/auth/me

const app = document.getElementById('app');
// segment — раздел сайта текущей страницы (grocery — продукты, tech — техника): по нему ищет поиск в шапке
const state = { meta: null, metaAt: 0, cleanup: [], lastPath: null, closeMore: null, segment: 'grocery' };

// Разделы сайта: у каждого свой каталог, свои магазины (meta.stores[].kind) и категории (meta.categories[].segment)
const SEGMENTS = {
  grocery: { path: '/catalog', title: 'Продукты', catalog: 'Продукты' },
  tech: { path: '/tech', title: 'Техника', catalog: 'Техника' },
};
const segCats = (meta, seg) => meta.categories.filter((c) => (c.segment || 'grocery') === seg);
const otherSeg = (seg) => (seg === 'tech' ? 'grocery' : 'tech');

// «каждые 30 мин», «каждые 2 ч», «раз в сутки»
function everyText(min) {
  if (!min) return '';
  if (min % 1440 === 0) return min === 1440 ? 'раз в сутки' : `раз в ${num(min / 1440)} ${plural(min / 1440, 'день', 'дня', 'дней')}`;
  if (min === 60) return 'каждый час';
  if (min % 60 === 0) return `каждые ${num(min / 60)} ч`;
  return `каждые ${num(min)} мин`;
}

applyTheme();
applyAccess();
document.getElementById('logo-mark').innerHTML = icons.logo;

// ------------------------------------------------------------------ аккаунт (необязательный)
const authReady = loadAuth();
let authUserId;
window.addEventListener('auth-change', () => {
  renderHeaderAccount();
  syncFavButtons();
  const id = auth.user ? auth.user.id : null;
  const changed = authUserId !== undefined && id !== authUserId;
  authUserId = id;
  if (!changed) return;
  if (location.pathname.startsWith('/account')) route();
  else if (location.pathname === '/') loadHomeForYou();
});

// Заход на сайт: при открытии и при возвращении на вкладку после получаса (сервер тоже считает
// новым заходом только то, перед чем полчаса не было действий)
const VISIT_GAP_MS = 30 * 60 * 1000;
let lastVisitAt = Date.now();
track('visit');
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible' || Date.now() - lastVisitAt < VISIT_GAP_MS) return;
  lastVisitAt = Date.now();
  track('visit');
});

// Переход в магазин по ссылке «Открыть в …» (журнал аккаунта или анонимная статистика гостей, см. track)
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[data-track-store]');
  if (a) track('store_click', { product_id: Number(a.dataset.trackProduct), store: a.dataset.trackStore });
});

// ------------------------------------------------------------------ корзина: счётчик и кнопки «в корзину»
function renderBasketCount() {
  const n = basketCount();
  document.querySelectorAll('[data-basket-count]').forEach((el) => {
    el.hidden = !n;
    el.textContent = n ? String(n > 99 ? '99+' : n) : '';
  });
}

// ------------------------------------------------------------------ нижнее меню на телефоне
// Главные разделы всегда под пальцем: Каталог (продукты и техника — переключатель «Продукты | Техника»
// над списком), Сравнение, Скидки, Корзина; остальное — в «Ещё».
const MORE_KEYS = ['promos', 'analytics', 'settings', 'account'];

function moreHTML() {
  const key = navKey();
  const link = (href, k, icon, title, sub) => `
    <a class="more__link ${key === k ? 'is-active' : ''}" href="${href}" data-link ${key === k ? 'aria-current="page"' : ''}>
      ${icon}<span class="more__text"><b>${title}</b><small>${sub}</small></span></a>`;
  const rows = [
    link('/promos', 'promos', icons.archive, 'Архив акций', 'Как часто магазины повторяют скидки'),
    link('/analytics', 'analytics', icons.chart, 'Аналитика', 'Кто чаще снижает цены и что дорожает'),
    auth.user
      ? link('/account', 'account', icons.heart, 'Избранное и кабинет', 'Подборки «Для вас», мой индекс цен')
      : `<button class="more__link" type="button" data-auth="login">${icons.user}<span class="more__text"><b>Войти</b><small>Избранное, уведомления и подборки «Для вас»</small></span></button>`,
    link('/settings', 'settings', icons.settings, 'Настройки', 'Тема, шрифт, мои магазины, вид каталога'),
  ];
  return `<div class="more__backdrop"></div>
    <div class="more__panel" role="dialog" aria-label="Другие разделы">${rows.join('')}</div>`;
}

function mountTabbar() {
  const bar = document.createElement('nav');
  bar.className = 'tabbar';
  bar.setAttribute('aria-label', 'Разделы');
  bar.innerHTML = `
    <a class="tabbar__item" href="/catalog" data-link data-nav="catalog">${icons.grid}<span>Каталог</span></a>
    <a class="tabbar__item" href="/catalog?compare=1&amp;sort=savings" data-link data-nav="compare">${icons.scale}<span>Сравнение</span></a>
    <a class="tabbar__item" href="/catalog?sort=discount&amp;min_discount=1" data-link data-nav="discounts">${icons.percent}<span>Скидки</span></a>
    <a class="tabbar__item" href="/basket" data-link data-nav="basket">${icons.cart}<span>Корзина</span><b class="nav__count tabbar__count num" data-basket-count hidden></b></a>
    <button class="tabbar__item" type="button" id="tabbar-more" aria-expanded="false" aria-controls="more-sheet">${icons.more}<span>Ещё</span></button>`;
  const sheet = document.createElement('div');
  sheet.className = 'more';
  sheet.id = 'more-sheet';
  sheet.hidden = true;
  document.body.append(bar, sheet);
  const btn = bar.querySelector('#tabbar-more');
  const close = (focusBtn = false) => {
    if (sheet.hidden) return;
    sheet.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
    if (focusBtn) btn.focus();
  };
  const open = () => {
    sheet.innerHTML = moreHTML();
    sheet.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    const first = sheet.querySelector('.more__link');
    if (first) first.focus({ preventScroll: true });
  };
  btn.addEventListener('click', () => (sheet.hidden ? open() : close(true)));
  // пункт меню или фон — закрыть (переход по ссылке делает общий обработчик data-link)
  sheet.addEventListener('click', (e) => { if (e.target.closest('.more__link, .more__backdrop')) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(true); });
  state.closeMore = close;
}
mountTabbar();

function syncAddButtons(root = document) {
  root.querySelectorAll('[data-add]').forEach((b) => {
    const inBasket = basketQty(Number(b.dataset.add)) > 0;
    b.classList.toggle('is-in', inBasket);
    b.innerHTML = inBasket ? icons.check : icons.plus;
    b.setAttribute('aria-pressed', inBasket ? 'true' : 'false');
    b.setAttribute('aria-label', inBasket ? 'Уже в корзине — убрать' : 'Добавить в корзину');
    b.title = inBasket ? 'В корзине. Нажмите, чтобы убрать' : 'Добавить в корзину';
  });
}

window.addEventListener('basket-change', () => { renderBasketCount(); syncAddButtons(); });
window.addEventListener('storage', (e) => { if (e.key && e.key.startsWith('cenomer.basket')) { renderBasketCount(); syncAddButtons(); } });
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-add]');
  if (!b) return;
  e.preventDefault();
  const id = Number(b.dataset.add);
  setBasketQty(id, basketQty(id) > 0 ? 0 : 1);
});

// ------------------------------------------------------------------ данные
async function getMeta(force = false) {
  if (!force && state.meta && Date.now() - state.metaAt < 60000) return state.meta;
  state.meta = await api('/api/meta');
  state.metaAt = Date.now();
  renderHeaderMeta();
  return state.meta;
}
const storeInfo = (code) => (state.meta ? state.meta.stores.find((s) => s.code === code) : null);
const storeName = (code) => (storeInfo(code) || {}).name || code;

// Все магазины с самой низкой ценой. Сервер хранит один «лучший» магазин, но при равной цене
// дешевле не он один: «Дешевле» должно стоять у каждого магазина с этой ценой.
function cheapestStores(p, offers) {
  const priced = (offers || []).filter((o) => o.price != null && o.is_active !== false);
  const avail = priced.filter((o) => o.is_available !== false);
  const pool = avail.length ? avail : priced;
  if (!pool.length) return p.best_store ? [p.best_store] : [];
  const lo = p.best_price != null ? p.best_price : Math.min(...pool.map((o) => o.price));
  const codes = [...new Set(pool.filter((o) => Math.abs(o.price - lo) < 0.005).map((o) => o.store))];
  return codes.length ? codes : (p.best_store ? [p.best_store] : []);
}

function latestUpdate(meta) {
  let best = null;
  for (const s of meta.stores) if (s.last_data_at && (!best || s.last_data_at > best)) best = s.last_data_at;
  return best;
}

function renderHeaderMeta() {
  const box = document.getElementById('header-meta');
  const m = state.meta;
  if (!m) return;
  const busy = m.stores.some((s) => s.updating_now);
  const last = latestUpdate(m);
  box.innerHTML = `
    <span class="city-chip" title="Цены для города ${esc(m.city.name)}">${icons.pin}<span>${esc(m.city.name)}</span></span>
    <span style="display:inline-flex;align-items:center;gap:8px" title="${last ? 'Последнее успешное получение данных: ' + esc(dateTime(last)) : ''}">
      <i class="live-dot ${busy ? 'is-busy' : last ? '' : 'is-stale'}"></i>
      ${busy ? 'идёт обновление' : last ? 'обновлено ' + esc(relTime(last)) : 'нет данных'}
    </span>`;
}

// ------------------------------------------------------------------ роутер
// Позицию прокрутки при переходах задаём сами: браузерное восстановление срабатывает,
// пока новая страница ещё не загрузилась, и на телефоне оставляло её внизу.
if ('scrollRestoration' in history) history.scrollRestoration = 'manual';

// Наверх — мгновенно. В CSS включена плавная прокрутка (для якорей), и при смене страницы
// window.scrollTo(0, 0) шёл анимацией: страница тут же становилась короче (заготовка),
// анимация на телефоне прерывалась касанием или медленным ответом — и товар открывался внизу.
function scrollTopNow() {
  const root = document.documentElement;
  root.style.scrollBehavior = 'auto';
  void getComputedStyle(root).scrollBehavior;  // применить стиль до прокрутки
  window.scrollTo(0, 0);
  root.style.scrollBehavior = '';
}

function navigate(url, { replace = false } = {}) {
  if (replace) history.replaceState({}, '', url);
  else history.pushState({}, '', url);
  route();
}

document.addEventListener('click', (e) => {
  const a = e.target.closest('a[data-link]');
  if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || a.target === '_blank') return;
  e.preventDefault();
  navigate(a.getAttribute('href'));
});
window.addEventListener('popstate', route);

// Подмена битых картинок
document.addEventListener('error', (e) => {
  const img = e.target;
  if (img.tagName === 'IMG' && img.dataset.fallback !== 'done') {
    img.dataset.fallback = 'done';
    const span = document.createElement('span');
    span.className = 'noimg';
    span.textContent = 'Нет фото';
    img.replaceWith(span);
  }
}, true);

function navKey() {
  const p = location.pathname;
  const qs = new URLSearchParams(location.search);
  if (p === '/catalog') return qs.get('compare') ? 'compare' : qs.get('sort') === 'discount' ? 'discounts' : 'catalog';
  if (p === '/tech') return 'catalog';  // техника — часть каталога (переключатель «Продукты | Техника»)
  if (p === '/analytics') return 'analytics';
  if (p === '/basket') return 'basket';
  if (p === '/promos') return 'promos';
  if (p === '/settings') return 'settings';
  if (p.startsWith('/account')) return 'account';
  return null;
}

function setNav() {
  const key = navKey();
  document.querySelectorAll('[data-nav]').forEach((a) => {
    const on = a.dataset.nav === key;
    a.classList.toggle('is-active', on);
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  const more = document.getElementById('tabbar-more');
  if (more) more.classList.toggle('is-active', MORE_KEYS.includes(key));
}

async function route() {
  state.cleanup.forEach((f) => { try { f(); } catch { /* */ } });
  state.cleanup = [];
  const path = location.pathname;
  if (state.lastPath !== path) scrollTopNow();
  state.lastPath = path;
  if (state.closeMore) state.closeMore();
  setNav();
  // раздел страницы; на странице товара уточняется после загрузки товара (viewProduct)
  state.segment = path === '/tech' ? 'tech' : 'grocery';
  const hs = document.getElementById('header-search');
  hs.style.visibility = path === '/' ? 'hidden' : 'visible';
  if (!hs.dataset.mounted) { mountSearch(hs, { segment: () => state.segment }); hs.dataset.mounted = '1'; }
  syncHeaderSearch();
  try {
    if (path === '/') return await viewHome();
    if (path === '/catalog') return await viewCatalog('grocery');
    if (path === '/tech') return await viewCatalog('tech');
    if (path === '/analytics') return await viewAnalytics(viewCtx);
    if (path === '/basket') return await viewBasket(viewCtx);
    if (path === '/promos') return await viewPromos(viewCtx);
    if (path === '/settings') return await viewSettings(viewCtx);
    const acc = path.match(/^\/account(?:\/([a-z-]+))?\/?$/);
    if (acc) { await authReady; return await viewAccount(viewCtx, acc[1] || 'favorites'); }
    const m = path.match(/^\/product\/(\d+)\/?$/);
    if (m) return await viewProduct(Number(m[1]));
    return viewNotFound();
  } catch (err) {
    app.innerHTML = `<div class="container page"><div class="error-box"><div class="empty__title">Не удалось загрузить данные</div><p>${esc(err.message)}</p><button class="btn" onclick="location.reload()">Обновить страницу</button></div></div>`;
  }
}

const SEARCH_HINT = { grocery: 'Поиск товаров и брендов', tech: 'Поиск техники: модель или бренд' };

function syncHeaderSearch() {
  const input = document.querySelector('#header-search input');
  if (!input) return;
  const inCatalog = location.pathname === '/catalog' || location.pathname === '/tech';
  input.value = inCatalog ? new URLSearchParams(location.search).get('q') || '' : '';
  input.placeholder = SEARCH_HINT[state.segment] || SEARCH_HINT.grocery;
  input.dispatchEvent(new Event('sync'));
}

// ------------------------------------------------------------------ поиск с подсказками
// segment — функция, возвращающая раздел для поиска (grocery | tech): у поиска в шапке он зависит от страницы
function mountSearch(container, { hero = false, value = '', segment = () => 'grocery' } = {}) {
  container.innerHTML = `
    <form class="search ${hero ? 'search--hero' : ''}" role="search" autocomplete="off">
      <div class="search__box">
        ${icons.search}
        <input type="search" name="q" maxlength="100" placeholder="${hero ? 'Найти товар или бренд — например, «молоко Adal»' : 'Поиск товаров и брендов'}" aria-label="Поиск товаров" value="${esc(value)}">
        <button type="button" class="search__clear" aria-label="Очистить">${icons.close}</button>
        ${hero ? '<button class="btn btn--primary" type="submit" style="height:42px">Найти</button>' : ''}
      </div>
      <div class="search__suggest" role="listbox"></div>
    </form>`;
  const form = container.querySelector('form');
  const input = form.querySelector('input');
  const clear = form.querySelector('.search__clear');
  const box = form.querySelector('.search__suggest');
  let items = [];
  let corrected = null;
  let active = -1;
  let seq = 0;

  const close = () => { box.classList.remove('is-open'); active = -1; };
  const toggleClear = () => clear.classList.toggle('is-visible', !!input.value);
  const render = (q) => {
    const seg = segment();
    const other = otherSeg(seg);
    // всегда можно поискать то же в другом разделе: «iphone» в продуктах ничего не найдёт
    const otherLink = `<a class="suggest-all suggest-all--other" href="${SEGMENTS[other].path}?q=${encodeURIComponent(q)}" data-link>Искать «${esc(q)}» в разделе «${SEGMENTS[other].title}»</a>`;
    if (!items.length) {
      box.innerHTML = `<div class="suggest-item" style="cursor:default;color:var(--text-3)">Ничего не найдено по запросу «${esc(q)}» в разделе «${SEGMENTS[seg].title}»</div>${otherLink}`;
    } else {
      box.innerHTML = (corrected ? `<div class="suggest-fix">Показаны результаты по запросу «<b>${esc(corrected)}</b>»</div>` : '') + items.map((it, i) => `
        <a class="suggest-item ${i === active ? 'is-active' : ''}" href="/product/${it.id}" data-link role="option">
          <span class="suggest-item__img">${it.image_url ? `<img src="${esc(it.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ''}</span>
          <span class="suggest-item__name">${esc(it.name)}<small>${it.has_comparison ? 'Есть в нескольких магазинах' : esc(storeName(it.best_store))}</small></span>
          <span class="suggest-item__price num">${it.has_comparison ? 'от ' : ''}${money(it.best_price)}</span>
        </a>`).join('') + `<a class="suggest-all" href="${SEGMENTS[seg].path}?q=${encodeURIComponent(q)}" data-link>Все результаты по запросу «${esc(q)}»</a>${otherLink}`;
    }
    box.classList.add('is-open');
  };
  const load = debounce(async () => {
    const q = input.value.trim();
    if (q.length < 2) { close(); return; }
    const my = ++seq;
    try {
      const res = await api(`/api/suggest?q=${encodeURIComponent(q)}&segment=${segment()}`);
      if (my !== seq) return;
      items = res.items;
      corrected = res.corrected || null;
      active = -1;
      render(q);
    } catch { close(); }
  }, 170);

  input.addEventListener('input', () => { toggleClear(); load(); });
  input.addEventListener('sync', toggleClear);
  input.addEventListener('focus', () => { if (items.length && input.value.trim().length >= 2) box.classList.add('is-open'); });
  input.addEventListener('keydown', (e) => {
    if (!box.classList.contains('is-open')) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const n = items.length;
      if (!n) return;
      active = e.key === 'ArrowDown' ? (active + 1) % n : (active - 1 + n) % n;
      render(input.value.trim());
    } else if (e.key === 'Escape') {
      close();
    } else if (e.key === 'Enter' && active >= 0 && items[active]) {
      e.preventDefault();
      close();
      navigate(`/product/${items[active].id}`);
    }
  });
  clear.addEventListener('click', () => { input.value = ''; toggleClear(); close(); input.focus(); });
  box.addEventListener('click', (e) => { if (e.target.closest('a')) close(); });
  document.addEventListener('click', (e) => { if (!form.contains(e.target)) close(); });
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    close();
    const q = input.value.trim();
    const path = SEGMENTS[segment()].path;
    navigate(q ? `${path}?q=${encodeURIComponent(q)}` : path);
    input.blur();
  });
  toggleClear();
}

// ------------------------------------------------------------------ карточка товара в сетке
// Пометка у предложения, связанного через акцию «в ассортименте» (см. backend/app/services/assortment.py)
function linkTag(o) {
  if (!o.link) return '';
  if (o.link.kind === 'variants') {
    const n = o.link.count;
    return `<small class="offer-line__tag" title="Конкретные варианты того же бренда и фасовки">${n} ${plural(n, 'вариант', 'варианта', 'вариантов')}</small>`;
  }
  return '<small class="offer-line__tag" title="Цена акции на тот же бренд и фасовку — какие вкусы или виды в неё входят, магазин не указывает">в ассортименте</small>';
}

function cardHTML(p, extra = {}) {
  const offers = (p.offers || []).filter((o) => o.price != null);
  const best = offers.find((o) => o.store === p.best_store) || offers[0];
  const badges = [];
  if (p.max_discount_pct) badges.push(`<span class="badge badge--accent">−${pct(p.max_discount_pct)}</span>`);
  // итог проверки скидки — по предложению с самой большой скидкой (если её удалось проверить)
  const checked = offers.filter((o) => o.discount_check).sort((a, b) => (b.discount_pct || 0) - (a.discount_pct || 0))[0];
  const ci = checked ? discountCheckInfo(checked.discount_check, checked.store) : null;
  if (ci && ci.badge) badges.push(`<span class="badge badge--${ci.cls} badge--icon" title="${esc(ci.title + '. ' + ci.text)}">${ci.icon}${esc(ci.badge)}</span>`);
  if (extra.drop_pct) badges.push(`<span class="badge badge--muted">↓ цена ${pct(extra.drop_pct)}</span>`);
  const img = p.image_url
    ? `<img src="${esc(p.image_url)}" alt="${esc(p.name)}" loading="lazy" decoding="async" referrerpolicy="no-referrer">`
    : '<span class="noimg">Нет фото</span>';
  const metaBits = [];
  if (p.size_text) metaBits.push(esc(p.size_text));
  if (p.unit_price && p.unit_label) metaBits.push(`<span class="num">${unitPrice(p.unit_price, p.unit_label)}</span>`);

  let prices = '';
  if (offers.length >= 2) {
    const cheap = cheapestStores(p, offers);
    const where = cheap.length > 2 ? `${cheap.length} магазинах` : listText(cheap.map(storeName));
    prices = offers.map((o) => `
      <div class="offer-line ${cheap.includes(o.store) ? 'is-best' : 'is-worse'}">
        <span class="offer-line__store"><i class="store-dot" style="background:${esc(o.store_color)}"></i><span class="offer-line__name">${esc(o.store_name)}</span>${linkTag(o)}</span>
        <span class="offer-line__price num">${o.old_price ? `<s>${money(o.old_price)}</s>` : ''}${o.link && o.link.kind === 'variants' && o.link.count > 1 ? 'от ' : ''}${money(o.price)}</span>
      </div>`).join('');
    prices += p.savings_abs > 0
      ? `<div class="pcard__save"><span>Выгоднее в ${esc(where)}</span><b class="num">−${money(p.savings_abs)} · ${pct(p.savings_pct)}</b></div>`
      : '<div class="pcard__save"><span>Цена одинаковая</span></div>';
  } else if (best) {
    prices = `
      <div class="pcard__price-main"><b class="num">${money(best.price)}</b>${best.old_price ? `<s class="num">${money(best.old_price)}</s>` : ''}</div>
      <div class="pcard__meta"><span class="store-tag"><i class="store-dot" style="background:${esc(best.store_color)}"></i>${esc(best.store_name)}</span>
      ${best.promo_ends ? `<span>акция до ${esc(dateShort(best.promo_ends))}</span>` : ''}
      ${best.is_available === false ? '<span>нет в наличии</span>' : ''}</div>`;
    if (extra.previous_price) prices += `<div class="pcard__save"><span>Было ${money(extra.previous_price)}</span><b class="num">${esc(dateShort(extra.dropped_at))}</b></div>`;
  }
  const inBasket = basketQty(p.id) > 0;
  const fav = auth.favorites.has(p.id);
  // extra.note — готовый HTML (без ссылок: карточка сама является ссылкой)
  return `
    <div class="pcard-wrap">
      <a class="pcard" href="/product/${p.id}" data-link>
        <div class="pcard__media">${img}<div class="pcard__badges">${badges.join('')}</div></div>
        <div class="pcard__body">
          <div class="pcard__name">${esc(p.name)}</div>
          ${metaBits.length ? `<div class="pcard__meta">${metaBits.join('<span>·</span>')}</div>` : ''}
          <div class="pcard__prices">${prices}</div>
          ${extra.note ? `<div class="pnote">${extra.note}</div>` : ''}
        </div>
      </a>
      <button class="pcard__add ${inBasket ? 'is-in' : ''}" type="button" data-add="${p.id}" aria-pressed="${inBasket}"
        aria-label="${inBasket ? 'Уже в корзине — убрать' : 'Добавить в корзину'}" title="${inBasket ? 'В корзине. Нажмите, чтобы убрать' : 'Добавить в корзину'}">${inBasket ? icons.check : icons.plus}</button>
      <button class="pcard__fav ${fav ? 'is-in' : ''}" type="button" data-fav="${p.id}" aria-pressed="${fav}"
        aria-label="${fav ? 'В избранном — убрать' : 'Добавить в избранное'}" title="${fav ? 'В избранном — убрать' : 'Добавить в избранное'}">${fav ? icons.heartFill : icons.heart}</button>
    </div>`;
}

// Контекст для разделов в отдельных модулях (аналитика, корзина)
const viewCtx = {
  app,
  state,
  getMeta: (force) => getMeta(force),
  storeInfo: (code) => storeInfo(code),
  storeName: (code) => storeName(code),
  cardHTML: (p, extra) => cardHTML(p, extra),
  navigate: (url, opts) => navigate(url, opts),
};

const skeletons = (n) => Array.from({ length: n }, () => '<div class="skeleton skel-card"></div>').join('');

// ------------------------------------------------------------------ главная
const STORE_DESC = {
  magnum: 'Акционные предложения с сайта magnum.kz',
  arbuz: 'Полный онлайн-каталог arbuz.kz',
  astore: 'Каталог акций a-store.kz, распознанный с картинок',
  carefood: 'Каталог доставки carefood.kz для Алматы',
  galmart: 'Популярные товары и акции galmart.kz',
  toimart: 'Каталог скидок toimart.kz (PDF)',
  technodom: 'Интернет-магазин technodom.kz, цены для Алматы',
  sulpak: 'Интернет-магазин sulpak.kz, цены для Алматы',
  whitewind: 'Интернет-магазин shop.kz, цены для Алматы',
  evrika: 'Интернет-магазин evrika.com, цены для Алматы',
};

const listText = (names) => (names.length > 1 ? `${names.slice(0, -1).join(', ')} и ${names[names.length - 1]}` : names.join(''));

function storeCardHTML(s) {
  return `
    <div class="card store-card">
      <div class="store-card__mark" style="background:${esc(s.color)}">${esc(s.name[0])}</div>
      <div class="store-card__body">
        <div class="store-card__title">${esc(s.name)}
          ${s.updating_now ? '<span class="badge badge--warn">обновляется</span>' : s.last_status === 'failed' ? '<span class="badge badge--err">ошибка обновления</span>' : ''}</div>
        <div class="store-card__desc">${esc(STORE_DESC[s.code] || s.base_url)} · ${num(s.active_offers)} ${plural(s.active_offers, 'позиция', 'позиции', 'позиций')}</div>
        <div class="store-card__upd"><i class="live-dot ${s.last_data_at ? '' : 'is-stale'}"></i>
          ${s.last_success_at ? `Обновлено ${esc(dateTime(s.last_success_at))}` : s.last_data_at ? `Данные получены ${esc(dateTime(s.last_data_at))}` : 'Ещё не обновлялся'}</div>
        <div class="store-card__upd faint">Автоматическая проверка ${esc(everyText(s.update_interval_minutes))}</div>
      </div>
    </div>`;
}

// Два отдельных раздела сайта — входы на главной: супермаркеты и магазины техники не смешиваются
function segCardsHTML(meta) {
  const card = (seg, icon, title, stores, total, note) => `
    <a class="seg-card" href="${SEGMENTS[seg].path}" data-link>
      <span class="seg-card__icon">${icon}</span>
      <span class="seg-card__body">
        <b class="seg-card__title">${title}</b>
        <span class="seg-card__stores">${esc(listText(stores.map((s) => s.name)))}</span>
        <span class="seg-card__count">${total ? `${num(total)} ${plural(total, 'товар', 'товара', 'товаров')}` : esc(note)}</span>
      </span>
      <span class="seg-card__arrow">${icons.arrow}</span>
    </a>`;
  const g = kindStores(meta.stores, 'grocery');
  const t = kindStores(meta.stores, 'tech');
  return `<div class="seg-cards">
    ${g.length ? card('grocery', icons.food, 'Продукты · супермаркеты', g, meta.totals.products, 'Данные ещё не собраны') : ''}
    ${t.length ? card('tech', icons.device, 'Техника · магазины техники', t, (meta.tech_totals || {}).products, 'Первые товары появятся после ближайшего сбора') : ''}
  </div>`;
}

// Блок «Техника» на главной: магазины техники и её категории (подборки главной — только продукты)
function homeTechHTML(meta) {
  const stores = kindStores(meta.stores, 'tech');
  if (!stores.length) return '';
  const cats = segCats(meta, 'tech').filter((c) => c.count > 0);
  const t = meta.tech_totals || {};
  const sub = t.products
    ? `${num(t.products)} ${plural(t.products, 'товар', 'товара', 'товаров')}, из них ${num(t.comparable)} можно сравнить между магазинами`
    : 'Цены техники собираются раз в сутки — первые товары появятся после ближайшего сбора';
  return `
    <section class="section">
      <div class="section__head">
        <div><h2 class="section__title">Техника — магазины техники</h2>
          <p class="section__sub">Отдельный раздел: смартфоны, ноутбуки, телевизоры и бытовая техника в ${esc(listText(stores.map((s) => s.name)))}. ${esc(sub)}</p></div>
        <a class="link-more" href="/tech" data-link>Открыть раздел ${icons.arrow}</a>
      </div>
      ${cats.length ? `<div class="chips home-tech__cats">${cats.map((c) => `<a class="chip" href="/tech?category=${c.slug}" data-link>${esc(c.name)} <small class="num">${num(c.count)}</small></a>`).join('')}</div>` : ''}
      <div class="stores-row">${stores.map(storeCardHTML).join('')}</div>
    </section>`;
}

async function viewHome() {
  document.title = 'TomenBaga — сравнение цен на продукты и технику в Алматы';
  app.innerHTML = `<div class="page"><div class="container"><div class="hero"><div class="skeleton" style="height:320px"></div></div></div></div>`;
  const meta = await getMeta(true);
  const last = latestUpdate(meta);
  const busy = meta.stores.some((s) => s.updating_now);
  const groceryStores = kindStores(meta.stores, 'grocery');
  const groceryCats = segCats(meta, 'grocery').filter((c) => c.count > 0);
  const topCats = [...groceryCats].sort((a, b) => b.count - a.count).slice(0, 8);
  const storeList = listText(groceryStores.map((s) => s.name));
  app.innerHTML = `
    <div class="page">
      <div class="container">
        <section class="hero">
          <span class="hero__eyebrow"><i class="live-dot ${busy ? 'is-busy' : last ? '' : 'is-stale'}"></i>
            ${busy ? 'Сейчас идёт обновление цен' : last ? `Цены обновлены ${esc(relTime(last))}` : 'Данные ещё не собраны'} · ${esc(meta.city.name)}</span>
          <h1 class="hero__title">Узнайте, где <em>дешевле</em>, прежде чем идти за покупками</h1>
          <p class="hero__lead">Сравниваем цены в супермаркетах и магазинах техники Алматы, следим за скидками и показываем, как менялась цена каждого товара.</p>
          <div class="hero__search" id="hero-search"></div>
          ${segCardsHTML(meta)}
        </section>

        <section class="section section--grocery">
          <div class="section__head">
            <div><h2 class="section__title">Продукты — супермаркеты</h2>
              <p class="section__sub">${esc(storeList)}: цены, скидки и сравнение одинаковых товаров.</p></div>
            <a class="link-more" href="/catalog" data-link>Открыть раздел ${icons.arrow}</a>
          </div>
          <div class="hero__cats">${topCats.map((c) => `<a class="chip" href="/catalog?category=${c.slug}" data-link>${esc(c.name)} <small class="num">${num(c.count)}</small></a>`).join('')}</div>
        </section>

        <div class="stats-row">
          <div class="stat"><div class="stat__value num">${num(meta.totals.products)}</div><div class="stat__label">товаров в базе</div></div>
          <div class="stat"><div class="stat__value num">${num(meta.totals.comparable)}</div><div class="stat__label">можно сравнить между магазинами</div></div>
          <div class="stat"><div class="stat__value num">${num(meta.totals.offers)}</div><div class="stat__label">актуальных цен</div></div>
          <div class="stat"><div class="stat__value num">${num(meta.totals.price_points)}</div><div class="stat__label">записей в истории цен</div></div>
        </div>
        <div class="stores-row">${groceryStores.map(storeCardHTML).join('')}</div>

        <div id="home-foryou"></div>
        ${dealSection('cheaper_elsewhere', 'Выгоднее в другом магазине', 'Одинаковые товары, которые сейчас заметно дешевле в одном из магазинов', '/catalog?compare=1&sort=savings')}
        ${dealSection('discounts', 'Самые большие скидки', 'Текущие скидки от старой цены магазина', '/catalog?sort=discount&min_discount=1')}
        ${dealSection('price_drops', 'Самые низкие цены', 'Товары, цена которых недавно снизилась и сейчас минимальна за всё время наблюдения', '/catalog?sort=updated')}

        <section class="section">
          <div class="section__head"><div><h2 class="section__title">Категории продуктов</h2></div><a class="link-more" href="/catalog" data-link>Все продукты ${icons.arrow}</a></div>
          <div class="cats">${groceryCats.map((c) => `
            <a class="cat-tile" href="/catalog?category=${c.slug}" data-link><span>${esc(c.name)}</span><small>${num(c.count)}</small></a>`).join('')}</div>
        </section>
        ${homeTechHTML(meta)}
      </div>
    </div>`;
  mountSearch(document.getElementById('hero-search'), { hero: true });
  for (const kind of ['cheaper_elsewhere', 'discounts', 'price_drops']) loadDeals(kind);
  authReady.then(loadHomeForYou);
}

// «Для вас» на главной — только для вошедших; по очереди из каждого раздела подборок
async function loadHomeForYou() {
  const box = document.getElementById('home-foryou');
  if (!box) return;
  if (!auth.user) { box.innerHTML = ''; return; }
  let res;
  try { res = await api('/api/me/recommendations'); } catch { box.innerHTML = ''; return; }
  const picked = [];
  const seen = new Set();
  const lists = res.sections.map((s) => s.items.slice());
  while (picked.length < 8 && lists.some((l) => l.length)) {
    for (const l of lists) {
      const p = l.shift();
      if (p && !seen.has(p.id) && picked.length < 8) { seen.add(p.id); picked.push(p); }
    }
  }
  if (!box.isConnected || !auth.user) return;
  box.innerHTML = !picked.length ? '' : `
    <section class="section">
      <div class="section__head">
        <div><h2 class="section__title">Для вас</h2><p class="section__sub">Скидки и выгодные замены по вашему избранному и просмотренным товарам</p></div>
        <a class="link-more" href="/account/for-you" data-link>Все подборки ${icons.arrow}</a>
      </div>
      <div class="grid">${picked.map((p) => cardHTML(p, { note: `<span>${esc(p.rec.reason)}</span>` })).join('')}</div>
    </section>`;
}

function dealSection(kind, title, sub, more) {
  return `
    <section class="section" id="deal-${kind}">
      <div class="section__head">
        <div><h2 class="section__title">${esc(title)}</h2><p class="section__sub">${esc(sub)}</p></div>
        <a class="link-more" href="${more}" data-link>Смотреть все ${icons.arrow}</a>
      </div>
      <div class="grid">${skeletons(4)}</div>
    </section>`;
}

async function loadDeals(kind) {
  const sec = document.getElementById(`deal-${kind}`);
  if (!sec) return;
  const grid = sec.querySelector('.grid');
  try {
    // «Мои магазины» из настроек; подборки главной — по продуктам
    const codes = scopeCodes(kindStores(state.meta && state.meta.stores, 'grocery'));
    const sp = codes ? `scope=${encodeURIComponent(codes.join(','))}` : '';
    const res = await api(`/api/deals?kind=${kind}&limit=8${sp ? '&' + sp : ''}`);
    if (!res.items.length) {
      if (kind === 'cheaper_elsewhere' && codes && codes.length === 1) {
        grid.outerHTML = `<div class="notice">${icons.info}<span>В <a href="/settings#stores" data-link>настройках</a> выбран один магазин — сравнивать цены не с чем.</span></div>`;
        return;
      }
      const msg = kind === 'price_drops'
        ? 'История цен только начала накапливаться. Как только цены начнут снижаться, такие товары появятся здесь — данные обновляются автоматически.'
        : kind === 'cheaper_elsewhere'
          ? 'Пока не найдено одинаковых товаров с разной ценой. Список обновится после следующего сбора данных.'
          : 'Сейчас нет товаров со скидкой.';
      grid.outerHTML = `<div class="notice">${icons.info}<span>${esc(msg)}</span></div>`;
      return;
    }
    grid.innerHTML = res.items.map((p) => cardHTML(p, p)).join('');
  } catch (e) {
    grid.outerHTML = `<div class="notice">${icons.info}<span>Не удалось загрузить подборку: ${esc(e.message)}</span></div>`;
  }
}

// ------------------------------------------------------------------ каталог
// Сортировка и «Только в наличии» по умолчанию берутся из «Настроек»; в адресе страницы они
// появляются, только если выбраны вручную. Поиск по умолчанию — «Рекомендуемые» (самые подходящие).
const defaultSort = (query) => (query ? 'relevance' : prefs().sort);

function readFilters() {
  const q = new URLSearchParams(location.search);
  const query = q.get('q') || '';
  const stock = q.get('in_stock');
  return {
    q: query,
    store: (q.get('store') || '').split(',').filter(Boolean),
    category: q.get('category') || '',
    min_price: q.get('min_price') || '',
    max_price: q.get('max_price') || '',
    min_discount: q.get('min_discount') || '',
    compare: q.get('compare') === '1',
    sort: SORT_LABELS[q.get('sort')] ? q.get('sort') : defaultSort(query),
    in_stock: stock === '1' ? true : stock === '0' ? false : prefs().inStock,
  };
}

// Адрес страницы каталога
function filtersToQuery(f) {
  const q = new URLSearchParams();
  if (f.q) q.set('q', f.q);
  if (f.store.length) q.set('store', f.store.join(','));
  if (f.category) q.set('category', f.category);
  if (f.min_price) q.set('min_price', f.min_price);
  if (f.max_price) q.set('max_price', f.max_price);
  if (f.min_discount) q.set('min_discount', f.min_discount);
  if (f.compare) q.set('compare', '1');
  if (f.sort && (f.sort !== 'relevance' || defaultSort(f.q) !== 'relevance')) q.set('sort', f.sort);
  if (f.in_stock !== prefs().inStock) q.set('in_stock', f.in_stock ? '1' : '0');
  return q.toString();
}

// Запрос к /api/products: сортировка и наличие — всегда явно, плюс «Мои магазины» и раздел
function filtersToApi(f, scope, seg = 'grocery') {
  const q = new URLSearchParams(filtersToQuery(f));
  q.delete('in_stock');
  q.delete('sort');
  if (f.sort !== 'relevance') q.set('sort', f.sort);
  if (f.in_stock) q.set('in_stock', 'true');
  if (scope) q.set('scope', scope.join(','));
  if (seg !== 'grocery') q.set('segment', seg);
  return q.toString();
}

// Переключатель «Продукты | Техника» над каталогом; поисковый запрос переносится в другой раздел
function segSwitchHTML(meta, seg, query) {
  const count = { grocery: (meta.totals || {}).products, tech: (meta.tech_totals || {}).products };
  return `
    <nav class="segswitch" aria-label="Раздел каталога">${Object.entries(SEGMENTS).map(([k, s]) => `
      <a href="${s.path}${query ? '?q=' + encodeURIComponent(query) : ''}" data-link class="${k === seg ? 'is-active' : ''}" ${k === seg ? 'aria-current="page"' : ''}>
        ${esc(s.title)}${count[k] != null ? ` <small class="num">${num(count[k])}</small>` : ''}</a>`).join('')}
    </nav>`;
}

async function viewCatalog(seg = 'grocery') {
  const meta = await getMeta();
  const base = SEGMENTS[seg];
  const f = readFilters();
  if (seg === 'tech' && f.sort === 'unit_price') f.sort = 'relevance';  // сортировка из настроек, у техники её нет
  // Магазины и категории раздела. «Мои магазины»: в фильтре только они; магазин из ссылки,
  // скрытый в настройках, не учитывается
  const segStores = kindStores(meta.stores, seg);
  const cats = segCats(meta, seg);
  const scope = scopeCodes(segStores);
  const shownStores = scope ? segStores.filter((s) => scope.includes(s.code)) : segStores;
  f.store = f.store.filter((c) => shownStores.some((s) => s.code === c));
  const view = prefs().view;
  const cat = cats.find((c) => c.slug === f.category);
  if (!cat) f.category = '';
  let title = base.catalog;
  if (f.q) title = `Результаты по запросу «${f.q}»`;
  else if (cat) title = cat.name;
  else if (f.compare) title = seg === 'tech' ? 'Сравнение цен на технику' : 'Сравнение цен';
  else if (f.sort === 'discount' && f.min_discount) title = seg === 'tech' ? 'Техника со скидкой' : 'Товары со скидкой';
  document.title = `${title}${seg === 'tech' && title !== base.catalog ? ' — Техника' : ''} — TomenBaga`;
  const sorts = Object.entries(SORT_LABELS).filter(([k]) => seg !== 'tech' || k !== 'unit_price');  // у техники нет цены за кг
  const techNote = seg === 'tech'
    ? `<p class="seg-note faint">Цены интернет-магазинов ${esc(listText(segStores.map((s) => s.name)))} для Алматы, обновляются ${esc(everyText((segStores[0] || {}).update_interval_minutes) || 'раз в сутки')}. Одним товаром считаются только совпадающие модель, память и цвет.</p>`
    : '';

  const discOpts = [['', 'Любая'], ['10', 'от 10%'], ['25', 'от 25%'], ['50', 'от 50%']];
  app.innerHTML = `
    <div class="page"><div class="container">
      <div class="catalog">
        <aside class="filters" id="filters" aria-label="Фильтры">
          <div class="filters__close" style="justify-content:space-between;align-items:center">
            <b>Фильтры</b><button class="btn btn--ghost btn--sm" id="filters-close" aria-label="Закрыть">${icons.close}</button></div>
          <div>
            <h3 class="filter__title">Магазины</h3>
            ${shownStores.map((s) => `
              <label class="check"><input type="checkbox" value="${s.code}" data-f="store" ${f.store.includes(s.code) ? 'checked' : ''}>
              <span class="store-tag" style="color:inherit"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</span>
              <small class="faint num" style="margin-left:auto">${num(s.active_offers)}</small></label>`).join('')}
            ${scope ? `<p class="faint filter__note">Остальные магазины скрыты в <a href="/settings#stores" data-link>настройках</a>.</p>` : ''}
          </div>
          <label class="toggle"><span>Только есть в нескольких магазинах</span><input type="checkbox" data-f="compare" ${f.compare ? 'checked' : ''}></label>
          <label class="toggle"><span>Только в наличии</span><input type="checkbox" data-f="in_stock" ${f.in_stock ? 'checked' : ''}></label>
          <div>
            <h3 class="filter__title">Скидка</h3>
            <div class="seg" id="seg-discount">${discOpts.map(([v, l]) => `<button type="button" data-v="${v}" class="${(f.min_discount || '') === v || (v === '' && !f.min_discount) ? 'is-active' : ''}">${l}</button>`).join('')}</div>
          </div>
          <div>
            <h3 class="filter__title">Цена, ₸</h3>
            <div class="range"><input class="input num" inputmode="numeric" placeholder="от" data-f="min_price" value="${esc(f.min_price)}"><span class="faint">—</span><input class="input num" inputmode="numeric" placeholder="до" data-f="max_price" value="${esc(f.max_price)}"></div>
          </div>
          <div>
            <h3 class="filter__title">Категории</h3>
            <div class="filter__list">
              <div class="filter-opt ${!f.category ? 'is-active' : ''}" data-cat="">Все категории</div>
              ${cats.filter((c) => c.count > 0).map((c) => `<div class="filter-opt ${f.category === c.slug ? 'is-active' : ''}" data-cat="${c.slug}"><span>${esc(c.name)}</span><small class="num">${num(c.count)}</small></div>`).join('')}
            </div>
          </div>
          <button class="btn btn--ghost btn--sm" id="reset-filters" type="button">Сбросить фильтры</button>
        </aside>
        <div class="overlay" id="overlay"></div>
        <section>
          ${segSwitchHTML(meta, seg, f.q)}
          <div class="results__head">
            <div><h1 class="results__title">${esc(title)}</h1><div class="results__count" id="count">Загрузка…</div></div>
            <div class="results__tools">
              <button class="btn btn--sm filters-toggle" id="filters-open" type="button">${icons.filter}Фильтры</button>
              <select class="select" id="sort" aria-label="Сортировка">${sorts.map(([k, l]) => `<option value="${k}" ${f.sort === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
              <div class="seg seg--2 view-toggle" role="group" aria-label="Вид каталога">
                <button type="button" data-view="grid" class="${view === 'grid' ? 'is-active' : ''}" aria-pressed="${view === 'grid'}" title="Сеткой" aria-label="Сеткой">${icons.grid}</button>
                <button type="button" data-view="list" class="${view === 'list' ? 'is-active' : ''}" aria-pressed="${view === 'list'}" title="Списком" aria-label="Списком">${icons.list}</button>
              </div>
            </div>
          </div>
          ${techNote}
          <div class="active-filters" id="active-filters"></div>
          <div id="corrected"></div>
          <div class="grid grid--3 ${view === 'list' ? 'grid--list' : ''}" id="results">${skeletons(6)}</div>
          <div class="load-more" id="more"></div>
        </section>
      </div>
    </div></div>`;

  const apply = (patch) => {
    const nf = { ...readFilters(), ...patch };
    const qs = filtersToQuery(nf);
    history.replaceState({}, '', `${base.path}${qs ? '?' + qs : ''}`);
    setNav();
    viewCatalog(seg);
  };

  app.querySelectorAll('input[data-f="store"]').forEach((cb) => cb.addEventListener('change', () => {
    const codes = [...app.querySelectorAll('input[data-f="store"]:checked')].map((x) => x.value);
    apply({ store: codes });
  }));
  app.querySelector('input[data-f="compare"]').addEventListener('change', (e) => apply({ compare: e.target.checked }));
  app.querySelector('input[data-f="in_stock"]').addEventListener('change', (e) => apply({ in_stock: e.target.checked }));
  // вид каталога запоминается в «Настройках» и меняется без перезагрузки результатов
  app.querySelectorAll('[data-view]').forEach((b) => b.addEventListener('click', () => {
    const v = setPrefs({ view: b.dataset.view }).view;
    app.querySelectorAll('[data-view]').forEach((x) => {
      x.classList.toggle('is-active', x.dataset.view === v);
      x.setAttribute('aria-pressed', String(x.dataset.view === v));
    });
    const res = app.querySelector('#results');
    if (res && res.classList.contains('grid')) res.classList.toggle('grid--list', v === 'list');
  }));
  app.querySelectorAll('#seg-discount button').forEach((b) => b.addEventListener('click', () => apply({ min_discount: b.dataset.v })));
  app.querySelectorAll('[data-cat]').forEach((el) => el.addEventListener('click', () => apply({ category: el.dataset.cat })));
  const priceApply = debounce(() => {
    const mn = app.querySelector('[data-f="min_price"]').value.replace(/\D/g, '');
    const mx = app.querySelector('[data-f="max_price"]').value.replace(/\D/g, '');
    apply({ min_price: mn, max_price: mx });
  }, 700);
  app.querySelectorAll('[data-f="min_price"],[data-f="max_price"]').forEach((i) => {
    i.addEventListener('input', priceApply);
    i.addEventListener('keydown', (e) => { if (e.key === 'Enter') priceApply(); });
  });
  app.querySelector('#sort').addEventListener('change', (e) => apply({ sort: e.target.value }));
  app.querySelector('#reset-filters').addEventListener('click', () => navigate(f.q ? `${base.path}?q=${encodeURIComponent(f.q)}` : base.path, { replace: true }));
  const panel = app.querySelector('#filters');
  const overlay = app.querySelector('#overlay');
  const openF = () => { panel.classList.add('is-open'); overlay.classList.add('is-open'); };
  const closeF = () => { panel.classList.remove('is-open'); overlay.classList.remove('is-open'); };
  app.querySelector('#filters-open').addEventListener('click', openF);
  app.querySelector('#filters-close').addEventListener('click', closeF);
  overlay.addEventListener('click', closeF);

  // активные фильтры чипами
  const chips = [];
  if (f.q) chips.push(['q', `«${f.q}»`]);
  f.store.forEach((s) => chips.push([`store:${s}`, storeName(s)]));
  if (cat) chips.push(['category', cat.name]);
  if (f.compare) chips.push(['compare', 'Есть в нескольких магазинах']);
  if (f.min_discount) chips.push(['min_discount', `Скидка от ${f.min_discount}%`]);
  if (f.min_price || f.max_price) chips.push(['price', `Цена ${f.min_price ? 'от ' + num(+f.min_price) : ''} ${f.max_price ? 'до ' + num(+f.max_price) : ''} ₸`]);
  if (f.in_stock) chips.push(['in_stock', 'В наличии']);
  const af = app.querySelector('#active-filters');
  // «Мои магазины» не снимаются здесь — только в настройках, поэтому это ссылка, а не кнопка
  const scopeChip = scope
    ? `<a class="chip chip--scope" href="/settings#stores" data-link title="Изменить в настройках">Мои магазины: ${esc(shownStores.map((s) => s.name).join(', '))} ${icons.settings}</a>`
    : '';
  af.innerHTML = scopeChip + chips.map(([k, l]) => `<button class="chip is-active" data-rm="${esc(k)}" type="button">${esc(l)} ${icons.close}</button>`).join('');
  af.querySelectorAll('[data-rm]').forEach((b) => b.addEventListener('click', () => {
    const k = b.dataset.rm;
    if (k === 'q') apply({ q: '' });
    else if (k.startsWith('store:')) apply({ store: f.store.filter((s) => s !== k.slice(6)) });
    else if (k === 'category') apply({ category: '' });
    else if (k === 'compare') apply({ compare: false });
    else if (k === 'min_discount') apply({ min_discount: '' });
    else if (k === 'price') apply({ min_price: '', max_price: '' });
    else if (k === 'in_stock') apply({ in_stock: false });
  }));

  let page = 1;
  const grid = app.querySelector('#results');
  const more = app.querySelector('#more');
  const count = app.querySelector('#count');
  const apiQs = filtersToApi(f, scope, seg);
  const fixBox = app.querySelector('#corrected');
  if (f.q) track('search', { query: f.q });
  const load = async (append) => {
    const res = await api(`/api/products?${apiQs}${apiQs ? '&' : ''}page=${page}&page_size=24`);
    count.textContent = `${num(res.total)} ${plural(res.total, 'товар', 'товара', 'товаров')}`;
    if (!append) {
      fixBox.innerHTML = res.corrected && res.total
        ? `<div class="notice notice--fix">${icons.search}<span>Показаны результаты по запросу «<b>${esc(res.corrected)}</b>» — с учётом опечаток, раскладки клавиатуры и написания латиницей или кириллицей.</span></div>`
        : '';
    }
    if (!res.total) {
      const other = SEGMENTS[otherSeg(seg)];
      const elsewhere = f.q
        ? ` Или поищите <a href="${other.path}?q=${encodeURIComponent(f.q)}" data-link>«${esc(f.q)}» в разделе «${esc(other.title)}»</a>.`
        : '';
      const noData = seg === 'tech' && !(meta.tech_totals || {}).products;
      const hint = noData
        ? 'Цены техники ещё не собраны: магазины техники обновляются раз в сутки, товары появятся после ближайшего сбора.'
        : f.compare && scope && scope.length === 1
          ? `В <a href="/settings#stores" data-link>настройках</a> выбран один магазин — сравнивать цены не с чем.`
          : scope
            ? `Попробуйте изменить запрос или сбросить фильтры. Учитываются только ваши магазины — их можно изменить в <a href="/settings#stores" data-link>настройках</a>.${elsewhere}`
            : `Попробуйте изменить запрос или сбросить фильтры.${elsewhere}`;
      grid.outerHTML = `<div class="empty" id="results"><div class="empty__title">${noData ? 'Пока пусто' : 'Ничего не найдено'}</div><p>${hint}</p></div>`;
      more.innerHTML = '';
      return;
    }
    const html = res.items.map((p) => cardHTML(p)).join('');
    if (append) grid.insertAdjacentHTML('beforeend', html);
    else grid.innerHTML = html;
    more.innerHTML = res.page < res.pages
      ? `<button class="btn btn--lg" id="more-btn" type="button">Показать ещё <span class="faint num">${num(res.total - res.page * res.page_size)}</span></button>`
      : '';
    const btn = more.querySelector('#more-btn');
    if (btn) btn.addEventListener('click', async () => {
      btn.disabled = true;
      btn.textContent = 'Загрузка…';
      page += 1;
      try { await load(true); } catch (e) { btn.disabled = false; btn.textContent = `Ошибка: ${e.message}. Повторить`; page -= 1; }
    });
  };
  await load(false);
}

// ------------------------------------------------------------------ карточка товара
const MATCH_TEXT = {
  barcode: 'Совпадение подтверждено штрихкодом',
  auto: 'Совпадение по названию, бренду и объёму',
  model: 'Совпадение по модели: бренд, модель, память и цвет',
  manual: 'Совпадение проверено вручную',
};

async function viewProduct(id) {
  app.innerHTML = `<div class="page"><div class="container"><div class="pp"><div class="skeleton" style="aspect-ratio:1"></div><div><div class="skeleton" style="height:40px;margin-bottom:16px"></div><div class="skeleton" style="height:240px"></div></div></div></div></div>`;
  const [p, meta] = await Promise.all([api(`/api/products/${id}`), getMeta()]);
  if (p.merged_into) return navigate(`/product/${p.merged_into}`, { replace: true });
  document.title = `${p.name} — цены в магазинах — TomenBaga`;
  const seg = SEGMENTS[p.segment] ? p.segment : 'grocery';
  state.segment = seg;  // поиск в шапке ищет в разделе этого товара
  syncHeaderSearch();

  const active = p.offers.filter((o) => o.price != null);
  const avail = active.filter((o) => o.is_available !== false);
  const all = p.offers_all;
  const own = all.filter((o) => !o.link);
  const best = active.find((o) => o.store === p.best_store);
  const worst = avail.length >= 2 ? avail[avail.length - 1] : null;
  const viaLink = avail.find((o) => o.link);
  const linkNote = !viaLink ? ''
    : viaLink.link.kind === 'variants'
      ? ` Это акция «в ассортименте»: какие вкусы или виды в неё входят, магазин не указывает. Для сравнения взят самый дешёвый из вариантов того же бренда и фасовки в ${viaLink.store_name}.`
      : ` В ${viaLink.store_name} это цена акции «в ассортименте» на тот же бренд и фасовку. Входит ли в неё именно этот вкус или вид, магазин не указывает — уточняйте в магазине.`;

  // Вердикт. При равной цене в нескольких магазинах «дешевле» — все они, а не один выбранный сервером
  const cheap = cheapestStores(p, active);
  let verdict;
  if (avail.length >= 2 && p.savings_abs > 0) {
    const tie = cheap.length >= 2 ? `Одинаковая цена ${money(p.best_price)} в ${cheap.length === 2 ? 'двух магазинах' : `${cheap.length} магазинах`}. ` : '';
    verdict = { cls: '', title: `Дешевле в ${listText(cheap.map(storeName))} на ${money(p.savings_abs)}`, sub: `${tie}Экономия ${pct(p.savings_pct)} по сравнению с ${worst.store_name} (${worst.link && worst.link.kind === 'variants' && worst.link.count > 1 ? 'от ' : ''}${money(worst.price)}).${linkNote}` };
  } else if (avail.length >= 2) {
    verdict = { cls: '', title: `Цена одинаковая ${avail.length === 2 ? 'в обоих магазинах' : 'во всех магазинах'}`, sub: `${money(p.best_price)} в ${listText(avail.map((o) => o.store_name))}.${linkNote}` };
  } else if (active.length >= 1) {
    const o = best || active[0];
    const gone = all.filter((x) => !x.is_active && x.store !== o.store);
    // сравниваются только магазины того же раздела: продукты — с продуктовыми, техника — с техникой
    const others = kindStores(meta.stores, seg).filter((s) => s.code !== o.store && !gone.some((g) => g.store === s.code));
    let sub = '';
    if (gone.length) sub = `В ${gone[0].store_name} последняя известная цена — ${money(gone[0].price)} (до ${dateShort(gone[0].disappeared_at || gone[0].last_checked_at)}); сейчас товара нет в публикуемом ассортименте.`;
    else if (others.length && seg === 'tech') sub = `Такой же модели в ${others.map((s) => s.name).join(', ')} не найдено. Одним товаром считаются только совпадающие модель, память и цвет — похожие модели не объединяются.`;
    else if (others.length) sub = `Такой же товар в ${others.map((s) => s.name).join(', ')} не найден.${others.some((s) => s.code === 'magnum') ? ' Magnum публикует только акционные товары.' : ''}${others.some((s) => s.code === 'astore') ? ' A-Store публикует только каталог акций.' : ''}`;
    verdict = { cls: 'verdict--neutral', title: `Сейчас продаётся в ${o.store_name} за ${money(o.price)}`, sub };
  } else {
    verdict = { cls: 'verdict--neutral', title: 'Сейчас нет в продаже', sub: 'Товар пропал из каталогов магазинов. Ниже — последние известные цены и история.' };
  }

  const facts = [];
  if (p.brand) facts.push(['Бренд', p.brand]);
  if (p.size_text) facts.push(['Фасовка', p.size_text]);
  if (p.category) facts.push(['Категория', p.category.name]);
  const country = own.map((o) => o.country).find(Boolean);
  if (country) facts.push(['Страна', country]);
  const manuf = own.map((o) => o.manufacturer).find(Boolean);
  if (manuf) facts.push(['Производитель', manuf]);
  if (p.barcode) facts.push(['Штрихкод', p.barcode]);

  const offerHTML = (o) => {
    const isBest = o.is_active && avail.length >= 2 && cheap.includes(o.store) && p.savings_abs > 0
      && o.price != null && Math.abs(o.price - p.best_price) < 0.005;
    const info = [];
    if (o.is_active) {
      info.push(o.is_available === true ? 'В наличии' : o.is_available === false ? 'Нет в наличии' : 'Наличие магазин не сообщает');
      if (o.promo_ends) info.push(`Акция до ${dateShort(o.promo_ends)}`);
      if (o.promo_label && !/^Magnum/.test(o.promo_label)) info.push(o.promo_label);
      info.push(`Проверено ${dateTime(o.last_checked_at)}`);
    } else {
      info.push(`Нет в каталоге с ${dateShort(o.disappeared_at || o.last_checked_at)}`);
      info.push(`Последняя проверка ${dateTime(o.last_checked_at)}`);
    }
    const ci = o.is_active && !(o.link && o.link.kind === 'variants') ? discountCheckInfo(o.discount_check, o.store) : null;
    const checkHTML = ci ? `
        <div class="dcheck dcheck--${ci.cls}">
          <span class="dcheck__icon">${ci.icon}</span>
          <div><b>${esc(ci.title)}</b><span>${esc(ci.text)}</span></div>
        </div>` : '';
    const lk = o.link;
    if (lk && lk.kind === 'variants') return variantsHTML(o, isBest);
    const piece = !lk && /^1 шт, /.test(o.size_text || '') ? o.size_text.slice(6) : null;
    const linkHTML = lk ? `
        <div class="offer__link">
          <span>Цена акции «в ассортименте» на тот же бренд и фасовку. Какие вкусы или виды в неё входят, магазин не указывает.</span>
          ${lk.product_id && lk.product_id !== p.id ? `<a href="/product/${lk.product_id}" data-link>Все варианты этой акции →</a>` : ''}
        </div>` : piece ? `
        <div class="offer__link">
          <span>Цена за 1 штуку весом ${esc(piece)}: магазин считает её по максимальному весу, итоговая сумма зависит от фактического веса. Цена за кг — по максимальному весу.</span>
        </div>` : '';
    return `
      <div class="offer ${isBest ? 'is-best' : ''} ${o.is_active ? '' : 'is-inactive'}">
        <div>
          <div class="offer__store"><i class="store-dot" style="background:${esc(o.store_color)}"></i>${esc(o.store_name)}
            ${isBest ? '<span class="badge badge--accent">Дешевле</span>' : ''}${lk ? '<span class="badge badge--muted">в ассортименте</span>' : ''}${o.is_active ? '' : '<span class="badge badge--muted">последняя известная цена</span>'}</div>
          <div class="offer__info">${info.map((x) => `<span>${esc(x)}</span>`).join('')}</div>
        </div>
        <div class="offer__price">
          <b class="num">${money(o.price)}</b>
          ${o.old_price ? `<s class="num">${money(o.old_price)}</s> <span class="badge badge--soft">−${pct(o.discount_pct)}</span>` : ''}
          ${o.unit_price ? `<span class="unit num">${unitPrice(o.unit_price, o.unit_label)}</span>` : ''}
        </div>
        ${linkHTML}
        ${checkHTML}
        <div class="offer__actions">
          <span class="faint" style="font-size:calc(12.5px * var(--fz))">${esc(o.name)}${o.match_method ? ' · ' + esc(MATCH_TEXT[o.match_method] || '') : ''}</span>
          ${o.url ? `<a class="btn btn--sm" href="${esc(o.url)}" target="_blank" rel="noopener noreferrer nofollow" data-track-store="${esc(o.store)}" data-track-product="${p.id}">Открыть в ${esc(o.store_name)} ${icons.ext}</a>` : ''}
        </div>
      </div>`;
  };

  // Варианты другого магазина для акции «в ассортименте»: каждый — отдельная карточка со своей ценой
  function variantsHTML(o, isBest) {
    const items = o.link.items || [];
    return `
      <div class="offer offer--variants ${isBest ? 'is-best' : ''}">
        <div>
          <div class="offer__store"><i class="store-dot" style="background:${esc(o.store_color)}"></i>${esc(o.store_name)}
            ${isBest ? '<span class="badge badge--accent">Дешевле</span>' : ''}<span class="badge badge--muted">${items.length} ${plural(items.length, 'вариант', 'варианта', 'вариантов')}</span></div>
          <div class="offer__info"><span class="wrap">Те же бренд и фасовка, вкус или вид указан</span><span>Проверено ${esc(dateTime(o.last_checked_at))}</span></div>
        </div>
        <div class="offer__price"><b class="num">${items.length > 1 ? 'от ' : ''}${money(o.price)}</b></div>
        <ul class="variant-list">
          ${items.map((v) => `<li><a href="/product/${v.product_id}" data-link>${esc(v.name)}</a>
            <span class="num">${v.old_price ? `<s>${money(v.old_price)}</s> ` : ''}${money(v.price)}${v.is_available === false ? ' · нет в наличии' : ''}</span></li>`).join('')}
        </ul>
      </div>`;
  }

  const hs = p.history_stats || {};
  app.innerHTML = `
    <div class="page"><div class="container">
      <nav class="crumbs" aria-label="Навигация"><a href="/" data-link>Главная</a><span>/</span><a href="${SEGMENTS[seg].path}" data-link>${esc(SEGMENTS[seg].catalog)}</a>
        ${p.category ? `<span>/</span><a href="${SEGMENTS[seg].path}?category=${p.category.slug}" data-link>${esc(p.category.name)}</a>` : ''}</nav>
      <div class="pp">
        <div class="pp__media">${p.image_url ? `<img src="${esc(p.image_url)}" alt="${esc(p.name)}" referrerpolicy="no-referrer">` : '<span class="noimg">Нет фото</span>'}</div>
        <div>
          <h1 class="pp__title">${esc(p.name)}</h1>
          <div class="pp__facts">${facts.map(([k, v]) => `<span>${esc(k)}: <b>${esc(v)}</b></span>`).join('')}</div>
          <div class="verdict ${verdict.cls}">
            <div class="verdict__icon">${verdict.cls ? icons.tag : icons.scale}</div>
            <div><div class="verdict__title num">${esc(verdict.title)}</div>${verdict.sub ? `<div class="verdict__sub">${esc(verdict.sub)}</div>` : ''}</div>
          </div>
          <div id="pp-analog-hint"></div>
          <div class="pp__basket"><span class="pp__basket-ctl" id="pp-basket"></span>
            <button class="btn btn--sm pp__fav" type="button" data-fav="${p.id}" data-fav-text></button></div>
          <div class="offers">${all.map(offerHTML).join('')}</div>

          <section class="card panel">
            <div class="panel__head">
              <h2 class="panel__title">История цены</h2>
              <div class="tabs" id="ranges" role="tablist">
                ${[[7, '7 дней'], [30, '30 дней'], [90, '90 дней'], [365, 'Год'], [3650, 'Всё время']].map(([d, l]) => `<button type="button" data-days="${d}" class="${d === 90 ? 'is-active' : ''}">${l}</button>`).join('')}
              </div>
            </div>
            <div class="legend" id="legend"></div>
            <div id="chart"></div>
            <p class="chart-note">Цена записывается при каждом изменении; линия продолжается до момента последней проверки. ${hs.since ? `Наблюдение ведётся с ${esc(dateYear(hs.since))}.` : ''}</p>
            <div class="minmax">
              <div><span>Минимум за всё время</span><b class="num">${money(hs.min_price)}</b></div>
              <div><span>Максимум за всё время</span><b class="num">${money(hs.max_price)}</b></div>
              <div><span>Последнее изменение цены</span><b class="num">${hs.last_change_at ? esc(dateTime(hs.last_change_at)) : 'пока не менялась'}</b></div>
            </div>
            <div style="margin-top:14px"><button class="btn btn--sm btn--ghost" id="toggle-table" type="button">Показать таблицей</button></div>
            <div id="hist-table" hidden style="margin-top:8px"></div>
          </section>

          <section class="card panel">
            <div class="panel__head"><h2 class="panel__title">История скидок</h2></div>
            ${p.discount_history.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Магазин</th><th>Период</th><th class="r">Цена</th><th class="r">Без скидки</th><th class="r">Скидка</th><th>Условия</th></tr></thead><tbody>
              ${p.discount_history.map((d) => `<tr>
                <td><span class="store-tag"><i class="store-dot" style="background:${esc((storeInfo(d.store) || {}).color || '#888')}"></i>${esc(d.store_name)}</span></td>
                <td class="num">${esc(dateShort(d.started_at))} — ${d.ended_at ? esc(dateShort(d.ended_at)) : '<span style="color:var(--text)">сейчас</span>'}</td>
                <td class="r num">${money(d.price)}</td><td class="r num faint">${money(d.old_price)}</td>
                <td class="r"><span class="badge badge--soft">−${pct(d.discount_pct)}</span></td>
                <td class="muted">${esc(d.label || '')}${d.valid_until ? ` · до ${esc(dateShort(d.valid_until))}` : ''}</td></tr>`).join('')}
              </tbody></table></div>` : '<div class="notice">' + icons.info + '<span>За время наблюдения скидок на этот товар не было.</span></div>'}
          </section>
        </div>
      </div>
      <div id="pp-similar"></div>
    </div></div>`;
  syncFavButtons(app);
  track('view', { product_id: p.id });
  loadSimilar(p);

  // Корзина: кнопка «Добавить» или выбор количества
  const basketBox = app.querySelector('#pp-basket');
  const renderBasketControl = () => {
    const qty = basketQty(p.id);
    basketBox.innerHTML = qty
      ? `<div class="stepper" role="group" aria-label="Количество в корзине">
           <button type="button" class="btn btn--sm" data-q="-1" aria-label="Меньше">${icons.minus}</button>
           <span class="num">${qty} шт.</span>
           <button type="button" class="btn btn--sm" data-q="1" aria-label="Больше" ${qty >= 99 ? 'disabled' : ''}>${icons.plus}</button>
         </div>
         <a class="btn btn--sm" href="/basket" data-link>${icons.cart}В корзине — сравнить итог</a>`
      : `<button type="button" class="btn btn--primary btn--sm" data-q="1">${icons.cart}Добавить в корзину</button>
         <span class="faint">Соберите список покупок — посчитаем, где он обойдётся дешевле</span>`;
    basketBox.querySelectorAll('[data-q]').forEach((b) => b.addEventListener('click', () => setBasketQty(p.id, basketQty(p.id) + Number(b.dataset.q))));
  };
  renderBasketControl();
  const onBasket = () => renderBasketControl();
  window.addEventListener('basket-change', onBasket);
  state.cleanup.push(() => window.removeEventListener('basket-change', onBasket));

  let days = 90;
  let current = null;
  const chartBox = app.querySelector('#chart');
  const legend = app.querySelector('#legend');
  const tableBox = app.querySelector('#hist-table');
  const loadHistory = async () => {
    chartBox.innerHTML = '<div class="skeleton" style="height:300px;margin-top:8px"></div>';
    try {
      current = await api(`/api/products/${id}/history?days=${days}`);
    } catch (e) {
      chartBox.innerHTML = `<div class="chart-empty">Не удалось загрузить историю: ${esc(e.message)}</div>`;
      return;
    }
    legend.innerHTML = current.series.map((s) => `<span class="legend__item"><i class="legend__swatch" style="background:${esc(s.color)}"></i>${esc(s.store_name)}${s.is_active ? '' : ' <small>(нет в каталоге)</small>'}</span>`).join('');
    const stop = renderPriceChart(chartBox, current, { emptyText: 'За выбранный период изменений не зафиксировано' });
    state.cleanup.push(stop);
    if (!tableBox.hidden) tableBox.innerHTML = historyTable(current);
  };
  app.querySelectorAll('#ranges button').forEach((b) => b.addEventListener('click', () => {
    app.querySelectorAll('#ranges button').forEach((x) => x.classList.toggle('is-active', x === b));
    days = Number(b.dataset.days);
    loadHistory();
  }));
  app.querySelector('#toggle-table').addEventListener('click', (e) => {
    tableBox.hidden = !tableBox.hidden;
    e.target.textContent = tableBox.hidden ? 'Показать таблицей' : 'Скрыть таблицу';
    if (!tableBox.hidden && current) tableBox.innerHTML = historyTable(current);
  });
  await loadHistory();
}

// ------------------------------------------------------------------ аналоги и замена бренда
const reasonsText = (m) => (m.reasons || []).join(' · ');

function substituteNote(m) {
  const save = `дешевле на ${money(m.savings_abs)} · ${pct(m.savings_pct)}`;
  const head = m.same_size
    ? `<b class="pnote__save">${save}</b>`
    : `<b class="pnote__save">≈ ${money(m.equiv_price)} за ${esc(m.base_size_text)}</b><span>в пересчёте на ту же фасовку ${save}</span>`;
  return `${head}${m.reasons && m.reasons.length ? `<span class="faint">Похоже: ${esc(reasonsText(m))}</span>` : ''}`;
}

function analogueNote(m) {
  const r = [...(m.reasons || [])];
  if (m.same_brand) r.unshift('тот же бренд');
  return r.length ? `<span class="faint">Похоже: ${esc(r.join(' · '))}</span>` : '';
}

async function loadSimilar(p) {
  const box = app.querySelector('#pp-similar');
  if (!box) return;
  let d;
  try { d = await api(`/api/products/${p.id}/similar`); } catch { return; }
  if (!box.isConnected) return;
  const by = p.segment === 'tech' ? 'категории и словам названия'
    : d.has_composition ? 'виду товара, фасовке, жирности, бренду и составу' : 'виду товара, фасовке, жирности и бренду';
  const subs = d.substitutes.length ? `
    <section class="section" id="pp-subs">
      <div class="section__head"><div><h2 class="section__title">${icons.swap}Замена бренда</h2>
        <p class="section__sub">Похожие товары других брендов, которые дешевле в пересчёте на ту же фасовку. Сравнение — с самой низкой ценой этого товара (${money(p.best_price)})</p></div></div>
      <div class="grid">${d.substitutes.map((c) => cardHTML(c, { note: substituteNote(c.match) })).join('')}</div>
    </section>` : '';
  const an = d.analogues.length ? `
    <section class="section" id="pp-analogues">
      <div class="section__head"><div><h2 class="section__title">${d.available ? 'Похожие товары' : 'Аналоги, которые есть в продаже'}</h2>
        <p class="section__sub">${d.available ? `Подобраны по ${by}` : `Этого товара сейчас нет в продаже. Похожие товары подобраны по ${by}`}</p></div></div>
      <div class="grid">${d.analogues.map((c) => cardHTML(c, { note: analogueNote(c.match) })).join('')}</div>
    </section>` : '';
  box.innerHTML = d.available ? subs + an : an + subs;
  syncFavButtons(box);
  const hint = app.querySelector('#pp-analog-hint');
  if (hint && !d.available) {
    hint.innerHTML = d.analogues.length
      ? `<a class="notice notice--link" href="#pp-analogues">${icons.arrow}<span>Товара нет в продаже — посмотрите <b>${num(d.analogues.length)} ${plural(d.analogues.length, 'аналог', 'аналога', 'аналогов')}</b>, которые можно купить сейчас</span></a>`
      : `<div class="notice">${icons.info}<span>Товара нет в продаже, и похожих товаров в каталоге сейчас не нашлось. Добавьте его в избранное — сообщим, когда он снова появится.</span></div>`;
  }
}

function viewNotFound() {
  document.title = 'Страница не найдена — TomenBaga';
  app.innerHTML = `<div class="container page"><div class="empty"><div class="empty__title">Страница не найдена</div><p>Возможно, ссылка устарела.</p><a class="btn" href="/" data-link>На главную</a></div></div>`;
}

// Обновление статуса в шапке раз в минуту (реальные данные с сервера)
setInterval(() => { getMeta(true).catch(() => {}); }, 60000);
getMeta().catch(() => {});
renderBasketCount();
route();
