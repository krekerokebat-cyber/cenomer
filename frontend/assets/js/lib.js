// Общие утилиты: API, форматирование, экранирование.
export const TZ = 'Asia/Almaty';

export async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, headers: { Accept: 'application/json' }, credentials: 'same-origin' };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  if (method !== 'GET') opts.headers['X-Requested-With'] = 'pricekz';
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    const err = new Error('Нет соединения с сервером');
    err.status = 0;
    throw err;
  }
  let data = null;
  try { data = await res.json(); } catch { /* пустой ответ */ }
  if (!res.ok) {
    let msg = `Ошибка ${res.status}`;
    if (data && data.detail) {
      msg = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join('; ') : String(data.detail);
    }
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

const escMap = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const esc = (s) => (s == null ? '' : String(s).replace(/[&<>"']/g, (c) => escMap[c]));

const nf0 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });
const nf2 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
export const num = (v) => (v == null ? '—' : (Math.abs(v - Math.round(v)) < 0.005 ? nf0 : nf2).format(v));
export const money = (v) => (v == null ? '—' : `${num(v)} ₸`);
export const pct = (v) => (v == null ? '' : `${num(Math.round(v))}%`);
export const unitPrice = (v, unit) => (v == null || !unit ? '' : `${num(Math.round(v))} ₸/${unit}`);

const dtf = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const df = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, day: 'numeric', month: 'short' });
const dfy = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, day: 'numeric', month: 'short', year: 'numeric' });
const tf = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, hour: '2-digit', minute: '2-digit' });

export const parseISO = (s) => (s ? new Date(s.length === 10 ? `${s}T00:00:00+05:00` : s) : null);
export const dateTime = (s) => (s ? dtf.format(parseISO(s)).replace(' г.', '') : '—');
export const dateShort = (s) => (s ? df.format(parseISO(s)).replace('.', '') : '—');
export const dateYear = (s) => (s ? dfy.format(parseISO(s)).replace(' г.', '') : '—');
export const timeOnly = (d) => tf.format(d);
export const fmtDate = (d) => df.format(d).replace('.', '');

export function plural(n, one, few, many) {
  const a = Math.abs(n) % 100;
  const b = a % 10;
  if (a > 10 && a < 20) return many;
  if (b > 1 && b < 5) return few;
  if (b === 1) return one;
  return many;
}

export function relTime(s) {
  if (!s) return 'нет данных';
  const diff = (Date.now() - parseISO(s).getTime()) / 1000;
  if (diff < 60) return 'только что';
  if (diff < 3600) { const m = Math.floor(diff / 60); return `${m} ${plural(m, 'минуту', 'минуты', 'минут')} назад`; }
  if (diff < 86400) { const h = Math.floor(diff / 3600); return `${h} ${plural(h, 'час', 'часа', 'часов')} назад`; }
  return dateTime(s);
}

// ------------------------------------------------------------------ корзина
// Хранится в браузере; у вошедшего пользователя она ещё и копия корзины в аккаунте —
// сверкой с сервером занимается sync.js.
const BASKET_KEY = 'cenomer.basket.v1';
export const BASKET_MAX = 100;

export function getBasket() {
  try {
    const raw = JSON.parse(localStorage.getItem(BASKET_KEY) || '[]');
    return Array.isArray(raw)
      ? raw.filter((x) => Number.isInteger(x.id) && x.id > 0).map((x) => ({ id: x.id, qty: Math.min(99, Math.max(1, x.qty | 0 || 1)) }))
      : [];
  } catch { return []; }
}

export function setBasket(items) {
  try { localStorage.setItem(BASKET_KEY, JSON.stringify(items.slice(0, BASKET_MAX))); } catch { /* приватный режим */ }
  window.dispatchEvent(new CustomEvent('basket-change'));
}

export function basketQty(id) {
  const it = getBasket().find((x) => x.id === id);
  return it ? it.qty : 0;
}

export function setBasketQty(id, qty) {
  const items = getBasket();
  const i = items.findIndex((x) => x.id === id);
  let added = false;
  if (qty <= 0) { if (i >= 0) items.splice(i, 1); }
  else if (i >= 0) items[i].qty = Math.min(99, qty);
  else if (items.length < BASKET_MAX) { items.push({ id, qty: Math.min(99, qty) }); added = true; }
  setBasket(items);
  if (added) track('basket_add', { product_id: id });
}

export const basketCount = () => getBasket().length;

// ------------------------------------------------------------------ аккаунт (необязательный)
// Состояние входа: пользователь, id товаров в избранном, число непрочитанных уведомлений.
export const auth = { user: null, favorites: new Set(), unread: 0, loaded: false };

// fresh — ответ сервера (вход, выход, /api/auth/me). false — сервер недоступен: тогда корзину
// и настройки в браузере не трогаем, иначе сбой сети выглядел бы как выход из аккаунта.
export function applyAuth(res, { fresh = true } = {}) {
  auth.user = (res && res.user) || null;
  auth.favorites = new Set((res && res.favorites) || []);
  auth.unread = (res && res.unread) || 0;
  auth.loaded = true;
  if (fresh) window.dispatchEvent(new CustomEvent('auth-data', { detail: res && res.user ? res : { user: null } }));
  window.dispatchEvent(new CustomEvent('auth-change'));
  // события, случившиеся до ответа /api/auth/me (например, просмотр товара при открытии страницы)
  trackQueue.splice(0).forEach(([k, d]) => track(k, d));
}

export async function loadAuth() {
  try { applyAuth(await api('/api/auth/me')); } catch { if (!auth.loaded) applyAuth(null, { fresh: false }); }
}

// Заходы, просмотры, переходы в магазины, поиски и добавления в корзину. У вошедших — журнал аккаунта
// (подборки «Для вас»), у гостей — анонимная статистика для админ-панели: случайный номер браузера
// в cookie, без почты и IP. Если браузер просит не отслеживать, у гостя ничего не отправляется.
const trackQueue = [];
const noTrack = () => navigator.globalPrivacyControl === true || navigator.doNotTrack === '1';
export function track(kind, data = {}) {
  if (!auth.loaded) { if (trackQueue.length < 20) trackQueue.push([kind, data]); return; }
  if (!auth.user && noTrack()) return;
  fetch('/api/events', {
    method: 'POST', keepalive: true, credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pricekz' },
    body: JSON.stringify({ kind, ...data }),
  }).catch(() => {});
}

// ------------------------------------------------------------------ подсказки при наведении
// Элементы с data-tip показывают подсказку при наведении и фокусе; значение всегда продублировано
// в тексте рядом или в таблице, подсказка только добавляет подробности.
export function attachTips(root) {
  let tip = document.getElementById('ui-tip');
  if (!tip) {
    tip = document.createElement('div');
    tip.id = 'ui-tip';
    tip.className = 'chart-tip ui-tip';
    tip.setAttribute('role', 'tooltip');
    document.body.appendChild(tip);
  }
  const show = (el, x, y) => {
    tip.textContent = '';
    el.dataset.tip.split('\n').forEach((line, i) => {
      const row = document.createElement('div');
      row.className = i === 0 ? 'chart-tip__row ui-tip__head' : 'chart-tip__row';
      row.textContent = line;
      tip.appendChild(row);
    });
    tip.classList.add('is-visible');
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    let left = x + 14;
    if (left + w > window.innerWidth - 8) left = x - w - 14;
    tip.style.left = `${Math.max(8, left)}px`;
    tip.style.top = `${Math.max(8, y - h - 10)}px`;
  };
  const hide = () => tip.classList.remove('is-visible');
  root.querySelectorAll('[data-tip]').forEach((el) => {
    el.addEventListener('pointermove', (e) => show(el, e.clientX, e.clientY));
    el.addEventListener('pointerleave', hide);
    el.addEventListener('focus', () => { const r = el.getBoundingClientRect(); show(el, r.left + r.width / 2, r.top); });
    el.addEventListener('blur', hide);
  });
  return hide;
}

export function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

export const icons = {
  search: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="9" cy="9" r="6"/><path d="m13.5 13.5 3.5 3.5" stroke-linecap="round"/></svg>',
  arrow: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 8h10M9 4l4 4-4 4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  ext: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M9 3h4v4M13 3 7 9M11 9.5V13H3V5h3.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  close: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="m4 4 8 8M12 4l-8 8" stroke-linecap="round"/></svg>',
  pin: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M8 14s5-4.2 5-8A5 5 0 0 0 3 6c0 3.8 5 8 5 8Z"/><circle cx="8" cy="6" r="1.8"/></svg>',
  tag: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 10.2V4a1 1 0 0 1 1-1h6.2l7 7-7.2 7.2-7-7Z" stroke-linejoin="round"/><circle cx="7" cy="7" r="1.3" fill="currentColor"/></svg>',
  info: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6.2"/><path d="M8 7.2v3.6M8 5.1v.1" stroke-linecap="round"/></svg>',
  filter: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M2.5 4h11M4.5 8h7M6.5 12h3" stroke-linecap="round"/></svg>',
  scale: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M10 3v14M5 17h10M4 7h12M4 7l-2 5h4L4 7Zm12 0-2 5h4l-2-5Z" stroke-linejoin="round" stroke-linecap="round"/></svg>',
  logo: '<svg viewBox="0 0 16 16" fill="none" stroke="#fff" stroke-width="2"><path d="M2.5 11.5 6 7.5l3 2.5 4.5-6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  cart: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M2.5 3.5h2l1.6 9h9.4l1.5-6.5H5.4" stroke-linecap="round" stroke-linejoin="round"/><circle cx="7.5" cy="16" r="1.2" fill="currentColor"/><circle cx="14.5" cy="16" r="1.2" fill="currentColor"/></svg>',
  plus: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M8 3v10M3 8h10" stroke-linecap="round"/></svg>',
  minus: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 8h10" stroke-linecap="round"/></svg>',
  check: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m3.5 8.5 3 3 6-7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  warn: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M8 2.5 14 13H2L8 2.5Z" stroke-linejoin="round"/><path d="M8 6.5v3M8 11.2v.1" stroke-linecap="round"/></svg>',
  cross: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="8" cy="8" r="6.2"/><path d="m5.8 5.8 4.4 4.4M10.2 5.8l-4.4 4.4" stroke-linecap="round"/></svg>',
  question: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6.2"/><path d="M6.4 6.3a1.7 1.7 0 1 1 2.3 1.6c-.5.2-.7.6-.7 1.1v.3M8 11.2v.1" stroke-linecap="round"/></svg>',
  heart: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M8 13.5S2.5 10.2 2.5 6.2A2.9 2.9 0 0 1 8 4.8a2.9 2.9 0 0 1 5.5 1.4c0 4-5.5 7.3-5.5 7.3Z" stroke-linejoin="round"/></svg>',
  heartFill: '<svg viewBox="0 0 16 16" fill="currentColor" stroke="currentColor" stroke-width="1.6"><path d="M8 13.5S2.5 10.2 2.5 6.2A2.9 2.9 0 0 1 8 4.8a2.9 2.9 0 0 1 5.5 1.4c0 4-5.5 7.3-5.5 7.3Z" stroke-linejoin="round"/></svg>',
  bell: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 11.5V7.2a4 4 0 0 1 8 0v4.3l1.2 1.2H2.8L4 11.5ZM6.6 14a1.5 1.5 0 0 0 2.8 0" stroke-linejoin="round" stroke-linecap="round"/></svg>',
  user: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="5.6" r="2.7"/><path d="M2.8 14c.6-2.6 2.7-4.2 5.2-4.2s4.6 1.6 5.2 4.2" stroke-linecap="round"/></svg>',
  swap: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 5h9.5M10 2.5 12.5 5 10 7.5M13 11H3.5M6 8.5 3.5 11 6 13.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  // нижнее меню на телефоне и настройки
  grid: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="3" width="5.5" height="5.5" rx="1.4"/><rect x="11.5" y="3" width="5.5" height="5.5" rx="1.4"/><rect x="3" y="11.5" width="5.5" height="5.5" rx="1.4"/><rect x="11.5" y="11.5" width="5.5" height="5.5" rx="1.4"/></svg>',
  list: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="3" y="3.5" width="4.5" height="4.5" rx="1.2"/><rect x="3" y="12" width="4.5" height="4.5" rx="1.2"/><path d="M10.5 5h6.5M10.5 7h4M10.5 13.5h6.5M10.5 15.5h4" stroke-linecap="round"/></svg>',
  percent: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><path d="m5 15 10-10" stroke-linecap="round"/><circle cx="6" cy="6" r="2.1"/><circle cx="14" cy="14" r="2.1"/></svg>',
  // разделы сайта: «Продукты» (яблоко) и «Техника» (смартфон)
  food: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="M10 6.2c-1.3-1-3.6-1.3-5 .1-1.8 1.8-1.4 5.4.4 8.2 1.1 1.7 2.4 2.6 3.4 2.2.5-.2.8-.3 1.2-.3s.7.1 1.2.3c1 .4 2.3-.5 3.4-2.2 1.8-2.8 2.2-6.4.4-8.2-1.4-1.4-3.7-1.1-5-.1Z"/><path d="M10 6.2c0-1.6.6-2.9 2-3.7" stroke-linecap="round"/></svg>',
  device: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="5.5" y="2.5" width="9" height="15" rx="2"/><path d="M9 14.5h2" stroke-linecap="round"/></svg>',
  more: '<svg viewBox="0 0 20 20" fill="currentColor"><circle cx="4.5" cy="10" r="1.7"/><circle cx="10" cy="10" r="1.7"/><circle cx="15.5" cy="10" r="1.7"/></svg>',
  archive: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="2.5" y="3.5" width="15" height="4" rx="1"/><path d="M4 7.5v8a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-8M8 11h4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  chart: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 16.5h14M5.5 13V9.5M10 13V5M14.5 13V8" stroke-linecap="round"/></svg>',
  // шестерёнка: на телефоне её узнают сразу (значок «ползунки» путали с фильтрами)
  settings: '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M15.7 8.2L17.9 8.6L17.9 11.4L15.7 11.8L15.3 12.8L16.5 14.6L14.6 16.5L12.8 15.3L11.8 15.7L11.4 17.9L8.6 17.9L8.2 15.7L7.2 15.3L5.4 16.5L3.5 14.6L4.7 12.8L4.3 11.8L2.1 11.4L2.1 8.6L4.3 8.2L4.7 7.2L3.5 5.4L5.4 3.5L7.2 4.7L8.2 4.3L8.6 2.1L11.4 2.1L11.8 4.3L12.8 4.7L14.6 3.5L16.5 5.4L15.3 7.2Z"/><circle cx="10" cy="10" r="2.5"/></svg>',
};

// ------------------------------------------------------------------ проверка скидки: тексты
const PROMO_ONLY = { magnum: 'Magnum', astore: 'A-Store' };

export function discountCheckInfo(check, storeCode) {
  if (!check) return null;
  const s = check.status;
  const ref = money(check.reference_price);
  const days = check.observed_days != null && check.observed_days < check.window_days
    ? ` (наблюдали ${num(check.observed_days)} ${plural(Math.round(check.observed_days), 'день', 'дня', 'дней')} до акции)` : '';
  if (s === 'real') {
    return { cls: 'ok', icon: icons.check, badge: 'скидка проверена', title: 'Скидка настоящая',
      text: `За ${check.window_days} дней до акции товар не продавался дешевле ${ref}${days}. Сейчас цена ниже на ${pct(check.real_pct)}.` };
  }
  if (s === 'inflated') {
    return { cls: 'warn', icon: icons.warn, badge: 'скидка завышена', title: 'Скидка меньше заявленной',
      text: `За ${check.window_days} дней до акции товар продавался и за ${ref}${days}, поэтому реальное снижение — ${pct(check.real_pct)}, а не ${pct(check.claimed_pct)}, как на ярлыке.` };
  }
  if (s === 'no_drop') {
    const higher = check.real_pct < 0;
    return { cls: 'err', icon: icons.cross, badge: higher ? 'дороже, чем до акции' : 'цена не снизилась',
      title: higher ? 'Цена выше, чем до акции' : 'Цена не снизилась',
      text: `За ${check.window_days} дней до акции товар уже продавался за ${ref}${days} — ${higher ? 'дешевле' : 'не дороже'}, чем сейчас со «скидкой» ${pct(check.claimed_pct)}.` };
  }
  const promoOnly = PROMO_ONLY[storeCode];
  const why = check.reason === 'short'
    ? 'до начала акции товар наблюдали меньше суток.'
    : promoOnly
      ? `${promoOnly} публикует только акционные товары, поэтому цену до акции увидеть нельзя.`
      : 'товар появился в каталоге уже со скидкой, цену до акции мы не видели.';
  return { cls: 'muted', icon: icons.question, badge: null, title: 'Скидку пока не проверить', text: `Не с чем сравнить: ${why}` };
}
