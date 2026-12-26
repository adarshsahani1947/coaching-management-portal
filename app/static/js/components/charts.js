/* ============================================================================
   Lightweight Pure-SVG Charts (`js/components/charts.js`)
   Visual Language matched to Primary SaaS Reference (Screenshot #15):
   - Smooth Rose Pink spline area chart
   - Concentric radial progress rings (Rose / Mint / Indigo)
   - Horizontal comparison bars (Lavender / Golden Yellow)
   - Vertical column bars (Indigo / Mint)
   Zero heavy dependencies — PythonAnywhere-friendly!
   ============================================================================ */
(function () {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  function el(tag, attrs, parent) {
    var node = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(node);
    return node;
  }

  /* ---- 1. Smooth Spline Area Chart ---- */
  function renderAreaChart(container, labels, values, opts) {
    if (!container) return;
    opts = opts || {};
    container.innerHTML = '';
    if (!values || !values.length) {
      container.innerHTML = '<div class="cmp-empty" style="padding:20px;">No data recorded yet.</div>';
      return;
    }
    var W = 520, H = 190, padL = 36, padR = 16, padT = 22, padB = 30;
    var maxV = Math.max.apply(null, values.concat([1]));
    var color = opts.color || '#ff5c8d';
    var svg = el('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': opts.label || 'Area trend chart' }, container);
    var defs = el('defs', {}, svg);
    var gradId = 'cmpAreaGrad_' + Math.random().toString(36).slice(2, 7);
    var grad = el('linearGradient', { id: gradId, x1: '0', y1: '0', x2: '0', y2: '1' }, defs);
    el('stop', { offset: '0%', 'stop-color': color, 'stop-opacity': '0.45' }, grad);
    el('stop', { offset: '100%', 'stop-color': color, 'stop-opacity': '0.03' }, grad);

    var pts = values.map(function (v, i) {
      var x = padL + (values.length === 1 ? (W - padL - padR) / 2 : (i / (values.length - 1)) * (W - padL - padR));
      var y = padT + (1 - Math.max(0, v) / maxV) * (H - padT - padB);
      return { x: x, y: y, v: v, l: labels[i] || '' };
    });

    // Grid lines
    for (var g = 0; g <= 2; g++) {
      var gy = padT + (g / 2) * (H - padT - padB);
      el('line', { x1: padL, y1: gy, x2: W - padR, y2: gy, stroke: 'var(--border-subtle)', 'stroke-dasharray': '3,3' }, svg);
    }

    var d = 'M ' + pts[0].x + ' ' + pts[0].y;
    for (var i = 1; i < pts.length; i++) {
      var cx = (pts[i - 1].x + pts[i].x) / 2;
      d += ' C ' + cx + ' ' + pts[i - 1].y + ', ' + cx + ' ' + pts[i].y + ', ' + pts[i].x + ' ' + pts[i].y;
    }
    var areaD = d + ' L ' + pts[pts.length - 1].x + ' ' + (H - padB) + ' L ' + pts[0].x + ' ' + (H - padB) + ' Z';
    el('path', { d: areaD, fill: 'url(#' + gradId + ')' }, svg);
    el('path', { d: d, fill: 'none', stroke: color, 'stroke-width': '3', 'stroke-linecap': 'round' }, svg);

    pts.forEach(function (p) {
      var dot = el('circle', { cx: p.x, cy: p.y, r: '4', fill: '#fff', stroke: color, 'stroke-width': '2.5' }, svg);
      var title = el('title', {}, dot);
      title.textContent = p.l + ': ' + p.v;
      var txt = el('text', { x: p.x, y: H - 10, 'text-anchor': 'middle', fill: 'var(--text-muted)', 'font-size': '10', 'font-weight': '600' }, svg);
      txt.textContent = p.l;
    });
  }

  /* ---- 2. Vertical Column Bars (Indigo / Mint) ---- */
  function renderColumnChart(container, labels, values, opts) {
    if (!container) return;
    opts = opts || {};
    container.innerHTML = '';
    if (!values || !values.length) {
      container.innerHTML = '<div class="cmp-empty" style="padding:20px;">No records available.</div>';
      return;
    }
    var W = 420, H = 170, padX = 16, padT = 18, padB = 34;
    var maxV = Math.max.apply(null, values.concat([1]));
    var color = opts.color || '#5e35f2';
    var track = opts.track || 'rgba(185, 131, 255, 0.22)';
    var svg = el('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': opts.label || 'Column chart' }, container);
    var slot = (W - padX * 2) / values.length;
    var bw = Math.min(26, Math.max(8, slot * 0.45));

    values.forEach(function (v, i) {
      var x = padX + i * slot + (slot - bw) / 2;
      var fullH = H - padT - padB;
      var barH = Math.max(3, (Math.max(0, v) / maxV) * fullH);
      el('rect', { x: x, y: padT, width: bw, height: fullH, rx: 5, fill: track }, svg);
      var rect = el('rect', { x: x, y: padT + (fullH - barH), width: bw, height: barH, rx: 5, fill: color }, svg);
      var t = el('title', {}, rect);
      t.textContent = (labels[i] || '') + ': ' + v;
      var lbl = el('text', { x: x + bw / 2, y: H - 14, 'text-anchor': 'middle', fill: 'var(--text-primary)', 'font-size': '10', 'font-weight': '700' }, svg);
      lbl.textContent = String(v);
      if (labels[i]) {
        var sub = el('text', { x: x + bw / 2, y: H - 2, 'text-anchor': 'middle', fill: 'var(--text-muted)', 'font-size': '9' }, svg);
        sub.textContent = String(labels[i]).slice(0, 12);
      }
    });
  }

  /* ---- 3. Concentric Radial Progress Ring ---- */
  function renderRadialRing(container, pct, color, label) {
    if (!container) return;
    pct = Math.max(0, Math.min(100, Number(pct) || 0));
    var size = 96, r = 38, circ = 2 * Math.PI * r;
    var offset = circ * (1 - pct / 100);
    container.innerHTML = '';
    var svg = el('svg', { viewBox: '0 0 ' + size + ' ' + size, style: 'width:84px;height:84px;margin:0 auto;', role: 'img', 'aria-label': (label || 'Progress') + ' ' + pct + '%' }, container);
    el('circle', { cx: size / 2, cy: size / 2, r: r, fill: 'none', stroke: 'var(--bg-surface-alt)', 'stroke-width': '10' }, svg);
    el('circle', {
      cx: size / 2, cy: size / 2, r: r, fill: 'none', stroke: color || '#5e35f2',
      'stroke-width': '10', 'stroke-linecap': 'round',
      'stroke-dasharray': circ.toFixed(1), 'stroke-dashoffset': offset.toFixed(1),
      transform: 'rotate(-90 ' + size / 2 + ' ' + size / 2 + ')'
    }, svg);
    var txt = el('text', { x: size / 2, y: size / 2 + 5, 'text-anchor': 'middle', fill: 'var(--text-primary)', 'font-size': '15', 'font-weight': '800' }, svg);
    txt.textContent = Math.round(pct) + '%';
  }

  /* ---- Auto-hydrate declarative [data-chart] elements ---- */
  function hydrateCharts() {
    document.querySelectorAll('[data-chart]').forEach(function (node) {
      var kind = node.getAttribute('data-chart');
      try {
        var labels = JSON.parse(node.getAttribute('data-labels') || '[]');
        var values = JSON.parse(node.getAttribute('data-values') || '[]');
        var color = node.getAttribute('data-color') || undefined;
        if (kind === 'area') renderAreaChart(node, labels, values, { color: color });
        else if (kind === 'columns') renderColumnChart(node, labels, values, { color: color });
        else if (kind === 'ring') renderRadialRing(node, node.getAttribute('data-pct'), color, node.getAttribute('data-label'));
      } catch (e) {}
    });
  }

  document.addEventListener('DOMContentLoaded', hydrateCharts);
  window.CMPCharts = { renderAreaChart: renderAreaChart, renderColumnChart: renderColumnChart, renderRadialRing: renderRadialRing, hydrate: hydrateCharts };
})();
