/**
 * CBT Examination Runner (`app/static/js/pages/cbt_runner.js`)
 * Supports both Standard Single-Section and Multi-Section/Sub-Section Timed Modes,
 * matching all 15 reference layouts while preserving server-authoritative timers,
 * tab conflict protection, offline retry queue, bookmarks, structured error reporting,
 * bidirectional comprehension jump pills, image zoom lightboxes, and Symbols guide.
 */
(function () {
  'use strict';

  var root = document.getElementById('cbtRunnerRoot');
  if (!root) return;

  var stateEl = document.getElementById('cbtStateJson');
  var STATE;
  try {
    STATE = JSON.parse(stateEl ? stateEl.textContent : '{}');
  } catch (e) {
    return;
  }

  var C = window.CBTCommon || {
    esc: function (s) { return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); },
    safeUrl: function (u) { return String(u || ''); },
    renderRich: function (t) { return String(t || '').replace(/\n/g, '<br/>'); },
    renderTablesHtml: function () { return ''; },
    renderQuestionFigures: function () { return ''; },
    renderOptionFigure: function () { return ''; },
    optionLetter: function (k, i) {
      var s = String(k == null ? '' : k).trim().toUpperCase().replace(/^[\(\[\{\.\:\-\s]+|[\)\]\}\.\:\-\s]+$/g, '');
      if (/^\d+$/.test(s)) { var n = parseInt(s, 10); if (n >= 1 && n <= 26) return String.fromCharCode(64 + n); }
      return s ? s.slice(0, 8) : String.fromCharCode(65 + (i || 0));
    },
  };

  var ATTEMPT_UID = STATE.attempt_uid;
  var TAB_TOKEN = STATE.tab_token || '';
  var QUESTIONS = STATE.questions || [];
  var ALL_SECTIONS = STATE.sections || (STATE.test && STATE.test.sections) || [];
  var ANSWERS = STATE.answers || {};
  var VISITS = STATE.visits || {};
  var SUBMITTED_SECTIONS = Array.isArray(STATE.submitted_sections) ? STATE.submitted_sections.map(String) : [];
  var BOOKMARKED = new Set((STATE.bookmarked_question_ids || []).map(Number));
  var UI_MODE = String(STATE.ui_mode || (STATE.test && STATE.test.ui_mode) || root.getAttribute('data-ui-mode') || 'standard').toLowerCase();
  var RESULT_URL_BASE = root.getAttribute('data-result-url-base') || '/mocktest/result/__UID__';
  var DASHBOARD_URL = root.getAttribute('data-dashboard-url') || '/mocktest/student';

  // Detect multi-section mode automatically when sections have parents or UI mode explicitly set
  var HAS_SUBSECTIONS = ALL_SECTIONS.some(function (s) { return s.parent_section_id != null && s.parent_section_id !== ''; });
  var IS_MULTI_MODE = (UI_MODE === 'multi_section' || HAS_SUBSECTIONS || ALL_SECTIONS.length > 2);

  var curIdx = Math.max(0, Math.min(QUESTIONS.length - 1, Number(STATE.current_question_index || 0)));
  var activeLang = (STATE.selected_lang === 'hi') ? 'hi' : 'en';
  var remainingSec = Math.max(0, Number(STATE.remaining_sec || 0));
  var qFontScale = 1.0;
  var qOpenedAtMs = Date.now();
  var isPaused = (STATE.status === 'paused');
  var isSubmitting = false;
  var pendingQueue = [];
  var curSectionFilter = null;
  var drawerViewMode = 'grid'; // 'grid' | 'list'
  var activePartIdx = 0;
  var pendingConfirmAction = null; // { type: 'test'|'section', sectionId, title }
  var timerId = null;

  var workspaceEl = document.getElementById('cbtWorkspace');
  var offlineBanner = document.getElementById('cbtOfflineBanner');
  var qScrollEl = document.getElementById('cbtQScroll');
  var passagePaneEl = document.getElementById('cbtPassagePane');
  var questionPaneEl = document.getElementById('cbtQuestionPane');
  var jumpPillEl = document.getElementById('cbtJumpPill');

  function fmtHMS(total) {
    total = Math.max(0, Math.floor(total));
    return {
      h: String(Math.floor(total / 3600)).padStart(2, '0'),
      m: String(Math.floor((total % 3600) / 60)).padStart(2, '0'),
      s: String(total % 60).padStart(2, '0'),
    };
  }

  function fmtHMSStr(total) {
    var t = fmtHMS(total);
    return t.h + ':' + t.m + ':' + t.s;
  }

  function renderTimer() {
    var t = fmtHMS(remainingSec);
    var hh = document.getElementById('cbtHH');
    var mm = document.getElementById('cbtMM');
    var ss = document.getElementById('cbtSS');
    if (hh) hh.textContent = t.h;
    if (mm) mm.textContent = t.m;
    if (ss) ss.textContent = t.s;
    var box = document.getElementById('cbtTimerBox');
    if (box) box.classList.toggle('is-urgent', remainingSec <= 300);

    var urg = document.getElementById('cbtUrgencyPill');
    if (urg) {
      var minsLeft = Math.ceil(remainingSec / 60);
      if (IS_MULTI_MODE && minsLeft <= 40 && remainingSec > 0) {
        urg.style.display = 'inline-flex';
        urg.textContent = 'Last ' + minsLeft + ' Min' + (minsLeft === 1 ? '' : 's');
      } else {
        urg.style.display = 'none';
      }
    }

    var q = QUESTIONS[curIdx];
    var qTimerEl = document.getElementById('cbtQTime');
    if (q && qTimerEl && !isPaused) {
      var prevSpent = (VISITS[String(q.question_id)] && VISITS[String(q.question_id)].total_time_sec) || 0;
      var delta = Math.max(0, Math.floor((Date.now() - qOpenedAtMs) / 1000));
      var qt = prevSpent + delta;
      qTimerEl.textContent = String(Math.floor(qt / 60)).padStart(2, '0') + ':' + String(qt % 60).padStart(2, '0');
    }
  }

  function apiPost(path, payload) {
    payload = Object.assign({}, payload || {}, { tab_token: TAB_TOKEN });
    return fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (r) {
      return r.json().then(function (d) { return { status: r.status, body: d }; });
    });
  }

  function handleSaveError(res, retryFn) {
    if (res && res.status === 409 && res.body && String(res.body.error || '').toLowerCase().indexOf('tab') !== -1) {
      if (window.CMPUI) window.CMPUI.openModal('cbtTabConflictModal');
      return;
    }
    if (retryFn) {
      pendingQueue.push(retryFn);
      if (offlineBanner) offlineBanner.style.display = 'flex';
    }
  }

  function flushOfflineQueue() {
    if (!pendingQueue.length) {
      if (offlineBanner) offlineBanner.style.display = 'none';
      return;
    }
    var copy = pendingQueue.slice();
    pendingQueue = [];
    copy.forEach(function (fn) { fn(); });
  }

  window.addEventListener('online', flushOfflineQueue);
  window.addEventListener('offline', function () { if (offlineBanner) offlineBanner.style.display = 'flex'; });

  function getAnswerEntry(qid) {
    var k = String(qid);
    if (!ANSWERS[k]) {
      ANSWERS[k] = { selected_options: [], status: 'not_visited', is_marked_for_review: false, is_visited: false };
    }
    return ANSWERS[k];
  }

  function computeStatus(entry) {
    if (!entry.is_visited) return 'not_visited';
    var hasSel = entry.selected_options && entry.selected_options.length > 0;
    if (hasSel && entry.is_marked_for_review) return 'answered_and_marked';
    if (entry.is_marked_for_review) return 'marked_for_review';
    if (hasSel) return 'answered';
    return 'not_answered';
  }

  function secTitle(s) { return (s && (s.name || s.title)) || 'Section'; }
  function isSecSubmitted(sid) { return sid != null && SUBMITTED_SECTIONS.indexOf(String(sid)) !== -1; }

  function getTopLevelSections() {
    if (!ALL_SECTIONS.length) return [];
    if (HAS_SUBSECTIONS) {
      return ALL_SECTIONS.filter(function (s) { return s.parent_section_id == null || s.parent_section_id === ''; });
    }
    return ALL_SECTIONS;
  }

  function getChildSections(parentId) {
    return ALL_SECTIONS.filter(function (s) { return String(s.parent_section_id) === String(parentId); });
  }

  function activeSectionObj() {
    var q = QUESTIONS[curIdx];
    if (!q || !q.section_id) return null;
    return ALL_SECTIONS.find(function (s) { return String(s.id) === String(q.section_id); }) || null;
  }

  function renderSectionBars() {
    var t1 = document.getElementById('cbtTier1Bar');
    var t2 = document.getElementById('cbtTier2Bar');
    var strip = document.getElementById('cbtMultiStatusStrip');
    var subSecBtn = document.getElementById('cbtSubmitSubSecBtn');
    var topSecs = getTopLevelSections();
    var curQ = QUESTIONS[curIdx];
    var curSec = activeSectionObj();

    if (strip) strip.style.display = IS_MULTI_MODE ? 'flex' : 'none';
    if (subSecBtn) subSecBtn.style.display = (IS_MULTI_MODE && ALL_SECTIONS.length > 0) ? 'inline-flex' : 'none';

    if (t1) {
      if (!ALL_SECTIONS.length) {
        t1.innerHTML = '<button type="button" class="cbt-sec-tab is-active" data-sec-id="all">' + C.esc((STATE.test && STATE.test.subject) || 'Test') + '</button>';
      } else {
        var html = (!IS_MULTI_MODE) ? '<button type="button" class="cbt-sec-tab' + (curSectionFilter === null ? ' is-active' : '') + '" data-sec-id="all">All</button>' : '';
        topSecs.forEach(function (s) {
          var isCur = false;
          if (HAS_SUBSECTIONS && curSec) {
            isCur = (String(curSec.parent_section_id) === String(s.id) || String(curSec.id) === String(s.id));
          } else {
            isCur = curSectionFilter !== null ? String(curSectionFilter) === String(s.id) : (curQ && String(curQ.section_id) === String(s.id));
          }
          var locked = isSecSubmitted(s.id);
          html += '<button type="button" class="cbt-sec-tab' + (isCur ? ' is-active' : '') + (locked ? ' is-locked' : '') + '" data-sec-id="' + C.esc(s.id) + '">' +
            (locked ? '✓ ' : '') + C.esc(secTitle(s)) + '</button>';
        });
        t1.innerHTML = html;
        t1.querySelectorAll('.cbt-sec-tab').forEach(function (btn) {
          btn.addEventListener('click', function () {
            var sid = btn.getAttribute('data-sec-id');
            if (sid === 'all') { curSectionFilter = null; renderCountsAndPalette(); return; }
            if (isSecSubmitted(sid)) {
              if (window.CMPUI) window.CMPUI.toast('This section is already submitted.', 'info');
              return;
            }
            var kids = HAS_SUBSECTIONS ? getChildSections(sid) : [];
            var targetId = kids.length ? (kids.find(function (k) { return !isSecSubmitted(k.id); }) || kids[0]).id : sid;
            curSectionFilter = targetId;
            var first = QUESTIONS.findIndex(function (q) { return String(q.section_id) === String(targetId); });
            if (first >= 0) navigateTo(first);
            else { renderSectionBars(); renderCountsAndPalette(); }
          });
        });
      }
    }

    if (t2) {
      var curParentId = (HAS_SUBSECTIONS && curSec) ? (curSec.parent_section_id || curSec.id) : null;
      var kids = curParentId ? getChildSections(curParentId) : [];
      if (kids.length) {
        t2.style.display = 'flex';
        t2.innerHTML = kids.map(function (k) {
          var act = curQ && String(curQ.section_id) === String(k.id);
          var locked = isSecSubmitted(k.id);
          return '<button type="button" class="cbt-subsec-pill' + (act ? ' is-active' : '') + (locked ? ' is-locked' : '') + '" data-subsec-id="' + C.esc(k.id) + '">' +
            (locked ? '✓ ' : '') + C.esc(secTitle(k)) + '</button>';
        }).join('');
        t2.querySelectorAll('.cbt-subsec-pill').forEach(function (btn) {
          btn.addEventListener('click', function () {
            var sid = btn.getAttribute('data-subsec-id');
            if (isSecSubmitted(sid)) return;
            curSectionFilter = sid;
            var first = QUESTIONS.findIndex(function (q) { return String(q.section_id) === String(sid); });
            if (first >= 0) navigateTo(first);
          });
        });
      } else {
        t2.style.display = 'none';
      }
    }
  }

  function renderPaletteButton(q, idx, square) {
    var e = getAnswerEntry(q.question_id);
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = (square ? 'cbt-pal-sq-btn' : 'cbt-pal-btn') + (idx === curIdx ? ' is-current' : '');
    btn.setAttribute('data-status', e.status);
    btn.innerHTML = String(q.number) + ((square && (e.status === 'marked_for_review' || e.status === 'answered_and_marked')) ? '<i class="cbt-tri">▲</i>' : '');
    btn.setAttribute('aria-label', 'Question ' + q.number + ' ' + e.status.replace(/_/g, ' '));
    btn.addEventListener('click', function () {
      if (isSecSubmitted(q.section_id)) {
        if (window.CMPUI) window.CMPUI.toast('This section is already submitted.', 'info');
        return;
      }
      navigateTo(idx);
      if (workspaceEl && window.innerWidth <= 900) workspaceEl.classList.remove('is-mobile-palette-open');
    });
    return btn;
  }

  function renderCountsAndPalette() {
    var counts = { not_visited: 0, not_answered: 0, answered: 0, marked_for_review: 0, answered_and_marked: 0 };
    QUESTIONS.forEach(function (q) {
      var e = getAnswerEntry(q.question_id);
      e.status = computeStatus(e);
      if (counts[e.status] !== undefined) counts[e.status]++;
    });
    var totalAns = counts.answered + counts.answered_and_marked;
    var setC = function (id, v) { var el = document.getElementById(id); if (el) el.textContent = String(v); };
    setC('cntAnswered', totalAns);
    setC('cntMarked', counts.marked_for_review);
    setC('cntNotVisited', counts.not_visited);
    setC('cntAnsMarked', counts.answered_and_marked);
    setC('cntNotAnswered', counts.not_answered);
    setC('cbtTotalAnsweredPill', totalAns);
    setC('msAnsCount', totalAns);
    setC('msUnansCount', Math.max(0, QUESTIONS.length - totalAns));

    // Toggle standard vs multi-section drawer sections
    var viewTabs = document.getElementById('cbtDrawerViewTabs');
    var stdLeg = document.getElementById('cbtStdLegend');
    var msCard = document.getElementById('cbtMultiSummaryCard');
    var partPills = document.getElementById('cbtPartPills');
    var palGrid = document.getElementById('cbtPalGrid');
    var palList = document.getElementById('cbtPalList');
    var palSecBanner = document.getElementById('cbtPalSecBanner');
    var msAcc = document.getElementById('cbtMultiPalAccordions');

    if (IS_MULTI_MODE && ALL_SECTIONS.length) {
      if (viewTabs) viewTabs.style.display = 'none';
      if (stdLeg) stdLeg.style.display = 'none';
      if (msCard) msCard.style.display = 'block';
      if (palGrid) palGrid.style.display = 'none';
      if (palList) palList.style.display = 'none';
      if (palSecBanner) palSecBanner.style.display = 'none';
      if (msAcc) msAcc.style.display = 'block';

      var topSecs = getTopLevelSections();
      if (partPills) {
        partPills.style.display = 'flex';
        partPills.innerHTML = topSecs.map(function (s, i) {
          var lbl = s.part_label || ('PART - ' + String.fromCharCode(65 + i));
          return '<button type="button" class="cbt-part-pill' + (i === activePartIdx ? ' is-active' : '') + '" data-pidx="' + i + '">' + C.esc(lbl) + '</button>';
        }).join('');
        partPills.querySelectorAll('.cbt-part-pill').forEach(function (b) {
          b.addEventListener('click', function () {
            activePartIdx = Number(b.getAttribute('data-pidx') || 0);
            renderCountsAndPalette();
          });
        });
      }

      if (msAcc) {
        var selTop = topSecs[activePartIdx] || topSecs[0];
        var kids = HAS_SUBSECTIONS ? getChildSections(selTop.id) : [selTop];
        msAcc.innerHTML = '<div class="cbt-ms-sec-title">' + C.esc(secTitle(selTop)) + '</div>';
        kids.forEach(function (k) {
          var locked = isSecSubmitted(k.id);
          var det = document.createElement('details');
          det.className = 'cbt-ms-acc';
          det.open = !locked;
          var sum = document.createElement('summary');
          sum.innerHTML = '<span>' + (locked ? '✓ ' : '') + C.esc(secTitle(k)) + '</span>';
          det.appendChild(sum);
          var grid = document.createElement('div');
          grid.className = 'cbt-pal-grid-7';
          QUESTIONS.forEach(function (q, idx) {
            if (String(q.section_id) === String(k.id) || (!HAS_SUBSECTIONS && ALL_SECTIONS.length === 1)) {
              grid.appendChild(renderPaletteButton(q, idx, true));
            }
          });
          det.appendChild(grid);
          msAcc.appendChild(det);
        });
      }
      return;
    }

    // Standard Mode: Grid View | List View
    if (viewTabs) viewTabs.style.display = 'flex';
    if (stdLeg) stdLeg.style.display = 'grid';
    if (msCard) msCard.style.display = 'none';
    if (partPills) partPills.style.display = 'none';
    if (msAcc) msAcc.style.display = 'none';
    if (palSecBanner) palSecBanner.style.display = 'block';

    var filtered = QUESTIONS.map(function (q, idx) { return { q: q, idx: idx }; }).filter(function (it) {
      return curSectionFilter === null || String(it.q.section_id) === String(curSectionFilter);
    });

    if (drawerViewMode === 'list') {
      if (palGrid) palGrid.style.display = 'none';
      if (palList) {
        palList.style.display = 'flex';
        palList.innerHTML = '';
        filtered.forEach(function (it) {
          var q = it.q, idx = it.idx;
          var e = getAnswerEntry(q.question_id);
          var row = document.createElement('button');
          row.type = 'button';
          row.className = 'cbt-pal-list-row' + (idx === curIdx ? ' is-current' : '');
          var stem = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || q.question_text_hi || '');
          row.innerHTML = '<span class="cbt-pal-btn" data-status="' + e.status + '">' + q.number + '</span>' +
            '<span class="cbt-pal-list-text">' + C.esc(String(stem).replace(/<[^>]*>/g, '').slice(0, 95)) + '</span>';
          row.addEventListener('click', function () {
            navigateTo(idx);
            if (workspaceEl && window.innerWidth <= 900) workspaceEl.classList.remove('is-mobile-palette-open');
          });
          palList.appendChild(row);
        });
      }
    } else {
      if (palList) palList.style.display = 'none';
      if (palGrid) {
        palGrid.style.display = 'grid';
        palGrid.className = 'cbt-pal-grid-7';
        palGrid.innerHTML = '';
        filtered.forEach(function (it) {
          palGrid.appendChild(renderPaletteButton(it.q, it.idx, false));
        });
      }
    }
  }

  function pickPassageLang(rawPassage) {
    var p = String(rawPassage || '').trim();
    if (!p) return '';
    if (p.indexOf('|||') !== -1) {
      var parts = p.split('|||');
      return (activeLang === 'hi' && (parts[1] || '').trim()) ? parts[1].trim() : ((parts[0] || '').trim() || (parts[1] || '').trim());
    }
    return p;
  }

  function computePassageRange(idx) {
    var cur = QUESTIONS[idx];
    var p = cur ? String(cur.passage_text || '').trim() : '';
    if (!p) return null;
    var s = idx, e = idx;
    while (s > 0 && String(QUESTIONS[s - 1].passage_text || '').trim() === p) s--;
    while (e < QUESTIONS.length - 1 && String(QUESTIONS[e + 1].passage_text || '').trim() === p) e++;
    return { start: QUESTIONS[s].number, end: QUESTIONS[e].number, count: e - s + 1 };
  }

  function updateJumpPill() {
    if (!jumpPillEl || !qScrollEl || !passagePaneEl || passagePaneEl.style.display === 'none') {
      if (jumpPillEl) jumpPillEl.style.display = 'none';
      return;
    }
    var hasScroll = qScrollEl.scrollHeight > qScrollEl.clientHeight + 80;
    if (!hasScroll) {
      jumpPillEl.style.display = 'none';
      return;
    }
    jumpPillEl.style.display = 'inline-flex';
    var qTop = questionPaneEl ? questionPaneEl.offsetTop : 400;
    var nearQuestion = (qScrollEl.scrollTop + qScrollEl.clientHeight * 0.45) >= qTop;
    jumpPillEl.textContent = nearQuestion ? 'Jump to Comprehension ⌃' : 'Jump to Question ⌄';
    jumpPillEl.setAttribute('data-dir', nearQuestion ? 'up' : 'down');
  }

  function renderQuestion() {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var entry = getAnswerEntry(q.question_id);
    if (!entry.is_visited) {
      entry.is_visited = true;
      entry.status = computeStatus(entry);
    }

    var qTitleEl = document.getElementById('cbtQTitle');
    var qMarksPosEl = document.getElementById('cbtQPos');
    var qMarksNegEl = document.getElementById('cbtQNeg');
    var qLangSel = document.getElementById('cbtQLangSelect');
    var biBtn = document.getElementById('cbtLangToggleBtn');
    var bmBtn = document.getElementById('cbtBookmarkBtn');
    var starBtn = document.getElementById('cbtStarBtn');
    var prevBtn = document.getElementById('cbtPrevBtn');
    var markBtn = document.getElementById('cbtMarkNextBtn');
    var palSecBanner = document.getElementById('cbtPalSecBanner');

    if (qTitleEl) qTitleEl.textContent = String(q.number);
    if (qMarksPosEl) qMarksPosEl.textContent = '+' + Number(q.pos_marks || 0).toFixed(1);
    if (qMarksNegEl) qMarksNegEl.textContent = '-' + Number(q.neg_marks || 0).toFixed(1);
    if (qLangSel) qLangSel.value = activeLang;

    // Auto-hide E|अ toggle on single-language sections (e.g. English Comprehension)
    var secObj = activeSectionObj();
    var isBilingual = !(secObj && secObj.is_bilingual === 0) && Boolean(q.question_text_hi && q.question_text_en);
    if (biBtn) biBtn.style.display = isBilingual ? 'inline-flex' : 'none';
    if (qLangSel) qLangSel.style.display = isBilingual ? 'inline-block' : 'none';

    // Bookmark & Star state
    var isBm = BOOKMARKED.has(Number(q.question_id));
    if (bmBtn) {
      bmBtn.classList.toggle('is-active', isBm);
      bmBtn.setAttribute('aria-pressed', isBm ? 'true' : 'false');
    }
    var isMarked = !!entry.is_marked_for_review;
    if (starBtn) {
      starBtn.textContent = isMarked ? '★' : '☆';
      starBtn.classList.toggle('is-active', isMarked);
      starBtn.setAttribute('aria-pressed', isMarked ? 'true' : 'false');
    }
    if (markBtn) {
      markBtn.textContent = isMarked ? 'Unmark Review' : 'Mark For Review';
      markBtn.classList.toggle('is-unmark', isMarked);
    }
    if (prevBtn) prevBtn.style.visibility = (curIdx === 0) ? 'hidden' : 'visible';

    // Passage split / stacked comprehension layout
    var rawPassage = String(q.passage_text || '').trim();
    var hasPassage = Boolean(rawPassage);
    if (qScrollEl) qScrollEl.classList.toggle('has-passage', hasPassage);
    if (passagePaneEl) {
      passagePaneEl.style.display = hasPassage ? 'block' : 'none';
      if (hasPassage) {
        var rng = computePassageRange(curIdx);
        var pt = document.getElementById('cbtPassageTitle');
        var pr = document.getElementById('cbtPassageRange');
        var pb = document.getElementById('cbtPassageBody');
        var pm = document.getElementById('cbtPassageMedia');
        if (pt) pt.textContent = 'Comprehension:';
        if (pr) pr.textContent = rng ? ('(Que No. ' + rng.start + ' - ' + rng.end + ')') : '';
        if (pb) {
          pb.style.fontSize = (qFontScale * 0.96) + 'rem';
          pb.innerHTML = C.renderRich(pickPassageLang(rawPassage), q.math_enabled);
        }
        if (pm) pm.innerHTML = C.renderTablesHtml(q, activeLang) + C.renderQuestionFigures(q, activeLang, ['passage']);
      }
    }

    // Interleaved Pre-Diagram Instruction + Diagram + Post-Diagram Question Stem
    var dirEl = document.getElementById('cbtQDirection');
    var mediaTopEl = document.getElementById('cbtQMediaTop');
    var qTextEl = document.getElementById('cbtQText');
    var qMediaEl = document.getElementById('cbtQMedia');
    var dirTxt = (activeLang === 'hi' && q.direction_text_hi) ? q.direction_text_hi : (q.direction_text_en || q.direction_text_hi || '');
    var qFigsHtml = C.renderQuestionFigures(q, activeLang, ['question', 'stem', 'diagram']);
    var qTablesHtml = hasPassage ? '' : C.renderTablesHtml(q, activeLang);

    if (dirEl && mediaTopEl && qMediaEl) {
      if (dirTxt && qFigsHtml) {
        dirEl.style.display = 'block';
        dirEl.innerHTML = C.renderRich(dirTxt, q.math_enabled);
        mediaTopEl.innerHTML = qFigsHtml + qTablesHtml;
        qMediaEl.innerHTML = '';
      } else {
        dirEl.style.display = dirTxt ? 'block' : 'none';
        dirEl.innerHTML = dirTxt ? C.renderRich(dirTxt, q.math_enabled) : '';
        mediaTopEl.innerHTML = '';
        qMediaEl.innerHTML = qFigsHtml + qTablesHtml;
      }
    }

    var stem = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || q.question_text_hi || '');
    if (qTextEl) {
      qTextEl.style.fontSize = (qFontScale * 1.02) + 'rem';
      qTextEl.innerHTML = C.renderRich(stem, q.math_enabled);
    }

    if (palSecBanner) {
      palSecBanner.textContent = secObj ? secTitle(secObj) : (q.subject || 'Test');
    }

    // Lettered Option Cards (A., B., C., D.) with aligned zoomable option figures
    var qOptionsEl = document.getElementById('cbtQOptions');
    if (qOptionsEl) {
      qOptionsEl.innerHTML = '';
      var hasOptImgs = (q.options || []).some(function (opt, oIdx) {
        return !!(opt.image_url || C.renderOptionFigure(q, opt.option_key, activeLang, oIdx));
      });
      qOptionsEl.classList.toggle('cbt-opts-img-grid', hasOptImgs);
      var inputType = q.question_type === 'multi_mcq' ? 'checkbox' : 'radio';
      (q.options || []).forEach(function (opt, oIdx) {
        var optLbl = (typeof C.optionLetter === 'function')
          ? C.optionLetter(opt.option_key, oIdx)
          : (String(opt.option_key || '').trim().toUpperCase() || String.fromCharCode(65 + oIdx));
        var isSel = (entry.selected_options || []).indexOf(opt.option_key) !== -1;
        var label = document.createElement('label');
        label.className = 'cbt-opt cbt-opt-card' + (isSel ? ' is-selected' : '');

        var inp = document.createElement('input');
        inp.type = inputType;
        inp.name = 'cbt_opt_' + q.question_id;
        inp.value = opt.option_key;
        inp.checked = isSel;
        inp.className = 'sr-only';
        inp.addEventListener('change', function () {
          if (inputType === 'radio') {
            entry.selected_options = [opt.option_key];
          } else {
            var set = (entry.selected_options || []).slice();
            var pos = set.indexOf(opt.option_key);
            if (inp.checked && pos === -1) set.push(opt.option_key);
            if (!inp.checked && pos !== -1) set.splice(pos, 1);
            entry.selected_options = set;
          }
          qOptionsEl.querySelectorAll('.cbt-opt-card').forEach(function (el) {
            var box = el.querySelector('input');
            el.classList.toggle('is-selected', !!(box && box.checked));
          });
        });

        var numBadge = document.createElement('span');
        numBadge.className = 'cbt-opt-num';
        numBadge.textContent = optLbl + '.';

        var body = document.createElement('div');
        body.className = 'cbt-opt-body';
        var txt = (activeLang === 'hi' && opt.option_text_hi) ? opt.option_text_hi : (opt.option_text_en || opt.option_text_hi || '');
        if (txt) {
          var span = document.createElement('span');
          span.className = 'cbt-opt-text';
          span.innerHTML = C.renderRich(txt, q.math_enabled);
          span.style.fontSize = (qFontScale * 0.96) + 'rem';
          body.appendChild(span);
        }
        var relFig = C.renderOptionFigure(q, opt.option_key, activeLang, oIdx);
        if (relFig) {
          label.classList.add('has-opt-fig');
          var fwrap = document.createElement('div');
          fwrap.className = 'cbt-opt-fig-wrap';
          fwrap.innerHTML = relFig;
          body.appendChild(fwrap);
        } else if (opt.image_url) {
          var safeImg = C.safeUrl(opt.image_url);
          if (safeImg) {
            label.classList.add('has-opt-fig');
            var owrap = document.createElement('figure');
            owrap.className = 'cbt-opt-fig';
            owrap.innerHTML = '<div class="cbt-fig-frame">' +
              '<img class="cbt-qimg" src="' + C.esc(safeImg) + '" alt="Option ' + C.esc(optLbl) + '" loading="lazy" />' +
              '<button type="button" class="cbt-fig-zoom-btn" data-zoom-src="' + C.esc(safeImg) + '" data-zoom-cap="Option ' + C.esc(optLbl) + '" aria-label="Zoom image" title="Expand">⤢</button>' +
              '</div>';
            body.appendChild(owrap);
          }
        }

        label.appendChild(inp);
        label.appendChild(numBadge);
        label.appendChild(body);
        qOptionsEl.appendChild(label);
      });
    }

    qOpenedAtMs = Date.now();
    renderSectionBars();
    renderCountsAndPalette();
    renderTimer();
    setTimeout(updateJumpPill, 60);
  }

  function commitCurrentDelta() {
    var q = QUESTIONS[curIdx];
    if (!q) return 0;
    var delta = Math.max(0, Math.floor((Date.now() - qOpenedAtMs) / 1000));
    var k = String(q.question_id);
    if (!VISITS[k]) VISITS[k] = { total_time_sec: 0, visit_count: 1 };
    VISITS[k].total_time_sec += delta;
    qOpenedAtMs = Date.now();
    return delta;
  }

  function navigateTo(nextIdx) {
    if (nextIdx < 0 || nextIdx >= QUESTIONS.length) return;
    var prevQ = QUESTIONS[curIdx];
    var delta = commitCurrentDelta();
    curIdx = nextIdx;
    if (qScrollEl) qScrollEl.scrollTop = 0;
    var nextQ = QUESTIONS[curIdx];
    renderQuestion();

    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/visit', {
      question_id: nextQ.question_id,
      question_index: curIdx,
      previous_question_id: prevQ ? prevQ.question_id : null,
      previous_delta_sec: delta
    }).then(function (res) {
      if (res.body && res.body.data && res.body.data.auto_submitted) goToResult();
      else if (res.body && res.body.data && typeof res.body.data.remaining_sec === 'number') remainingSec = res.body.data.remaining_sec;
      else if (!res.body || !res.body.ok) handleSaveError(res);
    }).catch(function () { if (offlineBanner) offlineBanner.style.display = 'flex'; });
  }

  function saveCurrent(opts) {
    opts = opts || {};
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var entry = getAnswerEntry(q.question_id);
    if (opts.clear) {
      entry.selected_options = [];
      entry.is_marked_for_review = false;
    } else if (opts.markReview !== undefined) {
      entry.is_marked_for_review = !!opts.markReview;
    }
    entry.is_visited = true;
    entry.status = computeStatus(entry);
    var delta = commitCurrentDelta();

    var payload = {
      question_id: q.question_id,
      selected_options: opts.clear ? [] : entry.selected_options,
      is_marked_for_review: entry.is_marked_for_review,
      clear_response: !!opts.clear,
      time_spent_delta_sec: delta,
      current_question_index: curIdx
    };

    var doPost = function () {
      apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/answer', payload).then(function (res) {
        if (res.body && res.body.data && res.body.data.auto_submitted) goToResult();
        else if (res.body && res.body.data && typeof res.body.data.remaining_sec === 'number') remainingSec = res.body.data.remaining_sec;
        else if (!res.body || !res.body.ok) handleSaveError(res, doPost);
      }).catch(function () { handleSaveError(null, doPost); });
    };
    doPost();

    if (opts.advance && curIdx < QUESTIONS.length - 1) navigateTo(curIdx + 1);
    else if (opts.advance && QUESTIONS.length > 1 && curIdx === QUESTIONS.length - 1) {
      renderQuestion();
      if (window.CMPUI) window.CMPUI.openModal('cbtLastQuestionModal');
    } else {
      renderQuestion();
    }
  }

  function buildSummaryRowsHtml() {
    var groups = ALL_SECTIONS.length ? ALL_SECTIONS : [{ id: null, name: (STATE.test && STATE.test.subject) || 'Test' }];
    return groups.map(function (sec) {
      var list = QUESTIONS.filter(function (q) { return sec.id === null || String(q.section_id) === String(sec.id); });
      var ans = 0, notAns = 0, mark = 0, notVis = 0;
      list.forEach(function (q) {
        var st = computeStatus(getAnswerEntry(q.question_id));
        if (st === 'answered') ans++;
        else if (st === 'not_answered') notAns++;
        else if (st === 'marked_for_review' || st === 'answered_and_marked') { mark++; if (st === 'answered_and_marked') ans++; }
        else notVis++;
      });
      return '<tr><td><strong>' + C.esc(secTitle(sec)) + '</strong></td><td>' + list.length + '</td><td>' + ans + '</td><td>' + notAns + '</td><td>' + mark + '</td><td>' + notVis + '</td></tr>';
    }).join('');
  }

  function openConfirmModal(action) {
    if (workspaceEl) workspaceEl.classList.remove('is-mobile-palette-open');
    pendingConfirmAction = action;
    var list = QUESTIONS;
    if (action.type === 'section' && action.sectionId != null) {
      list = QUESTIONS.filter(function (q) { return String(q.section_id) === String(action.sectionId); });
    }
    var att = 0, unatt = 0, marked = 0;
    list.forEach(function (q) {
      var st = computeStatus(getAnswerEntry(q.question_id));
      if (st === 'answered' || st === 'answered_and_marked') att++;
      else unatt++;
      if (st === 'marked_for_review' || st === 'answered_and_marked') marked++;
    });
    var setT = function (id, v) { var el = document.getElementById(id); if (el) el.textContent = String(v); };
    setT('cbtConfTimeLeft', fmtHMSStr(remainingSec));
    setT('cbtConfAttempted', att);
    setT('cbtConfUnattempted', unatt);
    setT('cbtConfMarked', marked);
    setT('cbtConfPromptText', action.title || 'Are you sure you want to submit the test?');
    if (window.CMPUI) window.CMPUI.openModal('cbtSubmitModal');
  }

  function submitSection(sectionId) {
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/submit-section', { section_id: Number(sectionId) })
      .then(function (res) {
        if (window.CMPUI) window.CMPUI.closeModal('cbtSubmitModal');
        if (res.body && res.body.ok) {
          var data = res.body.data || res.body;
          if (Array.isArray(data.submitted_sections)) SUBMITTED_SECTIONS = data.submitted_sections.map(String);
          else if (SUBMITTED_SECTIONS.indexOf(String(sectionId)) === -1) SUBMITTED_SECTIONS.push(String(sectionId));
          if (window.CMPUI) window.CMPUI.toast('Section submitted and locked.', 'success');
          var nextIdx = QUESTIONS.findIndex(function (q) { return !isSecSubmitted(q.section_id); });
          if (nextIdx >= 0) navigateTo(nextIdx);
          else renderQuestion();
        } else if (window.CMPUI) {
          window.CMPUI.toast((res.body && res.body.error) || 'Could not submit section.', 'danger');
        }
      }).catch(function () {
        if (window.CMPUI) window.CMPUI.toast('Network error submitting section.', 'danger');
      });
  }

  function goToResult() {
    window.location.href = RESULT_URL_BASE.replace('__UID__', encodeURIComponent(ATTEMPT_UID));
  }

  function finalSubmit(autoSub) {
    if (isSubmitting) return;
    isSubmitting = true;
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/submit', { auto_submitted: !!autoSub })
      .then(function (res) {
        if (res.status === 200 || res.status === 409) goToResult();
        else {
          isSubmitting = false;
          if (window.CMPUI) window.CMPUI.toast((res.body && res.body.error) || 'Submission failed.', 'danger');
        }
      }).catch(function () {
        isSubmitting = false;
        if (window.CMPUI) window.CMPUI.toast('Network error submitting test.', 'danger');
      });
  }

  function doPause() {
    var q = QUESTIONS[curIdx];
    var delta = commitCurrentDelta();
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/pause', {
      current_question_index: curIdx,
      current_question_id: q ? q.question_id : null,
      time_spent_delta_sec: delta
    }).then(function (res) {
      if (res.body && res.body.data && res.body.data.auto_submitted) { goToResult(); return; }
      if (res.body && res.body.ok) {
        isPaused = true;
        if (window.CMPUI) window.CMPUI.closeModal('cbtPauseConfirmModal');
        var tbody = document.getElementById('cbtPausedSummaryBody');
        if (tbody) tbody.innerHTML = buildSummaryRowsHtml();
        if (window.CMPUI) window.CMPUI.openModal('cbtPausedSummaryModal');
      } else if (window.CMPUI) {
        window.CMPUI.toast((res.body && res.body.error) || 'Pause not permitted.', 'warning');
      }
    }).catch(function () { if (window.CMPUI) window.CMPUI.toast('Network error while pausing.', 'danger'); });
  }

  function doResume() {
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/resume', {}).then(function (res) {
      if (res.body && res.body.expired) {
        if (window.CMPUI) window.CMPUI.toast(res.body.error || 'Paused guest test expired after 7 days.', 'warning');
        setTimeout(function () { window.location.href = DASHBOARD_URL; }, 1200);
        return;
      }
      if (res.body && res.body.data && res.body.data.auto_submitted) { goToResult(); return; }
      if (res.body && res.body.ok && res.body.data) {
        isPaused = false;
        TAB_TOKEN = res.body.data.tab_token || TAB_TOKEN;
        remainingSec = Number(res.body.data.remaining_sec || remainingSec);
        qOpenedAtMs = Date.now();
        if (window.CMPUI) window.CMPUI.closeModal('cbtPausedSummaryModal');
        renderTimer();
      }
    });
  }

  function bind(id, ev, fn) { var el = document.getElementById(id); if (el) el.addEventListener(ev, fn); }

  bind('cbtSaveNextBtn', 'click', function () { saveCurrent({ advance: true }); });
  bind('cbtWrapFirstYesBtn', 'click', function () {
    if (window.CMPUI) window.CMPUI.closeModal('cbtLastQuestionModal');
    navigateTo(0);
  });
  bind('cbtMarkNextBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var entry = getAnswerEntry(q.question_id);
    saveCurrent({ markReview: !entry.is_marked_for_review, advance: false });
  });
  bind('cbtStarBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var entry = getAnswerEntry(q.question_id);
    saveCurrent({ markReview: !entry.is_marked_for_review, advance: false });
  });
  bind('cbtBookmarkBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var qid = Number(q.question_id);
    var nextVal = !BOOKMARKED.has(qid);
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/bookmark', { question_id: qid, bookmarked: nextVal })
      .then(function (res) {
        if (res.body && res.body.ok) {
          if (nextVal) BOOKMARKED.add(qid); else BOOKMARKED.delete(qid);
          var bmBtn = document.getElementById('cbtBookmarkBtn');
          if (bmBtn) {
            bmBtn.classList.toggle('is-active', nextVal);
            bmBtn.setAttribute('aria-pressed', nextVal ? 'true' : 'false');
          }
          if (window.CMPUI) window.CMPUI.toast(nextVal ? 'Question bookmarked.' : 'Bookmark removed.', 'info');
        }
      });
  });
  bind('cbtClearBtn', 'click', function () { saveCurrent({ clear: true, advance: false }); });
  bind('cbtPrevBtn', 'click', function () { if (curIdx > 0) navigateTo(curIdx - 1); });

  bind('cbtSubmitOpenBtn', 'click', function () {
    openConfirmModal({ type: 'test', title: 'Are you sure you want to submit the test?' });
  });
  bind('cbtSubmitSubSecBtn', 'click', function () {
    var sec = activeSectionObj();
    if (!sec) return;
    openConfirmModal({
      type: 'section',
      sectionId: sec.id,
      title: HAS_SUBSECTIONS ? 'Are you sure you want to submit the sub-section?' : 'Are you sure you want to submit the section?'
    });
  });
  bind('cbtSubmitConfirmBtn', 'click', function () {
    if (pendingConfirmAction && pendingConfirmAction.type === 'section') submitSection(pendingConfirmAction.sectionId);
    else finalSubmit(false);
  });

  bind('cbtPauseBtn', 'click', function () { if (window.CMPUI) window.CMPUI.openModal('cbtPauseConfirmModal'); });
  bind('cbtPauseConfirmYesBtn', 'click', doPause);
  bind('cbtResumeNowBtn', 'click', doResume);
  bind('cbtPausedGoTestsBtn', 'click', function () { window.location.href = DASHBOARD_URL; });
  bind('cbtOpenSymbolsBtn', 'click', function () { if (window.CMPUI) window.CMPUI.openModal('cbtSymbolsModal'); });

  bind('cbtLangToggleBtn', 'click', function () {
    activeLang = (activeLang === 'hi') ? 'en' : 'hi';
    renderQuestion();
  });
  bind('cbtQLangSelect', 'change', function (e) {
    activeLang = e.target.value === 'hi' ? 'hi' : 'en';
    renderQuestion();
  });

  bind('cbtFullScreenBtn', 'click', function () {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen && document.documentElement.requestFullscreen().catch(function () {});
    else document.exitFullscreen && document.exitFullscreen().catch(function () {});
  });

  bind('cbtPalToggleHandle', 'click', function () {
    if (!workspaceEl) return;
    if (window.innerWidth <= 900) workspaceEl.classList.toggle('is-mobile-palette-open');
    else {
      workspaceEl.classList.toggle('is-palette-collapsed');
      var h = document.getElementById('cbtPalToggleHandle');
      if (h) h.textContent = workspaceEl.classList.contains('is-palette-collapsed') ? '‹' : '›';
    }
  });
  bind('cbtMobilePalBtn', 'click', function () { if (workspaceEl) workspaceEl.classList.toggle('is-mobile-palette-open'); });
  bind('cbtPalCloseBtn', 'click', function () { if (workspaceEl) workspaceEl.classList.remove('is-mobile-palette-open'); });
  bind('cbtPalBackdrop', 'click', function () { if (workspaceEl) workspaceEl.classList.remove('is-mobile-palette-open'); });

  document.querySelectorAll('#cbtDrawerViewTabs [data-dview]').forEach(function (tab) {
    tab.addEventListener('click', function () {
      drawerViewMode = tab.getAttribute('data-dview') || 'grid';
      document.querySelectorAll('#cbtDrawerViewTabs [data-dview]').forEach(function (b) { b.classList.toggle('is-active', b === tab); });
      renderCountsAndPalette();
    });
  });

  if (qScrollEl) qScrollEl.addEventListener('scroll', updateJumpPill);
  bind('cbtJumpPill', 'click', function () {
    if (!qScrollEl) return;
    var dir = jumpPillEl.getAttribute('data-dir');
    if (dir === 'up') qScrollEl.scrollTo({ top: 0, behavior: 'smooth' });
    else if (questionPaneEl) qScrollEl.scrollTo({ top: Math.max(0, questionPaneEl.offsetTop - 12), behavior: 'smooth' });
  });

  bind('cbtFontDec', 'click', function () { qFontScale = Math.max(0.85, qFontScale - 0.1); renderQuestion(); });
  bind('cbtFontReset', 'click', function () { qFontScale = 1.0; renderQuestion(); });
  bind('cbtFontInc', 'click', function () { qFontScale = Math.min(1.4, qFontScale + 0.1); renderQuestion(); });

  bind('cbtOpenPaperBtn', 'click', function () {
    var body = document.getElementById('cbtPaperList');
    if (body) {
      body.innerHTML = QUESTIONS.map(function (q) {
        var t = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || '');
        return '<div style="padding:10px 0;border-bottom:1px solid var(--border-subtle);"><strong>Q' + q.number + '.</strong> ' + C.renderRich(t, q.math_enabled) + '</div>';
      }).join('');
    }
    if (window.CMPUI) window.CMPUI.openModal('cbtPaperModal');
  });

  bind('cbtReportBtn', 'click', function () {
    var inp = document.getElementById('cbtReportReason');
    if (inp) inp.value = '';
    if (window.CMPUI) window.CMPUI.openModal('cbtReportModal');
  });
  bind('cbtReportSubmitBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    var inp = document.getElementById('cbtReportReason');
    var catSel = document.getElementById('cbtReportCategory');
    var reason = inp ? inp.value.trim() : '';
    var errorCategory = catSel ? catSel.value : 'question_error';
    if (!q || !reason) {
      if (window.CMPUI) window.CMPUI.toast('Please describe the issue briefly.', 'warning');
      return;
    }
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/report', {
      question_id: q.question_id,
      reason: reason,
      error_category: errorCategory
    }).then(function (res) {
      if (window.CMPUI) {
        window.CMPUI.closeModal('cbtReportModal');
        window.CMPUI.toast((res.body && (res.body.message || res.body.error)) || 'Reported to Admin & Teacher.', res.body && res.body.ok ? 'success' : 'danger');
      }
    });
  });

  bind('cbtClaimTabBtn', 'click', function () {
    fetch('/mocktest/api/attempts/' + ATTEMPT_UID + '/state?claim_tab=1')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok && d.data) {
          TAB_TOKEN = d.data.tab_token || TAB_TOKEN;
          if (window.CMPUI) {
            window.CMPUI.closeModal('cbtTabConflictModal');
            window.CMPUI.toast('Active control moved to this tab.', 'success');
          }
        }
      });
  });

  document.addEventListener('keydown', function (ev) {
    if (ev.target && (ev.target.tagName === 'INPUT' || ev.target.tagName === 'TEXTAREA' || ev.target.tagName === 'SELECT')) return;
    if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
      var step = ev.key === 'ArrowRight' ? 1 : -1;
      var target = curIdx + step;
      while (target >= 0 && target < QUESTIONS.length) {
        if (typeof isSecSubmitted !== 'function' || !isSecSubmitted(QUESTIONS[target].section_id)) {
          navigateTo(target);
          break;
        }
        target += step;
      }
    }
  });

  // Boot
  renderQuestion();
  if (isPaused) {
    var tbody = document.getElementById('cbtPausedSummaryBody');
    if (tbody) tbody.innerHTML = buildSummaryRowsHtml();
    if (window.CMPUI) window.CMPUI.openModal('cbtPausedSummaryModal');
  }
  timerId = setInterval(function () {
    if (isPaused || isSubmitting) return;
    remainingSec = Math.max(0, remainingSec - 1);
    renderTimer();
    if (remainingSec === 0) {
      clearInterval(timerId);
      finalSubmit(true);
    }
  }, 1000);
})();
