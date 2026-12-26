/* ============================================================================
   Result Analytics & Solution Review (`js/pages/cbt_review.js`)
   - Renders Score Distribution SVG (You are here, Average, Median)
   - Renders Question Distribution bars (Correct / Incorrect / Unattempted)
   - Filter (All / Correct / Incorrect / Unattempted)
   - Interactive Re-attempt Questions toggle & View Solution reveal
   - Bilingual EN / HI switch
   ============================================================================ */
(function () {
  'use strict';

  var activeLang = 'en';

  function renderScoreDistribution() {
    var el = document.getElementById('cbtScoreDistChart');
    if (!el) return;
    var raw = el.getAttribute('data-buckets') || '[]';
    var buckets;
    try { buckets = JSON.parse(raw); } catch (e) { buckets = []; }
    if (!buckets.length) {
      el.innerHTML = '<div class="cmp-empty" style="padding:18px;">Not enough attempt data yet.</div>';
      return;
    }
    var W = 560, H = 200, padL = 34, padR = 16, padT = 38, padB = 34;
    var maxC = Math.max.apply(null, buckets.map(function (b) { return Number(b.count || 0); }).concat([1]));
    var slot = (W - padL - padR) / buckets.length;
    var bw = Math.min(48, Math.max(18, slot * 0.62));
    var avg = el.getAttribute('data-avg') || '';
    var med = el.getAttribute('data-median') || '';

    var svg = '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="Score distribution chart">';
    buckets.forEach(function (b, i) {
      var c = Number(b.count || 0);
      var x = padL + i * slot + (slot - bw) / 2;
      var fullH = H - padT - padB;
      var bh = Math.max(3, (c / maxC) * fullH);
      var y = padT + (fullH - bh);
      var fill = b.has_me ? '#5e35f2' : 'rgba(185, 131, 255, 0.55)';
      svg += '<rect x="' + x + '" y="' + y + '" width="' + bw + '" height="' + bh + '" rx="6" fill="' + fill + '"><title>' + b.label + ': ' + c + ' candidate(s)</title></rect>';
      svg += '<text x="' + (x + bw / 2) + '" y="' + (H - 14) + '" text-anchor="middle" font-size="9.5" fill="var(--text-muted)">' + b.label + '</text>';
      svg += '<text x="' + (x + bw / 2) + '" y="' + (y - 5) + '" text-anchor="middle" font-size="10" font-weight="700" fill="var(--text-primary)">' + c + '</text>';
      if (b.has_me) {
        svg += '<text x="' + (x + bw / 2) + '" y="' + Math.max(12, y - 19) + '" text-anchor="middle" font-size="9.5" font-weight="800" fill="#5e35f2">You are here</text>';
      }
    });
    svg += '</svg>';
    if (avg || med) {
      svg += '<div style="display:flex;gap:14px;justify-content:center;font-size:0.78rem;color:var(--text-secondary);margin-top:6px;">' +
        '<span>🟣 <strong>You</strong></span>' +
        (avg ? '<span>📊 Average: <strong>' + avg + '</strong></span>' : '') +
        (med ? '<span>📍 Median: <strong>' + med + '</strong></span>' : '') +
        '</div>';
    }
    el.innerHTML = svg;
  }

  function applyFilter(cat) {
    document.querySelectorAll('.rc-tab').forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-rc-filter') === cat);
    });
    document.querySelectorAll('#rcQuestionsList .rc-q-card').forEach(function (card) {
      card.style.display = (cat === 'all' || card.getAttribute('data-rc-cat') === cat) ? 'block' : 'none';
    });
    document.querySelectorAll('.rc-jump-grid .rc-jump-btn').forEach(function (a) {
      a.style.display = (cat === 'all' || a.getAttribute('data-rc-cat') === cat) ? 'inline-flex' : 'none';
    });
  }

  function applyLang() {
    var btn = document.getElementById('rcLangToggle');
    if (btn) btn.textContent = activeLang === 'en' ? 'EN | हिं' : 'हिं | EN';
    document.querySelectorAll('#rcQuestionsList .rc-bilingual').forEach(function (box) {
      var enEl = box.querySelector('.rc-text-en');
      var hiEl = box.querySelector('.rc-text-hi');
      if (!hiEl) return;
      if (enEl) enEl.style.display = activeLang === 'en' ? '' : 'none';
      hiEl.style.display = activeLang === 'hi' ? '' : 'none';
    });
  }

  function renderReviewMathAndTables() {
    if (window.CMPMath && window.CMPMath.renderToHtml) {
      document.querySelectorAll('#rcQuestionsList .cmp-math-target').forEach(function (el) {
        var raw = el.getAttribute('data-raw');
        if (raw === null) {
          raw = el.textContent || '';
          el.setAttribute('data-raw', raw);
        }
        if (raw.indexOf('$') !== -1 || (el.getAttribute('data-math') === '1' && raw.indexOf('\\') !== -1)) {
          el.innerHTML = window.CMPMath.renderToHtml(raw, el.getAttribute('data-math') === '1');
        }
      });
    }
    var esc = function (s) {
      return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    };
    var fmtCell = function (val, mathOn) {
      var s = String(val || '');
      if ((mathOn || s.indexOf('$') !== -1) && window.CMPMath && window.CMPMath.renderToHtml) {
        return window.CMPMath.renderToHtml(s, mathOn);
      }
      return esc(s);
    };
    document.querySelectorAll('#rcQuestionsList .rc-qtable-wrap').forEach(function (wrap) {
      var raw = (activeLang === 'hi' && wrap.getAttribute('data-table-hi')) ? wrap.getAttribute('data-table-hi') : (wrap.getAttribute('data-table-en') || wrap.getAttribute('data-table-hi') || '');
      if (!raw) { wrap.innerHTML = ''; return; }
      try {
        var tbl = JSON.parse(raw);
        if (!tbl || !Array.isArray(tbl.rows)) return;
        var card = wrap.closest('.rc-q-card');
        var mathEl = card ? card.querySelector('.cmp-math-target[data-math="1"]') : null;
        var mathOn = Boolean(mathEl);
        var html = '<table class="cbt-qtable">';
        if (Array.isArray(tbl.headers) && tbl.headers.length) {
          html += '<thead><tr>' + tbl.headers.map(function (h) { return '<th>' + fmtCell(h, mathOn) + '</th>'; }).join('') + '</tr></thead>';
        }
        html += '<tbody>' + tbl.rows.map(function (row) {
          return '<tr>' + (row || []).map(function (cell) { return '<td>' + fmtCell(cell, mathOn) + '</td>'; }).join('') + '</tr>';
        }).join('') + '</tbody></table>';
        wrap.innerHTML = html;
      } catch (e) {}
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    renderScoreDistribution();
    renderReviewMathAndTables();

    document.querySelectorAll('.rc-tab').forEach(function (btn) {
      btn.addEventListener('click', function () { applyFilter(btn.getAttribute('data-rc-filter') || 'all'); });
    });

    var langBtn = document.getElementById('rcLangToggle');
    if (langBtn) {
      activeLang = (langBtn.getAttribute('data-default-lang') === 'hi') ? 'hi' : 'en';
      applyLang();
      renderReviewMathAndTables();
      langBtn.addEventListener('click', function () {
        activeLang = activeLang === 'en' ? 'hi' : 'en';
        applyLang();
        renderReviewMathAndTables();
      });
    }

    var reSw = document.getElementById('reattemptModeSwitch');
    if (reSw) {
      reSw.addEventListener('change', function () {
        var on = reSw.checked;
        document.querySelectorAll('#rcQuestionsList .rc-q-card').forEach(function (card) {
          card.classList.toggle('reattempt-masked', on);
          var btn = card.querySelector('.rc-reveal-btn');
          if (btn) btn.style.display = on ? 'inline-flex' : 'none';
        });
      });
    }

    document.addEventListener('click', function (ev) {
      var revBtn = ev.target.closest('.rc-reveal-btn');
      if (revBtn) {
        var card = revBtn.closest('.rc-q-card');
        if (card) card.classList.remove('reattempt-masked');
        revBtn.style.display = 'none';
        return;
      }
      var opt = ev.target.closest('.rc-opt');
      if (opt) {
        var pCard = opt.closest('.rc-q-card');
        if (pCard && pCard.classList.contains('reattempt-masked')) {
          pCard.classList.remove('reattempt-masked');
          var b = pCard.querySelector('.rc-reveal-btn');
          if (b) b.style.display = 'none';
        }
      }
    });
  });
})();
