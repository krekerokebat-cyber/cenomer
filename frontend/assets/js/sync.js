// Корзина и часть настроек в аккаунте: одинаковые на компьютере, телефоне и в других браузерах.
// Без входа всё по-прежнему хранится только в этом браузере.
//
// Корзина. В браузере лежит её копия и «снимок» — какой корзина была в аккаунте при последней
// сверке. Разница между копией и снимком — правки этого устройства, ещё не отправленные на
// сервер; они уходят как «новое количество товара» (а не «+1»), поэтому повтор безопасен.
// Ответ сервера — общая корзина со всех устройств; неотправленные правки накладываются поверх.
//
// Настройки. В аккаунте — «Мои магазины», «Только в наличии» и сортировка. Тема, шрифт,
// анимация и вид каталога у каждого устройства свои (телефону и компьютеру удобно разное).
import { api, auth, getBasket, setBasket, loadAuth, BASKET_MAX } from './lib.js';
import { prefs, setPrefs } from './settings.js';

const OWNER_KEY = 'cenomer.basket.owner';     // id аккаунта, чью корзину отражает браузер; нет — корзина гостя
const SNAP_KEY = 'cenomer.basket.synced';     // корзина в аккаунте на момент последней сверки
const PREFS_DIRTY_KEY = 'cenomer.prefs.dirty'; // id аккаунта, если настройки изменены, но ещё не сохранены в нём
export const SYNCED_PREFS = ['stores', 'inStock', 'sort'];

const PULL_MIN_MS = 15000;    // при возврате на вкладку — не чаще
const PULL_EVERY_MS = 60000;  // пока вкладка открыта и видна
const PUSH_DELAY_MS = 300;    // несколько нажатий «+» подряд — один запрос
const RETRY_MS = 15000;

const ls = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* приватный режим */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* приватный режим */ } },
};

// ------------------------------------------------------------------ корзина: правки и их наложение
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function diff(from, to) {  // правки, превращающие корзину from в to
  const a = new Map(from.map((x) => [x.id, x.qty]));
  const b = new Map(to.map((x) => [x.id, x.qty]));
  const out = [];
  for (const [id, qty] of b) if (a.get(id) !== qty) out.push({ id, qty });
  for (const id of a.keys()) if (!b.has(id)) out.push({ id, qty: 0 });
  return out;
}

function applyChanges(base, changes) {
  const items = base.map((x) => ({ ...x }));
  for (const { id, qty } of changes) {
    const i = items.findIndex((x) => x.id === id);
    if (qty <= 0) { if (i >= 0) items.splice(i, 1); }
    else if (i >= 0) items[i].qty = qty;
    else if (items.length < BASKET_MAX) items.push({ id, qty });
  }
  return items;
}

function snapshot() {
  try {
    const raw = JSON.parse(ls.get(SNAP_KEY) || '[]');
    return Array.isArray(raw) ? raw.filter((x) => Number.isInteger(x.id) && Number.isInteger(x.qty)) : [];
  } catch { return []; }
}

const linkedId = () => ls.get(OWNER_KEY);
const linked = () => !!auth.user && linkedId() === String(auth.user.id);

// Запись в корзину браузера, пришедшая с сервера, — её не нужно отправлять обратно
let applyingRemote = false;
function setBasketRemote(items) {
  if (same(items, getBasket())) return;
  applyingRemote = true;
  try { setBasket(items); } finally { applyingRemote = false; }
}

// Корзина из аккаунта + неотправленные правки этого устройства. sent — правки из только что
// выполненного запроса: они уже учтены в ответе сервера (сервер мог и пропустить товар, которого
// больше нет), поэтому неотправленным считается только то, что изменилось после отправки.
function reconcile(server, sent = []) {
  const local = getBasket();
  const pending = diff(applyChanges(snapshot(), sent), local);
  const merged = applyChanges(server, pending);
  ls.set(SNAP_KEY, JSON.stringify(server));
  setBasketRemote(merged);
  if (pending.length) schedulePush(0);
}

// ------------------------------------------------------------------ очередь запросов (по одному)
let chain = Promise.resolve();
const enqueue = (job) => (chain = chain.then(job, job));

async function pushBasket() {
  if (!linked()) return;
  const changes = diff(snapshot(), getBasket());
  if (!changes.length) return;
  try {
    const res = await api('/api/me/basket', { method: 'POST', body: { changes } });
    if (linked()) reconcile(res.basket, changes);
  } catch (e) {
    if (e.status === 401) { loadAuth(); return; }  // сессия закончилась — сверка при ответе /auth/me
    retryLater();
  }
}

async function pushPrefs() {
  if (!auth.user || ls.get(PREFS_DIRTY_KEY) !== String(auth.user.id)) return;
  const sent = pickPrefs(prefs());
  try {
    const res = await api('/api/me/prefs', { method: 'PUT', body: sent });
    // если за время запроса настройки снова поменяли — отправим ещё раз
    if (same(pickPrefs(prefs()), sent)) {
      ls.del(PREFS_DIRTY_KEY);
      applyRemotePrefs(res.prefs);
    } else enqueue(pushPrefs);
  } catch (e) {
    if (e.status === 401) { loadAuth(); return; }
    retryLater();
  }
}

let retryTimer = null;
function retryLater() {
  if (retryTimer) return;
  retryTimer = setTimeout(() => { retryTimer = null; enqueue(pushBasket); enqueue(pushPrefs); }, RETRY_MS);
}

let pushTimer = null;
function schedulePush(delay = PUSH_DELAY_MS) {
  clearTimeout(pushTimer);
  pushTimer = setTimeout(() => { pushTimer = null; enqueue(pushBasket); }, delay);
}

// Дождаться отправки всех правок (перед выходом из аккаунта)
export async function flushSync() {
  if (pushTimer) { clearTimeout(pushTimer); pushTimer = null; }
  enqueue(pushBasket);
  enqueue(pushPrefs);
  await chain;
}

// Перед удалением аккаунта: корзина остаётся в этом браузере как корзина без аккаунта
export function keepBasketAsGuest() {
  ls.del(OWNER_KEY);
  ls.del(SNAP_KEY);
}

// ------------------------------------------------------------------ настройки
function pickPrefs(p) {
  return { stores: Array.isArray(p.stores) && p.stores.length ? p.stores : null, inStock: !!p.inStock, sort: p.sort };
}

let applyingPrefs = false;
function applyRemotePrefs(p) {
  if (!p || typeof p !== 'object') return;
  const next = pickPrefs({ ...prefs(), ...p });
  if (same(next, pickPrefs(prefs()))) return;
  applyingPrefs = true;
  try { setPrefs(next); } finally { applyingPrefs = false; }
}

window.addEventListener('prefs-change', () => {
  if (applyingPrefs || !auth.user) return;
  ls.set(PREFS_DIRTY_KEY, String(auth.user.id));
  enqueue(pushPrefs);
});

// ------------------------------------------------------------------ ответ сервера о входе
window.addEventListener('auth-data', (e) => {
  const res = e.detail || {};
  const uid = res.user ? String(res.user.id) : null;
  const owner = linkedId();

  if (!uid) {
    // Вышли из аккаунта (или сессия закончилась). Корзина сохранена в аккаунте, а в браузере
    // её копия больше не нужна — на общем компьютере её не увидит следующий человек.
    // Неотправленные правки не теряем: такая корзина остаётся как корзина без аккаунта.
    if (owner) {
      const pending = diff(snapshot(), getBasket()).length > 0;
      keepBasketAsGuest();
      if (!pending) setBasketRemote([]);
    }
    return;
  }

  // корзина
  const server = Array.isArray(res.basket) ? res.basket : [];
  if (owner === uid) {
    reconcile(server);
  } else {
    // Первый вход в этом браузере: корзина, собранная без аккаунта, добавляется к корзине
    // в аккаунте (у одинаковых товаров — большее количество). Копию чужого аккаунта не переносим.
    const guest = owner ? [] : getBasket();
    ls.set(OWNER_KEY, uid);
    ls.set(SNAP_KEY, JSON.stringify(server));
    const have = new Map(server.map((x) => [x.id, x.qty]));
    const add = guest.filter((x) => !have.has(x.id) || have.get(x.id) < x.qty).map((x) => ({ id: x.id, qty: x.qty }));
    setBasketRemote(applyChanges(server, add));
    if (add.length) schedulePush(0);
  }

  // настройки: неотправленные изменения этого устройства важнее; в аккаунте их ещё нет — сохраняем туда
  if (ls.get(PREFS_DIRTY_KEY) === uid || !res.prefs) {
    ls.set(PREFS_DIRTY_KEY, uid);
    enqueue(pushPrefs);
  } else {
    if (ls.get(PREFS_DIRTY_KEY)) ls.del(PREFS_DIRTY_KEY);  // правки другого аккаунта
    applyRemotePrefs(res.prefs);
  }
});

window.addEventListener('basket-change', () => {
  if (!applyingRemote && linked()) schedulePush();
});

// ------------------------------------------------------------------ свежие данные с других устройств
// Корзина, избранное, уведомления и настройки обновляются, когда вкладка снова становится
// видимой (вернулись с другого устройства) и раз в минуту, пока она открыта.
let lastPull = Date.now();
function pull(force = false) {
  if (!auth.user || document.hidden) return;
  if (!force && Date.now() - lastPull < PULL_MIN_MS) return;
  lastPull = Date.now();
  loadAuth();
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { if (pushTimer) flushSync(); return; }  // уходим со вкладки — отправить правки сразу
  pull();
});
window.addEventListener('focus', () => pull());
setInterval(() => pull(true), PULL_EVERY_MS);
