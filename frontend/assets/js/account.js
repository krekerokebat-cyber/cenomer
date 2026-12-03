// Аккаунт посетителя (необязательный): вход и регистрация, избранное, личный кабинет
// (избранное, подборки, личный индекс цен, уведомления, настройки).
import {
  api, esc, money, num, dateShort, dateTime, dateYear, plural, icons, auth, applyAuth, loadAuth,
  getBasket, setBasket,
} from './lib.js';
import { renderLineChart } from './linechart.js';
import { appearancePanelHTML, bindAppearance } from './settings.js';
import { flushSync, keepBasketAsGuest } from './sync.js';

const TABS = [
  ['favorites', 'Избранное'],
  ['for-you', 'Для вас'],
  ['index', 'Мой индекс цен'],
  ['notifications', 'Уведомления'],
  ['settings', 'Настройки'],
];

// ------------------------------------------------------------------ всплывающее сообщение
export function toast(text, kind = '') {
  let box = document.getElementById('toasts');
  if (!box) {
    box = document.createElement('div');
    box.id = 'toasts';
    box.className = 'toasts';
    box.setAttribute('role', 'status');
    box.setAttribute('aria-live', 'polite');
    document.body.appendChild(box);
  }
  const t = document.createElement('div');
  t.className = `toast ${kind ? 'toast--' + kind : ''}`;
  t.textContent = text;
  box.appendChild(t);
  setTimeout(() => { t.classList.add('is-out'); setTimeout(() => t.remove(), 300); }, 2600);
}

// ------------------------------------------------------------------ шапка: вход / уведомления / кабинет
export function renderHeaderAccount() {
  const box = document.getElementById('header-account');
  if (!box) return;
  // «Настройки» доступны всем — значком в шапке на любой ширине (на телефоне ещё и в меню «Ещё»)
  const onSettings = location.pathname === '/settings';
  const gear = `<a class="hacc__icon hacc__settings ${onSettings ? 'is-active' : ''}" href="/settings" data-link data-nav="settings"
      title="Настройки" aria-label="Настройки" ${onSettings ? 'aria-current="page"' : ''}>${icons.settings}</a>`;
  if (!auth.loaded) { box.innerHTML = gear; return; }
  if (!auth.user) {
    box.innerHTML = `${gear}<button class="btn btn--sm hacc__login" type="button" data-auth="login">${icons.user}<span>Войти</span></button>`;
    return;
  }
  const n = auth.unread;
  const letter = (auth.user.email || '?')[0].toUpperCase();
  box.innerHTML = `${gear}
    <a class="hacc__icon" href="/account/notifications" data-link title="Уведомления"
       aria-label="Уведомления${n ? `, новых: ${n}` : ''}">${icons.bell}${n ? `<span class="hacc__badge num">${n > 99 ? '99+' : n}</span>` : ''}</a>
    <a class="hacc__avatar" href="/account" data-link title="Личный кабинет — ${esc(auth.user.email)}"
       aria-label="Личный кабинет">${esc(letter)}</a>`;
}

// ------------------------------------------------------------------ окно входа и регистрации
let modal = null;

export function closeAuth() {
  if (!modal) return;
  const { wrap, restore, onKey } = modal;
  document.removeEventListener('keydown', onKey, true);
  wrap.remove();
  document.body.classList.remove('has-modal');
  modal = null;
  if (restore && restore.isConnected) restore.focus();
}

export function openAuth({ mode = 'login', reason = '', then = null } = {}) {
  closeAuth();
  const wrap = document.createElement('div');
  wrap.className = 'modal';
  wrap.innerHTML = `
    <div class="modal__backdrop" data-close></div>
    <div class="modal__box" role="dialog" aria-modal="true" aria-labelledby="auth-title">
      <button class="modal__close btn btn--ghost btn--sm" type="button" data-close aria-label="Закрыть">${icons.close}</button>
      <h2 class="modal__title" id="auth-title"></h2>
      ${reason ? `<p class="modal__reason">${esc(reason)}</p>` : ''}
      <div class="tabs auth-tabs" role="tablist" aria-label="Вход или регистрация">
        <button type="button" role="tab" data-mode="login">Вход</button>
        <button type="button" role="tab" data-mode="register">Регистрация</button>
      </div>
      <form class="form" novalidate>
        <label class="field"><span class="field__label">Электронная почта</span>
          <input class="input" type="email" name="email" autocomplete="email" inputmode="email" maxlength="254" required></label>
        <label class="field"><span class="field__label">Пароль</span>
          <input class="input" type="password" name="password" maxlength="200" required></label>
        <p class="field__hint" data-hint></p>
        <div class="form__error" role="alert" hidden></div>
        <button class="btn btn--primary btn--lg form__submit" type="submit"></button>
      </form>
      <p class="modal__note">Регистрация необязательна: каталог, сравнение цен и корзина работают без неё.
        Аккаунт нужен для избранного, уведомлений о появлении товара, личных подборок и чтобы корзина
        и настройки были одинаковыми на телефоне и компьютере. Храним адрес почты, избранное, корзину,
        настройки и ваши действия на сайте (просмотренные товары, переходы в магазины, поисковые запросы) —
        действия только для подборок. Удалить аккаунт со всеми данными можно в настройках кабинета.</p>
    </div>`;
  document.body.appendChild(wrap);
  document.body.classList.add('has-modal');
  const box = wrap.querySelector('.modal__box');
  const form = wrap.querySelector('form');
  const email = form.elements.email;
  const password = form.elements.password;
  const err = form.querySelector('.form__error');
  const hint = form.querySelector('[data-hint]');
  const submit = form.querySelector('.form__submit');

  const setMode = (m) => {
    mode = m;
    wrap.querySelector('#auth-title').textContent = m === 'login' ? 'Вход в аккаунт' : 'Регистрация';
    wrap.querySelectorAll('[data-mode]').forEach((b) => {
      const on = b.dataset.mode === m;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    password.autocomplete = m === 'login' ? 'current-password' : 'new-password';
    hint.textContent = m === 'login'
      ? 'Восстановить забытый пароль по почте пока нельзя: сайт не отправляет писем.'
      : 'Пароль — не короче 8 символов.';
    submit.textContent = m === 'login' ? 'Войти' : 'Зарегистрироваться';
    err.hidden = true;
  };
  setMode(mode);

  wrap.querySelectorAll('[data-mode]').forEach((b) => b.addEventListener('click', () => setMode(b.dataset.mode)));
  wrap.querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', closeAuth));

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const em = email.value.trim();
    const pw = password.value;
    const showErr = (msg) => { err.textContent = msg; err.hidden = false; };
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(em)) { showErr('Проверьте адрес электронной почты'); email.focus(); return; }
    if (mode === 'register' && pw.length < 8) { showErr('Пароль должен быть не короче 8 символов'); password.focus(); return; }
    if (!pw) { showErr('Введите пароль'); password.focus(); return; }
    submit.disabled = true;
    err.hidden = true;
    try {
      const res = await api(`/api/auth/${mode}`, { method: 'POST', body: { email: em, password: pw } });
      closeAuth();
      applyAuth(res);
      toast(mode === 'login' ? 'Вы вошли в аккаунт' : 'Аккаунт создан');
      if (then) then();
    } catch (ex) {
      submit.disabled = false;
      showErr(ex.message);
    }
  });

  const onKey = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); closeAuth(); return; }
    if (e.key !== 'Tab') return;
    const f = [...box.querySelectorAll('button, input, a[href]')].filter((x) => !x.disabled && x.offsetParent !== null);
    if (!f.length) return;
    const first = f[0];
    const last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  document.addEventListener('keydown', onKey, true);
  modal = { wrap, restore: document.activeElement, onKey };
  email.focus();
}

// ------------------------------------------------------------------ избранное
const FAV_REASON = 'Войдите или зарегистрируйтесь, чтобы добавлять товары в избранное: покажем, как меняется их цена, и сообщим, когда товар снова появится в продаже.';

export function syncFavButtons(root = document) {
  root.querySelectorAll('[data-fav]').forEach((b) => {
    const on = auth.favorites.has(Number(b.dataset.fav));
    b.classList.toggle('is-in', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    const label = on ? 'В избранном — убрать' : 'Добавить в избранное';
    b.setAttribute('aria-label', label);
    b.title = label;
    b.innerHTML = (on ? icons.heartFill : icons.heart) + ('favText' in b.dataset ? `<span>${on ? 'В избранном' : 'В избранное'}</span>` : '');
  });
}

const pending = new Set();

export async function toggleFavorite(id) {
  if (!auth.user) {
    openAuth({ mode: 'register', reason: FAV_REASON, then: () => { if (!auth.favorites.has(id)) toggleFavorite(id); } });
    return;
  }
  if (pending.has(id)) return;
  pending.add(id);
  const on = auth.favorites.has(id);
  if (on) auth.favorites.delete(id); else auth.favorites.add(id);
  syncFavButtons();
  try {
    const res = await api(`/api/me/favorites/${id}`, { method: on ? 'DELETE' : 'PUT' });
    auth.favorites = new Set(res.favorites);
    toast(on ? 'Убрано из избранного' : 'Добавлено в избранное');
  } catch (e) {
    if (on) auth.favorites.add(id); else auth.favorites.delete(id);
    if (e.status === 401) {
      applyAuth(null);
      openAuth({ mode: 'login', reason: 'Сессия закончилась — войдите снова.' });
    } else {
      toast(e.message, 'err');
    }
  } finally {
    pending.delete(id);
    syncFavButtons();
    window.dispatchEvent(new CustomEvent('favorites-change'));
  }
}

document.addEventListener('click', (e) => {
  const fav = e.target.closest('[data-fav]');
  if (fav) {
    e.preventDefault();
    toggleFavorite(Number(fav.dataset.fav));
    return;
  }
  const a = e.target.closest('[data-auth]');
  if (a) {
    e.preventDefault();
    openAuth({ mode: a.dataset.auth === 'register' ? 'register' : 'login' });
  }
});

// ------------------------------------------------------------------ личный кабинет
const skeletons = (n) => Array.from({ length: n }, () => '<div class="skeleton skel-card"></div>').join('');
const signed = (v, digits = 1) => (v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${num(Math.abs(Number(v.toFixed(digits))))}%`);
const chgCls = (v) => (v == null || Math.abs(v) < 0.05 ? '' : v < 0 ? 'is-down' : 'is-up');

function guestPage(ctx) {
  document.title = 'Личный кабинет — TomenBaga';
  ctx.app.innerHTML = `
    <div class="page"><div class="container">
      <section class="guest card">
        <div class="guest__icon">${icons.user}</div>
        <h1 class="results__title">Личный кабинет</h1>
        <p class="muted">Регистрация необязательна — всё остальное на сайте работает без неё. С аккаунтом можно:</p>
        <ul class="guest__list">
          <li>${icons.heart}<span><b>Добавлять товары в избранное</b> и видеть, как изменилась цена с момента добавления</span></li>
          <li>${icons.bell}<span><b>Получать уведомление</b>, когда товар из избранного снова появится в каталоге магазина</span></li>
          <li>${icons.tag}<span><b>Смотреть личные подборки</b>: скидки на избранное и более дешёвые бренды</span></li>
          <li>${icons.scale}<span><b>Следить за личным индексом цен</b> — насколько подорожал или подешевел ваш набор продуктов</span></li>
        </ul>
        <div class="guest__actions">
          <button class="btn btn--primary btn--lg" type="button" data-auth="register">Зарегистрироваться</button>
          <button class="btn btn--lg" type="button" data-auth="login">Войти</button>
        </div>
      </section>
    </div></div>`;
}

export async function viewAccount(ctx, tab) {
  if (!auth.loaded) await loadAuth();
  if (!auth.user) return guestPage(ctx);
  if (!TABS.some(([k]) => k === tab)) tab = 'favorites';
  const label = TABS.find(([k]) => k === tab)[1];
  document.title = `${label} — личный кабинет — TomenBaga`;
  ctx.app.innerHTML = `
    <div class="page"><div class="container account">
      <div class="results__head">
        <div><h1 class="results__title">Личный кабинет</h1><div class="results__count">${esc(auth.user.email)}</div></div>
      </div>
      <nav class="acc-tabs" aria-label="Разделы кабинета" id="acc-tabs"></nav>
      <div id="acc-body"></div>
    </div></div>`;
  const nav = ctx.app.querySelector('#acc-tabs');
  const renderTabs = () => {
    nav.innerHTML = TABS.map(([k, l]) => {
      let extra = '';
      if (k === 'favorites' && auth.favorites.size) extra = ` <small class="num">${auth.favorites.size}</small>`;
      if (k === 'notifications' && auth.unread) extra = ` <span class="nav__count num">${auth.unread}</span>`;
      return `<a href="/account${k === 'favorites' ? '' : '/' + k}" data-link class="${k === tab ? 'is-active' : ''}" ${k === tab ? 'aria-current="page"' : ''}>${l}${extra}</a>`;
    }).join('');
  };
  renderTabs();
  window.addEventListener('favorites-change', renderTabs);
  window.addEventListener('auth-change', renderTabs);
  ctx.state.cleanup.push(() => {
    window.removeEventListener('favorites-change', renderTabs);
    window.removeEventListener('auth-change', renderTabs);
  });
  const body = ctx.app.querySelector('#acc-body');
  const views = { favorites: tabFavorites, 'for-you': tabForYou, index: tabIndex, notifications: tabNotifications, settings: tabSettings };
  await views[tab](ctx, body);
}

// --- Избранное
function favNote(f) {
  const bits = [];
  if (!f.available) bits.push(`<span class="pnote__warn">${icons.bell}Нет в продаже — сообщим, когда появится</span>`);
  if (f.price_at_add != null) {
    const ch = f.change_since_add_pct;
    const chg = ch != null && Math.abs(ch) >= 0.05 ? ` <b class="${chgCls(ch)}">${signed(ch)}</b>` : ch != null ? ' <span class="faint">без изменений</span>' : '';
    bits.push(`<span>При добавлении — ${money(f.price_at_add)}${chg}</span>`);
  }
  bits.push(`<span class="faint">В избранном с ${esc(dateShort(f.added_at))}</span>`);
  return bits.join('');
}

async function tabFavorites(ctx, body) {
  body.innerHTML = `<div class="grid">${skeletons(4)}</div>`;
  const res = await api('/api/me/favorites');
  if (!res.items.length) {
    body.innerHTML = `
      <div class="empty">
        <div class="empty__title">В избранном пока пусто</div>
        <p>Нажмите ${icons.heart.replace('<svg', '<svg class="inline-ico"')} на карточке товара — покажем, как меняется его цена, и сообщим, когда он снова появится в продаже.</p>
        <a class="btn" href="/catalog" data-link>Перейти в каталог</a>
      </div>`;
    return;
  }
  const items = res.items;
  const avail = items.filter((p) => p.favorite.available);
  const disc = items.filter((p) => p.favorite.available && p.max_discount_pct);
  body.innerHTML = `
    <div class="acc-summary">
      <span><b class="num">${num(items.length)}</b> ${plural(items.length, 'товар', 'товара', 'товаров')}</span>
      <span>в продаже: <b class="num">${num(avail.length)}</b></span>
      <span>со скидкой: <b class="num">${num(disc.length)}</b></span>
      ${avail.length ? `<button class="btn btn--sm" type="button" id="fav-basket">${icons.cart}Добавить в корзину всё, что в продаже</button>` : ''}
    </div>
    <div class="grid">${items.map((p) => ctx.cardHTML(p, { note: favNote(p.favorite) })).join('')}</div>`;
  const btn = body.querySelector('#fav-basket');
  if (btn) btn.addEventListener('click', () => {
    const basket = getBasket();
    let added = 0;
    for (const p of avail) {
      if (!basket.some((x) => x.id === p.id) && basket.length < 100) { basket.push({ id: p.id, qty: 1 }); added += 1; }
    }
    setBasket(basket);
    toast(added ? `В корзину добавлено: ${added}` : 'Эти товары уже в корзине');
  });
}

// --- Для вас
async function tabForYou(ctx, body) {
  body.innerHTML = `<div class="grid">${skeletons(4)}</div>`;
  const res = await api('/api/me/recommendations');
  const method = `<p class="chart-note">Подборки строятся только из фактов каталога: скидки на товары из избранного, похожие товары других брендов, которые дешевле в пересчёте на ту же фасовку, и скидки в разделах, которые вы чаще смотрите. Скидки, которые не подтвердились по истории цен, сюда не попадают.</p>`;
  if (!res.sections.length) {
    body.innerHTML = `<div class="notice">${icons.info}<span>${res.has_signals
      ? 'Сейчас подходящих предложений нет. Подборки обновляются после каждого сбора цен.'
      : 'Добавьте несколько товаров в избранное или посмотрите товары в каталоге — здесь появятся скидки и более выгодные замены под ваши покупки.'}</span></div>${method}`;
    return;
  }
  body.innerHTML = res.sections.map((s) => `
    <section class="acc-section">
      <div class="section__head"><div><h2 class="section__title">${esc(s.title)}</h2><p class="section__sub">${esc(s.sub || '')}</p></div></div>
      <div class="grid">${s.items.map((p) => ctx.cardHTML(p, { note: `<span>${esc(p.rec.reason)}</span>` })).join('')}</div>
    </section>`).join('') + method;
}

// --- Мой индекс цен
async function tabIndex(ctx, body) {
  let days = 30;
  body.innerHTML = `
    <section class="card panel acc-panel">
      <div class="panel__head">
        <h2 class="panel__title">Как изменилась стоимость вашего избранного</h2>
        <div class="tabs" id="idx-days" role="tablist">${[[7, '7 дней'], [30, '30 дней'], [90, '90 дней'], [365, 'Год']]
          .map(([d, l]) => `<button type="button" data-days="${d}" class="${d === days ? 'is-active' : ''}">${l}</button>`).join('')}</div>
      </div>
      <div id="idx-body"></div>
      <p class="chart-note">Индекс — стоимость постоянного набора: по одной штуке каждого товара из избранного по самой низкой цене среди магазинов на каждую дату. В расчёт входят товары, у которых есть цена и в начале периода, и сейчас. Это изменение цен именно ваших товаров, а не официальная инфляция.</p>
    </section>`;
  const box = body.querySelector('#idx-body');
  let stop = () => {};
  ctx.state.cleanup.push(() => stop());
  const load = async () => {
    box.innerHTML = '<div class="skeleton" style="height:300px"></div>';
    let d;
    try { d = await api(`/api/me/inflation?days=${days}`); } catch (e) {
      box.innerHTML = `<div class="chart-empty">Не удалось посчитать индекс: ${esc(e.message)}</div>`;
      return;
    }
    stop();
    if (!d.items.length) {
      box.innerHTML = `<div class="notice">${icons.info}<span>Индекс считается по товарам из избранного. Добавьте товары, которые покупаете регулярно, — и здесь появится их общая динамика цен.</span></div>`;
      return;
    }
    const table = itemsTable(d.items);
    if (!d.panel) {
      box.innerHTML = `<div class="notice">${icons.info}<span>Пока не с чем сравнить: для индекса нужна цена товара и в начале периода, и сейчас.
        ${d.observed_from ? `Цены ваших товаров отслеживаются с ${esc(dateYear(d.observed_from))}.` : ''} Попробуйте период покороче или загляните позже — история цен накапливается с каждым сбором.</span></div>${table}`;
      return;
    }
    const from = d.period_clipped ? d.observed_from : d.from;
    box.innerHTML = `
      <div class="idx-head">
        <b class="idx-head__val num ${chgCls(d.change_pct)}">${signed(d.change_pct, 2)}</b>
        <div class="idx-head__text">
          <div>с ${esc(dateShort(from))} по сегодня${d.period_clipped ? ' <span class="faint">(с начала наблюдений за этими товарами)</span>' : ''}</div>
          <div class="muted">Набор из ${num(d.panel)} ${plural(d.panel, 'товара', 'товаров', 'товаров')} стоил <b class="num">${money(d.cost_start)}</b>, сейчас — <b class="num">${money(d.cost_now)}</b></div>
        </div>
      </div>
      <div class="chart chart--line" id="idx-chart"></div>
      ${table}`;
    stop = renderLineChart(box.querySelector('#idx-chart'), [{
      name: 'Мой набор', color: '#e2165e', points: d.points.map((p) => ({ t: p.t, v: p.value - 100 })),
    }], { format: (v) => signed(v, 2), zero: 0, ariaLabel: 'Изменение стоимости набора товаров из избранного, %' });
  };
  body.querySelectorAll('#idx-days button').forEach((b) => b.addEventListener('click', () => {
    body.querySelectorAll('#idx-days button').forEach((x) => x.classList.toggle('is-active', x === b));
    days = Number(b.dataset.days);
    load();
  }));
  await load();
}

function itemsTable(items) {
  return `
    <div class="table-wrap" style="margin-top:16px"><table class="table">
      <thead><tr><th>Товар</th><th class="r">В начале периода</th><th class="r">Сейчас</th><th class="r">Изменение</th></tr></thead>
      <tbody>${items.map((it) => `<tr class="${it.in_index ? '' : 'is-off'}">
        <td><a href="/product/${it.product_id}" data-link class="tlink">${esc(it.name || 'Товар')}</a>${it.size_text ? ` <span class="faint">${esc(it.size_text)}</span>` : ''}
          ${it.in_index ? '' : `<div class="faint" style="font-size:calc(12px * var(--fz))">${it.price_now == null ? 'сейчас нет цены' : 'нет цены на начало периода'} — в индекс не входит</div>`}</td>
        <td class="r num">${money(it.price_start)}</td><td class="r num">${money(it.price_now)}</td>
        <td class="r num"><b class="${chgCls(it.change_pct)}">${it.change_pct == null ? '—' : signed(it.change_pct)}</b></td></tr>`).join('')}
      </tbody></table></div>`;
}

// --- Уведомления
async function tabNotifications(ctx, body) {
  body.innerHTML = '<div class="skeleton" style="height:160px"></div>';
  const res = await api('/api/me/notifications');
  if (!res.items.length) {
    body.innerHTML = `<div class="notice">${icons.bell}<span>Уведомлений пока нет. Когда товар из избранного, которого не было в продаже, снова появится в каталоге магазина, здесь появится сообщение. Проверка идёт после каждого сбора цен.</span></div>`;
    return;
  }
  body.innerHTML = `<ul class="nlist">${res.items.map((n) => `
    <li class="nitem ${n.read ? '' : 'is-new'}">
      <span class="nitem__icon">${icons.bell}</span>
      <div class="nitem__main">
        <div class="nitem__title">${n.product_id ? `<a href="/product/${n.product_id}" data-link>${esc(n.title)}</a>` : esc(n.title)}${n.read ? '' : ' <span class="badge badge--soft">новое</span>'}</div>
        ${n.body ? `<div class="nitem__body">${esc(n.body)}</div>` : ''}
        <div class="nitem__time">${esc(dateTime(n.created_at))}</div>
      </div>
    </li>`).join('')}</ul>`;
  if (res.items.some((n) => !n.read)) {
    try {
      await api('/api/me/notifications/read', { method: 'POST' });
      auth.unread = 0;
      window.dispatchEvent(new CustomEvent('auth-change'));
    } catch { /* отметим в следующий раз */ }
  }
}

// --- Настройки
function tabSettings(ctx, body) {
  body.innerHTML = `
    ${appearancePanelHTML({ moreLink: true })}
    <div class="acc-cols">
      <section class="card panel acc-panel">
        <h2 class="panel__title">Аккаунт</h2>
        <dl class="kv">
          <dt>Электронная почта</dt><dd>${esc(auth.user.email)}</dd>
          <dt>Аккаунт создан</dt><dd>${esc(dateYear(auth.user.created_at))}</dd>
        </dl>
        <button class="btn" type="button" id="logout">Выйти из аккаунта</button>
      </section>
      <section class="card panel acc-panel">
        <h2 class="panel__title">Какие данные хранятся</h2>
        <p class="muted">Адрес почты и хеш пароля (сам пароль не хранится), избранное, корзина, настройки «Мои магазины», «Только в наличии» и сортировка (чтобы они были одинаковыми на всех ваших устройствах), уведомления и журнал действий на сайте: заходы, просмотренные товары, переходы в магазины, поисковые запросы и добавления в корзину. Журнал нужен для подборок «Для вас» и хранится не дольше года. Без входа в аккаунт те же действия записываются анонимно для общей статистики сайта: по случайному номеру браузера, без почты и IP-адреса. Если в браузере включён запрет отслеживания (Do Not Track или Global Privacy Control), без аккаунта не записывается ничего.</p>
      </section>
    </div>
    <section class="card panel acc-panel acc-danger">
      <h2 class="panel__title">Удалить аккаунт</h2>
      <p class="muted">Будут удалены адрес почты, избранное, корзина и настройки в аккаунте, уведомления и журнал действий. Восстановить их будет нельзя. Корзина останется только в этом браузере.</p>
      <form class="form form--row" id="del-form" novalidate>
        <label class="field"><span class="field__label">Пароль для подтверждения</span>
          <input class="input" type="password" name="password" autocomplete="current-password" maxlength="200" required></label>
        <button class="btn btn--danger" type="submit">Удалить аккаунт</button>
        <div class="form__error" role="alert" hidden></div>
      </form>
    </section>`;
  const offTheme = bindAppearance(body);
  if (offTheme) ctx.state.cleanup.push(offTheme);
  body.querySelector('#logout').addEventListener('click', async (e) => {
    e.target.disabled = true;
    try {
      await flushSync();  // правки корзины и настроек — в аккаунт до выхода
      await api('/api/auth/logout', { method: 'POST' });
      // сначала уходим из кабинета: иначе он и главная перерисовывались бы одновременно
      // (заголовок вкладки оставался «Личный кабинет»)
      ctx.navigate('/');
      applyAuth(null);
      toast('Вы вышли. Корзина и избранное сохранены в аккаунте');
    } catch (ex) { e.target.disabled = false; toast(ex.message, 'err'); }
  });
  const form = body.querySelector('#del-form');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const err = form.querySelector('.form__error');
    const pw = form.elements.password.value;
    if (!pw) { err.textContent = 'Введите пароль'; err.hidden = false; return; }
    if (!window.confirm('Удалить аккаунт и все его данные? Это действие нельзя отменить.')) return;
    const btn = form.querySelector('button');
    btn.disabled = true;
    try {
      await api('/api/auth/delete', { method: 'POST', body: { password: pw } });
      keepBasketAsGuest();  // корзина остаётся в этом браузере, но уже без аккаунта
      ctx.navigate('/');
      applyAuth(null);
      toast('Аккаунт удалён');
    } catch (ex) {
      btn.disabled = false;
      err.textContent = ex.message;
      err.hidden = false;
    }
  });
}
