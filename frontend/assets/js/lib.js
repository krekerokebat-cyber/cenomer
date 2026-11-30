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
};
