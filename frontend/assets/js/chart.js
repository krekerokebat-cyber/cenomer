// График истории цен: ступенчатые линии (цена держится до следующего изменения),
// перекрестие с подсказкой, подписи на концах линий, табличный вид.
import { esc, money, dateTime, fmtDate, timeOnly, parseISO } from './lib.js';

const NS = 'http://www.w3.org/2000/svg';

function el(tag, attrs = {}, parent) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

function niceStep(range, count) {
  const raw = range / Math.max(1, count);
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  return step * mag;
}

// Превращает точки истории в отрезки [t0, t1, price, available]
export function buildSegments(series, domainEnd) {
  const pts = series.points.filter((p) => p.price != null);
  const segs = [];
  const changes = [];
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i];
    const t0 = parseISO(p.t).getTime();
    if (p.event === 'disappeared') {
      changes.push({ t: t0, price: p.price, event: p.event });
      break;
    }
    let t1;
    if (i + 1 < pts.length) t1 = parseISO(pts[i + 1].t).getTime();
    else t1 = series.is_active && series.last_checked_at ? parseISO(series.last_checked_at).getTime() : t0;
    t1 = Math.min(Math.max(t1, t0), domainEnd);
    segs.push({ t0, t1, price: p.price, old: p.old_price, available: p.available !== false });
    if (p.event !== 'carry') changes.push({ t: t0, price: p.price, event: p.event });
  }
  return { segs, changes };
}

export function renderPriceChart(root, data, { emptyText } = {}) {
  root.innerHTML = '';
  const series = (data.series || []).filter((s) => s.points && s.points.some((p) => p.price != null));
  if (!series.length) {
    root.innerHTML = `<div class="chart-empty">${esc(emptyText || 'Нет данных за выбранный период')}</div>`;
    return () => {};
  }
  const now = Date.now();
  const built = series.map((s) => ({ s, ...buildSegments(s, now) }));
  let tMin = Infinity;
  let tMax = -Infinity;
  let pMin = Infinity;
  let pMax = -Infinity;
  for (const b of built) {
    for (const g of b.segs) {
      tMin = Math.min(tMin, g.t0); tMax = Math.max(tMax, g.t1);
      pMin = Math.min(pMin, g.price); pMax = Math.max(pMax, g.price);
    }
    for (const c of b.changes) { tMin = Math.min(tMin, c.t); tMax = Math.max(tMax, c.t); }
  }
  if (!Number.isFinite(tMin)) {
    root.innerHTML = `<div class="chart-empty">${esc(emptyText || 'Нет данных')}</div>`;
    return () => {};
  }
  // Ось времени заканчивается «сейчас» (линии — на моменте последней проверки),
  // короткую историю показываем минимум за 2 часа, чтобы точки не слипались.
  if (built.some((b) => b.s.is_active)) tMax = Math.max(tMax, now);
  if (tMax - tMin < 2 * 3600e3) tMin = tMax - 2 * 3600e3;
  if (pMax - pMin < 1) { pMin -= Math.max(10, pMin * 0.05); pMax += Math.max(10, pMax * 0.05); }
  const pad = (pMax - pMin) * 0.12;
  let yLo = Math.max(0, pMin - pad);
  let yHi = pMax + pad;
  const step = niceStep(yHi - yLo, 4);
  yLo = Math.floor(yLo / step) * step;
  yHi = Math.ceil(yHi / step) * step;

  const wrap = document.createElement('div');
  wrap.className = 'chart';
  root.appendChild(wrap);
  const tip = document.createElement('div');
  tip.className = 'chart-tip';
  wrap.appendChild(tip);

  let cleanup = () => {};
  const draw = () => {
    wrap.querySelectorAll('svg').forEach((n) => n.remove());
    const W = wrap.clientWidth || 600;
    const H = wrap.clientHeight || 300;
    const ticksY = [];
    for (let v = yLo; v <= yHi + step / 2; v += step) ticksY.push(v);
    const labelW = Math.max(...ticksY.map((v) => money(v).length)) * 6.6 + 8;
    const M = { l: labelW, r: W < 480 ? 64 : 84, t: 12, b: 28 };
    const iw = Math.max(10, W - M.l - M.r);
    const ih = Math.max(10, H - M.t - M.b);
    const x = (t) => M.l + ((t - tMin) / (tMax - tMin)) * iw;
    const y = (v) => M.t + (1 - (v - yLo) / (yHi - yLo)) * ih;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': 'График истории цены' });
    wrap.insertBefore(svg, tip);

    for (const v of ticksY) {
      el('line', { class: 'grid-line', x1: M.l, x2: M.l + iw, y1: y(v), y2: y(v) }, svg);
      const tx = el('text', { class: 'tick', x: M.l - 10, y: y(v) + 4, 'text-anchor': 'end' }, svg);
      tx.textContent = money(v);
    }
    el('line', { class: 'axis-line', x1: M.l, x2: M.l + iw, y1: M.t + ih, y2: M.t + ih }, svg);
    const span = tMax - tMin;
    const short = span < 2 * 86400e3;
    const fmtTick = (d) => (short ? `${fmtDate(d)}, ${timeOnly(d)}` : fmtDate(d));
    const tickW = fmtTick(new Date(tMax)).length * 6.6 + 24; // ширина подписи с отступом
    const nX = Math.max(1, Math.min(6, Math.floor(iw / tickW)));
    for (let i = 0; i <= nX; i++) {
      const t = tMin + (span * i) / nX;
      const tx = el('text', { class: 'tick', x: x(t), y: H - 8, 'text-anchor': i === 0 ? 'start' : i === nX ? 'end' : 'middle' }, svg);
      tx.textContent = fmtTick(new Date(t));
    }

    const ends = [];
    for (const b of built) {
      const color = b.s.color || '#999';
      // отрезки: доступные — сплошные, «нет в наличии» — пунктир
      const groups = [];
      for (const g of b.segs) {
        const last = groups[groups.length - 1];
        if (last && last.available === g.available) last.items.push(g);
        else groups.push({ available: g.available, items: [g] });
      }
      for (const grp of groups) {
        let d = '';
        grp.items.forEach((g, i) => {
          const X0 = x(g.t0); const X1 = x(g.t1); const Y = y(g.price);
          d += i === 0 ? `M${X0},${Y}` : `V${Y}`;
          d += `H${X1}`;
        });
        const path = el('path', { d, class: `series series-path${grp.available ? '' : ' series--off'}`, stroke: color }, svg);
        try { path.style.setProperty('--len', path.getTotalLength()); } catch { /* old browsers */ }
      }
      for (const c of b.changes) {
        if (c.event === 'carry') continue;
        const gone = c.event === 'disappeared';
        const m = el('circle', { class: 'marker', cx: x(c.t), cy: y(c.price), r: 4, fill: color }, svg);
        if (gone) { m.style.fill = 'var(--surface-1)'; m.style.stroke = color; } // полый кружок под цвет темы
      }
      const lastSeg = b.segs[b.segs.length - 1];
      if (lastSeg && b.s.is_active) ends.push({ y: y(lastSeg.price), x: x(lastSeg.t1), price: lastSeg.price, color });
    }
    // подписи на концах линий без наложений
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 16) ends[i].y = ends[i - 1].y + 16;
    for (const e of ends) {
      el('circle', { cx: M.l + iw + 10, cy: e.y, r: 3.5, fill: e.color }, svg);
      const t = el('text', { class: 'end-label', x: M.l + iw + 18, y: e.y + 4 }, svg);
      t.textContent = money(e.price);
    }

    // слой наведения
    const cross = el('line', { class: 'crosshair', y1: M.t, y2: M.t + ih, x1: -10, x2: -10, visibility: 'hidden' }, svg);
    const dots = built.map((b) => el('circle', { r: 5, fill: b.s.color, class: 'marker', visibility: 'hidden' }, svg));
    const hit = el('rect', { x: M.l, y: M.t, width: iw, height: ih, fill: 'transparent' }, svg);
    const hide = () => { cross.setAttribute('visibility', 'hidden'); dots.forEach((d) => d.setAttribute('visibility', 'hidden')); tip.classList.remove('is-visible'); };
    const move = (ev) => {
      const rect = svg.getBoundingClientRect();
      const px = ((ev.touches ? ev.touches[0].clientX : ev.clientX) - rect.left) * (W / rect.width);
      const t = tMin + ((Math.min(Math.max(px, M.l), M.l + iw) - M.l) / iw) * span;
      const X = x(t);
      cross.setAttribute('x1', X); cross.setAttribute('x2', X); cross.setAttribute('visibility', 'visible');
      const rows = [];
      built.forEach((b, i) => {
        const g = b.segs.find((s) => t >= s.t0 && t <= s.t1);
        if (!g) { dots[i].setAttribute('visibility', 'hidden'); return; }
        dots[i].setAttribute('cx', X); dots[i].setAttribute('cy', y(g.price)); dots[i].setAttribute('visibility', 'visible');
        rows.push({ name: b.s.store_name, color: b.s.color, price: g.price, old: g.old, available: g.available });
      });
      if (!rows.length) { tip.classList.remove('is-visible'); return; }
      rows.sort((a, b) => a.price - b.price);
      tip.innerHTML = `<div class="chart-tip__date">${esc(dateTime(new Date(t).toISOString()))}</div>` + rows.map((r) => `
        <div class="chart-tip__row"><span><i class="store-dot" style="background:${r.color}"></i>${esc(r.name)}</span>
        <b>${money(r.price)}</b></div>${r.old ? `<div class="chart-tip__row"><span style="padding-left:15px">без скидки</span><span>${money(r.old)}</span></div>` : ''}
        ${r.available ? '' : '<div class="chart-tip__row"><span style="padding-left:15px">нет в наличии</span></div>'}`).join('');
      tip.classList.add('is-visible');
      const tw = tip.offsetWidth;
      const left = (X / W) * rect.width;
      let pos = left + 14;
      if (pos + tw > rect.width) pos = left - tw - 14;
      tip.style.left = `${Math.max(0, pos)}px`;
      tip.style.top = '8px';
    };
    hit.addEventListener('mousemove', move);
    hit.addEventListener('mouseleave', hide);
    hit.addEventListener('touchstart', move, { passive: true });
    hit.addEventListener('touchmove', move, { passive: true });
    hit.addEventListener('touchend', hide);
  };
  draw();
  let rw = wrap.clientWidth;
  const ro = new ResizeObserver(() => { if (Math.abs(wrap.clientWidth - rw) > 4) { rw = wrap.clientWidth; draw(); } });
  ro.observe(wrap);
  cleanup = () => ro.disconnect();
  return cleanup;
}

export function historyTable(data) {
  const rows = [];
  for (const s of data.series || []) {
    for (const p of s.points) {
      if (p.event === 'carry' || p.price == null) continue;
      rows.push({ t: p.t, store: s.store_name, color: s.color, price: p.price, old: p.old_price, event: p.event, available: p.available });
    }
  }
  rows.sort((a, b) => (a.t < b.t ? 1 : -1));
  const ev = { initial: 'Начало наблюдения', price: 'Изменение цены', discount: 'Изменение скидки', availability: 'Наличие', disappeared: 'Исчез из каталога', reappeared: 'Снова в продаже' };
  if (!rows.length) return '<div class="chart-empty">Нет записей</div>';
  return `<div class="table-wrap"><table class="table"><thead><tr><th>Дата</th><th>Магазин</th><th class="r">Цена</th><th class="r">Без скидки</th><th>Событие</th></tr></thead><tbody>${rows.map((r) => `
    <tr><td class="num">${esc(dateTime(r.t))}</td><td><span class="store-tag"><i class="store-dot" style="background:${r.color}"></i>${esc(r.store)}</span></td>
    <td class="r num">${money(r.price)}</td><td class="r num faint">${r.old ? money(r.old) : '—'}</td>
    <td class="muted">${esc(ev[r.event] || r.event)}${r.available === false && r.event !== 'disappeared' ? ' · нет в наличии' : ''}</td></tr>`).join('')}</tbody></table></div>`;
}
