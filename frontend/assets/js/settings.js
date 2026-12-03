// Настройки сайта: тема оформления, удобство чтения, «Мои магазины» и вид каталога.
// Настройки хранятся в браузере (localStorage) и работают без аккаунта. У вошедшего пользователя
// «Мои магазины», «Только в наличии» и сортировка сохраняются ещё и в аккаунте (sync.js).
// Тема, крупный шрифт и «меньше анимации» применяются ещё до загрузки стилей — коротким
// скриптом в <head> index.html, который читает те же ключи: так страница не мигает.
import { esc, icons, auth, num } from './lib.js';

const THEME_KEY = 'cenomer.theme';
const PREFS_KEY = 'cenomer.prefs';

// Сортировки каталога (те же значения принимает /api/products)
export const SORT_LABELS = {
  relevance: 'Рекомендуемые', price_asc: 'Сначала дешёвые', price_desc: 'Сначала дорогие',
  discount: 'По размеру скидки', savings: 'По экономии', unit_price: 'По цене за кг / л', updated: 'Недавно изменились',
};
export const VIEWS = [['grid', 'Сетка'], ['list', 'Список']];

// stores: null — все магазины, иначе коды выбранных; sort — сортировка каталога по умолчанию
const DEFAULT_PREFS = { stores: null, inStock: false, sort: 'relevance', view: 'grid', fontLarge: false, lessMotion: false };

export function prefs() {
  let raw = null;
  try { raw = JSON.parse(localStorage.getItem(PREFS_KEY) || 'null'); } catch { /* приватный режим или повреждённая запись */ }
  const p = { ...DEFAULT_PREFS };
  if (raw && typeof raw === 'object') {
    if (Array.isArray(raw.stores) && raw.stores.length) p.stores = raw.stores.filter((c) => typeof c === 'string');
    p.inStock = raw.inStock === true;
    if (Object.keys(SORT_LABELS).includes(raw.sort)) p.sort = raw.sort;
    if (VIEWS.some(([k]) => k === raw.view)) p.view = raw.view;
    p.fontLarge = raw.fontLarge === true;
    p.lessMotion = raw.lessMotion === true;
  }
  return p;
}

export function setPrefs(patch) {
  const next = { ...prefs(), ...patch };
  try { localStorage.setItem(PREFS_KEY, JSON.stringify(next)); } catch { /* приватный режим: действует до перезагрузки */ }
  applyAccess(next);
  window.dispatchEvent(new CustomEvent('prefs-change', { detail: next }));
  return next;
}

// Крупный шрифт и «меньше анимации» — атрибутами на <html> (правила — в app.css)
export function applyAccess(p = prefs()) {
  const root = document.documentElement;
  if (p.fontLarge) root.dataset.font = 'large'; else delete root.dataset.font;
  if (p.lessMotion) root.dataset.motion = 'reduce'; else delete root.dataset.motion;
}

// Разделы сайта: продукты и техника. У магазина — kind, у категории — segment.
// «Мои магазины» выбираются в каждом разделе отдельно: scopeCodes вызывается для магазинов
// одного раздела (kindStores), и выбор среди продуктовых не скрывает технику, и наоборот.
export const KINDS = [['grocery', 'Продукты'], ['tech', 'Техника']];
export const kindOf = (s) => (s && s.kind) || 'grocery';
export const kindStores = (stores, kind) => (stores || []).filter((s) => kindOf(s) === kind);

// «Мои магазины»: коды выбранных магазинов или null, если выбраны все (или выбор устарел).
// stores — магазины одного раздела; если в разделе не отмечен ни один, ограничения нет.
export function scopeCodes(stores, p = prefs()) {
  if (!p.stores || !stores || !stores.length) return null;
  const known = stores.map((s) => s.code);
  const chosen = known.filter((c) => p.stores.includes(c));
  return chosen.length && chosen.length < known.length ? chosen : null;
}

// Параметр scope=… для API (пустая строка — без ограничения)
export function scopeParam(stores) {
  const codes = scopeCodes(stores);
  return codes ? `scope=${encodeURIComponent(codes.join(','))}` : '';
}
export const THEMES = [
  ['dark', 'Тёмная'],
  ['light', 'Светлая'],
  ['system', 'Как в системе'],
];
const META_COLOR = { dark: '#0a0a0c', light: '#f5f5f7' };
const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;

export function themePref() {
  let v = null;
  try { v = localStorage.getItem(THEME_KEY); } catch { /* приватный режим */ }
  return THEMES.some(([k]) => k === v) ? v : 'dark';
}

export function applyTheme(pref = themePref()) {
  const eff = pref === 'system' ? (mq && mq.matches ? 'light' : 'dark') : pref;
  document.documentElement.dataset.theme = eff;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', META_COLOR[eff]);
}

export function setTheme(pref) {
  try { localStorage.setItem(THEME_KEY, pref); } catch { /* приватный режим: тема действует до перезагрузки */ }
  applyTheme(pref);
  window.dispatchEvent(new CustomEvent('theme-change', { detail: pref }));
}

// «Как в системе»: следим за сменой темы телефона или компьютера; другая вкладка — за localStorage
if (mq) {
  const onSys = () => { if (themePref() === 'system') applyTheme('system'); };
  if (mq.addEventListener) mq.addEventListener('change', onSys); else if (mq.addListener) mq.addListener(onSys);
}
window.addEventListener('storage', (e) => {
  if (e.key === THEME_KEY) applyTheme();
  if (e.key === PREFS_KEY) { applyAccess(); window.dispatchEvent(new CustomEvent('prefs-change', { detail: prefs() })); }
});

// ------------------------------------------------------------------ блок «Оформление» (страница настроек и кабинет)
// moreLink — для кабинета: остальные настройки сайта живут на странице /settings
export function appearancePanelHTML({ moreLink = false } = {}) {
  const cur = themePref();
  return `
    <section class="card panel acc-panel" id="appearance">
      <h2 class="panel__title">Оформление</h2>
      <p class="muted">Тема своя на каждом устройстве и действует сразу, без перезагрузки.</p>
      <fieldset class="theme-pick">
        <legend class="sr-only">Тема оформления</legend>
        ${THEMES.map(([k, l]) => `
          <label class="theme-opt ${k === cur ? 'is-active' : ''}">
            <input type="radio" name="theme" value="${k}" ${k === cur ? 'checked' : ''}>
            <span class="theme-opt__prev theme-opt__prev--${k}" aria-hidden="true"><i></i><i></i><i></i></span>
            <span class="theme-opt__name">${esc(l)}<span class="theme-opt__check">${icons.check}</span></span>
          </label>`).join('')}
      </fieldset>
      <p class="faint theme-note">«Как в системе» — тема переключается вместе с настройкой телефона или компьютера.</p>
      ${moreLink ? '<p class="faint theme-note">Крупный шрифт, мои магазины и вид каталога — в <a href="/settings" data-link>настройках сайта</a>.</p>' : ''}
    </section>`;
}

export function bindAppearance(root) {
  const box = root.querySelector('#appearance');
  if (!box) return;
  const sync = () => {
    const cur = themePref();
    box.querySelectorAll('.theme-opt').forEach((l) => {
      const inp = l.querySelector('input');
      inp.checked = inp.value === cur;
      l.classList.toggle('is-active', inp.checked);
    });
  };
  box.addEventListener('change', (e) => {
    if (e.target.name === 'theme') { setTheme(e.target.value); sync(); }
  });
  window.addEventListener('theme-change', sync);
  return () => window.removeEventListener('theme-change', sync);
}

// ------------------------------------------------------------------ блоки «Удобство чтения», «Мои магазины», «Каталог»
function toggleRow(key, title, hint, checked) {
  return `
    <label class="toggle pref"><span class="pref__text"><b>${esc(title)}</b><small>${esc(hint)}</small></span>
      <input type="checkbox" data-pref="${key}" ${checked ? 'checked' : ''}></label>`;
}

// Где хранится блок настроек: только на этом устройстве или ещё и в аккаунте
function scopeNoteHTML(kind) {
  if (kind === 'device') return '<p class="pref-scope">Только на этом устройстве</p>';
  return auth.user
    ? '<p class="pref-scope is-synced">Сохраняется в аккаунте — одинаково на всех ваших устройствах</p>'
    : '<p class="pref-scope">В этом браузере. <button class="linklike" type="button" data-auth="login">Войдите</button>, чтобы было одинаково на телефоне и компьютере</p>';
}

function readingPanelHTML(p) {
  return `
    <section class="card panel acc-panel" id="reading">
      <h2 class="panel__title">Удобство чтения</h2>
      ${scopeNoteHTML('device')}
      <div class="pref-list">
        ${toggleRow('fontLarge', 'Крупный шрифт', 'Текст на всех страницах сайта примерно на 15% крупнее.', p.fontLarge)}
        ${toggleRow('lessMotion', 'Меньше анимации', 'Без плавных появлений, сдвигов и прокрутки. Если уменьшение движения включено в настройках телефона или компьютера, сайт учитывает его и без этого переключателя.', p.lessMotion)}
      </div>
    </section>`;
}

// Группы «Моих магазинов» по разделам (пустые разделы не показываются)
function storeGroups(stores) {
  return KINDS.map(([kind, title]) => ({ kind, title, stores: kindStores(stores, kind) })).filter((g) => g.stores.length);
}

function storesHint(stores, p) {
  const groups = storeGroups(stores);
  const parts = [];
  let warn = false;
  for (const g of groups) {
    const codes = scopeCodes(g.stores, p);
    const prefix = groups.length > 1 ? `${g.title}: ` : '';
    if (!codes) { parts.push(`${prefix}${groups.length > 1 ? 'все магазины' : 'Выбраны все магазины'}.`); continue; }
    const names = g.stores.filter((s) => codes.includes(s.code)).map((s) => s.name).join(', ');
    parts.push(`${prefix}${groups.length > 1 ? 'только' : 'Только'} ${names}.`);
    if (codes.length === 1) warn = true;
  }
  if (warn) parts.push('Где выбран один магазин, в разделе «Сравнение» сравнивать будет не с чем — для него нужно хотя бы два магазина.');
  return { text: parts.join(' '), warn };
}

function storesPanelHTML(stores, p) {
  const hint = storesHint(stores, p);
  const groups = storeGroups(stores);
  return `
    <section class="card panel acc-panel" id="stores">
      <h2 class="panel__title">Мои магазины</h2>
      <div data-scope-note>${scopeNoteHTML('account')}</div>
      <p class="muted">Каталог, сравнение, подборки на главной и корзина учитывают только отмеченные магазины: цены остальных скрываются, а товары, которые есть только в них, не показываются. На странице товара по-прежнему видны цены всех магазинов.${groups.length > 1 ? ' Магазины продуктов и техники выбираются отдельно.' : ''}</p>
      ${groups.map((g) => {
        const codes = scopeCodes(g.stores, p);
        return `
        <div class="pref-group">
          ${groups.length > 1 ? `<h3 class="filter__title">${esc(g.title)}</h3>` : ''}
          <div class="pref-stores">${g.stores.map((s) => `
            <label class="check"><input type="checkbox" data-pref="store" data-kind="${g.kind}" value="${esc(s.code)}" ${!codes || codes.includes(s.code) ? 'checked' : ''}>
              <span class="store-tag" style="color:inherit"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</span>
              <small class="faint num">${num(s.active_offers)}</small></label>`).join('')}</div>
        </div>`;
      }).join('')}
      <p class="pref-hint ${hint.warn ? 'is-warn' : 'faint'}" id="stores-hint" aria-live="polite">${esc(hint.text)}</p>
    </section>`;
}

function catalogPanelHTML(p) {
  return `
    <section class="card panel acc-panel" id="catalog-prefs">
      <h2 class="panel__title">Каталог</h2>
      <div data-scope-note>${scopeNoteHTML('account')}</div>
      <div class="pref-list">
        ${toggleRow('inStock', 'Только в наличии', 'Скрывать товары, которых сейчас нет в наличии ни в одном из ваших магазинов. В каталоге это можно временно выключить в фильтрах.', p.inStock)}
        <label class="pref pref--field"><span class="pref__text"><b>Сортировка по умолчанию</b>
          <small>Как упорядочен каталог, если не выбрать другую сортировку. Результаты поиска по-прежнему сначала показывают самые подходящие товары.</small></span>
          <select class="select" data-pref="sort">${Object.entries(SORT_LABELS).map(([k, l]) => `<option value="${k}" ${p.sort === k ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select></label>
        <div class="pref pref--field"><span class="pref__text"><b>Вид каталога</b><small>Сеткой — больше товаров на экране, списком — крупнее названия и цены. Свой на каждом устройстве.</small></span>
          <div class="seg seg--2" role="group" aria-label="Вид каталога">${VIEWS.map(([k, l]) => `
            <button type="button" data-view="${k}" class="${p.view === k ? 'is-active' : ''}" aria-pressed="${p.view === k}">${icons[k]}${esc(l)}</button>`).join('')}</div></div>
      </div>
    </section>`;
}

function bindPrefs(root, stores) {
  const sync = () => {
    const p = prefs();
    const codes = Object.fromEntries(KINDS.map(([kind]) => [kind, scopeCodes(kindStores(stores, kind), p)]));
    root.querySelectorAll('[data-pref]').forEach((el) => {
      const k = el.dataset.pref;
      if (k === 'store') { const c = codes[el.dataset.kind || 'grocery']; el.checked = !c || c.includes(el.value); }
      else if (k === 'sort') el.value = p.sort;
      else el.checked = !!p[k];
    });
    root.querySelectorAll('[data-view]').forEach((b) => {
      b.classList.toggle('is-active', b.dataset.view === p.view);
      b.setAttribute('aria-pressed', String(b.dataset.view === p.view));
    });
    const hintBox = root.querySelector('#stores-hint');
    if (hintBox) {
      const hint = storesHint(stores, p);
      hintBox.textContent = hint.text;
      hintBox.className = `pref-hint ${hint.warn ? 'is-warn' : 'faint'}`;
    }
  };
  root.addEventListener('change', (e) => {
    const el = e.target.closest('[data-pref]');
    if (!el) return;
    const k = el.dataset.pref;
    if (k === 'store') {
      const chosen = [...root.querySelectorAll('[data-pref="store"]:checked')].map((x) => x.value);
      const kind = el.dataset.kind || 'grocery';
      if (!root.querySelector(`[data-pref="store"][data-kind="${kind}"]:checked`)) {  // в каждом разделе хотя бы один магазин
        el.checked = true;
        const hintBox = root.querySelector('#stores-hint');
        if (hintBox) {
          hintBox.textContent = storeGroups(stores).length > 1 ? 'В каждом разделе нужен хотя бы один магазин.' : 'Нужен хотя бы один магазин.';
          hintBox.className = 'pref-hint is-warn';
        }
        return;
      }
      setPrefs({ stores: chosen.length === stores.length ? null : chosen });
    } else if (k === 'sort') {
      setPrefs({ sort: el.value });
    } else {
      setPrefs({ [k]: el.checked });
    }
    sync();
  });
  root.addEventListener('click', (e) => {
    const b = e.target.closest('[data-view]');
    if (!b) return;
    setPrefs({ view: b.dataset.view });
    sync();
  });
  window.addEventListener('prefs-change', sync);  // изменение в другой вкладке
  return () => window.removeEventListener('prefs-change', sync);
}

// ------------------------------------------------------------------ страница /settings (для всех, без входа)
function accountBlockHTML() {
  if (!auth.loaded) return '<p class="muted">Загрузка…</p>';
  return auth.user
    ? `<p class="muted">Вы вошли как <b class="settings-email">${esc(auth.user.email)}</b>. Выход из аккаунта и его удаление — в личном кабинете.</p>
       <div class="guest__actions"><a class="btn" href="/account/settings" data-link>${icons.user}Настройки аккаунта</a></div>`
    : `<p class="muted">Аккаунт не обязателен. С ним можно добавлять товары в избранное, получать уведомления о наличии и подборки «Для вас».</p>
       <div class="guest__actions">
         <button class="btn btn--primary" type="button" data-auth="register">Зарегистрироваться</button>
         <button class="btn" type="button" data-auth="login">Войти</button>
       </div>`;
}

export async function viewSettings(ctx) {
  document.title = 'Настройки — TomenBaga';
  let stores = [];
  try { stores = (await ctx.getMeta()).stores; } catch { /* список магазинов не загрузился — блок «Мои магазины» не показываем */ }
  const p = prefs();
  ctx.app.innerHTML = `
    <div class="page"><div class="container settings">
      <div class="results__head"><div><h1 class="results__title">Настройки</h1>
        <div class="results__count">Сохраняются сразу</div></div></div>
      ${appearancePanelHTML()}
      ${readingPanelHTML(p)}
      ${stores.length ? storesPanelHTML(stores, p) : ''}
      ${catalogPanelHTML(p)}
      <section class="card panel acc-panel">
        <h2 class="panel__title">Аккаунт</h2>
        <div id="settings-account">${accountBlockHTML()}</div>
      </section>
    </div></div>`;
  const off = bindAppearance(ctx.app);
  if (off) ctx.state.cleanup.push(off);
  ctx.state.cleanup.push(bindPrefs(ctx.app.querySelector('.settings'), stores));
  // переход по ссылке «Изменить» из каталога или корзины: /settings#stores
  if (location.hash) {
    const target = document.getElementById(location.hash.slice(1));
    if (target) target.scrollIntoView({ block: 'start' });
  }
  // вход или выход (в том числе в другой вкладке) — обновить блок «Аккаунт» и пометки «где хранится»
  const onAuth = () => {
    const box = document.getElementById('settings-account');
    if (box) box.innerHTML = accountBlockHTML();
    ctx.app.querySelectorAll('[data-scope-note]').forEach((el) => { el.innerHTML = scopeNoteHTML('account'); });
  };
  window.addEventListener('auth-change', onAuth);
  ctx.state.cleanup.push(() => window.removeEventListener('auth-change', onAuth));
}
