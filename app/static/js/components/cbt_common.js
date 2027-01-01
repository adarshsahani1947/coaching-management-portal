/**
 * Shared CBT Utilities (`app/static/js/components/cbt_common.js`)
 * Provides XSS-safe escaping, URL sanitization, rich LaTeX/table/figure rendering
 * (supporting both relational `figure_role`/`image_url` and legacy `placement`/`src`),
 * fullscreen diagram zoom lightbox (`⤢`), catalog category/type/search filtering,
 * and the Syllabus preview modal.
 */
(function () {
  'use strict';

  function esc(s) {
    if (window.CMPUI && typeof window.CMPUI.escapeHtml === 'function') {
      return window.CMPUI.escapeHtml(s == null ? '' : String(s));
    }
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function safeUrl(u) {
    var s = String(u || '').trim();
    if (!s) return '';
    if (s.startsWith('/') || s.startsWith('https://') || s.startsWith('http://')) {
      return s;
    }
    if (/^data:image\/(png|jpeg|jpg|webp|gif);base64,/i.test(s)) {
      return s;
    }
    return '';
  }

  function renderRich(text, mathEnabled) {
    var s = String(text == null ? '' : text);
    if (!s) return '';
    if (window.CMPMath && typeof window.CMPMath.renderToHtml === 'function' && (mathEnabled || s.indexOf('$') !== -1 || s.indexOf('\\') !== -1)) {
      return window.CMPMath.renderToHtml(s, !!mathEnabled);
    }
    return esc(s).replace(/\n/g, '<br/>');
  }

  function renderTableHtml(rawJson, mathEnabled) {
    if (!rawJson) return '';
    try {
      var tbl = (typeof rawJson === 'string') ? JSON.parse(rawJson) : rawJson;
      if (!tbl || !Array.isArray(tbl.rows)) return '';
      var hideHdr = !!tbl.hide_headers || tbl.show_headers === false;
      var headers = hideHdr ? [] : (tbl.headers || tbl.columns || []);
      var hasHeaders = Array.isArray(headers) && headers.some(function (h) { return String(h == null ? '' : h).trim() !== ''; });
      var fmtCell = function (val) {
        var s = String(val == null ? '' : val);
        if ((mathEnabled || s.indexOf('$') !== -1) && window.CMPMath && window.CMPMath.renderToHtml) {
          return window.CMPMath.renderToHtml(s, !!mathEnabled);
        }
        return esc(s);
      };
      var html = '<div class="cbt-qtable-scroll"><table class="cbt-qtable' + (hasHeaders ? '' : ' cbt-qtable-headerless') + '">';
      if (hasHeaders) {
        html += '<thead><tr>' + headers.map(function (h) { return '<th>' + fmtCell(h) + '</th>'; }).join('') + '</tr></thead>';
      }
      html += '<tbody>' + tbl.rows.map(function (row) {
        return '<tr>' + (Array.isArray(row) ? row : []).map(function (cell) { return '<td>' + fmtCell(cell) + '</td>'; }).join('') + '</tr>';
      }).join('') + '</tbody></table></div>';
      return html;
    } catch (e) {
      return '';
    }
  }

  function figureRole(f) {
    return String((f && (f.figure_role || f.placement)) || 'question').toLowerCase();
  }

  function figureSrc(f) {
    return safeUrl(f && (f.image_url || f.src || f.figure_src || f.url));
  }

  function figureCaption(f, lang) {
    if (!f) return '';
    if (lang === 'hi' && f.caption_hi) return String(f.caption_hi);
    return String(f.caption_en || f.caption || f.alt_text || '');
  }

  function renderFigureCard(src, alt, cap, cls) {
    if (!src) return '';
    var wrapCls = cls || 'cbt-qfig';
    var html = '<figure class="' + wrapCls + '">' +
      '<div class="cbt-fig-frame">' +
      '<img class="cbt-qimg" src="' + esc(src) + '" alt="' + esc(alt || 'Diagram') + '" loading="lazy" />' +
      '<button type="button" class="cbt-fig-zoom-btn" data-zoom-src="' + esc(src) + '" data-zoom-cap="' + esc(cap || alt || 'Diagram') + '" aria-label="Zoom image" title="Expand diagram">⤢</button>' +
      '</div>';
    if (cap) html += '<figcaption class="cbt-qfig-cap">' + esc(cap) + '</figcaption>';
    html += '</figure>';
    return html;
  }

  function renderQuestionFigures(q, lang, roles) {
    var figs = Array.isArray(q && q.figures) ? q.figures : [];
    var allowed = Array.isArray(roles) ? roles : ['question', 'passage', 'stem', 'diagram'];
    var matching = figs.filter(function (f) {
      var r = figureRole(f);
      return allowed.indexOf(r) !== -1;
    });
    var html = '';
    if (matching.length) {
      matching.forEach(function (f) {
        var src = figureSrc(f);
        if (!src) return;
        html += renderFigureCard(src, f.alt_text || 'Question diagram', figureCaption(f, lang));
      });
    } else if (allowed.indexOf('question') !== -1) {
      var fallback = safeUrl(q && q.image_url);
      if (fallback) html += renderFigureCard(fallback, 'Question diagram', '');
    }
    return html;
  }

  function optionLetter(rawKey, idx) {
    var s = String(rawKey == null ? '' : rawKey).trim().toUpperCase().replace(/^[\(\[\{\.\:\-\s]+|[\)\]\}\.\:\-\s]+$/g, '');
    if (/^\d+$/.test(s)) {
      var num = parseInt(s, 10);
      if (num >= 1 && num <= 26) return String.fromCharCode(64 + num);
    }
    if (s) return s.slice(0, 8);
    var i = Number(idx || 0);
    return (i >= 0 && i < 26) ? String.fromCharCode(65 + i) : ('OPT' + (i + 1));
  }

  function renderOptionFigure(q, optKey, lang, optIdx) {
    var figs = Array.isArray(q && q.figures) ? q.figures : [];
    var keyUpper = String(optKey || '').toUpperCase();
    var dispKey = optionLetter(optKey, optIdx);
    var match = figs.filter(function (f) {
      return figureRole(f) === 'option' && (
        String(f.option_key || '').toUpperCase() === keyUpper ||
        optionLetter(f.option_key, -1) === dispKey
      );
    });
    if (!match.length) return '';
    return match.map(function (f) {
      var src = figureSrc(f);
      if (!src) return '';
      return renderFigureCard(src, f.alt_text || ('Option ' + dispKey + ' figure'), figureCaption(f, lang), 'cbt-opt-fig');
    }).join('');
  }

  function renderTablesHtml(q, lang) {
    var html = '';
    var tables = Array.isArray(q && q.tables) ? q.tables : [];
    if (tables.length) {
      var matching = tables.filter(function (t) { return (t.lang || 'en') === lang; });
      var chosen = matching.length ? matching : tables.filter(function (t) { return (t.lang || 'en') === 'en'; });
      if (!chosen.length) chosen = tables;
      chosen.forEach(function (t) {
        if (t.title) html += '<div class="cbt-qtable-title">' + esc(t.title) + '</div>';
        html += renderTableHtml(t, q.math_enabled);
      });
    } else if (q) {
      var raw = (lang === 'hi' && q.table_hi_json) ? q.table_hi_json : (q.table_en_json || q.table_hi_json || '');
      html += renderTableHtml(raw, q.math_enabled);
    }
    return html;
  }

  function ensureLightbox() {
    var el = document.getElementById('cbtImgLightbox');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'cbtImgLightbox';
    el.className = 'cbt-lightbox-backdrop';
    el.setAttribute('aria-hidden', 'true');
    el.innerHTML =
      '<div class="cbt-lightbox-box" role="dialog" aria-modal="true" aria-label="Expanded Diagram">' +
      '<div class="cbt-lightbox-head">' +
      '<span id="cbtLightboxCap">Diagram Preview</span>' +
      '<div style="display:flex;gap:6px;align-items:center;">' +
      '<button type="button" class="cbt-lb-btn" id="cbtLbZoomOut" title="Zoom out">−</button>' +
      '<button type="button" class="cbt-lb-btn" id="cbtLbZoomIn" title="Zoom in">+</button>' +
      '<button type="button" class="cbt-lb-btn" id="cbtLbClose" aria-label="Close">✕</button>' +
      '</div></div>' +
      '<div class="cbt-lightbox-stage"><img id="cbtLightboxImg" alt="Expanded figure" /></div>' +
      '</div>';
    document.body.appendChild(el);

    var zoomScale = 1;
    function setScale(val) {
      zoomScale = Math.max(0.75, Math.min(3, val));
      var img = document.getElementById('cbtLightboxImg');
      if (img) img.style.transform = 'scale(' + zoomScale + ')';
    }
    function closeLb() {
      el.classList.remove('is-open');
      el.setAttribute('aria-hidden', 'true');
      setScale(1);
    }
    el.querySelector('#cbtLbClose').addEventListener('click', closeLb);
    el.querySelector('#cbtLbZoomIn').addEventListener('click', function () { setScale(zoomScale + 0.35); });
    el.querySelector('#cbtLbZoomOut').addEventListener('click', function () { setScale(zoomScale - 0.35); });
    el.addEventListener('click', function (e) { if (e.target === el) closeLb(); });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && el.classList.contains('is-open')) closeLb();
    });
    el._setScale = setScale;
    return el;
  }

  function openImageLightbox(src, caption) {
    var safe = safeUrl(src);
    if (!safe) return;
    var el = ensureLightbox();
    var img = document.getElementById('cbtLightboxImg');
    var cap = document.getElementById('cbtLightboxCap');
    if (img) img.src = safe;
    if (cap) cap.textContent = caption || 'Diagram Preview';
    if (el._setScale) el._setScale(1);
    el.classList.add('is-open');
    el.setAttribute('aria-hidden', 'false');
  }

  // Global delegated handler for any .cbt-fig-zoom-btn so zooming inside option cards never picks the option
  document.addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('.cbt-fig-zoom-btn') : null;
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    openImageLightbox(btn.getAttribute('data-zoom-src'), btn.getAttribute('data-zoom-cap'));
  });

  function initCatalogFilter(opts) {
    opts = opts || {};
    var catWrap = document.getElementById(opts.catExplorerId || 'mtCatExplorer');
    var typeWrap = document.getElementById(opts.typeTabsId || 'mtTypeChips');
    var searchInp = document.getElementById(opts.searchId || 'mtSearchInput');
    var countBadge = document.getElementById(opts.countBadgeId || 'mtVisibleCountBadge');
    var emptyMsg = document.getElementById(opts.emptyMsgId || 'mtEmptyFilterMsg');
    var activeTileCount = document.getElementById(opts.activeTileCountId || 'mtActiveTileCount');
    var activeTileLabel = document.getElementById(opts.activeTileLabelId || 'mtActiveTileLabel');
    var cards = Array.prototype.slice.call(document.querySelectorAll(opts.cardSelector || '.mt-card-item'));

    var activeCat = (catWrap && catWrap.getAttribute('data-init-cat')) || 'ALL';
    var activeType = 'ALL';

    function typeLabel(t) {
      if (t === 'chapter_wise') return 'Chapter Test';
      if (t === 'subject_wise') return 'Subject Test';
      if (t === 'full_length') return 'Full Test';
      if (t === 'practice') return 'Practice Test';
      return 'All Tests';
    }

    function applyFilter() {
      var q = ((searchInp && searchInp.value) || '').trim().toLowerCase();
      var visible = 0;
      cards.forEach(function (card) {
        var cCat = (card.getAttribute('data-cat') || 'CUSTOM').toUpperCase();
        var cType = (card.getAttribute('data-ttype') || 'full_length').toLowerCase();
        var cTitle = (card.getAttribute('data-title') || '').toLowerCase();
        var cSubj = (card.getAttribute('data-subj') || '').toLowerCase();
        var okCat = (activeCat === 'ALL' || cCat === activeCat);
        var okType = (activeType === 'ALL' || cType === activeType);
        var okQ = (!q || cTitle.indexOf(q) !== -1 || cSubj.indexOf(q) !== -1);
        var show = okCat && okType && okQ;
        card.style.display = show ? '' : 'none';
        if (show) visible += 1;
      });
      if (countBadge) countBadge.textContent = visible + ' Test' + (visible === 1 ? '' : 's');
      if (activeTileCount) activeTileCount.textContent = visible + ' Test' + (visible === 1 ? '' : 's');
      if (activeTileLabel) activeTileLabel.textContent = typeLabel(activeType);
      if (emptyMsg) emptyMsg.style.display = (cards.length > 0 && visible === 0) ? 'block' : 'none';
    }

    if (catWrap) {
      catWrap.querySelectorAll('[data-cat-code]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          activeCat = (btn.getAttribute('data-cat-code') || 'ALL').toUpperCase();
          catWrap.querySelectorAll('[data-cat-code]').forEach(function (b) { b.classList.toggle('is-active', b === btn); });
          applyFilter();
        });
      });
    }
    if (typeWrap) {
      typeWrap.querySelectorAll('[data-ttype]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          activeType = (btn.getAttribute('data-ttype') || 'ALL').toLowerCase();
          typeWrap.querySelectorAll('[data-ttype]').forEach(function (b) { b.classList.toggle('is-active', b === btn); });
          applyFilter();
        });
      });
    }
    if (searchInp) searchInp.addEventListener('input', applyFilter);

    // Syllabus modal handler
    document.querySelectorAll('[data-syllabus-test]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var tid = btn.getAttribute('data-syllabus-test');
        if (!tid) return;
        openSyllabusModal(tid);
      });
    });

    // Share button handler
    document.querySelectorAll('[data-share-msg]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var msg = btn.getAttribute('data-share-msg') || '';
        if (window.CMPUI && typeof window.CMPUI.shareWhatsApp === 'function') {
          window.CMPUI.shareWhatsApp({ text: msg });
        } else {
          window.open('https://wa.me/?text=' + encodeURIComponent(msg), '_blank', 'noopener');
        }
      });
    });

    applyFilter();
  }

  function openSyllabusModal(testId) {
    var bd = document.getElementById('cbtSyllabusModal');
    if (!bd) {
      bd = document.createElement('div');
      bd.id = 'cbtSyllabusModal';
      bd.className = 'cmp-modal-backdrop';
      bd.setAttribute('aria-hidden', 'true');
      bd.innerHTML =
        '<div class="cmp-modal-box" style="max-width:560px;" role="dialog" aria-modal="true" aria-label="Test Syllabus">' +
        '<button type="button" class="cmp-modal-close" id="cbtSylClose">✕ Close</button>' +
        '<h3 id="cbtSylTitle" style="margin:0 0 8px;">Syllabus</h3>' +
        '<div id="cbtSylBody" style="font-size:0.9rem;color:var(--text-secondary);">Loading syllabus…</div>' +
        '</div>';
      document.body.appendChild(bd);
      bd.querySelector('#cbtSylClose').addEventListener('click', function () {
        bd.classList.remove('is-open');
        bd.setAttribute('aria-hidden', 'true');
      });
      bd.addEventListener('click', function (e) {
        if (e.target === bd) {
          bd.classList.remove('is-open');
          bd.setAttribute('aria-hidden', 'true');
        }
      });
    }
    var titleEl = document.getElementById('cbtSylTitle');
    var bodyEl = document.getElementById('cbtSylBody');
    if (bodyEl) bodyEl.innerHTML = '<p style="margin:0;">Loading syllabus…</p>';
    bd.classList.add('is-open');
    bd.setAttribute('aria-hidden', 'false');

    fetch('/mocktest/api/tests/' + encodeURIComponent(testId) + '/syllabus', { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.ok) {
          bodyEl.innerHTML = '<p style="color:var(--danger);">' + esc((d && d.error) || 'Could not load syllabus.') + '</p>';
          return;
        }
        titleEl.textContent = (d.title || 'Test') + ' — Syllabus';
        var html = '<div class="cbt-syl-meta">' +
          '<span class="cmp-badge cmp-badge-primary">⏱ ' + esc(d.duration_mins) + ' Mins</span> ' +
          '<span class="cmp-badge">❓ ' + esc(d.total_questions) + ' Qs</span> ' +
          '<span class="cmp-badge cmp-badge-success">🏆 ' + esc(d.total_marks) + ' Marks</span> ' +
          '<span class="cmp-badge">+' + esc(d.pos_marks) + ' / -' + esc(d.neg_marks) + '</span>' +
          '</div>';
        if (Array.isArray(d.sections) && d.sections.length) {
          html += '<h4 style="margin:14px 0 6px;">Sections</h4><ul class="cbt-syl-list">';
          d.sections.forEach(function (s) {
            html += '<li><strong>' + esc(s.name || s.title) + '</strong>' +
              (s.question_count ? ' — ' + esc(s.question_count) + ' Qs' : '') +
              (s.duration_sec ? ' (' + Math.round(s.duration_sec / 60) + ' min)' : '') +
              '</li>';
          });
          html += '</ul>';
        }
        if (Array.isArray(d.subjects) && d.subjects.length) {
          html += '<h4 style="margin:12px 0 6px;">Subjects</h4><div class="cbt-syl-chips">' +
            d.subjects.map(function (s) {
              var lbl = (s && typeof s === 'object')
                ? String(s.subject || s.name || s.title || '') + (s.count ? ' (' + s.count + ')' : '')
                : String(s || '');
              return '<span class="cmp-badge">' + esc(lbl) + '</span>';
            }).join(' ') + '</div>';
        }
        if (Array.isArray(d.topics) && d.topics.length) {
          html += '<h4 style="margin:12px 0 6px;">Topics Covered</h4><div class="cbt-syl-chips">' +
            d.topics.map(function (t) {
              var lbl = (t && typeof t === 'object')
                ? String(t.topic || t.name || t.title || '') + (t.count ? ' (' + t.count + ')' : '')
                : String(t || '');
              return '<span class="cmp-badge cmp-badge-primary">' + esc(lbl) + '</span>';
            }).join(' ') + '</div>';
        }
        if (d.instructions) {
          html += '<div style="margin-top:12px;padding:10px;border-radius:8px;background:var(--bg-surface-alt);font-size:0.84rem;">' + esc(d.instructions) + '</div>';
        }
        bodyEl.innerHTML = html;
      })
      .catch(function () {
        bodyEl.innerHTML = '<p style="color:var(--danger);">Network error loading syllabus.</p>';
      });
  }

  window.CBTCommon = {
    esc: esc,
    safeUrl: safeUrl,
    renderRich: renderRich,
    renderTableHtml: renderTableHtml,
    renderTablesHtml: renderTablesHtml,
    renderQuestionFigures: renderQuestionFigures,
    renderOptionFigure: renderOptionFigure,
    optionLetter: optionLetter,
    openImageLightbox: openImageLightbox,
    openSyllabusModal: openSyllabusModal,
    initCatalogFilter: initCatalogFilter,
    figureRole: figureRole,
    figureSrc: figureSrc,
  };
})();
