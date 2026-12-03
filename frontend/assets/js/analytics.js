// Раздел «Аналитика рынка»: кто чаще снижает цены, стоимость корзины, что дорожает, честность акций.
import { api, esc, money, num, plural, icons, dateShort, dateTime, attachTips } from './lib.js';
import { renderLineChart } from './linechart.js';

const nf1 = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 0, maximumFractionDigits: 2 });
const signed = (v, f = nf1) => (v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${f.format(Math.abs(v))}%`);
const share = (a, b) => (b ? (a / b) * 100 : 0);
const PERIODS = [[7, '7 дней'], [30, '30 дней'], [90, '90 дней']];
const STATUS = [
  ['real', 'настоящая скидка', 'var(--ok)'],
  ['inflated', 'меньше заявленной', 'var(--warn)'],
  ['no_drop', 'цена не снизилась', 'var(--err)'],
  ['unverified', 'не с чем сравнить', 'var(--text-3)'],
];

export async function viewAnalytics(ctx) {
  const { app, state } = ctx;
  document.title = 'Аналитика рынка — TomenBaga';
  const qs = new URLSearchParams(location.search);
  let days = Number(qs.get('days')) || 30;
  if (!PERIODS.some(([d]) => d === days)) days = 30;
  await ctx.getMeta();

  app.innerHTML = `
    <div class="page"><div class="container analytics">
      <div class="results__head">
        <div><h1 class="results__title">Аналитика рынка</h1>
          <div class="results__count" id="an-sub">Загрузка…</div></div>
        <div class="tabs" id="an-period" role="tablist" aria-label="Период">
          ${PERIODS.map(([d, l]) => `<button type="button" role="tab" data-days="${d}" class="${d === days ? 'is-active' : ''}" aria-selected="${d === days}">${l}</button>`).join('')}
        </div>
      </div>
      <div id="an-body"><div class="skeleton" style="height:520px"></div></div>
    </div></div>`;

  const body = app.querySelector('#an-body');
  let seq = 0;
  let stopChart = () => {};
  state.cleanup.push(() => stopChart());

  const load = async () => {
    const my = ++seq;
    body.classList.add('is-loading');
    let data;
    try {
      data = await api(`/api/analytics?days=${days}`);
    } catch (e) {
      if (my === seq) body.innerHTML = `<div class="notice">${icons.info}<span>Не удалось загрузить аналитику: ${esc(e.message)}</span></div>`;
      return;
    }
    if (my !== seq) return;
    body.classList.remove('is-loading');
    stopChart();
    stopChart = render(body, data, ctx);
    app.querySelector('#an-sub').textContent = data.observed_since
      ? `По истории цен, которую сервис собирает с ${dateShort(data.observed_since)} · расчёт ${dateTime(data.generated_at)}`
      : 'История цен ещё не собрана';
  };

  app.querySelectorAll('#an-period button').forEach((b) => b.addEventListener('click', () => {
    days = Number(b.dataset.days);
    app.querySelectorAll('#an-period button').forEach((x) => {
      x.classList.toggle('is-active', x === b);
      x.setAttribute('aria-selected', x === b ? 'true' : 'false');
    });
    history.replaceState({}, '', `/analytics${days === 30 ? '' : `?days=${days}`}`);
    load();
  }));
  await load();
}

function render(body, data, ctx) {
  const stores = data.stores.filter((s) => s.active_offers > 0 || s.period_from);
  const withPeriod = stores.filter((s) => s.period_from);
  const tot = (f) => stores.reduce((a, s) => a + f(s), 0);
  const drops = tot((s) => s.moves.drops);
  const rises = tot((s) => s.moves.rises);
  const regUp = tot((s) => (s.regular ? s.regular.up : 0));
  const regDown = tot((s) => (s.regular ? s.regular.down : 0));
  const checked = tot((s) => s.discounts.real + s.discounts.inflated + s.discounts.no_drop);
  const honest = tot((s) => s.discounts.real);
  const discounted = tot((s) => s.discounts.discounted);

  const periodNote = (() => {
    const from = withPeriod.map((s) => s.period_from).sort()[0];
    if (!from) return '';
    const asked = new Date(data.since).getTime();
    return new Date(from).getTime() > asked + 3600e3
      ? `<div class="notice">${icons.info}<span>Наблюдение ведётся недавно, поэтому период фактически начинается ${esc(dateTime(from))}, а не ${data.days} дней назад. С каждым днём выводы будут точнее.</span></div>`
      : '';
  })();

  // ---------------------------------------------------------------- кто чаще снижает цены
  const moveRows = [...stores].sort((a, b) => share(b.moves.items_down, b.active_offers) - share(a.moves.items_down, a.active_offers));
  const maxShare = Math.max(1, ...moveRows.map((s) => share(s.moves.items_down, s.active_offers)));
  const moveRow = (s) => {
    const m = s.moves;
    const sh = share(m.items_down, s.active_offers);
    const tip = `${s.name}\nСнизили цену: ${num(m.items_down)} из ${num(s.active_offers)} (${nf1.format(sh)}%)\nСнижений: ${num(m.drops)}, из них начало акций: ${num(m.promo_starts)}\nПовышений: ${num(m.rises)}, из них конец акций: ${num(m.promo_ends)}`;
    return `
      <div class="mrow" tabindex="0" data-tip="${esc(tip)}">
        <div class="mrow__name"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</div>
        <div class="mrow__bar">${sh > 0 ? `<i style="width:${Math.max(1.5, (sh / maxShare) * 100)}%;background:${esc(s.color)}"></i>` : ''}</div>
        <div class="mrow__val num">${nf1.format(sh)}%</div>
        <div class="mrow__sub">${num(m.drops)} ${plural(m.drops, 'снижение', 'снижения', 'снижений')}${m.avg_drop_pct != null ? ` в среднем на ${nf1.format(m.avg_drop_pct)}%` : ''} · ${num(m.rises)} ${plural(m.rises, 'повышение', 'повышения', 'повышений')} · начало акций ${num(m.promo_starts)}, конец ${num(m.promo_ends)}</div>
      </div>`;
  };

  // ---------------------------------------------------------------- стоимость корзины (индекс)
  const idxStores = stores.filter((s) => s.index && s.index.points.length > 1);
  const idxTable = idxStores.map((s) => `<tr><td><span class="store-tag"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</span></td>
    <td class="r num">${num(s.index.panel)}</td><td class="r num">${num(s.index.changed)}</td><td class="r num">${signed(s.index.change_pct, nf2)}</td></tr>`).join('');

  // ---------------------------------------------------------------- что дорожает
  const cats = data.categories.slice(0, 10);
  const catRows = cats.map((c) => `<tr>
    <td>${c.slug ? `<a href="/catalog?category=${esc(c.slug)}" data-link>${esc(c.name)}</a>` : esc(c.name)}</td>
    <td class="r num">${num(c.panel)}</td><td class="r num">${num(c.up)}</td><td class="r num">${num(c.down)}</td>
    <td class="r num"><b>${signed(c.avg_change_pct, nf2)}</b></td></tr>`).join('');
  const riserRow = (r) => `
    <a class="rrow" href="/product/${r.product_id}" data-link>
      <span class="rrow__img">${r.image_url ? `<img src="${esc(r.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : ''}</span>
      <span class="rrow__name">${esc(r.name)}<small><i class="store-dot" style="background:${esc((ctx.storeInfo(r.store) || {}).color || '#888')}"></i>${esc(ctx.storeName(r.store))}${r.size_text ? ` · ${esc(r.size_text)}` : ''}</small></span>
      <span class="rrow__price num"><s>${money(r.from)}</s> → ${money(r.to)}</span>
      <span class="rrow__chg num">${signed(r.change_pct)}</span>
    </a>`;

  // ---------------------------------------------------------------- честность акций
  const discStores = stores.filter((s) => s.discounts.discounted > 0);
  const discRow = (s) => {
    const d = s.discounts;
    const segs = STATUS.map(([k, label, color]) => ({ k, label, color, n: d[k] })).filter((x) => x.n > 0);
    const verified = d.real + d.inflated + d.no_drop;
    return `
      <div class="drow">
        <div class="drow__head">
          <span class="store-tag" style="color:var(--text);font-size:calc(14px * var(--fz))"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</span>
          <span class="muted">${num(d.discounted)} ${plural(d.discounted, 'товар', 'товара', 'товаров')} со скидкой${d.avg_claimed_pct != null ? ` · в среднем −${nf1.format(d.avg_claimed_pct)}% на ярлыке` : ''}</span>
        </div>
        <div class="segbar" role="img" aria-label="${esc(segs.map((x) => `${x.label}: ${x.n}`).join(', '))}">
          ${segs.map((x) => `<i tabindex="0" style="flex:${x.n};background:${x.color}" data-tip="${esc(`${s.name}: ${x.label}\n${num(x.n)} из ${num(d.discounted)} (${nf1.format(share(x.n, d.discounted))}%)`)}"></i>`).join('')}
        </div>
        <div class="drow__nums">
          ${STATUS.map(([k, label]) => `<span><i class="sw sw--${k}"></i>${esc(label)}: <b class="num">${num(d[k])}</b></span>`).join('')}
        </div>
        <div class="drow__note faint">${verified ? `Проверено ${num(verified)} из ${num(d.discounted)}: честных ${nf1.format(share(d.real, verified))}%.` : 'Проверить пока нечего: нужна история цен до начала акций.'}
          ${d.compared ? ` Среди товаров, которые есть и в других магазинах, акционная цена здесь самая низкая у ${num(d.cheapest)} из ${num(d.compared)}.` : ''}
          ${['magnum', 'astore'].includes(s.code) ? ` ${esc(s.name)} публикует только акционные товары — цену до акции увидеть можно, только если товар уже был в каталоге раньше.` : ''}</div>
      </div>`;
  };

  body.innerHTML = `
    ${periodNote}
    <div class="stats-row stats-row--an">
      <div class="stat"><div class="stat__value">${num(drops)}</div><div class="stat__label">${plural(drops, 'снижение', 'снижения', 'снижений')} цен за период</div></div>
      <div class="stat"><div class="stat__value">${num(rises)}</div><div class="stat__label">${plural(rises, 'повышение', 'повышения', 'повышений')} цен</div></div>
      <div class="stat"><div class="stat__value">${num(regUp)}</div><div class="stat__label">${plural(regUp, 'товар', 'товара', 'товаров')} подорожали без учёта акций (подешевели — ${num(regDown)})</div></div>
      <div class="stat"><div class="stat__value">${checked ? `${nf1.format(share(honest, checked))}%` : '—'}</div><div class="stat__label">${checked ? `честных скидок среди проверенных (${num(checked)} из ${num(discounted)})` : `скидок пока не проверить — нужна история до начала акций`}</div></div>
    </div>

    <section class="section">
      <div class="section__head"><div><h2 class="section__title">Кто чаще снижает цены</h2>
        <p class="section__sub">Доля товаров магазина, у которых за период снижалась цена (включая начало акций)</p></div></div>
      <div class="card panel"><div class="mlist">${moveRows.map(moveRow).join('')}</div>
        <p class="chart-note">Magnum и A-Store публикуют только акционные товары: товары появляются и исчезают вместе с акциями, поэтому снижений внутри их каталогов почти не бывает.</p></div>
    </section>

    <section class="section">
      <div class="section__head"><div><h2 class="section__title">Как меняется стоимость корзины</h2>
        <p class="section__sub">Индекс цен: как изменилась цена тех же товаров, что продавались в начале периода (с учётом акций)</p></div></div>
      <div class="card panel">
        ${idxStores.length ? `<div class="legend">${idxStores.map((s) => `<span class="legend__item"><i class="legend__swatch" style="background:${esc(s.color)}"></i>${esc(s.name)} <small class="num">${signed(s.index.change_pct, nf2)}</small></span>`).join('')}</div>` : ''}
        <div id="an-index"></div>
        <p class="chart-note">0% — уровень цен в начале периода. Для каждого товара берётся отношение цены сейчас к цене в начале периода, затем среднее по всем товарам магазина: так дорогие товары не перевешивают дешёвые.</p>
        ${idxTable ? `<details class="table-toggle"><summary>Показать таблицей</summary><div class="table-wrap"><table class="table"><thead><tr><th>Магазин</th><th class="r">Товаров в расчёте</th><th class="r">Цена менялась</th><th class="r">Изменение</th></tr></thead><tbody>${idxTable}</tbody></table></div></details>` : ''}
      </div>
    </section>

    <section class="section">
      <div class="section__head"><div><h2 class="section__title">Что дорожает быстрее</h2>
        <p class="section__sub">Регулярная цена — без учёта акций: старая цена, если идёт акция, иначе текущая</p></div></div>
      <div class="an-grid">
        <div class="card panel">
          <div class="panel__head"><h3 class="panel__title">Категории</h3></div>
          ${catRows ? `<div class="table-wrap"><table class="table"><thead><tr><th>Категория</th><th class="r">Товаров</th><th class="r">Подорожали</th><th class="r">Подешевели</th><th class="r">В среднем</th></tr></thead><tbody>${catRows}</tbody></table></div>` : `<div class="notice">${icons.info}<span>Пока недостаточно истории.</span></div>`}
        </div>
        <div class="card panel">
          <div class="panel__head"><h3 class="panel__title">Подорожали сильнее всего</h3></div>
          ${data.risers.length ? `<div class="rlist">${data.risers.map(riserRow).join('')}</div>` : `<div class="notice">${icons.info}<span>За период регулярные цены не выросли больше чем на 1%.</span></div>`}
        </div>
      </div>
    </section>

    <section class="section">
      <div class="section__head"><div><h2 class="section__title">Где акции настоящие</h2>
        <p class="section__sub">Акционную цену сравниваем не со старой ценой на ярлыке, а с самой низкой ценой товара за ${data.method.discount_window_days} дней до начала акции — по нашей истории</p></div></div>
      <div class="card panel">
        <div class="legend">${STATUS.map(([k, label]) => `<span class="legend__item"><i class="sw sw--${k}"></i>${esc(label)}</span>`).join('')}</div>
        <div class="dlist">${discStores.length ? discStores.map(discRow).join('') : `<div class="notice">${icons.info}<span>Сейчас нет товаров со скидкой.</span></div>`}</div>
        <p class="chart-note">«Меньше заявленной» — реальное снижение меньше процента на ярлыке больше чем на ${num(data.method.discount_tolerance_pp)} п.п. «Не с чем сравнить» — товар появился в каталоге уже со скидкой или до акции его наблюдали меньше суток. Так же считают скидки в Евросоюзе: от самой низкой цены за 30 дней до акции.</p>
      </div>
      <h3 class="subhead">Проверенные скидки</h3>
      ${data.real_discounts.length ? `<div class="grid">${data.real_discounts.map((p) => ctx.cardHTML(p)).join('')}</div>`
        : `<div class="notice">${icons.info}<span>Пока нет скидок, которые удалось проверить: для этого товар должен продаваться без акции хотя бы сутки до её начала. Список заполнится по мере накопления истории.</span></div>`}
    </section>`;

  const hideTips = attachTips(body);
  let stop = () => {};
  const box = body.querySelector('#an-index');
  if (idxStores.length) {
    stop = renderLineChart(box, idxStores.map((s) => ({
      name: s.name, color: s.color, points: s.index.points.map((p) => ({ t: p.t, v: p.value - 100 })),
    })), { format: (v) => signed(v, nf2), zero: 0, ariaLabel: 'Изменение индекса цен по магазинам' });
  } else {
    box.innerHTML = '<div class="chart-empty">Недостаточно истории для расчёта: нужны цены в начале и в конце периода</div>';
  }
  return () => { stop(); hideTips(); };
}
