/* ============================================================================
   Dedicated Full-Screen Split Solutions Workspace (`js/pages/cbt_solutions.js`)
   - Renders ONLY when user explicitly opens `?view=solutions`
   - Bilingual EN / HI switch, passage split-pane, offline math & tables
   - Interactive Re-attempt Questions toggle with View Solution reveal
   - "Your first attempt" badge & speed indicators
   - Right palette with Filter dropdown, Question Paper & Summary modals
   ============================================================================ */
(function () {
  'use strict';

  var root = document.getElementById('solRunnerRoot');
  var stateEl = document.getElementById('solStateJson');
  if (!root || !stateEl) return;

  var DATA;
  try { DATA = JSON.parse(stateEl.textContent || '{}'); } catch (e) { return; }

  var QUESTIONS = DATA.questions || [];
  var SECTIONS = DATA.sections || [];
  var EXPL_VISIBLE = !!DATA.explanations_visible;
  var ATTEMPT_UID = DATA.attempt_uid || '';
  var SAVED_KEY = 'cmp_sol_saved_' + ATTEMPT_UID;

  var curIdx = 0;
  var activeLang = DATA.selected_lang === 'hi' ? 'hi' : 'en';
  var filterMode = 'all';
  var curSecFilter = null;
  var reattemptOn = false;
  var revealedMap = {};
  var reattemptPick = {};
  var savedMap = {};

  try {
    savedMap = JSON.parse(localStorage.getItem(SAVED_KEY) || '{}') || {};
  } catch (e) {
    savedMap = {};
  }

  // Deep link support: `#q-5` jumps straight to Question 5
  var hashMatch = String(window.location.hash || '').match(/^#q-(\d+)$/i);
  if (hashMatch) {
    var targetNo = Number(hashMatch[1]);
    var foundIdx = QUESTIONS.findIndex(function (q) { return Number(q.number) === targetNo; });
    if (foundIdx >= 0) curIdx = foundIdx;
  }

  function esc(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function safeUrl(u) {
    u = String(u || '').trim();
    if (!u) return '';
    if (u.startsWith('/') || u.startsWith('http://') || u.startsWith('https://') ||
        u.startsWith('data:image/png;base64,') || u.startsWith('data:image/jpeg;base64,') ||
        u.startsWith('data:image/webp;base64,') || u.startsWith('data:image/svg+xml;base64,')) return u;
    return '';
  }

  function fmtMMSS(sec) {
    sec = Math.max(0, Math.round(Number(sec || 0)));
    return String(Math.floor(sec / 60)).padStart(2, '0') + ':' + String(sec % 60).padStart(2, '0');
  }

  function renderRich(raw, forceMath) {
    if (window.CMPMath && window.CMPMath.renderToHtml) {
      return window.CMPMath.renderToHtml(String(raw || ''), !!forceMath);
    }
    return esc(raw).replace(/\n/g, '<br>');
  }

  function renderTableHtml(rawJson, mathEnabled) {
    if (!rawJson) return '';
    try {
      var tbl = (typeof rawJson === 'string') ? JSON.parse(rawJson) : rawJson;
      if (!tbl || !Array.isArray(tbl.rows)) return '';
      var fmtCell = function (val) {
        var s = String(val || '');
        if ((mathEnabled || s.indexOf('$') !== -1) && window.CMPMath && window.CMPMath.renderToHtml) {
          return window.CMPMath.renderToHtml(s, !!mathEnabled);
        }
        return esc(s);
      };
      var hideHdr = !!tbl.hide_headers || tbl.show_headers === false;
      var hasHdr = !hideHdr && Array.isArray(tbl.headers) && tbl.headers.some(function (h) { return String(h || '').trim() !== ''; });
      var html = '<table class="cbt-qtable' + (hasHdr ? '' : ' cbt-qtable-headerless') + '">';
      if (hasHdr) {
        html += '<thead><tr>' + tbl.headers.map(function (h) { return '<th>' + fmtCell(h) + '</th>'; }).join('') + '</tr></thead>';
      }
      html += '<tbody>' + tbl.rows.map(function (row) {
        return '<tr>' + (row || []).map(function (cell) { return '<td>' + fmtCell(cell) + '</td>'; }).join('') + '</tr>';
      }).join('') + '</tbody></table>';
      return html;
    } catch (e) {
      return '';
    }
  }

  function renderRelationalMediaHtml(q) {
    if (window.CBTCommon) {
      return window.CBTCommon.renderQuestionFigures(q, activeLang, ['question', 'passage', 'stem', 'diagram']) +
        window.CBTCommon.renderTablesHtml(q, activeLang);
    }
    var html = '';
    var figs = Array.isArray(q.figures) ? q.figures : [];
    var stemFigs = figs.filter(function (f) {
      var role = String((f && (f.figure_role || f.placement)) || 'question').toLowerCase();
      return role === 'question' || role === 'passage' || role === 'stem' || role === 'diagram';
    });
    if (stemFigs.length) {
      stemFigs.forEach(function (f) {
        var src = safeUrl(f.image_url || f.src || f.figure_src);
        if (!src) return;
        var cap = (activeLang === 'hi' && f.caption_hi) ? f.caption_hi : (f.caption_en || f.alt_text || '');
        html += '<figure class="cbt-qfig"><img class="cbt-qimg" src="' + esc(src) + '" alt="' + esc(f.alt_text || 'Question diagram') + '" />';
        if (cap) html += '<figcaption class="cbt-qfig-cap">' + esc(cap) + '</figcaption>';
        html += '</figure>';
      });
    } else {
      var img = safeUrl(q.image_url);
      if (img) html += '<img class="cbt-qimg" src="' + esc(img) + '" alt="Question diagram" />';
    }
    var tables = Array.isArray(q.tables) ? q.tables : [];
    if (tables.length) {
      var matching = tables.filter(function (t) { return (t.lang || 'en') === activeLang; });
      var chosen = matching.length ? matching : tables.filter(function (t) { return (t.lang || 'en') === 'en'; });
      if (!chosen.length) chosen = tables;
      chosen.forEach(function (t) {
        if (t.title) html += '<div class="cbt-qtable-title">' + esc(t.title) + '</div>';
        html += renderTableHtml(t, q.math_enabled);
      });
    } else {
      var tbl = (activeLang === 'hi' && q.table_hi_json) ? q.table_hi_json : (q.table_en_json || q.table_hi_json || '');
      html += renderTableHtml(tbl, q.math_enabled);
    }
    return html;
  }

  function qCategory(q) {
    if (q.is_correct === true) return 'correct';
    if (q.is_correct === false) return 'incorrect';
    return 'unattempted';
  }

  function matchesFilter(q) {
    if (curSecFilter !== null && String(q.section_id) !== String(curSecFilter)) return false;
    if (filterMode === 'all') return true;
    if (filterMode === 'saved') return !!savedMap[String(q.question_id)];
    return qCategory(q) === filterMode;
  }

  function renderSectionTabs() {
    var wrap = document.getElementById('solSectionTabs');
    if (!wrap) return;
    var html = '<button type="button" class="cbt-sec-tab' + (curSecFilter === null ? ' is-active' : '') + '" data-sol-sec="all">All</button>';
    SECTIONS.forEach(function (sec) {
      var act = curSecFilter !== null && String(curSecFilter) === String(sec.id);
      html += '<button type="button" class="cbt-sec-tab' + (act ? ' is-active' : '') + '" data-sol-sec="' + esc(sec.id) + '">' + esc(sec.name) + '</button>';
    });
    wrap.innerHTML = html;
    wrap.querySelectorAll('.cbt-sec-tab').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var sid = btn.getAttribute('data-sol-sec');
        curSecFilter = sid === 'all' ? null : sid;
        var first = QUESTIONS.findIndex(function (q) { return matchesFilter(q); });
        if (first >= 0) curIdx = first;
        // Always start with mobile solutions palette collapsed on <= 900px
  (function () {
    var wsInit = document.getElementById('solWorkspace');
    if (wsInit) wsInit.classList.remove('is-mobile-palette-open');
    window.addEventListener('resize', function () {
      if (wsInit && window.innerWidth <= 900) wsInit.classList.remove('is-mobile-palette-open');
    });
  })();

  renderAll();
      });
    });
  }

  function renderCountsAndPalette() {
    var cCorr = 0, cWrong = 0, cUn = 0;
    QUESTIONS.forEach(function (q) {
      var cat = qCategory(q);
      if (cat === 'correct') cCorr++;
      else if (cat === 'incorrect') cWrong++;
      else cUn++;
    });
    var setC = function (id, v) { var el = document.getElementById(id); if (el) el.textContent = String(v); };
    setC('solCntCorrect', cCorr);
    setC('solCntWrong', cWrong);
    setC('solCntUnatt', cUn);

    var banner = document.getElementById('solPalSecBanner');
    var q = QUESTIONS[curIdx];
    if (banner && q) {
      var secObj = SECTIONS.find(function (s) { return String(s.id) === String(q.section_id); });
      banner.textContent = 'SECTION: ' + (secObj ? secObj.name : (q.subject || 'Test'));
    }

    var grid = document.getElementById('solPalGrid');
    if (!grid) return;
    grid.innerHTML = '';
    QUESTIONS.forEach(function (item, idx) {
      if (!matchesFilter(item)) return;
      var cat = qCategory(item);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cbt-pal-btn sol-pal-btn is-' + cat + (idx === curIdx ? ' is-current' : '');
      btn.textContent = String(item.number);
      btn.setAttribute('aria-label', 'Question ' + item.number + ' ' + cat);
      btn.addEventListener('click', function () {
        curIdx = idx;
        // Always start with mobile solutions palette collapsed on <= 900px
  (function () {
    var wsInit = document.getElementById('solWorkspace');
    if (wsInit) wsInit.classList.remove('is-mobile-palette-open');
    window.addEventListener('resize', function () {
      if (wsInit && window.innerWidth <= 900) wsInit.classList.remove('is-mobile-palette-open');
    });
  })();

  renderAll();
        var ws = document.getElementById('solWorkspace');
        if (ws) ws.classList.remove('is-mobile-palette-open');
      });
      grid.appendChild(btn);
    });
  }

  function renderQuestion() {
    var q = QUESTIONS[curIdx];
    if (!q) return;

    try {
      history.replaceState(null, '', '#q-' + q.number);
    } catch (e) {}

    var cat = qCategory(q);
    var masked = reattemptOn && !revealedMap[String(q.question_id)];

    var titleEl = document.getElementById('solQTitle');
    if (titleEl) titleEl.textContent = 'Question No. ' + q.number;

    var stBadge = document.getElementById('solQStatusBadge');
    if (stBadge) {
      stBadge.textContent = cat === 'correct' ? 'Correct' : (cat === 'incorrect' ? 'Incorrect' : 'Unattempted');
      stBadge.className = 'cmp-badge ' + (cat === 'correct' ? 'cmp-badge-success' : (cat === 'incorrect' ? 'cmp-badge-danger' : ''));
    }

    var tMeta = document.getElementById('solQTimeMeta');
    if (tMeta) {
      var spMap = { superfast: '⚡', on_time: '⏱', slow: '🐢', on_time_wrong: '⚠', slow_wrong: '⏰', unattempted: '⏱' };
      tMeta.textContent = (spMap[q.speed_tag] || '⏱') + ' You: ' + fmtMMSS(q.time_spent_sec) + ' | Avg: ' + fmtMMSS(q.avg_time_sec);
    }

    var mBadge = document.getElementById('solQMarksBadge');
    if (mBadge) {
      var mw = Number(q.marks_awarded || 0);
      mBadge.textContent = (mw > 0 ? '+' : '') + mw;
      mBadge.className = 'cmp-badge ' + (mw > 0 ? 'cmp-badge-success' : (mw < 0 ? 'cmp-badge-danger' : ''));
    }

    var pBadge = document.getElementById('solQPctBadge');
    if (pBadge) {
      pBadge.textContent = Number(q.pct_answered_correctly || 0).toFixed(2) + '% answered correctly';
      pBadge.style.display = EXPL_VISIBLE ? 'inline-flex' : 'none';
    }

    var saveBtn = document.getElementById('solSaveBtn');
    if (saveBtn) {
      var isSaved = !!savedMap[String(q.question_id)];
      saveBtn.textContent = isSaved ? '★ Saved' : '🔖 Save';
      saveBtn.classList.toggle('is-saved', isSaved);
    }

    var langSel = document.getElementById('solLangSelect');
    if (langSel) langSel.value = activeLang;

    // Passage split-pane
    var qScroll = document.getElementById('solQScroll');
    var pPane = document.getElementById('solPassagePane');
    var rawPassage = String(q.passage_text || '').trim();
    var hasPassage = !!rawPassage;
    if (qScroll) qScroll.classList.toggle('has-passage', hasPassage);
    if (pPane) {
      pPane.style.display = hasPassage ? 'block' : 'none';
      if (hasPassage) {
        var parts = rawPassage.split('|||');
        var pText = (activeLang === 'hi' && parts.length > 1 && parts[1].trim()) ? parts[1].trim() : parts[0].trim();
        var pb = document.getElementById('solPassageBody');
        if (pb) pb.innerHTML = renderRich(pText, q.math_enabled);
        var pm = document.getElementById('solPassageMedia');
        if (pm) {
          pm.innerHTML = renderRelationalMediaHtml(q);
        }
      }
    }

    var qTextEl = document.getElementById('solQText');
    var stem = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || q.question_text_hi || '');
    if (qTextEl) qTextEl.innerHTML = renderRich(stem, q.math_enabled);

    var qMedia = document.getElementById('solQMedia');
    if (qMedia) {
      if (hasPassage) {
        qMedia.innerHTML = '';
      } else {
        qMedia.innerHTML = renderRelationalMediaHtml(q);
      }
    }

    // Options
    var optWrap = document.getElementById('solOptions');
    if (optWrap) {
      optWrap.innerHTML = '';
      var hasOptImgsSol = (q.options || []).some(function (opt) {
        return !!(safeUrl(opt.image_url) || (window.CBTCommon && window.CBTCommon.renderOptionFigure(q, opt.option_key, activeLang)));
      });
      optWrap.classList.toggle('cbt-opts-img-grid', hasOptImgsSol);
      var origSel = q.selected_options || [];
      var corrKeys = q.correct_options || [];
      var newPick = reattemptPick[String(q.question_id)] || '';

      var optLetterFn = (window.CBTCommon && typeof window.CBTCommon.optionLetter === 'function')
        ? window.CBTCommon.optionLetter
        : function (k, i) {
            var s = String(k == null ? '' : k).trim().toUpperCase().replace(/^[\(\[\{\.\:\-\s]+|[\)\]\}\.\:\-\s]+$/g, '');
            if (/^\d+$/.test(s)) {
              var n = parseInt(s, 10);
              if (n >= 1 && n <= 26) return String.fromCharCode(64 + n);
            }
            return s ? s.slice(0, 8) : String.fromCharCode(65 + (i || 0));
          };

      (q.options || []).forEach(function (opt, oIdx) {
        var key = opt.option_key;
        var dispKey = optLetterFn(key, oIdx);
        var isOrig = origSel.indexOf(key) !== -1;
        var isCorr = EXPL_VISIBLE && corrKeys.indexOf(key) !== -1;
        var isNewPick = newPick === key;

        var row = document.createElement(masked ? 'button' : 'div');
        if (masked) row.type = 'button';
        var cls = 'sol-opt';
        if (!masked && EXPL_VISIBLE) {
          if (isCorr) cls += ' is-correct';
          else if ((reattemptOn && isNewPick && !isCorr) || (!reattemptOn && isOrig && !isCorr)) cls += ' is-wrong';
          else if (reattemptOn && isOrig && !isCorr) cls += ' is-orig-wrong';
        }
        if (masked) cls += ' is-interactive';
        row.className = cls;

        var iconHtml = '';
        if (!masked && EXPL_VISIBLE) {
          if (isCorr) iconHtml = '<span class="sol-opt-mark">✓</span>';
          else if (reattemptOn && isNewPick && !isCorr) iconHtml = '<span class="sol-opt-mark">↺</span>';
          else if (isOrig && !isCorr) iconHtml = '<span class="sol-opt-mark">✗</span>';
          else iconHtml = '<span class="sol-opt-key">' + esc(dispKey) + '</span>';
        } else {
          iconHtml = '<span class="sol-opt-radio" aria-hidden="true"></span>';
        }

        var oTxt = (activeLang === 'hi' && opt.option_text_hi) ? opt.option_text_hi : (opt.option_text_en || opt.option_text_hi || '');
        var oImg = safeUrl(opt.image_url);
        var relFig = (window.CBTCommon && typeof window.CBTCommon.renderOptionFigure === 'function')
          ? window.CBTCommon.renderOptionFigure(q, key, activeLang, oIdx)
          : '';
        var figHtml = '';
        if (relFig) {
          figHtml = '<div class="cbt-opt-fig-wrap">' + relFig + '</div>';
        } else if (oImg) {
          figHtml = '<figure class="cbt-opt-fig"><div class="cbt-fig-frame">' +
            '<img src="' + esc(oImg) + '" alt="Option ' + esc(dispKey) + '" class="cbt-qimg sol-opt-img" loading="lazy" />' +
            '<button type="button" class="cbt-fig-zoom-btn" data-zoom-src="' + esc(oImg) + '" data-zoom-cap="Option ' + esc(dispKey) + '" aria-label="Zoom image" title="Expand">⤢</button>' +
            '</div></figure>';
        }
        var badgeHtml = '';
        if (!masked && EXPL_VISIBLE) {
          if (isCorr) {
            badgeHtml += '<span class="sol-opt-pill is-corr tabular-nums">' + Number(q.pct_answered_correctly || 0).toFixed(2) + '% answered correctly</span>';
          }
          if (reattemptOn && isOrig && !isCorr) {
            badgeHtml += '<span class="sol-opt-pill is-first">Your first attempt</span>';
          } else if (!reattemptOn && isOrig && !isCorr) {
            badgeHtml += '<span class="sol-opt-pill is-first">Your attempt</span>';
          }
        }

        row.innerHTML = (hasOptImgsSol
          ? '<div class="sol-opt-head">' + iconHtml + (oTxt ? '<span class="cbt-opt-text">' + renderRich(oTxt, q.math_enabled) + '</span>' : '<span class="sol-opt-letter-lbl">' + esc(dispKey) + '.</span>') + '</div>' +
            '<div class="sol-opt-body">' + figHtml + '</div>' +
            (badgeHtml ? '<div class="sol-opt-badges">' + badgeHtml + '</div>' : '')
          : iconHtml +
            '<div class="sol-opt-body">' +
            (oTxt ? '<div>' + renderRich(oTxt, q.math_enabled) + '</div>' : '') +
            figHtml +
            '</div>' +
            '<div class="sol-opt-badges">' + badgeHtml + '</div>');

        if (masked) {
          row.addEventListener('click', function () {
            reattemptPick[String(q.question_id)] = key;
            revealedMap[String(q.question_id)] = true;
            renderQuestion();
          });
        }
        optWrap.appendChild(row);
      });
    }

    // Reattempt banner
    var reBanner = document.getElementById('solReattemptBanner');
    if (reBanner) reBanner.style.display = (masked && EXPL_VISIBLE) ? 'flex' : 'none';

    // Explanation block
    var expBox = document.getElementById('solExplanationBox');
    if (expBox) {
      if (!EXPL_VISIBLE) {
        expBox.style.display = 'block';
        expBox.innerHTML = '<div class="as-alert as-alert-info" style="margin:0;">Detailed solutions and correct answers will be released according to the examination visibility settings.</div>';
      } else if (masked) {
        expBox.style.display = 'none';
      } else {
        var expTxt = (activeLang === 'hi' && q.explanation_hi) ? q.explanation_hi : (q.explanation_en || q.explanation_hi || '');
        var solImg = safeUrl(q.solution_image_url);
        var expBlob = ((q.explanation_en || '') + ' ' + (q.explanation_hi || '')).toLowerCase();
        var isAi = expBlob.indexOf('[ai generated]') !== -1 || expBlob.indexOf('[ai जनरेटेड]') !== -1;
        var corrLabel = (q.correct_options || []).map(function (ck, ci) {
          return (window.CBTCommon && window.CBTCommon.optionLetter) ? window.CBTCommon.optionLetter(ck, ci) : ck;
        }).join(', ');

        expBox.style.display = 'block';
        expBox.innerHTML =
          '<div class="sol-exp-head"><span>Solution</span>' +
          (isAi ? ' <span class="cmp-badge cmp-badge-info" style="font-size:0.7rem;">🤖 AI Generated</span>' : '') +
          '</div>' +
          (corrLabel ? '<p class="sol-exp-ans">Correct Answer: <strong>Option ' + esc(corrLabel) + '</strong></p>' : '') +
          (expTxt ? '<div class="sol-exp-body">' + renderRich(expTxt, q.math_enabled) + '</div>' : '<div class="sol-exp-body" style="color:var(--text-muted);">No additional text explanation provided for this question.</div>') +
          (solImg ? '<img class="cbt-qimg" src="' + esc(solImg) + '" alt="Solution diagram" />' : '');
      }
    }

    var prevBtn = document.getElementById('solPrevBtn');
    var nextBtn = document.getElementById('solNextBtn');
    if (prevBtn) prevBtn.disabled = curIdx <= 0;
    if (nextBtn) nextBtn.disabled = curIdx >= QUESTIONS.length - 1;
  }

  function renderAll() {
    renderSectionTabs();
    renderCountsAndPalette();
    renderQuestion();
  }

  function bind(id, ev, fn) {
    var el = document.getElementById(id);
    if (el) el.addEventListener(ev, fn);
  }

  bind('solPrevBtn', 'click', function () {
    if (curIdx > 0) { curIdx--; renderAll(); }
  });
  bind('solNextBtn', 'click', function () {
    if (curIdx < QUESTIONS.length - 1) { curIdx++; renderAll(); }
  });
  bind('solLangSelect', 'change', function (ev) {
    activeLang = ev.target.value === 'hi' ? 'hi' : 'en';
    renderQuestion();
  });
  bind('solFilterSelect', 'change', function (ev) {
    filterMode = ev.target.value || 'all';
    var first = QUESTIONS.findIndex(function (q) { return matchesFilter(q); });
    if (first >= 0) curIdx = first;
    // Always start with mobile solutions palette collapsed on <= 900px
  (function () {
    var wsInit = document.getElementById('solWorkspace');
    if (wsInit) wsInit.classList.remove('is-mobile-palette-open');
    window.addEventListener('resize', function () {
      if (wsInit && window.innerWidth <= 900) wsInit.classList.remove('is-mobile-palette-open');
    });
  })();

  renderAll();
  });
  bind('solReattemptToggle', 'change', function (ev) {
    reattemptOn = !!ev.target.checked;
    if (reattemptOn) {
      revealedMap = {};
      reattemptPick = {};
    }
    renderQuestion();
  });
  bind('solRevealBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    revealedMap[String(q.question_id)] = true;
    renderQuestion();
  });
  bind('solSaveBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var k = String(q.question_id);
    if (savedMap[k]) delete savedMap[k];
    else savedMap[k] = true;
    try { localStorage.setItem(SAVED_KEY, JSON.stringify(savedMap)); } catch (e) {}
    renderQuestion();
    renderCountsAndPalette();
  });
  bind('solAttemptSwitch', 'change', function (ev) {
    if (ev.target.value) window.location.href = ev.target.value;
  });
  bind('solPalToggleHandle', 'click', function () {
    var ws = document.getElementById('solWorkspace');
    if (!ws) return;
    if (window.innerWidth <= 900) {
      ws.classList.toggle('is-mobile-palette-open');
    } else {
      ws.classList.toggle('is-palette-collapsed');
      var h = document.getElementById('solPalToggleHandle');
      if (h) h.textContent = ws.classList.contains('is-palette-collapsed') ? '‹' : '›';
    }
  });
  bind('solMobilePalBtn', 'click', function () {
    var ws = document.getElementById('solWorkspace');
    if (ws) ws.classList.toggle('is-mobile-palette-open');
  });
  bind('solPalBackdrop', 'click', function () {
    var ws = document.getElementById('solWorkspace');
    if (ws) ws.classList.remove('is-mobile-palette-open');
  });
  bind('solPalCloseBtn', 'click', function () {
    var ws = document.getElementById('solWorkspace');
    if (ws) ws.classList.remove('is-mobile-palette-open');
  });
  bind('solOpenPaperBtn', 'click', function () {
    var list = document.getElementById('solPaperList');
    if (list) {
      list.innerHTML = QUESTIONS.map(function (q) {
        var t = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || '');
        var cat = qCategory(q);
        return '<div style="padding:10px 0;border-bottom:1px solid var(--border-subtle);display:flex;justify-content:space-between;gap:10px;">' +
          '<div><strong>Q' + q.number + '.</strong> ' + renderRich(t, q.math_enabled) + '</div>' +
          '<span class="cmp-badge ' + (cat === 'correct' ? 'cmp-badge-success' : (cat === 'incorrect' ? 'cmp-badge-danger' : '')) + '" style="flex-shrink:0;align-self:flex-start;">' + cat + '</span>' +
          '</div>';
      }).join('');
    }
    if (window.CMPUI) window.CMPUI.openModal('solPaperModal');
  });
  bind('solOpenSummaryBtn', 'click', function () {
    var tbody = document.getElementById('solSummaryBody');
    if (tbody) {
      var rows = DATA.sectional_rows || [];
      tbody.innerHTML = rows.map(function (s) {
        return '<tr><td><strong>' + esc(s.name) + '</strong></td><td>' + s.total + '</td>' +
          '<td style="color:#059669;font-weight:700;">' + s.correct + '</td>' +
          '<td style="color:#dc2626;font-weight:700;">' + s.incorrect + '</td>' +
          '<td>' + s.unattempted + '</td>' +
          '<td><strong>' + s.score + ' / ' + Math.round(s.max_marks) + '</strong></td></tr>';
      }).join('');
    }
    if (window.CMPUI) window.CMPUI.openModal('solSummaryModal');
  });

  document.addEventListener('keydown', function (ev) {
    if (ev.target && (ev.target.tagName === 'INPUT' || ev.target.tagName === 'TEXTAREA' || ev.target.tagName === 'SELECT')) return;
    if (ev.key === 'ArrowRight' && curIdx < QUESTIONS.length - 1) { curIdx++; renderAll(); }
    else if (ev.key === 'ArrowLeft' && curIdx > 0) { curIdx--; renderAll(); }
  });

  bind('solReportBtn', 'click', function () {
    var inp = document.getElementById('solReportReason');
    if (inp) inp.value = '';
    if (window.CMPUI) window.CMPUI.openModal('solReportModal');
  });
  bind('solReportSubmitBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    var inp = document.getElementById('solReportReason');
    var cat = document.getElementById('solReportCategory');
    var reason = inp ? inp.value.trim() : '';
    if (!q || !reason) {
      if (window.CMPUI) window.CMPUI.toast('Please describe the issue briefly.', 'warning');
      return;
    }
    var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
    fetch('/mocktest/api/reports', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify({
        source: 'question',
        test_id: DATA.test_id,
        question_id: q.question_id,
        error_category: cat ? cat.value : 'wrong_answer',
        reason: reason,
        route_path: window.location.pathname
      })
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (window.CMPUI) {
        window.CMPUI.closeModal('solReportModal');
        window.CMPUI.toast((d && (d.message || d.error)) || 'Report submitted to Teacher & Admin.', d && d.ok ? 'success' : 'danger');
      }
    }).catch(function () {
      if (window.CMPUI) window.CMPUI.toast('Network error submitting report.', 'danger');
    });
  });

  // Always start with mobile solutions palette collapsed on <= 900px
  (function () {
    var wsInit = document.getElementById('solWorkspace');
    if (wsInit) wsInit.classList.remove('is-mobile-palette-open');
    window.addEventListener('resize', function () {
      if (wsInit && window.innerWidth <= 900) wsInit.classList.remove('is-mobile-palette-open');
    });
  })();

  renderAll();
})();
