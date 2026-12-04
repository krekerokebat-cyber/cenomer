// TomenBaga — административная панель.
import { api, esc, money, num, dateTime, relTime, plural, debounce, icons, parseISO, fmtDate } from './lib.js';

const root = document.getElementById('root');
const state = { timer: null, view: null, dash: null };

// ------------------------------------------------------------------ утилиты
let toastTimer;
function toast(msg, isErr = false) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = `toast is-visible${isErr ? ' toast--err' : ''}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = 'toast'; }, 3800);
}

const STATUS = { success: 'Успешно', partial: 'Частично', failed: 'Ошибка', running: 'Выполняется', queued: 'В очереди' };
const statusBadge = (s) => `<span class="status status--${esc(s || 'none')}">${esc(STATUS[s] || 'Нет данных')}</span>`;
const TRIGGER = { manual: 'вручную', schedule: 'по расписанию' };
const LEVEL = { error: 'ошибка', warning: 'предупр.', info: 'инфо' };
const SOURCE = { magnum: 'Magnum', arbuz: 'Arbuz', astore: 'A-Store', carefood: 'Carefood', galmart: 'Galmart', toimart: 'Toimart',
  technodom: 'Технодом', sulpak: 'Sulpak', whitewind: 'Белый Ветер', evrika: 'Evrika', matching: 'Сопоставление', worker: 'Обработчик', admin: 'Админ-панель', users: 'Пользователи' };
const STORE_CODES = ['magnum', 'arbuz', 'astore', 'carefood', 'galmart', 'toimart', 'technodom', 'sulpak', 'whitewind', 'evrika'];

function duration(s) {
  if (s == null) return '—';
  if (s < 60) return `${Math.round(s)} с`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} мин ${Math.round(s % 60)} с`;
  return `${Math.floor(m / 60)} ч ${m % 60} мин`;
}

async function act(btn, fn, okMsg) {
  if (btn) btn.disabled = true;
  try {
    const res = await fn();
    if (okMsg) toast(typeof okMsg === 'function' ? okMsg(res) : okMsg);
    return res;
  } catch (e) {
    if (e.status === 401) { showLogin('Сессия истекла, войдите снова'); return null; }
    toast(e.message, true);
    return null;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function adminApi(path, opts) {
  try {
    return await api(path, opts);
  } catch (e) {
    if (e.status === 401) showLogin('Сессия истекла, войдите снова');
    throw e;
  }
}

function setTimer(fn, ms) {
  clearInterval(state.timer);
  state.timer = fn ? setInterval(fn, ms) : null;
}

// ------------------------------------------------------------------ вход
async function boot() {
  let me;
  try {
    me = await api('/api/admin/me');
  } catch (e) {
    root.innerHTML = `<div class="login"><div class="login__card"><h1>Сервер недоступен</h1><p>${esc(e.message)}</p><button class="btn" onclick="location.reload()">Повторить</button></div></div>`;
    return;
  }
  if (!me.configured) {
    root.innerHTML = `<div class="login"><div class="login__card">
      <a class="logo" href="/"><span class="logo__mark">${icons.logo}</span><span class="word">TomenBaga</span></a>
      <h1>Панель не настроена</h1>
      <p>Задайте переменную ADMIN_PASSWORD в файле .env и перезапустите сервер. Без пароля панель управления отключена.</p></div></div>`;
    return;
  }
  if (!me.authenticated) return showLogin();
  mountShell();
}

function showLogin(message = '') {
  setTimer(null);
  root.innerHTML = `
    <div class="login"><form class="login__card" id="login-form">
      <a class="logo" href="/"><span class="logo__mark">${icons.logo}</span><span class="word">TomenBaga</span></a>
      <h1>Вход в панель управления</h1>
      <p>Доступ только для администратора.</p>
      <input class="input" type="password" name="password" placeholder="Пароль" autocomplete="current-password" required autofocus>
      <div class="login__err" id="login-err">${esc(message)}</div>
      <button class="btn btn--primary btn--lg" type="submit">Войти</button>
    </form></div>`;
  const form = document.getElementById('login-form');
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = form.querySelector('button');
    const err = document.getElementById('login-err');
    btn.disabled = true;
    err.textContent = '';
    try {
      await api('/api/admin/login', { method: 'POST', body: { password: form.password.value } });
      mountShell();
    } catch (ex) {
      err.textContent = ex.message;
      form.password.select();
    } finally {
      btn.disabled = false;
    }
  });
}

// ------------------------------------------------------------------ каркас
const VIEWS = {
  overview: ['Обзор', viewOverview],
  stores: ['Парсеры', viewStores],
  runs: ['Запуски', viewRuns],
  logs: ['Логи', viewLogs],
  matching: ['Сопоставления', viewMatching],
  products: ['Товары', viewProducts],
  clicks: ['Клики и переходы', viewClicks],
  users: ['Пользователи', viewUsers],
};

function mountShell() {
  root.innerHTML = `
    <div class="admin">
      <aside class="side">
        <a class="logo" href="/"><span class="logo__mark">${icons.logo}</span><span class="word">TomenBaga</span></a>
        <div class="side__label">Управление</div>
        ${Object.entries(VIEWS).map(([k, [label]]) => `<a class="nav-item" href="#${k}" data-view="${k}"><span>${label}</span><small id="nav-${k}"></small></a>`).join('')}
        <div class="side__foot">
          <a class="btn btn--ghost btn--sm" href="/" target="_blank" rel="noopener">Открыть сайт ${icons.ext}</a>
          <button class="btn btn--ghost btn--sm" id="logout" type="button">Выйти</button>
        </div>
      </aside>
      <main class="main" id="view"></main>
    </div>
    <div class="drawer-bg" id="drawer-bg"></div>
    <aside class="drawer" id="drawer" aria-label="Карточка товара"></aside>`;
  document.getElementById('logout').addEventListener('click', async () => {
    await api('/api/admin/logout', { method: 'POST' }).catch(() => {});
    showLogin('Вы вышли из панели');
  });
  document.getElementById('drawer-bg').addEventListener('click', closeDrawer);
  window.onhashchange = render;
  render();
}

function render() {
  const key = (location.hash || '#overview').slice(1).split('?')[0];
  const view = VIEWS[key] ? key : 'overview';
  document.querySelectorAll('.nav-item').forEach((a) => a.classList.toggle('is-active', a.dataset.view === view));
  setTimer(null);
  closeDrawer();
  state.view = view;
  document.title = `${VIEWS[view][0]} — управление — TomenBaga`;
  const box = document.getElementById('view');
  box.innerHTML = '<div class="skeleton" style="height:120px"></div>';
  VIEWS[view][1](box).catch((e) => {
    if (e.status === 401) return;
    box.innerHTML = `<div class="error-box"><div class="empty__title">Не удалось загрузить раздел</div><p>${esc(e.message)}</p></div>`;
  });
}

function head(title, sub = '', actions = '') {
  return `<div class="main__head"><div><h1 class="main__title">${esc(title)}</h1>${sub ? `<div class="main__sub">${sub}</div>` : ''}</div><div style="display:flex;gap:8px;flex-wrap:wrap">${actions}</div></div>`;
}

function updateNavBadges(d) {
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v || ''; };
  set('nav-matching', d.totals.suggestions ? num(d.totals.suggestions) : '');
  set('nav-logs', d.totals.errors_24h ? `${num(d.totals.errors_24h)} ош.` : '');
  set('nav-stores', d.stores.some((s) => s.current_run && s.current_run.status === 'running') ? 'идёт сбор' : '');
}

const isExternal = (d) => d.worker.mode === 'external';

function workerNotice(d) {
  if (d.worker.alive) return '';
  const since = d.worker.heartbeat_at ? ` с ${esc(dateTime(d.worker.heartbeat_at))}` : '';
  const body = isExternal(d)
    ? `<b style="color:var(--warn)">Проходов по расписанию не было${since}.</b>
       Сбор запускает GitHub Actions. Откройте вкладку Actions в репозитории: workflow «Сбор цен» мог быть отключён или завершиться ошибкой.`
    : `<b style="color:var(--warn)">Фоновый обработчик не отвечает${since}.</b>
       Автоматический сбор и ручные запуски не выполняются, пока он не запущен. Запуск: <code>python -m app.worker</code> (в Docker — сервис <code>worker</code>).`;
  return `<div class="notice" style="margin-bottom:16px;border-color:rgba(240,180,41,.35)">${icons.info}<span>${body}</span></div>`;
}

// Когда начнётся запуск, поставленный в очередь
function queuedHint(d) {
  if (isExternal(d)) {
    if (!d.worker.alive) return 'Выполнится, когда возобновятся проходы по расписанию.';
    return d.worker.dispatch ? 'Запуск передан в GitHub Actions, обычно начинается через 1–2 минуты.'
      : `Выполнится в ближайший проход по расписанию (примерно раз в ${num(d.worker.tick_minutes)} мин).`;
  }
  return d.worker.alive ? 'Начнётся в течение нескольких секунд.' : 'Начнётся после запуска фонового обработчика.';
}

function queuedToast(d, subject, res) {
  if (isExternal(d) && res && res.dispatch === 'ok') return `${subject}: запуск передан в GitHub Actions`;
  if (isExternal(d) && res && res.dispatch === 'failed') return `${subject}: в очереди. GitHub Actions не ответил, выполнится в ближайший проход по расписанию`;
  return `${subject}: в очереди. ${queuedHint(d)}`;
}

// ------------------------------------------------------------------ обзор
async function viewOverview(box) {
  const d = await adminApi('/api/admin/dashboard');
  state.dash = d;
  updateNavBadges(d);
  const t = d.totals;
  const kpi = (label, value, note = '', mod = '') => `<div class="kpi ${mod}"><div class="kpi__label">${label}</div><div class="kpi__value">${value}</div>${note ? `<div class="kpi__note">${note}</div>` : ''}</div>`;
  box.innerHTML = `
    ${head('Обзор', `${esc(d.city)} · база данных ${esc(d.database)} · данные на ${esc(dateTime(d.now))}`,
      `<button class="btn btn--sm" id="refresh" type="button">Обновить</button>`)}
    ${workerNotice(d)}
    <div class="kpis">
      ${kpi('Карточек товаров', num(t.products_active), `всего ${num(t.products_total)}`)}
      ${kpi('Есть в 2+ магазинах', num(t.comparable), `сопоставлено предложений: ${num(t.matched_offers)}`)}
      ${kpi('Актуальных цен', num(t.offers_active), `всего предложений ${num(t.offers_total)}`)}
      ${kpi('Записей истории цен', num(t.price_points), `изменений цен за 24 ч: ${num(t.price_changes_24h)}`)}
      ${kpi('Запусков за 24 ч', num(t.runs_24h), `неудачных: ${num(t.runs_failed_24h)} · всего ${num(t.runs_total)}`, t.runs_failed_24h ? 'kpi--warn' : '')}
      ${kpi('Ошибок за 24 ч', num(t.errors_24h), `всего ${num(t.errors_total)} · предупреждений ${num(t.warnings_24h)}`, t.errors_24h ? 'kpi--err' : '')}
      ${kpi('На проверку', num(t.suggestions), 'возможных совпадений', t.suggestions ? 'kpi--warn' : '')}
      ${kpi('Эпизодов скидок', num(t.discount_episodes), 'в истории скидок')}
    </div>
    <div class="cols">
      <div class="box">
        <div class="box__head"><h2 class="box__title">Парсеры</h2><a class="link-more" href="#stores">Управление ${icons.arrow}</a></div>
        <table class="table"><thead><tr><th>Магазин</th><th>Статус</th><th>Последний успех</th><th class="r">Цен</th></tr></thead><tbody>
        ${storeGroups(d.stores).map((g) => `<tr class="group-row"><th colspan="4">${g.title}</th></tr>` + g.list.map((s) => `<tr><td><span class="store-tag"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</span>${s.is_enabled ? '' : '<span class="sub">выключен</span>'}</td>
          <td>${statusBadge(s.current_run ? s.current_run.status : s.last_status)}</td>
          <td class="num">${s.last_success_at ? esc(dateTime(s.last_success_at)) : '—'}<span class="sub">${s.last_success_at ? esc(relTime(s.last_success_at)) : ''}</span></td>
          <td class="r num">${num(s.offers_active)}</td></tr>`).join('')).join('')}
        </tbody></table>
        <div class="kv" style="margin-top:16px">
          <div><span>${isExternal(d) ? 'Расписание GitHub Actions' : 'Фоновый обработчик'}</span><b style="color:${d.worker.alive ? 'var(--ok)' : 'var(--warn)'}">${d.worker.alive ? 'работает' : (isExternal(d) ? 'нет проходов' : 'не отвечает')}</b></div>
          <div><span>${isExternal(d) ? 'Последний проход' : 'Последний сигнал'}</span><b>${d.worker.heartbeat_at ? esc(dateTime(d.worker.heartbeat_at)) : '—'}</b></div>
        </div>
      </div>
      <div class="box">
        <div class="box__head"><h2 class="box__title">Запуски за 14 дней</h2><a class="link-more" href="#runs">Все запуски ${icons.arrow}</a></div>
        <div id="runs-chart"></div>
      </div>
    </div>`;
  box.querySelector('#refresh').addEventListener('click', () => render());
  runsChart(box.querySelector('#runs-chart'), d.runs_by_day);
  setTimer(async () => {
    if (state.view !== 'overview') return;
    try { const nd = await adminApi('/api/admin/dashboard'); updateNavBadges(nd); } catch { /* */ }
  }, 30000);
}

// Столбчатая диаграмма запусков по дням: цвет = статус (зарезервированные цвета состояний).
function runsChart(el, days) {
  const series = [['success', 'Успешно', 'var(--ok)'], ['partial', 'Частично', 'var(--warn)'], ['failed', 'Ошибка', 'var(--err)']];
  const totals = days.map((d) => d.success + d.partial + d.failed + d.other);
  const max = Math.max(1, ...totals);
  const W = 560; const H = 200; const M = { l: 28, r: 6, t: 8, b: 24 };
  const iw = W - M.l - M.r; const ih = H - M.t - M.b;
  const bw = iw / days.length;
  const step = max <= 5 ? 1 : Math.ceil(max / 4);
  const top = Math.ceil(max / step) * step;
  const y = (v) => M.t + ih - (v / top) * ih;
  let svg = '';
  for (let v = 0; v <= top; v += step) svg += `<line class="grid-line" x1="${M.l}" x2="${W - M.r}" y1="${y(v)}" y2="${y(v)}"/><text class="tick" x="${M.l - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
  days.forEach((d, i) => {
    let acc = 0;
    const x = M.l + i * bw + bw * 0.18;
    const w = bw * 0.64;
    for (const [k, , color] of series) {
      if (!d[k]) continue;
      const y0 = y(acc); const y1 = y(acc + d[k]);
      svg += `<rect x="${x}" y="${y1 + 1}" width="${w}" height="${Math.max(0, y0 - y1 - 2)}" rx="3" fill="${color}"/>`;
      acc += d[k];
    }
    if (i % 2 === 0 || days.length <= 8) svg += `<text class="tick" x="${x + w / 2}" y="${H - 6}" text-anchor="middle">${esc(fmtDate(parseISO(d.date)))}</text>`;
    svg += `<rect class="hit" data-i="${i}" x="${M.l + i * bw}" y="${M.t}" width="${bw}" height="${ih}"/>`;
  });
  el.innerHTML = `<div class="bars-legend">${series.map(([, l, c]) => `<span><i style="background:${c}"></i>${l}</span>`).join('')}</div>
    <div class="bars"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Число запусков сбора по дням">${svg}</svg><div class="chart-tip"></div></div>`;
  const tip = el.querySelector('.chart-tip');
  const wrap = el.querySelector('.bars');
  el.querySelectorAll('rect.hit').forEach((r) => {
    r.addEventListener('mouseenter', () => {
      const d = days[Number(r.dataset.i)];
      tip.innerHTML = `<div class="chart-tip__date">${esc(fmtDate(parseISO(d.date)))}</div>${series.map(([k, l]) => `<div class="chart-tip__row"><span>${l}</span><b>${d[k]}</b></div>`).join('')}${d.other ? `<div class="chart-tip__row"><span>Прочие</span><b>${d.other}</b></div>` : ''}`;
      tip.classList.add('is-visible');
      const rect = wrap.getBoundingClientRect();
      const rr = r.getBoundingClientRect();
      let left = rr.left - rect.left + rr.width + 6;
      if (left + tip.offsetWidth > rect.width) left = rr.left - rect.left - tip.offsetWidth - 6;
      tip.style.left = `${Math.max(0, left)}px`;
      tip.style.top = '4px';
    });
    r.addEventListener('mouseleave', () => tip.classList.remove('is-visible'));
  });
}

// ------------------------------------------------------------------ парсеры
// Супермаркеты и магазины техники — отдельными группами (на сайте это разделы «Продукты» и «Техника»)
const STORE_GROUPS = [
  ['grocery', 'Супермаркеты', 'Раздел «Продукты» на сайте'],
  ['tech', 'Магазины техники', 'Раздел «Техника» на сайте · сбор раз в сутки'],
];

function storeGroups(stores) {
  return STORE_GROUPS
    .map(([kind, title, sub]) => ({ kind, title, sub, list: stores.filter((s) => (s.kind || 'grocery') === kind) }))
    .filter((g) => g.list.length);
}

function storeGroupsHTML(d) {
  return storeGroups(d.stores).map((g) => `
    <div class="store-group" id="group-${g.kind}">
      <div class="store-group__head"><h2 class="store-group__title">${g.title} <span class="faint num">${g.list.length}</span></h2>
        <span class="faint">${g.sub}</span></div>
      ${g.list.map((s) => storeBox(s, d)).join('')}
    </div>`).join('');
}

async function viewStores(box) {
  const d = await adminApi('/api/admin/dashboard');
  state.dash = d;
  updateNavBadges(d);
  const busy = d.stores.some((s) => s.current_run);
  box.innerHTML = `
    ${head('Парсеры', isExternal(d)
      ? `Сбор запускает GitHub Actions примерно раз в ${num(d.worker.tick_minutes)} мин: магазин собирается, когда с прошлого запуска прошёл его интервал. Здесь можно запустить сбор вручную, изменить интервал или отключить магазин.`
      : 'Сбор выполняется фоновым обработчиком по расписанию. Здесь можно запустить сбор вручную, изменить интервал или отключить магазин.')}
    ${workerNotice(d)}
    <div id="store-groups">${storeGroupsHTML(d)}</div>`;
  for (const s of d.stores) bindStore(box, s, d);
  setTimer(() => { if (state.view === 'stores') refreshStores(box); }, busy ? 4000 : 20000);
}

function storeBox(s, d) {
  const run = s.current_run;
  let progress = '';
  if (run) {
    progress = run.status === 'queued'
      ? `<div class="progress">${statusBadge('queued')}<span>Запуск #${run.id} ${esc(TRIGGER[run.trigger] || run.trigger)} поставлен ${esc(relTime(run.created_at))}. ${esc(queuedHint(d))}</span></div>`
      : `<div class="progress">${statusBadge('running')}
          <span>Запуск #${run.id}</span><span>страниц: <b>${num(run.pages_fetched)}</b></span><span>товаров: <b>${num(run.items_seen)}</b></span>
          <span>идёт <b>${esc(duration(run.duration_s))}</b></span>${s.avg_duration_s ? `<span>обычно ~${esc(duration(s.avg_duration_s))}</span>` : ''}
          <span>сигнал ${esc(relTime(run.heartbeat_at))}</span></div>`;
  }
  return `
    <section class="box" id="store-${s.code}">
      <div class="box__head">
        <div class="store-box__head"><div class="store-box__mark" style="background:${esc(s.color)}">${esc(s.name[0])}</div>
          <div><div class="store-box__title">${esc(s.name)}</div><div class="faint" style="font-size:12.5px">${s.is_enabled ? `автосбор каждые ${num(s.interval_minutes)} мин` : 'автосбор выключен'}</div></div></div>
        ${statusBadge(run ? run.status : s.last_status)}
      </div>
      <div class="kv">
        <div><span>Последний успешный сбор</span><b>${s.last_success_at ? `${esc(dateTime(s.last_success_at))} · ${esc(relTime(s.last_success_at))}` : '—'}</b></div>
        <div><span>${isExternal(d) ? 'Следующий плановый запуск, не раньше' : 'Следующий плановый запуск'}</span><b>${s.is_enabled ? (s.next_run_at ? esc(dateTime(s.next_run_at)) : (isExternal(d) ? 'в ближайший проход по расписанию' : 'при первом цикле обработчика')) : 'выключен'}</b></div>
        <div><span>Последний запуск</span><b>${s.last_run_started_at ? esc(dateTime(s.last_run_started_at)) : '—'}${s.last_run_finished_at && s.last_run_finished_at >= s.last_run_started_at ? ` → ${esc(dateTime(s.last_run_finished_at))}` : s.last_run_started_at ? ' → выполняется' : ''}</b></div>
        <div><span>Средняя длительность</span><b>${esc(duration(s.avg_duration_s))}</b></div>
        <div><span>Актуальных предложений</span><b>${num(s.offers_active)} из ${num(s.offers_total)}</b></div>
        <div><span>За 24 часа</span><b>${num(s.runs_24h)} ${plural(s.runs_24h, 'запуск', 'запуска', 'запусков')} · <span style="color:${s.errors_24h ? 'var(--err)' : 'inherit'}">${num(s.errors_24h)} ${plural(s.errors_24h, 'ошибка', 'ошибки', 'ошибок')}</span></b></div>
      </div>
      ${s.last_error && s.last_status !== 'success' ? `<div class="err-text">Последняя ошибка: ${esc(s.last_error)}</div>` : ''}
      ${progress}
      <div class="store-box__actions">
        <button class="btn btn--primary btn--sm" data-run="${s.code}" type="button" ${run ? 'disabled' : ''}>${run ? 'Сбор уже идёт' : 'Запустить сбор сейчас'}</button>
        <label class="interval">Интервал, мин <input class="input num" type="number" min="${s.min_interval_minutes}" max="10080" step="5" value="${s.interval_minutes}" data-interval="${s.code}"></label>
        <button class="btn btn--sm" data-save="${s.code}" type="button">Сохранить</button>
        <span class="faint" style="font-size:12px">мин. ${num(s.min_interval_minutes)}</span>
        <label class="toggle" style="margin-left:auto;gap:10px"><span>Автосбор</span><input type="checkbox" data-enabled="${s.code}" ${s.is_enabled ? 'checked' : ''}></label>
        <a class="btn btn--ghost btn--sm" href="#logs?source=${s.code}">Логи</a>
      </div>
    </section>`;
}

function bindStore(box, s, d) {
  const sec = box.querySelector(`#store-${s.code}`);
  if (!sec) return;
  sec.querySelector('[data-run]').addEventListener('click', async (e) => {
    const res = await act(e.currentTarget, () => adminApi(`/api/admin/stores/${s.code}/run`, { method: 'POST' }),
      (r) => queuedToast(d, `Сбор ${s.name}`, r));
    if (res) refreshStores(box, true);
  });
  sec.querySelector('[data-save]').addEventListener('click', async (e) => {
    const v = Number(sec.querySelector('[data-interval]').value);
    if (!Number.isFinite(v) || v < s.min_interval_minutes) { toast(`Минимальный интервал — ${s.min_interval_minutes} мин`, true); return; }
    const res = await act(e.currentTarget, () => adminApi(`/api/admin/stores/${s.code}`, { method: 'PATCH', body: { interval_minutes: Math.round(v) } }), `Интервал ${s.name}: ${Math.round(v)} мин`);
    if (res) refreshStores(box, true);
  });
  sec.querySelector('[data-enabled]').addEventListener('change', async (e) => {
    const on = e.target.checked;
    const res = await act(null, () => adminApi(`/api/admin/stores/${s.code}`, { method: 'PATCH', body: { is_enabled: on } }), on ? `Автосбор ${s.name} включён` : `Автосбор ${s.name} выключен`);
    if (!res) e.target.checked = !on;
    else refreshStores(box, true);
  });
}

async function refreshStores(box, force = false) {
  let d;
  try { d = await adminApi('/api/admin/dashboard'); } catch { return; }
  if (state.view !== 'stores') return;
  updateNavBadges(d);
  // Не перерисовываем, пока пользователь редактирует интервал
  const editing = document.activeElement && document.activeElement.matches('[data-interval]');
  if (editing && !force) return;
  const busy = d.stores.some((s) => s.current_run);
  const groups = box.querySelector('#store-groups');
  if (!groups) return;
  box.querySelectorAll('.notice').forEach((n) => n.remove());
  groups.insertAdjacentHTML('beforebegin', workerNotice(d));
  groups.innerHTML = storeGroupsHTML(d);
  for (const s of d.stores) bindStore(box, s, d);
  setTimer(() => { if (state.view === 'stores') refreshStores(box); }, busy ? 4000 : 20000);
}

// ------------------------------------------------------------------ запуски
async function viewRuns(box) {
  const f = { store: '', status: '', offset: 0 };
  const LIMIT = 50;
  box.innerHTML = `
    ${head('Запуски сбора', 'История всех запусков парсеров с результатами.')}
    <div class="filters-row">
      <select class="select" id="f-store"><option value="">Все магазины</option>${STORE_CODES.map((c) => `<option value="${c}">${esc(SOURCE[c])}</option>`).join('')}</select>
      <select class="select" id="f-status"><option value="">Все статусы</option>${Object.entries(STATUS).map(([k, l]) => `<option value="${k}">${l}</option>`).join('')}</select>
    </div>
    <div class="box" style="padding:6px 8px"><div class="table-wrap" id="runs-table"></div></div>
    <div class="pager" id="runs-pager"></div>`;
  const load = async () => {
    const qs = new URLSearchParams({ limit: LIMIT, offset: f.offset });
    if (f.store) qs.set('store', f.store);
    if (f.status) qs.set('status', f.status);
    const res = await adminApi(`/api/admin/runs?${qs}`);
    const tb = box.querySelector('#runs-table');
    if (!res.items.length) {
      tb.innerHTML = '<div class="empty"><div class="empty__title">Запусков нет</div><p>Измените фильтры.</p></div>';
    } else {
      tb.innerHTML = `<table class="table"><thead><tr><th>#</th><th>Магазин</th><th>Статус</th><th>Начало</th><th class="r">Длительность</th><th class="r">Страниц</th><th class="r">Товаров</th><th class="r">Новых</th><th class="r">Изм. цен</th><th class="r">Исчезло</th><th class="r">Ошибок</th><th>Итог</th></tr></thead><tbody>
        ${res.items.map((r) => `<tr class="clickable" data-run="${r.id}" title="Показать логи запуска">
          <td class="num faint">${r.id}</td><td>${esc(SOURCE[r.store] || r.store)}<span class="sub">${esc(TRIGGER[r.trigger] || r.trigger)}</span></td>
          <td>${statusBadge(r.status)}</td><td class="num" style="white-space:nowrap">${r.started_at ? esc(dateTime(r.started_at)) : `<span class="faint">создан ${esc(dateTime(r.created_at))}</span>`}</td>
          <td class="r num">${esc(duration(r.duration_s))}</td><td class="r num">${num(r.pages_fetched)}</td><td class="r num">${num(r.items_seen)}</td>
          <td class="r num">${num(r.items_new)}</td><td class="r num">${num(r.price_changes)}</td><td class="r num">${num(r.items_disappeared)}</td>
          <td class="r num" style="color:${r.errors_count ? 'var(--err)' : 'inherit'}">${num(r.errors_count)}</td>
          <td class="wrap muted" style="font-size:12.5px">${esc(r.message || '')}</td></tr>`).join('')}
        </tbody></table>`;
      tb.querySelectorAll('[data-run]').forEach((tr) => tr.addEventListener('click', () => { location.hash = `#logs?run_id=${tr.dataset.run}`; }));
    }
    pager(box.querySelector('#runs-pager'), res.total, f.offset, LIMIT, (o) => { f.offset = o; load(); });
  };
  box.querySelector('#f-store').addEventListener('change', (e) => { f.store = e.target.value; f.offset = 0; load(); });
  box.querySelector('#f-status').addEventListener('change', (e) => { f.status = e.target.value; f.offset = 0; load(); });
  await load();
  setTimer(() => { if (state.view === 'runs' && f.offset === 0) load().catch(() => {}); }, 15000);
}

function pager(el, total, offset, limit, go) {
  if (total <= limit) { el.innerHTML = total ? `<span>Всего: ${num(total)}</span>` : ''; return; }
  el.innerHTML = `<span>${num(offset + 1)}–${num(Math.min(total, offset + limit))} из ${num(total)}</span>
    <div><button class="btn btn--sm" data-p="prev" ${offset === 0 ? 'disabled' : ''} type="button">Назад</button>
    <button class="btn btn--sm" data-p="next" ${offset + limit >= total ? 'disabled' : ''} type="button">Вперёд</button></div>`;
  el.querySelector('[data-p="prev"]').addEventListener('click', () => go(Math.max(0, offset - limit)));
  el.querySelector('[data-p="next"]').addEventListener('click', () => go(offset + limit));
}

// ------------------------------------------------------------------ логи
async function viewLogs(box) {
  const hashQs = new URLSearchParams((location.hash.split('?')[1]) || '');
  const f = { levels: new Set(['error', 'warning', 'info']), source: hashQs.get('source') || '', run_id: hashQs.get('run_id') || '', q: '', offset: 0 };
  const LIMIT = 100;
  box.innerHTML = `
    ${head('Логи', 'События парсеров, сопоставления, обработчика и действий администратора.')}
    <div class="filters-row">
      ${['error', 'warning', 'info'].map((l) => `<label class="check-inline"><input type="checkbox" data-lvl="${l}" checked> <span class="lvl lvl--${l}">${LEVEL[l]}</span></label>`).join('')}
      <select class="select" id="f-source"><option value="">Все источники</option>${Object.entries(SOURCE).map(([k, l]) => `<option value="${k}" ${f.source === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
      <input class="input" id="f-q" placeholder="Поиск по тексту">
      ${f.run_id ? `<button class="chip is-active" id="f-run" type="button">Запуск #${esc(f.run_id)} ${icons.close}</button>` : ''}
    </div>
    <div class="box" style="padding:6px 8px"><div class="table-wrap" id="logs-table"></div></div>
    <div class="pager" id="logs-pager"></div>`;
  const load = async () => {
    const qs = new URLSearchParams({ limit: LIMIT, offset: f.offset, level: [...f.levels].join(',') || 'none' });
    if (f.source) qs.set('source', f.source);
    if (f.run_id) qs.set('run_id', f.run_id);
    if (f.q) qs.set('q', f.q);
    const res = await adminApi(`/api/admin/logs?${qs}`);
    const tb = box.querySelector('#logs-table');
    if (!res.items.length) {
      tb.innerHTML = '<div class="empty"><div class="empty__title">Записей нет</div><p>По выбранным фильтрам событий не найдено.</p></div>';
    } else {
      tb.innerHTML = `<table class="table"><thead><tr><th>Время</th><th>Уровень</th><th>Источник</th><th>Сообщение</th></tr></thead><tbody>
        ${res.items.map((x) => `<tr ${x.details ? 'class="clickable" data-log="1"' : ''}>
          <td class="num" style="white-space:nowrap">${esc(dateTime(x.created_at))}</td>
          <td><span class="lvl lvl--${esc(x.level)}">${esc(LEVEL[x.level] || x.level)}</span></td>
          <td class="muted" style="white-space:nowrap">${esc(SOURCE[x.source] || x.source)}${x.run_id ? `<span class="sub">запуск #${x.run_id}</span>` : ''}</td>
          <td class="wrap">${esc(x.message)}${x.details ? `<span class="sub">подробности ▾</span><div class="details" hidden>${esc(x.details)}</div>` : ''}</td></tr>`).join('')}
        </tbody></table>`;
      tb.querySelectorAll('[data-log]').forEach((tr) => tr.addEventListener('click', () => {
        const det = tr.querySelector('.details');
        det.hidden = !det.hidden;
      }));
    }
    pager(box.querySelector('#logs-pager'), res.total, f.offset, LIMIT, (o) => { f.offset = o; load(); });
  };
  box.querySelectorAll('[data-lvl]').forEach((cb) => cb.addEventListener('change', () => {
    if (cb.checked) f.levels.add(cb.dataset.lvl); else f.levels.delete(cb.dataset.lvl);
    f.offset = 0; load();
  }));
  box.querySelector('#f-source').addEventListener('change', (e) => { f.source = e.target.value; f.offset = 0; load(); });
  box.querySelector('#f-q').addEventListener('input', debounce((e) => { f.q = e.target.value.trim(); f.offset = 0; load(); }, 400));
  const runChip = box.querySelector('#f-run');
  if (runChip) runChip.addEventListener('click', () => { location.hash = '#logs'; });
  await load();
}

// ------------------------------------------------------------------ сопоставления
async function viewMatching(box) {
  const d = await adminApi('/api/admin/dashboard');
  updateNavBadges(d);
  let offset = 0;
  const LIMIT = 20;
  box.innerHTML = `
    ${head('Сопоставления', 'Пары товаров, которые похожи, но автоматически не объединены: подтвердите или отклоните. Решение сохраняется и учитывается при следующих сопоставлениях.',
      `<button class="btn btn--sm" id="rematch" type="button" ${d.rematch_pending ? 'disabled' : ''}>${d.rematch_pending ? 'Пересопоставление в очереди' : 'Пересопоставить все товары'}</button>`)}
    ${d.rematch_pending && !d.worker.alive ? workerNotice(d) : ''}
    ${d.rematch_pending && d.worker.alive && isExternal(d) ? `<div class="notice" style="margin-bottom:16px">${icons.info}<span>Пересопоставление в очереди. ${esc(queuedHint(d))}</span></div>` : ''}
    <div class="kpis" style="margin-bottom:16px">
      <div class="kpi"><div class="kpi__label">Есть в 2+ магазинах</div><div class="kpi__value">${num(d.totals.comparable)}</div></div>
      <div class="kpi"><div class="kpi__label">Сопоставлено предложений</div><div class="kpi__value">${num(d.totals.matched_offers)}</div></div>
      <div class="kpi"><div class="kpi__label">Ждут проверки</div><div class="kpi__value" id="sugg-total">${num(d.totals.suggestions)}</div></div>
      <div class="kpi"><div class="kpi__label">Ручные исправления</div><div class="kpi__value"><a href="#products?matched=manual" class="link-more" style="font-size:14px">Смотреть ${icons.arrow}</a></div></div>
    </div>
    <div id="pairs"></div>
    <div class="pager" id="pairs-pager"></div>`;
  box.querySelector('#rematch').addEventListener('click', async (e) => {
    const res = await act(e.currentTarget, () => adminApi('/api/admin/match/rematch', { method: 'POST' }),
      (r) => (isExternal(d) ? queuedToast(d, 'Пересопоставление', r)
        : (d.worker.alive ? 'Пересопоставление запущено, займёт до минуты' : 'Пересопоставление поставлено в очередь')));
    if (res) { e.currentTarget.textContent = 'Пересопоставление в очереди'; e.currentTarget.disabled = true; }
  });
  const side = (o) => `
    <div class="pair__side">
      <div class="pair__img">${o.image_url ? `<img src="${esc(o.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ''}</div>
      <div style="min-width:0">
        <div class="store-tag"><i class="store-dot" style="background:${esc(o.store_color)}"></i>${esc(o.store_name)} · <b class="num">${money(o.price)}</b></div>
        <div class="pair__name">${esc(o.name)}</div>
        <div class="pair__meta">${o.brand ? `<span>бренд: ${esc(o.brand)}</span>` : ''}${o.size_text ? `<span>${esc(o.size_text)}</span>` : ''}${o.barcode ? `<span>штрихкод ${esc(o.barcode)}</span>` : ''}
          ${o.url ? `<a href="${esc(o.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--text-2)">в магазине ↗</a>` : ''}</div>
      </div>
    </div>`;
  const load = async () => {
    const res = await adminApi(`/api/admin/match/suggestions?limit=${LIMIT}&offset=${offset}`);
    box.querySelector('#sugg-total').textContent = num(res.total);
    const el = box.querySelector('#pairs');
    if (!res.items.length) {
      el.innerHTML = '<div class="empty"><div class="empty__title">Нет пар на проверку</div><p>Все найденные похожие товары разобраны. Новые появятся после следующих сборов.</p></div>';
    } else {
      el.innerHTML = res.items.map((s) => `
        <div class="pair" data-id="${s.id}">
          ${side(s.a)}
          <div class="pair__mid"><div class="pair__score">${Math.round(s.score * 100)}%</div><div class="pair__reason">${esc(s.reason || '')}</div></div>
          ${side(s.b)}
          <div class="pair__actions">
            <button class="btn btn--sm" data-reject="${s.id}" type="button">Разные товары</button>
            <button class="btn btn--primary btn--sm" data-accept="${s.id}" type="button">Это один товар</button>
          </div>
        </div>`).join('');
      el.querySelectorAll('[data-accept]').forEach((b) => b.addEventListener('click', async () => {
        const res2 = await act(b, () => adminApi(`/api/admin/match/suggestions/${b.dataset.accept}/accept`, { method: 'POST' }), 'Товары объединены');
        if (res2) load();
      }));
      el.querySelectorAll('[data-reject]').forEach((b) => b.addEventListener('click', async () => {
        const res2 = await act(b, () => adminApi(`/api/admin/match/suggestions/${b.dataset.reject}/reject`, { method: 'POST' }), 'Отмечено как разные товары');
        if (res2) load();
      }));
    }
    pager(box.querySelector('#pairs-pager'), res.total, offset, LIMIT, (o) => { offset = o; load(); });
  };
  await load();
}

// ------------------------------------------------------------------ товары
async function viewProducts(box) {
  const hashQs = new URLSearchParams((location.hash.split('?')[1]) || '');
  const f = { q: '', store: '', matched: hashQs.get('matched') || '', active: 'yes', page: 1 };
  box.innerHTML = `
    ${head('Товары и сопоставления', 'Поиск предложений магазинов. Откройте карточку, чтобы исправить название, категорию или состав совпадения.')}
    <div class="filters-row">
      <input class="input" id="f-q" placeholder="Название, штрихкод или № карточки">
      <select class="select" id="f-store"><option value="">Все магазины</option>${STORE_CODES.map((c) => `<option value="${c}">${esc(SOURCE[c])}</option>`).join('')}</select>
      <select class="select" id="f-matched">
        <option value="">Все</option><option value="yes">Сопоставленные</option><option value="no">Без пары</option><option value="manual">Исправленные вручную</option>
      </select>
      <select class="select" id="f-active"><option value="yes">Актуальные</option><option value="no">Исчезнувшие</option><option value="">Все</option></select>
    </div>
    <div class="box" style="padding:6px 8px"><div class="table-wrap" id="offers-table"></div></div>
    <div class="pager" id="offers-pager"></div>`;
  box.querySelector('#f-matched').value = f.matched;
  const PAGE = 30;
  const load = async () => {
    const qs = new URLSearchParams({ page: f.page, page_size: PAGE });
    for (const k of ['q', 'store', 'matched', 'active']) if (f[k]) qs.set(k, f[k]);
    const res = await adminApi(`/api/admin/offers?${qs}`);
    const tb = box.querySelector('#offers-table');
    const MM = { barcode: 'штрихкод', auto: 'авто', model: 'модель', manual: 'вручную' };
    if (!res.items.length) {
      tb.innerHTML = '<div class="empty"><div class="empty__title">Ничего не найдено</div><p>Измените запрос или фильтры.</p></div>';
    } else {
      tb.innerHTML = `<table class="table"><thead><tr><th>Предложение</th><th>Магазин</th><th class="r">Цена</th><th>Карточка</th><th>Совпадение</th><th>Проверено</th></tr></thead><tbody>
        ${res.items.map((o) => `<tr class="clickable" data-pid="${o.product_id}">
          <td class="wrap">${esc(o.name)}<span class="sub">${['№ ' + o.id, o.size_text, o.barcode ? 'штрихкод ' + o.barcode : '', o.is_available === false ? 'нет в наличии' : '', o.is_active ? '' : 'исчез из каталога'].filter(Boolean).map(esc).join(' · ')}</span></td>
          <td><span class="store-tag"><i class="store-dot" style="background:${esc(o.store_color)}"></i>${esc(o.store_name)}</span></td>
          <td class="r num">${money(o.price)}</td>
          <td class="num faint">#${o.product_id}</td>
          <td>${o.match_method ? `<span class="badge ${o.match_method === 'manual' ? 'badge--warn' : 'badge--ok'}">${esc(MM[o.match_method] || o.match_method)}${o.match_score && o.match_method === 'auto' ? ' ' + Math.round(o.match_score * 100) + '%' : ''}</span>` : '<span class="faint">—</span>'}${o.match_locked ? '<span class="sub">зафиксировано</span>' : ''}</td>
          <td class="num muted" style="white-space:nowrap">${esc(dateTime(o.last_checked_at))}</td></tr>`).join('')}
        </tbody></table>`;
      tb.querySelectorAll('[data-pid]').forEach((tr) => tr.addEventListener('click', () => openProduct(Number(tr.dataset.pid), load)));
    }
    pager(box.querySelector('#offers-pager'), res.total, (f.page - 1) * PAGE, PAGE, (o) => { f.page = Math.floor(o / PAGE) + 1; load(); });
  };
  box.querySelector('#f-q').addEventListener('input', debounce((e) => { f.q = e.target.value.trim(); f.page = 1; load(); }, 400));
  for (const k of ['store', 'matched', 'active']) box.querySelector(`#f-${k}`).addEventListener('change', (e) => { f[k] = e.target.value; f.page = 1; load(); });
  await load();
}

// ------------------------------------------------------------------ клики и переходы
// Все товары сайта с бессрочными счётчиками (services/clicks.py): открытия карточки и переходы в магазины
async function viewClicks(box) {
  const f = { q: '', segment: '', only: '', sort: 'card', page: 1 };
  const PAGE = 50;
  box.innerHTML = `
    ${head('Клики и переходы', 'Все товары сайта со счётчиками, которые копятся бессрочно и не удаляются: сколько раз открывали карточку товара (клик по товару в каталоге, поиске, на главной) и сколько раз переходили с неё на сайт магазина. Повтор того же действия в течение 30 секунд, боты и браузеры с включённым «не отслеживать» не учитываются.')}
    <div class="kpis" id="c-kpis" style="margin-bottom:16px"></div>
    <div id="c-stores"></div>
    <div class="filters-row">
      <input class="input" id="c-q" placeholder="Название, штрихкод или № карточки">
      <select class="select" id="c-segment"><option value="">Все разделы</option><option value="grocery">Продукты</option><option value="tech">Техника</option></select>
      <select class="select" id="c-only"><option value="">Все товары</option><option value="clicked">Только с кликами</option></select>
      <select class="select" id="c-sort"><option value="card">Больше кликов</option><option value="store">Больше переходов</option><option value="recent">Недавние</option><option value="name">По названию</option></select>
    </div>
    <div class="box" style="padding:6px 8px"><div class="table-wrap" id="c-table"></div></div>
    <div class="pager" id="c-pager"></div>`;
  const zero = (n) => (n ? num(n) : '<span class="faint">0</span>');
  const load = async () => {
    const qs = new URLSearchParams({ page: f.page, page_size: PAGE, sort: f.sort });
    for (const k of ['q', 'segment', 'only']) if (f[k]) qs.set(k, f[k]);
    const res = await adminApi(`/api/admin/clicks?${qs}`);
    const t = res.totals;
    box.querySelector('#c-kpis').innerHTML = `
      <div class="kpi"><div class="kpi__label">Кликов по товарам</div><div class="kpi__value">${num(t.card_clicks)}</div></div>
      <div class="kpi"><div class="kpi__label">Переходов в магазины</div><div class="kpi__value">${num(t.store_clicks)}</div></div>
      <div class="kpi"><div class="kpi__label">Товаров с кликами</div><div class="kpi__value">${num(t.products)}</div></div>
      <div class="kpi"><div class="kpi__label">Первый учтённый клик</div><div class="kpi__value" style="font-size:16px">${t.since ? esc(dateTime(t.since)) : '—'}</div></div>`;
    box.querySelector('#c-stores').innerHTML = res.stores.length ? `
      <div class="notice" style="margin-bottom:16px">${icons.info}<span>Переходы по магазинам: ${res.stores.map((s) => `${esc(SOURCE[s.store] || s.store)} — <b class="num">${num(s.clicks)}</b>`).join(' · ')}</span></div>` : '';
    const tb = box.querySelector('#c-table');
    if (!res.items.length) {
      tb.innerHTML = `<div class="empty"><div class="empty__title">${f.only ? 'Кликов пока нет' : 'Ничего не найдено'}</div><p>${f.only ? 'Счётчики растут, когда посетители открывают карточки товаров и переходят в магазины.' : 'Измените запрос или фильтры.'}</p></div>`;
    } else {
      tb.innerHTML = `<table class="table"><thead><tr><th>Товар</th><th>Раздел</th><th class="r">Клики</th><th class="r">Переходы в магазин</th><th>Последнее действие</th></tr></thead><tbody>
        ${res.items.map((p) => {
          const last = [p.last_card_at, p.last_store_at].filter(Boolean).sort().pop();
          const sub = ['#' + p.id, p.category, p.best_price != null ? money(p.best_price) : '',
            p.merged_into_id ? `объединена с #${p.merged_into_id}` : (p.is_active ? '' : 'нет в продаже')].filter(Boolean);
          return `<tr class="clickable" data-pid="${p.id}">
          <td class="wrap">${esc(p.name)}<span class="sub">${sub.map(esc).join(' · ')}</span></td>
          <td>${p.segment === 'tech' ? 'Техника' : 'Продукты'}</td>
          <td class="r num">${zero(p.card_clicks)}</td>
          <td class="r num">${zero(p.store_clicks)}${p.stores.length ? `<span class="sub">${p.stores.map((s) => `${esc(SOURCE[s.store] || s.store)} ${num(s.clicks)}`).join(' · ')}</span>` : ''}</td>
          <td class="num muted" style="white-space:nowrap">${last ? esc(dateTime(last)) : '—'}</td></tr>`;
        }).join('')}
        </tbody></table>`;
      tb.querySelectorAll('[data-pid]').forEach((tr) => tr.addEventListener('click', () => openProduct(Number(tr.dataset.pid), load)));
    }
    pager(box.querySelector('#c-pager'), res.total, (f.page - 1) * PAGE, PAGE, (o) => { f.page = Math.floor(o / PAGE) + 1; load(); });
  };
  box.querySelector('#c-q').addEventListener('input', debounce((e) => { f.q = e.target.value.trim(); f.page = 1; load(); }, 400));
  for (const k of ['segment', 'only', 'sort']) box.querySelector(`#c-${k}`).addEventListener('change', (e) => { f[k] = e.target.value; f.page = 1; load(); });
  await load();
}

// ------------------------------------------------------------------ пользователи: вместе, зарегистрированные, гости
const USER_TABS = { all: 'Вместе', users: 'Зарегистрированные', guests: 'Гости' };
const DEVICE = { mobile: 'Телефон', tablet: 'Планшет', desktop: 'Компьютер' };
// Цвета серий: слоты 1 и 2 категориальной палитры (проверены на различимость при дальтонизме)
const SIDES = [['guests', 'Гости', 'var(--series-guests)'], ['users', 'Зарегистрированные', 'var(--series-users)']];
const hashParams = () => new URLSearchParams(location.hash.split('?')[1] || '');
const pctOf = (a, b) => (b ? `${num(Math.round((a / b) * 100))}%` : '—');

async function viewUsers(box) {
  const tab = USER_TABS[hashParams().get('tab')] ? hashParams().get('tab') : 'all';
  box.innerHTML = `
    ${head('Пользователи', 'Все посетители сайта: зарегистрированные и гости без аккаунта. Гости учитываются анонимно — по случайному номеру браузера, без почты и IP.')}
    <nav class="tabs u-tabs" aria-label="Кого показать">${Object.entries(USER_TABS).map(([k, l]) => `<a href="#users?tab=${k}" ${k === tab ? 'class="is-active" aria-current="page"' : ''}>${l}</a>`).join('')}</nav>
    <div id="u-body"></div>`;
  const body = box.querySelector('#u-body');
  if (tab === 'users') return viewRegistered(body);
  if (tab === 'guests') return viewGuests(body);
  return viewAudience(body);
}

// --- Вместе: гости и зарегистрированные рядом
async function viewAudience(box) {
  const PERIODS = [7, 30, 90];
  let days = PERIODS.includes(Number(hashParams().get('days'))) ? Number(hashParams().get('days')) : 30;
  box.innerHTML = `
    <div class="filters-row">
      <div class="tabs" id="a-days" role="group" aria-label="Период">${PERIODS.map((d) => `<button type="button" data-d="${d}">${d} дней</button>`).join('')}</div>
      <span class="faint" id="a-since" style="font-size:13px"></span>
    </div>
    <div class="kpis" id="a-kpis"></div>
    <div class="cols">
      <div class="box"><div class="box__head"><h2 class="box__title">Кто что делает</h2></div><div class="table-wrap" id="a-table"></div><p class="faint" id="a-devices" style="font-size:12.5px;margin:12px 0 0"></p></div>
      <div class="box"><div class="box__head"><h2 class="box__title">Посетители по дням</h2></div><div id="a-chart"></div></div>
    </div>
    <div class="cols">
      <div class="box"><div class="box__head"><h2 class="box__title">Что смотрят</h2></div><div class="table-wrap" id="a-products"></div></div>
      <div class="box"><div class="box__head"><h2 class="box__title">Что ищут</h2></div><div class="table-wrap" id="a-searches"></div></div>
    </div>`;
  const load = async () => {
    box.querySelectorAll('#a-days button').forEach((b) => {
      const on = Number(b.dataset.d) === days;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', String(on));
    });
    const d = await adminApi(`/api/admin/audience?days=${days}`);
    const m = d.metrics;
    const both = (k) => m[k].guests + m[k].users;
    const split = (k) => `гостей ${num(m[k].guests)} · с аккаунтом ${num(m[k].users)}`;
    box.querySelector('#a-since').textContent = `с ${fmtDate(parseISO(d.since))} по сегодня`;
    box.querySelector('#a-kpis').innerHTML = [
      ['Посетителей', num(both('people')), split('people')],
      ['Доля гостей', pctOf(m.people.guests, both('people')), 'среди посетителей за период'],
      ['Переходов в магазины', num(both('store_click')), split('store_click')],
      ['Регистраций', num(d.new.users), `новых гостей: ${num(d.new.guests)}`],
    ].map(([l, v, n]) => `<div class="kpi"><div class="kpi__label">${l}</div><div class="kpi__value">${v}</div><div class="kpi__note">${n}</div></div>`).join('');
    const rows = [['people', 'Посетителей'], ['visit', 'Заходов на сайт'], ['view', 'Просмотров карточек'],
      ['store_click', 'Переходов в магазины'], ['search', 'Поисков'], ['basket_add', 'Добавлений в корзину']];
    box.querySelector('#a-table').innerHTML = `<table class="table"><thead><tr><th></th><th class="r">Гости</th><th class="r">Зарегистрированные</th><th class="r">Всего</th></tr></thead><tbody>
      ${rows.map(([k, l]) => `<tr><td>${l}</td><td class="r num">${num(m[k].guests)}</td><td class="r num">${num(m[k].users)}</td><td class="r num"><b>${num(both(k))}</b></td></tr>`).join('')}
      <tr><td>Новых</td><td class="r num">${num(d.new.guests)}<span class="sub">впервые</span></td><td class="r num">${num(d.new.users)}<span class="sub">регистраций</span></td><td class="r num"><b>${num(d.new.guests + d.new.users)}</b></td></tr>
    </tbody></table>`;
    const dv = d.guest_devices;
    const dvTotal = Object.values(dv).reduce((a, b) => a + b, 0);
    box.querySelector('#a-devices').textContent = dvTotal
      ? `Гости по устройствам: ${Object.entries(DEVICE).map(([k, l]) => `${l.toLowerCase()} ${num(dv[k])} (${pctOf(dv[k], dvTotal)})`).join(' · ')}.`
      : '';
    audienceChart(box.querySelector('#a-chart'), d.by_day);
    const cell = (p, k) => `${num(p.guests[k] + p.users[k])}<span class="sub">${num(p.guests[k])} / ${num(p.users[k])}</span>`;
    box.querySelector('#a-products').innerHTML = d.top_products.length
      ? `<table class="table"><thead><tr><th>Товар</th><th class="r">Просмотров</th><th class="r">Переходов</th><th class="r">В корзину</th></tr></thead><tbody>
          ${d.top_products.map((p) => `<tr><td class="wrap"><a href="/product/${p.product_id}" target="_blank" rel="noopener">${esc(p.name || `товар #${p.product_id}`)}</a></td>
            <td class="r num">${cell(p, 'views')}</td><td class="r num">${cell(p, 'clicks')}</td><td class="r num">${cell(p, 'basket')}</td></tr>`).join('')}
        </tbody></table><p class="faint" style="font-size:12.5px;margin:10px 0 0">Под числом: гости / зарегистрированные.</p>`
      : '<div class="empty"><p>За период никто не открывал карточки товаров.</p></div>';
    box.querySelector('#a-searches').innerHTML = d.top_searches.length
      ? `<table class="table"><thead><tr><th>Запрос</th><th class="r">Гости</th><th class="r">Зарегистрированные</th><th class="r">Всего</th></tr></thead><tbody>
          ${d.top_searches.map((s) => `<tr><td class="wrap">${esc(s.query)}</td><td class="r num">${num(s.guests)}</td><td class="r num">${num(s.users)}</td><td class="r num"><b>${num(s.guests + s.users)}</b></td></tr>`).join('')}
        </tbody></table>`
      : '<div class="empty"><p>За период ничего не искали.</p></div>';
  };
  box.querySelector('#a-days').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-d]');
    if (!b || Number(b.dataset.d) === days) return;
    days = Number(b.dataset.d);
    history.replaceState(null, '', `#users?tab=all&days=${days}`);
    load().catch((ex) => toast(ex.message, true));
  });
  await load();
}

// Уникальные посетители по дням: гости и зарегистрированные стопкой, подсказка с числами при наведении.
function audienceChart(el, days) {
  const totals = days.map((d) => d.guests + d.users);
  const max = Math.max(1, ...totals);
  const W = 560; const H = 200; const M = { l: 28, r: 6, t: 8, b: 24 };
  const iw = W - M.l - M.r; const ih = H - M.t - M.b;
  const bw = iw / days.length;
  const step = max <= 5 ? 1 : Math.ceil(max / 4);
  const top = Math.ceil(max / step) * step;
  const y = (v) => M.t + ih - (v / top) * ih;
  const every = Math.ceil(days.length / 7);
  let svg = '';
  for (let v = 0; v <= top; v += step) svg += `<line class="grid-line" x1="${M.l}" x2="${W - M.r}" y1="${y(v)}" y2="${y(v)}"/><text class="tick" x="${M.l - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
  days.forEach((d, i) => {
    let acc = 0;
    const x = M.l + i * bw + bw * 0.15;
    const w = Math.max(1, bw * 0.7);
    for (const [k, , color] of SIDES) {
      if (!d[k]) continue;
      const y0 = y(acc); const y1 = y(acc + d[k]);
      svg += `<rect x="${x}" y="${y1 + 1}" width="${w}" height="${Math.max(0, y0 - y1 - 2)}" rx="${Math.min(3, w / 3)}" fill="${color}"/>`;
      acc += d[k];
    }
    if ((days.length - 1 - i) % every === 0) svg += `<text class="tick" x="${x + w / 2}" y="${H - 6}" text-anchor="middle">${esc(fmtDate(parseISO(d.date)))}</text>`;
    svg += `<rect class="hit" data-i="${i}" x="${M.l + i * bw}" y="${M.t}" width="${bw}" height="${ih}"/>`;
  });
  const sum = (k) => days.reduce((a, d) => a + d[k], 0);
  el.innerHTML = `<div class="bars-legend">${SIDES.map(([, l, c]) => `<span><i style="background:${c}"></i>${l}</span>`).join('')}</div>
    <div class="bars"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Уникальные посетители по дням: гостей в сумме за дни ${sum('guests')}, зарегистрированных ${sum('users')}">${svg}</svg><div class="chart-tip"></div></div>
    <p class="faint" style="font-size:12.5px;margin:8px 0 0">Посетитель считается один раз в день, сколько бы действий ни сделал.</p>`;
  const tip = el.querySelector('.chart-tip');
  const wrap = el.querySelector('.bars');
  el.querySelectorAll('rect.hit').forEach((r) => {
    r.addEventListener('mouseenter', () => {
      const d = days[Number(r.dataset.i)];
      tip.innerHTML = `<div class="chart-tip__date">${esc(fmtDate(parseISO(d.date)))}</div>${SIDES.map(([k, l, c]) => `<div class="chart-tip__row"><span><i class="tip-dot" style="background:${c}"></i>${l}</span><b>${num(d[k])}</b></div>`).join('')}<div class="chart-tip__row"><span>Всего</span><b>${num(d.guests + d.users)}</b></div>`;
      tip.classList.add('is-visible');
      const rect = wrap.getBoundingClientRect();
      const rr = r.getBoundingClientRect();
      let left = rr.left - rect.left + rr.width + 6;
      if (left + tip.offsetWidth > rect.width) left = rr.left - rect.left - tip.offsetWidth - 6;
      tip.style.left = `${Math.max(0, left)}px`;
      tip.style.top = '4px';
    });
    r.addEventListener('mouseleave', () => tip.classList.remove('is-visible'));
  });
}

// --- Гости без аккаунта
async function viewGuests(box) {
  const f = { device: '', page: 1 };
  const PAGE = 30;
  box.innerHTML = `
    <div class="kpis" id="g-kpis" style="margin-bottom:16px"></div>
    <div class="box">
      <div class="box__head"><h2 class="box__title">Гости</h2><span class="faint" style="font-size:12.5px">Действия — за последние 30 дней</span></div>
      <div class="filters-row" style="margin-bottom:10px"><select class="select" id="g-device" aria-label="Устройство"><option value="">Все устройства</option>${Object.entries(DEVICE).map(([k, l]) => `<option value="${k}">${l}</option>`).join('')}</select></div>
      <div class="table-wrap" id="g-table"></div>
      <div class="pager" id="g-pager"></div>
    </div>`;
  const load = async () => {
    const qs = new URLSearchParams({ page: f.page, page_size: PAGE });
    if (f.device) qs.set('device', f.device);
    const res = await adminApi(`/api/admin/guests?${qs}`);
    const t = res.totals;
    const dv = t.devices_30d;
    box.querySelector('#g-kpis').innerHTML = `
      <div class="kpi"><div class="kpi__label">Гостей всего</div><div class="kpi__value">${num(t.guests)}</div><div class="kpi__note">разных браузеров без входа</div></div>
      <div class="kpi"><div class="kpi__label">Заходили за 30 дней</div><div class="kpi__value">${num(t.active_30d)}</div></div>
      <div class="kpi"><div class="kpi__label">Новых за 30 дней</div><div class="kpi__value">${num(t.new_30d)}</div></div>
      <div class="kpi"><div class="kpi__label">С телефона</div><div class="kpi__value">${pctOf(dv.mobile, t.active_30d)}</div><div class="kpi__note">компьютер ${num(dv.desktop)} · планшет ${num(dv.tablet)} · телефон ${num(dv.mobile)}</div></div>`;
    const tb = box.querySelector('#g-table');
    if (!res.items.length) {
      tb.innerHTML = `<div class="empty"><div class="empty__title">${f.device ? 'Никого не найдено' : 'Гостей пока нет'}</div><p>${f.device ? 'Выберите другое устройство.' : 'Гость появится здесь после первого захода на сайт без входа в аккаунт.'}</p></div>`;
    } else {
      tb.innerHTML = `<table class="table"><thead><tr><th>Гость</th><th>Первый заход</th><th>Последний раз</th><th class="r">Заходов</th><th class="r">Просмотров</th><th class="r" title="Переходов в магазины">Переходов</th><th class="r">Поисков</th><th class="r">В корзину</th></tr></thead><tbody>
        ${res.items.map((g) => `<tr class="clickable" data-gid="${g.id}" title="Открыть действия гостя">
          <td style="white-space:nowrap">Гость #${g.id}<span class="sub">${esc(DEVICE[g.device] || g.device)}</span></td>
          <td class="num" style="white-space:nowrap">${esc(dateTime(g.created_at))}</td>
          <td class="num" style="white-space:nowrap">${esc(relTime(g.last_seen_at))}</td>
          <td class="r num">${num(g.visit_30d)}</td><td class="r num">${num(g.view_30d)}</td><td class="r num">${num(g.store_click_30d)}</td>
          <td class="r num">${num(g.search_30d)}</td><td class="r num">${num(g.basket_add_30d)}</td></tr>`).join('')}
        </tbody></table>`;
      tb.querySelectorAll('[data-gid]').forEach((tr) => tr.addEventListener('click', () => openGuest(Number(tr.dataset.gid))));
    }
    pager(box.querySelector('#g-pager'), res.total, (f.page - 1) * PAGE, PAGE, (o) => { f.page = Math.floor(o / PAGE) + 1; load(); });
  };
  box.querySelector('#g-device').addEventListener('change', (e) => { f.device = e.target.value; f.page = 1; load(); });
  await load();
}

// --- Зарегистрированные
async function viewRegistered(box) {
  const f = { q: '', page: 1 };
  const PAGE = 30;
  box.innerHTML = `
    <div class="kpis" id="u-kpis" style="margin-bottom:16px"></div>
    <div class="box">
      <div class="box__head"><h2 class="box__title">Аккаунты</h2></div>
      <div class="filters-row" style="margin-bottom:10px"><input class="input" id="u-q" placeholder="Поиск по адресу почты"></div>
      <div class="table-wrap" id="u-table"></div>
      <div class="pager" id="u-pager"></div>
    </div>
    <div class="box" style="margin-top:16px">
      <div class="box__head"><h2 class="box__title">Чаще всего в избранном</h2></div>
      <div class="table-wrap" id="u-top"></div>
    </div>`;
  const load = async () => {
    const qs = new URLSearchParams({ page: f.page, page_size: PAGE });
    if (f.q) qs.set('q', f.q);
    const res = await adminApi(`/api/admin/users?${qs}`);
    const t = res.totals;
    box.querySelector('#u-kpis').innerHTML = `
      <div class="kpi"><div class="kpi__label">Пользователей</div><div class="kpi__value">${num(t.users)}</div></div>
      <div class="kpi"><div class="kpi__label">Заходили за 30 дней</div><div class="kpi__value">${num(t.active_30d)}</div></div>
      <div class="kpi"><div class="kpi__label">Товаров в избранном</div><div class="kpi__value">${num(t.favorites)}</div><div class="kpi__note">у всех пользователей</div></div>`;
    box.querySelector('#u-top').innerHTML = res.top_favorites.length
      ? `<table class="table"><thead><tr><th>Товар</th><th class="r">Пользователей</th></tr></thead><tbody>
          ${res.top_favorites.map((x) => `<tr><td class="wrap"><a href="/product/${x.product_id}" target="_blank" rel="noopener">${esc(x.name)}</a></td><td class="r num">${num(x.users)}</td></tr>`).join('')}
        </tbody></table>`
      : '<div class="empty"><p>Пока никто не добавлял товары в избранное.</p></div>';
    const tb = box.querySelector('#u-table');
    if (!res.items.length) {
      tb.innerHTML = `<div class="empty"><div class="empty__title">${f.q ? 'Никого не найдено' : 'Пользователей пока нет'}</div><p>${f.q ? 'Измените запрос.' : 'Регистрация на сайте необязательна; здесь появятся те, кто создаст аккаунт.'}</p></div>`;
    } else {
      tb.innerHTML = `<table class="table"><thead><tr><th>Почта</th><th>Регистрация</th><th>Последний визит</th><th class="r">Избранное</th><th class="r">Заходов за 30 дн</th><th class="r">Действий за 30 дн</th><th class="r">Переходов в магазины</th></tr></thead><tbody>
        ${res.items.map((u) => `<tr class="clickable" data-uid="${u.id}" title="Открыть карточку пользователя">
          <td class="wrap">${esc(u.email)}${u.is_active ? '' : '<span class="sub">отключён</span>'}</td>
          <td class="num" style="white-space:nowrap">${esc(dateTime(u.created_at))}</td>
          <td class="num" style="white-space:nowrap">${u.last_seen_at ? esc(relTime(u.last_seen_at)) : '—'}</td>
          <td class="r num">${num(u.favorites)}</td><td class="r num">${num(u.visits_30d)}</td><td class="r num">${num(u.events_30d)}</td><td class="r num">${num(u.store_clicks_30d)}</td></tr>`).join('')}
        </tbody></table>`;
      tb.querySelectorAll('[data-uid]').forEach((tr) => tr.addEventListener('click', () => openUser(Number(tr.dataset.uid))));
    }
    pager(box.querySelector('#u-pager'), res.total, (f.page - 1) * PAGE, PAGE, (o) => { f.page = Math.floor(o / PAGE) + 1; load(); });
  };
  box.querySelector('#u-q').addEventListener('input', debounce((e) => { f.q = e.target.value.trim(); f.page = 1; load(); }, 400));
  await load();
}

const productLink = (pid, name) => (pid ? `<a href="/product/${pid}" target="_blank" rel="noopener">${esc(name || `товар #${pid}`)}</a>` : esc(name || '—'));

// Открывает боковую панель и загружает данные; null — ошибка (уже показана в панели)
async function openDrawerWith(path) {
  const dr = document.getElementById('drawer');
  dr.innerHTML = '<div class="skeleton" style="height:200px"></div>';
  dr.classList.add('is-open');
  document.getElementById('drawer-bg').classList.add('is-open');
  try { return await adminApi(path); } catch (e) {
    dr.innerHTML = `<div class="error-box">${esc(e.message)}</div>`;
    return null;
  }
}

function drawerHead(sub, title) {
  return `<div class="drawer__head">
      <div><div class="faint" style="font-size:12.5px">${sub}</div><h2 class="drawer__title">${esc(title)}</h2></div>
      <button class="btn btn--ghost btn--sm" id="dr-close" type="button" aria-label="Закрыть">${icons.close}</button>
    </div>`;
}

// Общая часть карточки пользователя и гостя: счётчики, товары, поиски, лента действий
function activityKV(c) {
  return `<div><span>Заходов на сайт</span><b>${num(c.visit || 0)}</b></div>
      <div><span>Просмотров</span><b>${num(c.view || 0)}</b></div>
      <div><span>Переходов в магазины</span><b>${num(c.store_click || 0)}</b></div>
      <div><span>Поисков</span><b>${num(c.search || 0)}</b></div>
      <div><span>Добавлений в корзину</span><b>${num(c.basket_add || 0)}</b></div>`;
}

function activityHTML(d) {
  return `
    <h3 class="box__title" style="margin:18px 0 8px">Часто отслеживаемые товары</h3>
    ${d.tracked.length ? `<table class="table"><thead><tr><th>Товар</th><th class="r">Просмотров</th><th class="r">Переходов</th><th class="r">В корзину</th><th>Последний раз</th></tr></thead><tbody>
      ${d.tracked.map((x) => `<tr><td class="wrap">${productLink(x.product_id, x.name)}</td><td class="r num">${num(x.views)}</td><td class="r num">${num(x.clicks)}</td><td class="r num">${num(x.basket)}</td><td class="num" style="white-space:nowrap">${esc(dateTime(x.last_at))}</td></tr>`).join('')}
    </tbody></table>` : '<p class="faint">Пока нет просмотров</p>'}
    <h3 class="box__title" style="margin:18px 0 8px">Поисковые запросы</h3>
    ${d.searches.length ? `<div style="display:flex;flex-wrap:wrap;gap:6px">${d.searches.map((s) => `<span class="chip" style="cursor:default">${esc(s.query)} <small>${num(s.count)}</small></span>`).join('')}</div>` : '<p class="faint">Нет</p>'}
    <h3 class="box__title" style="margin:18px 0 8px">Последние действия</h3>
    ${d.events.length ? `<table class="table"><thead><tr><th>Время</th><th>Действие</th><th>Подробности</th></tr></thead><tbody>
      ${d.events.map((e) => `<tr><td class="num" style="white-space:nowrap">${esc(dateTime(e.created_at))}</td><td style="white-space:nowrap">${esc(e.label)}</td>
        <td class="wrap">${e.kind === 'search' ? `«${esc(e.query || '')}»` : e.kind === 'visit' ? '' : productLink(e.product_id, e.product_name)}${e.store ? `<span class="sub">${esc(SOURCE[e.store] || e.store)}</span>` : ''}</td></tr>`).join('')}
    </tbody></table>` : '<p class="faint">Действий нет</p>'}`;
}

async function openUser(uid) {
  const d = await openDrawerWith(`/api/admin/users/${uid}`);
  if (!d) return;
  const u = d.user;
  const chg = (a, b) => (a && b ? `${b > a ? '+' : b < a ? '−' : ''}${num(Math.abs(Math.round((b / a - 1) * 1000) / 10))}%` : '');
  const dr = document.getElementById('drawer');
  dr.innerHTML = `
    ${drawerHead(`Пользователь #${u.id}${u.is_active ? '' : ' · отключён'}`, u.email)}
    <div class="kv" style="margin-bottom:16px">
      <div><span>Регистрация</span><b>${esc(dateTime(u.created_at))}</b></div>
      <div><span>Последний вход</span><b>${u.last_login_at ? esc(dateTime(u.last_login_at)) : '—'}</b></div>
      <div><span>Последний визит</span><b>${u.last_seen_at ? esc(dateTime(u.last_seen_at)) : '—'}</b></div>
      ${activityKV(d.counts)}
    </div>
    <h3 class="box__title" style="margin:6px 0 8px">Избранное (${d.favorites.length})</h3>
    ${d.favorites.length ? `<table class="table"><thead><tr><th>Товар</th><th class="r">При добавлении</th><th class="r">Сейчас</th></tr></thead><tbody>
      ${d.favorites.map((x) => `<tr><td class="wrap">${productLink(x.product_id, x.name)}<span class="sub">с ${esc(dateTime(x.added_at))}${x.is_active ? '' : ' · нет в каталоге'}</span></td>
        <td class="r num">${money(x.price_at_add)}</td><td class="r num">${money(x.price_now)}<span class="sub">${chg(x.price_at_add, x.price_now)}</span></td></tr>`).join('')}
    </tbody></table>` : '<p class="faint">Пусто</p>'}
    ${activityHTML(d)}`;
  dr.querySelector('#dr-close').addEventListener('click', closeDrawer);
}

async function openGuest(gid) {
  const d = await openDrawerWith(`/api/admin/guests/${gid}`);
  if (!d) return;
  const g = d.guest;
  const dr = document.getElementById('drawer');
  dr.innerHTML = `
    ${drawerHead('Гость без аккаунта · анонимно', `Гость #${g.id}`)}
    <div class="kv" style="margin-bottom:16px">
      <div><span>Устройство</span><b>${esc(DEVICE[g.device] || g.device)}</b></div>
      <div><span>Первый заход</span><b>${esc(dateTime(g.created_at))}</b></div>
      <div><span>Последний раз</span><b>${esc(dateTime(g.last_seen_at))}</b></div>
      ${activityKV(d.counts)}
    </div>
    ${activityHTML(d)}`;
  dr.querySelector('#dr-close').addEventListener('click', closeDrawer);
}

function closeDrawer() {
  const dr = document.getElementById('drawer');
  const bg = document.getElementById('drawer-bg');
  if (dr) dr.classList.remove('is-open');
  if (bg) bg.classList.remove('is-open');
}

async function openProduct(pid, onChange) {
  const dr = document.getElementById('drawer');
  const bg = document.getElementById('drawer-bg');
  dr.innerHTML = '<div class="skeleton" style="height:200px"></div>';
  dr.classList.add('is-open');
  bg.classList.add('is-open');
  let p;
  try {
    p = await adminApi(`/api/admin/products/${pid}`);
  } catch (e) {
    dr.innerHTML = `<div class="error-box">${esc(e.message)}</div>`;
    return;
  }
  const MM = { barcode: 'по штрихкоду', auto: 'автоматически по названию', model: 'по модели (техника)', manual: 'вручную' };
  dr.innerHTML = `
    <div class="drawer__head">
      <div><div class="faint" style="font-size:12.5px">Карточка #${p.id}${p.merged_into_id ? ` · объединена в #${p.merged_into_id}` : ''}</div><h2 class="drawer__title">${esc(p.name)}</h2></div>
      <button class="btn btn--ghost btn--sm" id="dr-close" type="button" aria-label="Закрыть">${icons.close}</button>
    </div>
    <div style="display:flex;gap:8px;margin-bottom:18px;flex-wrap:wrap">
      ${p.is_active && !p.is_hidden ? `<a class="btn btn--sm" href="/product/${p.id}" target="_blank" rel="noopener">Открыть на сайте ${icons.ext}</a>` : ''}
      ${p.has_comparison ? '<span class="badge badge--ok">есть сравнение</span>' : ''}${p.is_hidden ? '<span class="badge badge--warn">скрыта с сайта</span>' : ''}
    </div>
    <div class="field"><label for="dr-name">Название${p.name_locked ? ' (исправлено вручную)' : ''}</label>
      <div class="field-row"><input class="input" id="dr-name" value="${esc(p.name)}" maxlength="500"><button class="btn btn--sm" id="dr-save-name" type="button">Сохранить</button></div>
      ${p.name_locked ? '<button class="btn btn--ghost btn--sm" id="dr-unlock-name" type="button" style="align-self:flex-start">Вернуть автоматическое название</button>' : ''}</div>
    <div class="field"><label for="dr-cat">Категория${p.category_locked ? ' (выбрана вручную)' : ''}</label>
      <div class="field-row"><select class="select" id="dr-cat">${p.categories.map((c) => `<option value="${c.slug}" ${c.slug === p.category ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select>
      <button class="btn btn--sm" id="dr-save-cat" type="button">Сохранить</button></div></div>
    <label class="toggle" style="margin-bottom:18px"><span>Скрыть карточку с сайта</span><input type="checkbox" id="dr-hidden" ${p.is_hidden ? 'checked' : ''}></label>
    <h3 class="box__title" style="margin:6px 0 10px">Предложения магазинов (${p.offers.length})</h3>
    ${p.offers.map((o) => `
      <div class="offer-row">
        <div class="offer-row__top">
          <div style="min-width:0"><div class="store-tag"><i class="store-dot" style="background:${esc(o.store_color)}"></i>${esc(o.store_name)} · #${o.id}</div>
            <div style="font-size:13.5px;margin-top:4px">${esc(o.name)}</div>
            <div class="faint" style="font-size:12px;margin-top:3px">${[o.brand && 'бренд ' + o.brand, o.size_text, o.barcode && 'штрихкод ' + o.barcode, o.category_raw].filter(Boolean).map(esc).join(' · ')}</div>
            <div class="faint" style="font-size:12px;margin-top:3px">${o.match_method ? `Совпадение ${esc(MM[o.match_method] || o.match_method)}${o.match_score && o.match_method === 'auto' ? ` (${Math.round(o.match_score * 100)}%)` : ''}` : 'Без пары'}${o.match_locked ? ' · зафиксировано вручную' : ''}${o.is_active ? '' : ' · исчез из каталога'}</div>
          </div>
          <b class="num" style="white-space:nowrap">${money(o.price)}</b>
        </div>
        <div class="offer-row__actions">
          ${p.offers.length > 1 ? `<button class="btn btn--sm" data-unlink="${o.id}" type="button">Отделить в отдельную карточку</button>` : ''}
          ${o.match_locked ? `<button class="btn btn--ghost btn--sm" data-unlock="${o.id}" type="button">Снять ручную фиксацию</button>` : ''}
          ${o.url ? `<a class="btn btn--ghost btn--sm" href="${esc(o.url)}" target="_blank" rel="noopener noreferrer">В магазине ${icons.ext}</a>` : ''}
        </div>
      </div>`).join('')}
    <div class="field" style="margin-top:18px"><label for="dr-link">Добавить в эту карточку предложение другого магазина (№ предложения из списка товаров)</label>
      <div class="field-row"><input class="input num" id="dr-link" inputmode="numeric" placeholder="например, 12345"><button class="btn btn--sm" id="dr-link-btn" type="button">Объединить</button></div></div>`;
  const reload = () => { openProduct(p.id, onChange); if (onChange) onChange(); };
  dr.querySelector('#dr-close').addEventListener('click', closeDrawer);
  dr.querySelector('#dr-save-name').addEventListener('click', async (e) => {
    const name = dr.querySelector('#dr-name').value.trim();
    if (name.length < 2) { toast('Название слишком короткое', true); return; }
    if (await act(e.currentTarget, () => adminApi(`/api/admin/products/${p.id}`, { method: 'PATCH', body: { name } }), 'Название сохранено')) reload();
  });
  const un = dr.querySelector('#dr-unlock-name');
  if (un) un.addEventListener('click', async (e) => {
    if (await act(e.currentTarget, () => adminApi(`/api/admin/products/${p.id}`, { method: 'PATCH', body: { unlock_name: true } }), 'Название снова определяется автоматически')) reload();
  });
  dr.querySelector('#dr-save-cat').addEventListener('click', async (e) => {
    const category = dr.querySelector('#dr-cat').value;
    if (await act(e.currentTarget, () => adminApi(`/api/admin/products/${p.id}`, { method: 'PATCH', body: { category } }), 'Категория сохранена')) reload();
  });
  dr.querySelector('#dr-hidden').addEventListener('change', async (e) => {
    const is_hidden = e.target.checked;
    if (!(await act(null, () => adminApi(`/api/admin/products/${p.id}`, { method: 'PATCH', body: { is_hidden } }), is_hidden ? 'Карточка скрыта с сайта' : 'Карточка снова видна на сайте'))) e.target.checked = !is_hidden;
    else reload();
  });
  dr.querySelectorAll('[data-unlink]').forEach((b) => b.addEventListener('click', async () => {
    const res = await act(b, () => adminApi('/api/admin/match/unlink', { method: 'POST', body: { offer_id: Number(b.dataset.unlink) } }), (r) => `Предложение отделено в карточку #${r.new_product_id}`);
    if (res) reload();
  }));
  dr.querySelectorAll('[data-unlock]').forEach((b) => b.addEventListener('click', async () => {
    const res = await act(b, () => adminApi(`/api/admin/match/${b.dataset.unlock}/unlock`, { method: 'POST' }), 'Фиксация снята, товары будут пересопоставлены');
    if (res) reload();
  }));
  dr.querySelector('#dr-link-btn').addEventListener('click', async (e) => {
    const id = Number(dr.querySelector('#dr-link').value.replace(/\D/g, ''));
    if (!id) { toast('Укажите номер предложения', true); return; }
    if (await act(e.currentTarget, () => adminApi('/api/admin/match/link', { method: 'POST', body: { offer_id: id, product_id: p.id } }), 'Предложение добавлено в карточку')) reload();
  });
}

document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });
boot();
