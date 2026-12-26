/* ============================================================================
   Exam Analysis & Performance Report (`js/pages/cbt_review.js`)
   - SVG Line Chart for Marks Distribution (Average, Median, You are here)
   - Weakness & Strengths 3-tab switcher (Weak / Strong / Uncategorized)
   - Interactive Rank Predictor slider backed by real DB peer scores
   - WhatsApp result share action
   ============================================================================ */
(function () {
  'use strict';

  function esc(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  function renderMarksDistributionLineChart() {
    var el = document.getElementById('cbtScoreDistChart');
    if (!el) return;
    var raw = el.getAttribute('data-buckets') || '[]';
    var buckets;
    try { buckets = JSON.parse(raw); } catch (e) { buckets = []; }
    if (!buckets.length) {
      el.innerHTML = '<div class="cmp-empty" style="padding:20px;">Not enough attempt data yet.</div>';
      return;
    }

    var avg = el.getAttribute('data-avg') || '';
    var med = el.getAttribute('data-median') || '';
    var myScore = el.getAttribute('data-my-score') || '';

    var W = 680, H = 260;
    var padL = 56, padR = 34, padT = 48, padB = 48;
    var chartW = W - padL - padR;
    var chartH = H - padT - padB;
    var counts = buckets.map(function (b) { return Number(b.count || 0); });
    var maxC = Math.max.apply(null, counts.concat([1]));
    var yMax = Math.ceil(maxC * 1.15);

    var pts = buckets.map(function (b, i) {
      var x = buckets.length === 1 ? (padL + chartW / 2) : (padL + (i / (buckets.length - 1)) * chartW);
      var y = padT + chartH - (Number(b.count || 0) / yMax) * chartH;
      return { x: x, y: y, b: b, c: Number(b.count || 0) };
    });

    var gridLines = '';
    var ySteps = 4;
    for (var g = 0; g <= ySteps; g++) {
      var gy = padT + (g / ySteps) * chartH;
      var val = Math.round(yMax * (1 - g / ySteps));
      gridLines += '<line x1="' + padL + '" y1="' + gy + '" x2="' + (W - padR) + '" y2="' + gy + '" stroke="var(--border-subtle)" stroke-width="1" />';
      gridLines += '<text x="' + (padL - 8) + '" y="' + (gy + 4) + '" text-anchor="end" font-size="10" fill="var(--text-muted)">' + val + '</text>';
    }

    var linePath = pts.map(function (p, i) {
      return (i === 0 ? 'M' : 'L') + p.x.toFixed(1) + ',' + p.y.toFixed(1);
    }).join(' ');

    var areaPath = linePath +
      ' L' + pts[pts.length - 1].x.toFixed(1) + ',' + (padT + chartH) +
      ' L' + pts[0].x.toFixed(1) + ',' + (padT + chartH) + ' Z';

    var dotsSvg = '';
    var labelUsedOffsets = {};
    pts.forEach(function (p, i) {
      var r = p.b.has_me ? 5.5 : 4;
      var fill = p.b.has_me ? 'var(--primary)' : 'var(--bg-surface)';
      var stroke = p.b.has_me ? 'var(--primary)' : '#06b6d4';
      dotsSvg += '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) + '" r="' + r + '" fill="' + fill + '" stroke="' + stroke + '" stroke-width="2.5">' +
        '<title>' + esc(p.b.label) + ': ' + p.c + ' candidate(s)</title></circle>';
      dotsSvg += '<text x="' + p.x.toFixed(1) + '" y="' + (padT + chartH + 18) + '" text-anchor="middle" font-size="9.5" fill="var(--text-muted)">' + esc(p.b.short_label || p.b.label) + '</text>';

      var tags = [];
      if (p.b.has_me && myScore !== '') tags.push('You are here: ' + myScore);
      if (p.b.has_avg && avg !== '') tags.push('Avg: ' + avg);
      if (p.b.has_median && med !== '') tags.push('Median: ' + med);
      if (tags.length) {
        var anchor = i === 0 ? 'start' : (i === pts.length - 1 ? 'end' : 'middle');
        var lx = i === 0 ? Math.max(padL, p.x) : (i === pts.length - 1 ? Math.min(W - padR, p.x) : p.x);
        var key = Math.round(p.x / 50);
        var stack = labelUsedOffsets[key] || 0;
        var ly = Math.max(15, p.y - 12 - stack * 14);
        labelUsedOffsets[key] = stack + 1;
        dotsSvg += '<text x="' + lx.toFixed(1) + '" y="' + ly.toFixed(1) + '" text-anchor="' + anchor + '" font-size="9.5" font-weight="700" fill="' + (p.b.has_me ? 'var(--primary)' : 'var(--text-primary)') + '">' + esc(tags.join(' | ')) + '</text>';
      }
    });

    var svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" class="cbt-line-svg" role="img" aria-label="Marks distribution line chart">' +
      '<defs><linearGradient id="cbtDistGrad" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="#06b6d4" stop-opacity="0.22" />' +
      '<stop offset="100%" stop-color="#06b6d4" stop-opacity="0.01" />' +
      '</linearGradient></defs>' +
      gridLines +
      '<path d="' + areaPath + '" fill="url(#cbtDistGrad)" />' +
      '<path d="' + linePath + '" fill="none" stroke="#06b6d4" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" />' +
      dotsSvg +
      '<text x="' + (padL + chartW / 2) + '" y="' + (H - 10) + '" text-anchor="middle" font-size="10.5" font-style="italic" fill="var(--text-secondary)">Marks</text>' +
      '<text x="15" y="' + (padT + chartH / 2) + '" text-anchor="middle" font-size="10.5" font-style="italic" fill="var(--text-secondary)" transform="rotate(-90 15 ' + (padT + chartH / 2) + ')">Candidates</text>' +
      '</svg>';

    el.innerHTML = svg;
  }

  function initChapterTabs() {
    var card = document.getElementById('cbtChaptersCard');
    if (!card) return;
    var tabs = card.querySelectorAll('.cbt-utab');
    var panels = card.querySelectorAll('.cbt-ch-panel');
    tabs.forEach(function (tab) {
      tab.addEventListener('click', function () {
        var key = tab.getAttribute('data-ch-tab');
        tabs.forEach(function (t) {
          var active = t === tab;
          t.classList.toggle('is-active', active);
          t.setAttribute('aria-selected', active ? 'true' : 'false');
        });
        panels.forEach(function (p) {
          p.classList.toggle('is-active', p.getAttribute('data-ch-panel') === key);
        });
      });
    });
  }

  function initRankPredictor() {
    var box = document.getElementById('cbtRankPredictor');
    var slider = document.getElementById('cbtRpSlider');
    var bubble = document.getElementById('cbtRpBubble');
    var rankLbl = document.getElementById('cbtRpRankLabel');
    var scoreVal = document.getElementById('cbtRpScoreVal');
    var ticksEl = document.getElementById('cbtRpTicks');
    if (!box || !slider) return;

    var minM = Number(box.getAttribute('data-min') || 0);
    var maxM = Number(box.getAttribute('data-max') || 100);
    if (maxM <= minM) maxM = minM + 1;
    var scores = [];
    try { scores = JSON.parse(box.getAttribute('data-scores') || '[]'); } catch (e) { scores = []; }

    if (ticksEl) {
      var ticks = [];
      for (var i = 0; i <= 5; i++) {
        var v = minM + (i / 5) * (maxM - minM);
        ticks.push('<span>' + (Math.round(v * 10) / 10) + '</span>');
      }
      ticksEl.innerHTML = ticks.join('');
    }

    function update() {
      var val = Number(slider.value || minM);
      var pct = Math.max(0, Math.min(100, ((val - minM) / (maxM - minM)) * 100));
      var higherCount = 0;
      for (var i = 0; i < scores.length; i++) {
        if (Number(scores[i]) > val) higherCount++;
      }
      var predRank = 1 + higherCount;
      if (bubble) bubble.style.left = pct.toFixed(2) + '%';
      if (rankLbl) rankLbl.textContent = 'Rank ' + predRank;
      if (scoreVal) scoreVal.textContent = String(Math.round(val * 100) / 100);
    }

    slider.addEventListener('input', update);
    update();
  }

  function initShareBtn() {
    var btn = document.getElementById('cbtShareResultBtn');
    if (!btn) return;
    btn.addEventListener('click', function () {
      var msg = btn.getAttribute('data-share-msg') || '';
      if (window.CMPUI && window.CMPUI.shareWhatsApp) {
        window.CMPUI.shareWhatsApp(msg, window.location.href);
      }
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    renderMarksDistributionLineChart();
    initChapterTabs();
    initRankPredictor();
    initShareBtn();
  });
})();
