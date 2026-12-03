// Архив акций: завершившиеся скидки и как часто магазины повторяют акции (данные — /api/promos/*).
import { api, esc, money, pct, num, dateShort, dateYear, plural, debounce, icons } from './lib.js';
import { kindStores } from './settings.js';

const PERIODS = [[30, '30 дней'], [90, '90 дней'], [365, 'Год']];
const days = (v) => (v == null ? '—' : `${num(v)} ${plural(Math.round(v * 10) % 10 ? 2 : Math.round(v), 'день', 'дня', 'дней')}`);

function storeCard(s) {
  if (!s.observed_since) {
    return `
      <div class="card pstat">
        <div class="pstat__head"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</div>
        <p class="faint">Акций этого магазина пока не наблюдали.</p>
      </div>`;
  }
  const rows = [
    ['Завершилось акций', num(s.ended)],
    ['Началось за период', num(s.started)],
    ['Идёт сейчас', num(s.active_now)],
    ['Средняя скидка', s.avg_discount_pct != null ? pct(s.avg_discount_pct) : '—'],
    ['Средняя длительность', days(s.avg_duration_days)],
    ['Товаров с повторной акцией', s.repeat_share_pct != null ? `${num(s.repeated_items)} из ${num(s.items)} · ${pct(s.repeat_share_pct)}` : '—'],
    ['Перерыв между акциями', s.avg_repeat_gap_days != null ? `≈ ${days(s.avg_repeat_gap_days)}` : '—'],
  ];
  return `
    <div class="card pstat">
      <div class="pstat__head"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}
        <small class="faint">наблюдаем с ${esc(dateYear(s.observed_since))}</small></div>
      <dl class="kv kv--tight">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd class="num">${esc(v)}</dd>`).join('')}</dl>
    </div>`;
}

function archiveRow(it) {
  const img = it.image_url ? `<img src="${esc(it.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : '<span class="noimg">Нет фото</span>';
  const period = `${it.start_known ? esc(dateShort(it.started_at)) : `<span title="Акция уже шла, когда мы начали наблюдение">до ${esc(dateShort(it.started_at))}</span>`} — ${esc(dateShort(it.ended_at))}`;
  const repeat = it.promos_total > 1
    ? `${num(it.promos_total)} ${plural(it.promos_total, 'акция', 'акции', 'акций')}${it.avg_gap_days != null ? `, в среднем раз в ${days(it.avg_gap_days)}` : ''}`
    : 'первая наблюдаемая акция';
  return `
    <div class="arow">
      <a class="arow__img" href="/product/${it.product_id}" data-link tabindex="-1" aria-hidden="true">${img}</a>
      <div class="arow__main">
        <a class="arow__name" href="/product/${it.product_id}" data-link>${esc(it.name)}</a>
        <div class="arow__meta">
          <span class="store-tag"><i class="store-dot" style="background:${esc(it.store_color)}"></i>${esc(it.store_name)}</span>
          ${it.size_text ? `<span>${esc(it.size_text)}</span>` : ''}
          <span class="num">${period}${it.duration_days != null && it.start_known ? ` · ${days(it.duration_days)}` : ''}</span>
          <span>${esc(repeat)}</span>
          ${it.running_again ? '<span class="badge badge--soft">снова по акции</span>' : ''}
        </div>
      </div>
      <div class="arow__price">
        <b class="num">${money(it.price)}</b>
        ${it.old_price ? `<s class="num">${money(it.old_price)}</s>` : ''}
        ${it.discount_pct ? `<span class="badge badge--muted">−${pct(it.discount_pct)}</span>` : ''}
      </div>
    </div>`;
}

export async function viewPromos(ctx) {
  document.title = 'Архив акций — TomenBaga';
  const meta = await ctx.getMeta();
  const stores = kindStores(meta.stores, 'grocery');  // архив акций — только продуктовые магазины
  const qs = new URLSearchParams(location.search);
  let period = Number(qs.get('days')) || 90;
  if (!PERIODS.some(([d]) => d === period)) period = 90;
  let store = qs.get('store') || '';
  if (store && !stores.some((s) => s.code === store)) store = '';
  let q = qs.get('q') || '';

  ctx.app.innerHTML = `
    <div class="page"><div class="container promos">
      <div class="results__head">
        <div><h1 class="results__title">Архив акций</h1>
          <div class="results__count">Завершившиеся скидки: как часто магазины проводят акции и повторяют их на те же товары</div></div>
        <div class="tabs" id="p-period" role="tablist">${PERIODS.map(([d, l]) => `<button type="button" data-days="${d}" class="${d === period ? 'is-active' : ''}">${l}</button>`).join('')}</div>
      </div>
      <div class="pstats" id="p-stats">${stores.map(() => '<div class="skeleton" style="height:250px"></div>').join('')}</div>
      <p class="chart-note" id="p-note"></p>

      <section class="section" id="p-top-wrap" hidden>
        <div class="section__head"><div><h2 class="section__title">Чаще всего по акции</h2>
          <p class="section__sub">Товары, на которые за период акция начиналась несколько раз</p></div></div>
        <div class="card panel" style="margin-top:0"><div class="table-wrap"><table class="table">
          <thead><tr><th>Товар</th><th>Магазин</th><th class="r">Акций</th><th class="r">В среднем раз в</th></tr></thead>
          <tbody id="p-top"></tbody></table></div></div>
      </section>

      <section class="section">
        <div class="section__head"><div><h2 class="section__title">Завершившиеся акции</h2>
          <p class="section__sub">Новые сверху. Цена — акционная цена в последний день акции</p></div></div>
        <div class="archive-tools">
          <div class="chips" id="p-stores">
            <button type="button" class="chip ${store ? '' : 'is-active'}" data-store="">Все магазины</button>
            ${stores.map((s) => `<button type="button" class="chip ${store === s.code ? 'is-active' : ''}" data-store="${esc(s.code)}"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</button>`).join('')}
          </div>
          <label class="search__box archive-search">${icons.search}<input type="search" id="p-q" maxlength="100" placeholder="Найти товар в архиве" aria-label="Поиск в архиве акций" value="${esc(q)}"></label>
        </div>
        <div class="results__count" id="p-count" style="margin:12px 0">Загрузка…</div>
        <div class="alist" id="p-list"></div>
        <div class="load-more" id="p-more"></div>
      </section>
    </div></div>`;

  const sync = () => {
    const u = new URLSearchParams();
    if (period !== 90) u.set('days', String(period));
    if (store) u.set('store', store);
    if (q) u.set('q', q);
    const s = u.toString();
    history.replaceState({}, '', `/promos${s ? '?' + s : ''}`);
  };

  const loadSummary = async () => {
    const box = ctx.app.querySelector('#p-stats');
    box.classList.add('is-loading');
    let d;
    try { d = await api(`/api/promos/summary?days=${period}`); } catch (e) {
      box.classList.remove('is-loading');
      box.innerHTML = `<div class="notice">${icons.info}<span>Не удалось загрузить статистику: ${esc(e.message)}</span></div>`;
      return;
    }
    box.classList.remove('is-loading');
    box.innerHTML = d.stores.map(storeCard).join('');
    const since = d.stores.map((s) => s.observed_since).filter(Boolean).sort()[0];
    ctx.app.querySelector('#p-note').textContent = `Считается по нашим наблюдениям за ${PERIODS.find(([x]) => x === period)[1].toLowerCase()}`
      + `${since ? `; акции собираем с ${dateYear(since)}, поэтому за более ранний срок данных нет` : ''}. `
      + '«Началось» и длительность учитываются только у акций, начало которых мы видели (а не тех, что уже шли при первом сборе). Если товар пропал из каталога магазина во время акции, акция считается завершённой в этот момент.';
    const top = d.top_repeated || [];
    const wrap = ctx.app.querySelector('#p-top-wrap');
    wrap.hidden = !top.length;
    ctx.app.querySelector('#p-top').innerHTML = top.map((t) => `<tr>
      <td><a class="tlink" href="/product/${t.product_id}" data-link>${esc(t.name)}</a></td>
      <td><span class="store-tag">${esc(ctx.storeName(t.store))}</span></td>
      <td class="r num">${num(t.promos)}</td><td class="r num">${t.avg_gap_days != null ? days(t.avg_gap_days) : '—'}</td></tr>`).join('');
  };

  let page = 1;
  const list = ctx.app.querySelector('#p-list');
  const more = ctx.app.querySelector('#p-more');
  const count = ctx.app.querySelector('#p-count');
  let seq = 0;
  const loadArchive = async (append) => {
    const my = ++seq;
    const u = new URLSearchParams({ page: String(page), page_size: '30' });
    if (store) u.set('store', store);
    if (q) u.set('q', q);
    if (!append) list.classList.add('is-loading');
    let d;
    try { d = await api(`/api/promos/archive?${u}`); } catch (e) {
      if (my !== seq) return;
      list.classList.remove('is-loading');
      list.innerHTML = `<div class="notice">${icons.info}<span>Не удалось загрузить архив: ${esc(e.message)}</span></div>`;
      return;
    }
    if (my !== seq) return;
    list.classList.remove('is-loading');
    count.textContent = `${num(d.total)} ${plural(d.total, 'завершившаяся акция', 'завершившиеся акции', 'завершившихся акций')}`;
    if (!d.total) {
      list.innerHTML = `<div class="empty"><div class="empty__title">Завершившихся акций не найдено</div><p>${q || store ? 'Попробуйте изменить запрос или выбрать другой магазин.' : 'Архив пополняется по мере того, как заканчиваются акции.'}</p></div>`;
      more.innerHTML = '';
      return;
    }
    const html = d.items.map(archiveRow).join('');
    if (append) list.insertAdjacentHTML('beforeend', html); else list.innerHTML = html;
    more.innerHTML = d.page < d.pages
      ? `<button class="btn btn--lg" type="button" id="p-more-btn">Показать ещё <span class="faint num">${num(d.total - d.page * d.page_size)}</span></button>` : '';
    const btn = more.querySelector('#p-more-btn');
    if (btn) btn.addEventListener('click', async () => {
      btn.disabled = true;
      btn.textContent = 'Загрузка…';
      page += 1;
      await loadArchive(true);
    });
  };

  ctx.app.querySelectorAll('#p-period button').forEach((b) => b.addEventListener('click', () => {
    ctx.app.querySelectorAll('#p-period button').forEach((x) => x.classList.toggle('is-active', x === b));
    period = Number(b.dataset.days);
    sync();
    loadSummary();
  }));
  ctx.app.querySelectorAll('#p-stores [data-store]').forEach((b) => b.addEventListener('click', () => {
    ctx.app.querySelectorAll('#p-stores [data-store]').forEach((x) => x.classList.toggle('is-active', x === b));
    store = b.dataset.store;
    page = 1;
    sync();
    loadArchive(false);
  }));
  const input = ctx.app.querySelector('#p-q');
  input.addEventListener('input', debounce(() => {
    q = input.value.trim();
    page = 1;
    sync();
    loadArchive(false);
  }, 400));

  await Promise.all([loadSummary(), loadArchive(false)]);
}
