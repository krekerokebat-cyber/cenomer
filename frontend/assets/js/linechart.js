// Линейный график для аналитики (индекс цен по магазинам): одна ось, линии 2px,
// перекрестие с подсказкой по всем линиям, подписи на концах линий (если не налезают).
import { esc, dateTime, fmtDate, timeOnly, parseISO } from './lib.js';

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

/**
 * series: [{ name, color, points: [{ t: ISO, v: number }] }]
 * opts: { format(v) — подпись значения, zero — значение базовой линии, ariaLabel }
 */
export function renderLineChart(root, series, opts = {}) {
  const format = opts.format || ((v) => String(v));
  root.innerHTML = '';
  const data = series
    .map((s) => ({ ...s, pts: s.points.map((p) => ({ t: parseISO(p.t).getTime(), v: p.v })).filter((p) => Number.isFinite(p.v)) }))
    .filter((s) => s.pts.length);
  if (!data.length) {
    root.innerHTML = `<div class="chart-empty">${esc(opts.emptyText || 'Нет данных за период')}</div>`;
    return () => {};
  }
  let tMin = Infinity; let tMax = -Infinity; let vMin = Infinity; let vMax = -Infinity;
  for (const s of data) for (const p of s.pts) {
    tMin = Math.min(tMin, p.t); tMax = Math.max(tMax, p.t);
    vMin = Math.min(vMin, p.v); vMax = Math.max(vMax, p.v);
  }
  if (opts.zero != null) { vMin = Math.min(vMin, opts.zero); vMax = Math.max(vMax, opts.zero); }
  if (vMax - vMin < 0.2) { vMin -= 0.1; vMax += 0.1; }
  if (tMax === tMin) tMax = tMin + 3600e3;
  const step = niceStep(vMax - vMin, 4);
  const yLo = Math.floor(vMin / step) * step;
  const yHi = Math.ceil(vMax / step) * step;
  const times = [...new Set(data.flatMap((s) => s.pts.map((p) => p.t)))].sort((a, b) => a - b);

  const wrap = document.createElement('div');
  wrap.className = 'chart chart--line';
  root.appendChild(wrap);
  const tip = document.createElement('div');
  tip.className = 'chart-tip';
  wrap.appendChild(tip);

  const draw = () => {
    wrap.querySelectorAll('svg').forEach((n) => n.remove());
    const W = wrap.clientWidth || 600;
    const H = wrap.clientHeight || 260;
    const ticks = [];
    for (let v = yLo; v <= yHi + step / 2; v += step) ticks.push(Math.round(v * 1000) / 1000);
    const labelW = Math.max(...ticks.map((v) => format(v).length)) * 6.6 + 10;
    const M = { l: labelW, r: W < 480 ? 58 : 72, t: 12, b: 28 };
    const iw = Math.max(10, W - M.l - M.r);
    const ih = Math.max(10, H - M.t - M.b);
    const x = (t) => M.l + ((t - tMin) / (tMax - tMin)) * iw;
    const y = (v) => M.t + (1 - (v - yLo) / (yHi - yLo)) * ih;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': opts.ariaLabel || 'График' });
    wrap.insertBefore(svg, tip);

    for (const v of ticks) {
      el('line', { class: opts.zero != null && Math.abs(v - opts.zero) < 1e-9 ? 'axis-line' : 'grid-line', x1: M.l, x2: M.l + iw, y1: y(v), y2: y(v) }, svg);
      const tx = el('text', { class: 'tick', x: M.l - 10, y: y(v) + 4, 'text-anchor': 'end' }, svg);
      tx.textContent = format(v);
    }
    const span = tMax - tMin;
    const short = span < 3 * 86400e3;
    const fmtTick = (d) => (short ? `${fmtDate(d)}, ${timeOnly(d)}` : fmtDate(d));
    const tickW = fmtTick(new Date(tMax)).length * 6.6 + 24;
    const nX = Math.max(1, Math.min(6, Math.floor(iw / tickW) - 1)); // интервалов на один меньше, чем подписей
    for (let i = 0; i <= nX; i++) {
      const t = tMin + (span * i) / nX;
      const tx = el('text', { class: 'tick', x: x(t), y: H - 8, 'text-anchor': i === 0 ? 'start' : i === nX ? 'end' : 'middle' }, svg);
      tx.textContent = fmtTick(new Date(t));
    }

    const ends = [];
    for (const s of data) {
      const d = s.pts.map((p, i) => `${i ? 'L' : 'M'}${x(p.t)},${y(p.v)}`).join('');
      const path = el('path', { d, class: 'series series-path', stroke: s.color }, svg);
      try { path.style.setProperty('--len', path.getTotalLength()); } catch { /* старые браузеры */ }
      const last = s.pts[s.pts.length - 1];
      el('circle', { class: 'marker', cx: x(last.t), cy: y(last.v), r: 4, fill: s.color }, svg);
      ends.push({ y: y(last.v), v: last.v });
    }
    // Подписи на концах линий — только если не налезают друг на друга (иначе значения в подсказке и таблице)
    const sorted = [...ends].sort((a, b) => a.y - b.y);
    const collide = sorted.some((e, i) => i > 0 && e.y - sorted[i - 1].y < 15);
    if (!collide) {
      for (const e of ends) {
        const t = el('text', { class: 'end-label', x: M.l + iw + 10, y: e.y + 4 }, svg);
        t.textContent = format(e.v);
      }
    }

    const cross = el('line', { class: 'crosshair', y1: M.t, y2: M.t + ih, x1: -10, x2: -10, visibility: 'hidden' }, svg);
    const dots = data.map((s) => el('circle', { r: 5, fill: s.color, class: 'marker', visibility: 'hidden' }, svg));
    const hit = el('rect', { x: M.l - 8, y: M.t, width: iw + 16, height: ih, fill: 'transparent', tabindex: 0 }, svg);
    const hide = () => { cross.setAttribute('visibility', 'hidden'); dots.forEach((d) => d.setAttribute('visibility', 'hidden')); tip.classList.remove('is-visible'); };
    const showAt = (t, rect) => {
      const X = x(t);
      cross.setAttribute('x1', X); cross.setAttribute('x2', X); cross.setAttribute('visibility', 'visible');
      const rows = [];
      data.forEach((s, i) => {
        const p = s.pts.find((q) => q.t === t);
        if (!p) { dots[i].setAttribute('visibility', 'hidden'); return; }
        dots[i].setAttribute('cx', X); dots[i].setAttribute('cy', y(p.v)); dots[i].setAttribute('visibility', 'visible');
        rows.push({ name: s.name, color: s.color, v: p.v });
      });
      tip.textContent = '';
      const head = document.createElement('div');
      head.className = 'chart-tip__date';
      head.textContent = dateTime(new Date(t).toISOString());
      tip.appendChild(head);
      rows.sort((a, b) => b.v - a.v).forEach((r) => {
        const row = document.createElement('div');
        row.className = 'chart-tip__row';
        const name = document.createElement('span');
        const key = document.createElement('i');
        key.className = 'line-key';
        key.style.background = r.color;
        name.appendChild(key);
        name.appendChild(document.createTextNode(r.name));
        const val = document.createElement('b');
        val.textContent = format(r.v);
        row.appendChild(name);
        row.appendChild(val);
        tip.appendChild(row);
      });
      tip.classList.add('is-visible');
      const tw = tip.offsetWidth;
      const left = (X / W) * rect.width;
      let pos = left + 14;
      if (pos + tw > rect.width) pos = left - tw - 14;
      tip.style.left = `${Math.max(0, pos)}px`;
      tip.style.top = '8px';
    };
    const nearest = (px) => {
      const t = tMin + ((Math.min(Math.max(px, M.l), M.l + iw) - M.l) / iw) * span;
      return times.reduce((best, c) => (Math.abs(c - t) < Math.abs(best - t) ? c : best), times[0]);
    };
    const move = (ev) => {
      const rect = svg.getBoundingClientRect();
      const px = ((ev.touches ? ev.touches[0].clientX : ev.clientX) - rect.left) * (W / rect.width);
      showAt(nearest(px), rect);
    };
    let focusIdx = times.length - 1;
    hit.addEventListener('mousemove', move);
    hit.addEventListener('mouseleave', hide);
    hit.addEventListener('touchstart', move, { passive: true });
    hit.addEventListener('touchmove', move, { passive: true });
    hit.addEventListener('touchend', hide);
    hit.addEventListener('focus', () => showAt(times[focusIdx], svg.getBoundingClientRect()));
    hit.addEventListener('blur', hide);
    hit.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      focusIdx = Math.min(times.length - 1, Math.max(0, focusIdx + (e.key === 'ArrowRight' ? 1 : -1)));
      showAt(times[focusIdx], svg.getBoundingClientRect());
    });
  };
  draw();
  let rw = wrap.clientWidth;
  const ro = new ResizeObserver(() => { if (Math.abs(wrap.clientWidth - rw) > 4) { rw = wrap.clientWidth; draw(); } });
  ro.observe(wrap);
  return () => ro.disconnect();
}
