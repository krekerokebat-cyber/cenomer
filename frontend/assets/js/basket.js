// Умная корзина: стоимость списка покупок в каждом магазине и самый дешёвый вариант.
import { api, esc, money, plural, icons, dateTime, dateShort, getBasket, setBasket, setBasketQty, attachTips } from './lib.js';
import { scopeCodes, KINDS, kindStores } from './settings.js';

export async function viewBasket(ctx) {
  const { app, state } = ctx;
  document.title = 'Корзина — TomenBaga';
  const meta = await ctx.getMeta();
  // «Мои магазины» из настроек: корзина считается только по ним. Выбор свой в каждом разделе
  // (продукты, техника); в разделе без ограничения учитываются все его магазины.
  const byKind = KINDS.map(([k]) => { const st = kindStores(meta.stores, k); return [st, scopeCodes(st)]; });
  const codes = byKind.some(([, c]) => c) ? byKind.flatMap(([st, c]) => c || st.map((s) => s.code)) : null;
  const scopeQ = codes ? `scope=${encodeURIComponent(codes.join(','))}` : '';
  const chosenNames = byKind.flatMap(([st, c]) => (c ? st.filter((s) => c.includes(s.code)).map((s) => s.name) : []));
  const scopeNote = codes
    ? `<a class="chip chip--scope" href="/settings#stores" data-link title="Изменить в настройках">Только мои магазины: ${esc(chosenNames.join(', '))} ${icons.settings}</a>`
    : '';
  let seq = 0;
  let subsCache = { key: null, items: {} };

  const render = async () => {
    const items = getBasket();
    const my = ++seq;
    if (!items.length) {
      app.innerHTML = `
        <div class="page"><div class="container">
          <h1 class="results__title">Корзина</h1>
          <div class="empty">
            <div class="empty__title">Корзина пуста</div>
            <p>Добавляйте товары кнопкой «+» на карточке или «Добавить в корзину» на странице товара —<br>мы посчитаем, сколько весь список стоит в каждом магазине и как купить его дешевле.</p>
            <a class="btn btn--primary" href="/catalog" data-link>Перейти в каталог</a>
          </div>
        </div></div>`;
      return;
    }
    if (!app.querySelector('.basket')) {
      app.innerHTML = `<div class="page"><div class="container"><div class="skeleton" style="height:420px"></div></div></div>`;
    } else {
      app.querySelector('.basket').classList.add('is-loading');
    }
    const res = await api(`/api/basket?items=${items.map((x) => `${x.id}:${x.qty}`).join(',')}${scopeQ ? '&' + scopeQ : ''}`);
    if (my !== seq) return;
    draw(res);
  };

  const draw = (res) => {
    const n = res.items.length;
    const stores = [...res.stores].sort((a, b) => b.available - a.available || a.total - b.total);
    const opt = res.optimal;
    const bestSingle = res.best_single;
    const storeName = (code) => ctx.storeName(code);
    const color = (code) => (ctx.storeInfo(code) || {}).color || '#888';

    // Главный вывод
    let head;
    if (!opt.available) {
      head = { title: 'Ни одного товара сейчас нет в продаже', sub: 'Цены появятся, когда товары снова будут в каталогах магазинов.' };
    } else if (bestSingle && res.savings_vs_single > 0 && opt.split.length > 1) {
      head = {
        title: `Выгоднее купить в ${opt.split.length} ${plural(opt.split.length, 'магазине', 'магазинах', 'магазинах')}: ${money(opt.total)}`,
        sub: `Это на ${money(res.savings_vs_single)} дешевле, чем всё в ${storeName(bestSingle.store)} (${money(bestSingle.total)}).`,
      };
    } else if (bestSingle) {
      head = { title: `Дешевле всего — всё в ${storeName(bestSingle.store)}: ${money(bestSingle.total)}`, sub: 'Разделять покупку по магазинам не выгоднее.' };
    } else {
      const parts = opt.split.map((s) => `${storeName(s.store)} — ${s.count} ${plural(s.count, 'товар', 'товара', 'товаров')}`).join(', ');
      head = {
        title: `Самый дешёвый вариант: ${money(opt.total)}`,
        sub: `Ни в одном магазине нет всего списка сразу. Покупка по лучшим ценам: ${parts}.${opt.missing.length ? ` Сейчас нет в продаже: ${opt.missing.length} ${plural(opt.missing.length, 'товар', 'товара', 'товаров')}.` : ''}`,
      };
    }

    const maxTotal = Math.max(...stores.map((s) => s.total || 0), opt.total || 0, 1);
    const storeRow = (s) => {
      const pctW = Math.max(2, (s.total / maxTotal) * 100);
      const tip = `${s.name}\nИтого: ${money(s.total)}\nЕсть ${s.available} из ${n}${s.missing.length ? `\nНет: ${s.missing.length}` : ''}`;
      return `
        <div class="mrow" tabindex="0" data-tip="${esc(tip)}">
          <div class="mrow__name"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}
            ${s.complete ? '<span class="badge badge--ok">весь список</span>' : `<span class="badge badge--muted">${s.available} из ${n}</span>`}</div>
          <div class="mrow__bar">${s.available ? `<i style="width:${pctW}%;background:${esc(s.color)}"></i>` : ''}</div>
          <div class="mrow__val num">${s.available ? money(s.total) : '—'}</div>
        </div>`;
    };
    const optRow = `
      <div class="mrow mrow--opt" tabindex="0" data-tip="${esc(`Лучшие цены по ${codes ? 'вашим' : 'всем'} магазинам\nИтого: ${money(opt.total)}\nЕсть ${opt.available} из ${n}`)}">
        <div class="mrow__name"><i class="store-dot" style="background:var(--accent)"></i>По лучшим ценам
          <span class="badge badge--muted">${opt.available} из ${n}</span></div>
        <div class="mrow__bar mrow__bar--split">${opt.split.map((s) => `<i style="width:${Math.max(1, (s.total / maxTotal) * 100)}%;background:${esc(color(s.store))}"></i>`).join('')}</div>
        <div class="mrow__val num"><b>${money(opt.total)}</b></div>
      </div>`;

    const itemRow = (it) => {
      const q = it.qty;
      if (!it.found) {
        return `<div class="bitem is-missing"><div class="bitem__img"><span class="noimg">—</span></div>
          <div class="bitem__body"><div class="bitem__name">Товар больше не найден</div><div class="bitem__meta faint">Он удалён из каталога сервиса</div></div>
          <div class="bitem__qty"></div><div class="bitem__price"></div>
          <button class="btn btn--ghost btn--sm" data-rm="${it.requested_id}" aria-label="Убрать">${icons.close}</button></div>`;
      }
      // связь «в ассортименте»: акция без указания вкуса или самый дешёвый из вариантов другого магазина
      const tag = (o) => (!o.link ? ''
        : o.link.kind === 'variants'
          ? ` <small title="Самый дешёвый из вариантов того же бренда и фасовки">${o.link.count > 1 ? `из ${o.link.count} ${plural(o.link.count, 'варианта', 'вариантов', 'вариантов')}` : 'похожий вариант'}</small>`
          : ' <small title="Акция на несколько вкусов или видов — какие именно, магазин не указывает">в ассортименте</small>');
      // при равной цене в нескольких магазинах выделяются все они
      const offers = it.offers.map((o) => `<span class="bitem__offer ${it.best_price != null && Math.abs(o.price - it.best_price) < 0.005 ? 'is-best' : ''}"><i class="store-dot" style="background:${esc(color(o.store))}"></i>${esc(storeName(o.store))} <b class="num">${money(o.price)}</b>${o.old_price ? ` <s class="num">${money(o.old_price)}</s>` : ''}${o.promo_ends ? ` <small>до ${esc(dateShort(o.promo_ends))}</small>` : ''}${tag(o)}</span>`).join('');
      // страница товара в магазине, где он дешевле всего (для связи «в ассортименте» — страница акции или варианта)
      const best = it.offers.find((o) => o.store === it.best_store);
      const open = best && best.url
        ? `<a class="btn btn--sm bitem__open" href="${esc(best.url)}" target="_blank" rel="noopener noreferrer nofollow" title="Страница товара на сайте магазина" data-track-store="${esc(best.store)}" data-track-product="${it.product_id}">Открыть в ${esc(storeName(best.store))} ${icons.ext}</a>`
        : '';
      return `
        <div class="bitem ${it.best_store ? '' : 'is-missing'}">
          <a class="bitem__img" href="/product/${it.product_id}" data-link>${it.image_url ? `<img src="${esc(it.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : '<span class="noimg">Нет фото</span>'}</a>
          <div class="bitem__body">
            <a class="bitem__name" href="/product/${it.product_id}" data-link>${esc(it.name)}</a>
            <div class="bitem__meta">${it.size_text ? `<span class="faint">${esc(it.size_text)}</span>` : ''}${offers || '<span class="faint">Сейчас нет в продаже ни в одном магазине</span>'}</div>
            ${open}
          </div>
          <div class="stepper" role="group" aria-label="Количество">
            <button type="button" class="btn btn--sm" data-q="${it.requested_id}" data-d="-1" aria-label="Меньше">${icons.minus}</button>
            <span class="num">${q}</span>
            <button type="button" class="btn btn--sm" data-q="${it.requested_id}" data-d="1" aria-label="Больше" ${q >= 99 ? 'disabled' : ''}>${icons.plus}</button>
          </div>
          <div class="bitem__price num">${it.line_total != null ? `<b>${money(it.line_total)}</b>${q > 1 ? `<small>${money(it.best_price)} × ${q}</small>` : ''}` : '—'}</div>
          <button class="btn btn--ghost btn--sm" data-rm="${it.requested_id}" aria-label="Убрать из корзины" title="Убрать">${icons.close}</button>
        </div>`;
    };

    const tableRows = stores.map((s) => `<tr><td><span class="store-tag"><i class="store-dot" style="background:${esc(s.color)}"></i>${esc(s.name)}</span></td>
      <td class="r num">${s.available ? money(s.total) : '—'}</td><td class="r num">${s.available} из ${n}</td></tr>`).join('');

    app.innerHTML = `
      <div class="page"><div class="container basket">
        <div class="results__head">
          <div><h1 class="results__title">Корзина</h1>
            <div class="results__count">${n} ${plural(n, 'товар', 'товара', 'товаров')}${res.last_checked_at ? ` · цены проверены ${esc(dateTime(res.last_checked_at))}` : ''}</div></div>
          <button class="btn btn--ghost btn--sm" id="clear-basket" type="button">Очистить корзину</button>
        </div>
        ${scopeNote ? `<div class="active-filters">${scopeNote}</div>` : ''}
        <div class="verdict ${bestSingle || opt.available ? '' : 'verdict--neutral'}">
          <div class="verdict__icon">${icons.cart}</div>
          <div><div class="verdict__title num">${esc(head.title)}</div><div class="verdict__sub">${esc(head.sub)}</div></div>
        </div>
        <section class="card panel">
          <div class="panel__head"><h2 class="panel__title">Стоимость списка в магазинах</h2></div>
          <div class="mlist">${optRow}${stores.map(storeRow).join('')}</div>
          <p class="chart-note">Для магазина считаются только товары, которые в нём сейчас продаются; «из» — сколько позиций списка там есть. Magnum и A-Store публикуют только акционные товары, поэтому обычно в них есть лишь часть списка.</p>
          <details class="table-toggle"><summary>Показать таблицей</summary>
            <div class="table-wrap"><table class="table"><thead><tr><th>Магазин</th><th class="r">Итого</th><th class="r">Товаров есть</th></tr></thead>
            <tbody><tr><td>По лучшим ценам</td><td class="r num">${money(opt.total)}</td><td class="r num">${opt.available} из ${n}</td></tr>${tableRows}</tbody></table></div>
          </details>
        </section>
        <section class="card panel">
          <div class="panel__head"><h2 class="panel__title">Товары</h2><span class="faint">Цена — лучшая из магазинов, где товар есть</span></div>
          <div class="blist">${res.items.map(itemRow).join('')}</div>
        </section>
        <div id="b-subs"></div>
      </div></div>`;

    loadSubstitutes(res.items);
    state.cleanup.push(attachTips(app));
    app.querySelectorAll('[data-q]').forEach((b) => b.addEventListener('click', () => {
      const id = Number(b.dataset.q);
      const cur = getBasket().find((x) => x.id === id);
      setBasketQty(id, (cur ? cur.qty : 1) + Number(b.dataset.d));
    }));
    app.querySelectorAll('[data-rm]').forEach((b) => b.addEventListener('click', () => setBasketQty(Number(b.dataset.rm), 0)));
    app.querySelector('#clear-basket').addEventListener('click', () => {
      if (window.confirm('Убрать из корзины все товары?')) setBasket([]);
    });
  };

  // ---- Замена бренда: похожий товар другого бренда, который дешевле в пересчёте на ту же фасовку
  const loadSubstitutes = async (items) => {
    const found = items.filter((it) => it.found && it.best_store);
    const key = found.map((it) => it.product_id).sort((a, b) => a - b).join(',');
    if (!key) return;
    if (subsCache.key !== key) {
      try {
        const r = await api(`/api/substitutes?ids=${key}`);
        subsCache = { key, items: r.items };
      } catch { return; }
    }
    const box = app.querySelector('#b-subs');
    if (!box || getBasket().length === 0) return;
    drawSubstitutes(box, found, subsCache.items);
  };

  const drawSubstitutes = (box, found, subs) => {
    // Замена считается по лучшим ценам всех магазинов. При «Моих магазинах» показываем её, только если
    // замена дешевле всего в одном из ваших магазинов и ваш товар сравнивался по той же цене, что в корзине —
    // иначе экономия была бы посчитана по ценам скрытых магазинов.
    const fits = (it, c) => !codes || (codes.includes(c.best_store)
      && Math.abs(c.match.equiv_price + c.match.savings_abs - it.best_price) < 0.01);
    const rows = found.map((it) => ({ it, c: subs[String(it.product_id)] })).filter((x) => x.c && fits(x.it, x.c));
    if (!rows.length) { box.innerHTML = ''; return; }
    const total = rows.reduce((s, { it, c }) => s + c.match.savings_abs * it.qty, 0);
    const color = (code) => (ctx.storeInfo(code) || {}).color || '#888';
    box.innerHTML = `
      <section class="card panel">
        <div class="panel__head">
          <h2 class="panel__title">${icons.swap}Замена бренда: можно сэкономить ещё ≈ ${money(Math.round(total))}</h2>
        </div>
        <p class="chart-note" style="margin-top:-6px">Похожие товары других брендов (тот же вид, жирность, близкая фасовка), которые дешевле в пересчёте на фасовку вашего товара. Экономия учитывает количество в корзине.</p>
        <div class="slist">${rows.map(({ it, c }) => {
          const m = c.match;
          const best = (c.offers || []).find((o) => o.store === c.best_store);
          return `
          <div class="sitem">
            <a class="bitem__img" href="/product/${c.id}" data-link>${c.image_url ? `<img src="${esc(c.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : '<span class="noimg">Нет фото</span>'}</a>
            <div class="sitem__body">
              <div class="sitem__from faint">Вместо «${esc(it.name)}» — ${money(it.best_price)}</div>
              <a class="bitem__name" href="/product/${c.id}" data-link>${esc(c.name)}</a>
              <div class="bitem__meta">
                ${c.size_text ? `<span class="faint">${esc(c.size_text)}</span>` : ''}
                ${best ? `<span class="bitem__offer is-best"><i class="store-dot" style="background:${esc(color(best.store))}"></i>${esc(best.store_name)} <b class="num">${money(best.price)}</b></span>` : ''}
                ${m.same_size ? '' : `<span>≈ ${money(m.equiv_price)} за ${esc(m.base_size_text)}</span>`}
                ${m.reasons && m.reasons.length ? `<span class="faint">${esc(m.reasons.join(' · '))}</span>` : ''}
              </div>
            </div>
            <div class="bitem__price num"><b class="sitem__save">−${money(Math.round(m.savings_abs * it.qty * 100) / 100)}</b><small>${m.same_size ? '' : 'в пересчёте · '}${Math.round(m.savings_pct)}%${it.qty > 1 ? ` · ×${it.qty}` : ''}</small></div>
            <button class="btn btn--sm" type="button" data-swap="${it.requested_id}" data-to="${c.id}">Заменить</button>
          </div>`;
        }).join('')}</div>
      </section>`;
    box.querySelectorAll('[data-swap]').forEach((b) => b.addEventListener('click', () => {
      const from = Number(b.dataset.swap);
      const to = Number(b.dataset.to);
      const list = getBasket();
      const i = list.findIndex((x) => x.id === from);
      if (i < 0) return;
      const j = list.findIndex((x) => x.id === to);
      if (j >= 0) { list[j].qty = Math.min(99, list[j].qty + list[i].qty); list.splice(i, 1); }
      else list[i] = { id: to, qty: list[i].qty };
      setBasket(list);
    }));
  };

  const onChange = () => { render().catch((e) => { app.innerHTML = `<div class="container page"><div class="error-box"><div class="empty__title">Не удалось посчитать корзину</div><p>${esc(e.message)}</p></div></div>`; }); };
  window.addEventListener('basket-change', onChange);
  state.cleanup.push(() => window.removeEventListener('basket-change', onChange));
  await render();
}
