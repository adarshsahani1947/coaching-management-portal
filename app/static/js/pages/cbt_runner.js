/* ============================================================================
   Testbook-Grade Live CBT Examination Runner (`js/pages/cbt_runner.js`)
   - Server-authoritative countdown timer (`HH:MM:SS`)
   - Section tabs, bilingual EN/HI toggle per question, option images & tables
   - Save & Next, Mark for Review & Next, Clear Response, Previous/Next
   - Collapsible 5-column palette with mid-height `>` handle & 5-state counters
   - Font size controls (A- / A / A+), Fullscreen, Light/Dark toggle
   - Offline retry queue, tab_conflict claim modal, 2-step Pause modal
   - 6-column Submit Summary modal, Report Question, Question Paper & Instructions
   - Keyboard shortcuts & automatic submission on timeout
   ============================================================================ */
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

  var ATTEMPT_UID = STATE.attempt_uid;
  var TAB_TOKEN = STATE.tab_token || '';
  var QUESTIONS = STATE.questions || [];
  var SECTIONS = (STATE.test && STATE.test.sections) || [];
  var ANSWERS = STATE.answers || {};
  var VISITS = STATE.visits || {};
  var RESULT_URL_BASE = root.getAttribute('data-result-url-base') || '/mocktest/result/__UID__';
  var DASHBOARD_URL = root.getAttribute('data-dashboard-url') || '/mocktest/student';

  var curIdx = Math.max(0, Math.min(QUESTIONS.length - 1, Number(STATE.current_question_index || 0)));
  var activeLang = (STATE.selected_lang === 'hi') ? 'hi' : 'en';
  var remainingSec = Math.max(0, Number(STATE.remaining_sec || 0));
  var qFontScale = 1.0;
  var qOpenedAtMs = Date.now();
  var isPaused = (STATE.status === 'paused');
  var isSubmitting = false;
  var pendingQueue = [];
  var isOnline = navigator.onLine !== false;
  var curSectionFilter = null;
  var timerId = null;

  var qTimerEl = document.getElementById('cbtQTime');
  var qTitleEl = document.getElementById('cbtQTitle');
  var qMarksPosEl = document.getElementById('cbtQPos');
  var qMarksNegEl = document.getElementById('cbtQNeg');
  var qTextEl = document.getElementById('cbtQText');
  var qMediaEl = document.getElementById('cbtQMedia');
  var qOptionsEl = document.getElementById('cbtQOptions');
  var qLangSel = document.getElementById('cbtQLangSelect');
  var palGridEl = document.getElementById('cbtPalGrid');
  var palSecBanner = document.getElementById('cbtPalSecBanner');
  var workspaceEl = document.getElementById('cbtWorkspace');
  var offlineBanner = document.getElementById('cbtOfflineBanner');

  function safeUrl(u) {
    u = String(u || '').trim();
    if (!u) return '';
    if (u.startsWith('/') || u.startsWith('http://') || u.startsWith('https://') ||
        u.startsWith('data:image/png;base64,') || u.startsWith('data:image/jpeg;base64,') ||
        u.startsWith('data:image/webp;base64,')) return u;
    return '';
  }

  function escapeHtml(s) {
    return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function fmtHMS(total) {
    total = Math.max(0, Math.floor(total));
    var h = String(Math.floor(total / 3600)).padStart(2, '0');
    var m = String(Math.floor((total % 3600) / 60)).padStart(2, '0');
    var s = String(total % 60).padStart(2, '0');
    return { h: h, m: m, s: s };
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

    var q = QUESTIONS[curIdx];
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

  function showTabConflict() {
    if (window.CMPUI) window.CMPUI.openModal('cbtTabConflictModal');
  }

  function handleSaveError(res, retryFn) {
    if (res && res.status === 409 && res.body && String(res.body.error || '').toLowerCase().indexOf('tab') !== -1) {
      showTabConflict();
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

  window.addEventListener('online', function () { isOnline = true; flushOfflineQueue(); });
  window.addEventListener('offline', function () { isOnline = false; if (offlineBanner) offlineBanner.style.display = 'flex'; });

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

  function renderTableHtml(rawJson, mathEnabled) {
    if (!rawJson) return '';
    try {
      var tbl = JSON.parse(rawJson);
      if (!tbl || !Array.isArray(tbl.rows)) return '';
      var fmtCell = function (val) {
        var s = String(val || '');
        if ((mathEnabled || s.indexOf('$') !== -1) && window.CMPMath && window.CMPMath.renderToHtml) {
          return window.CMPMath.renderToHtml(s, !!mathEnabled);
        }
        return escapeHtml(s);
      };
      var html = '<table class="cbt-qtable">';
      if (Array.isArray(tbl.headers) && tbl.headers.length) {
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

  function renderCountsAndPalette() {
    var counts = { not_visited: 0, not_answered: 0, answered: 0, marked_for_review: 0, answered_and_marked: 0 };
    QUESTIONS.forEach(function (q) {
      var e = getAnswerEntry(q.question_id);
      var st = computeStatus(e);
      e.status = st;
      if (counts[st] !== undefined) counts[st]++;
    });
    var setC = function (id, v) { var el = document.getElementById(id); if (el) el.textContent = String(v); };
    setC('cntAnswered', counts.answered);
    setC('cntMarked', counts.marked_for_review);
    setC('cntNotVisited', counts.not_visited);
    setC('cntAnsMarked', counts.answered_and_marked);
    setC('cntNotAnswered', counts.not_answered);

    if (!palGridEl) return;
    palGridEl.innerHTML = '';
    QUESTIONS.forEach(function (q, idx) {
      if (curSectionFilter !== null && String(q.section_id) !== String(curSectionFilter)) return;
      var e = getAnswerEntry(q.question_id);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cbt-pal-btn' + (idx === curIdx ? ' is-current' : '');
      btn.setAttribute('data-status', e.status);
      btn.textContent = String(q.number);
      btn.setAttribute('aria-label', 'Question ' + q.number + ' ' + e.status.replace(/_/g, ' '));
      btn.addEventListener('click', function () { navigateTo(idx); });
      palGridEl.appendChild(btn);
    });
  }

  var qScrollEl = document.getElementById('cbtQScroll');
  var passagePaneEl = document.getElementById('cbtPassagePane');
  var passageTitleEl = document.getElementById('cbtPassageTitle');
  var passageRangeEl = document.getElementById('cbtPassageRange');
  var passageBodyEl = document.getElementById('cbtPassageBody');
  var passageMediaEl = document.getElementById('cbtPassageMedia');

  function renderRich(raw, forceMath) {
    if (window.CMPMath && window.CMPMath.renderToHtml) {
      return window.CMPMath.renderToHtml(raw, !!forceMath);
    }
    return escapeHtml(raw).replace(/\n/g, '<br>');
  }

  function pickPassageLang(rawPassage) {
    var p = String(rawPassage || '').trim();
    if (!p) return '';
    if (p.indexOf('|||') !== -1) {
      var parts = p.split('|||');
      var enPart = (parts[0] || '').trim();
      var hiPart = (parts[1] || '').trim();
      return (activeLang === 'hi' && hiPart) ? hiPart : (enPart || hiPart);
    }
    return p;
  }

  function computePassageRange(idx) {
    var cur = QUESTIONS[idx];
    var p = cur ? String(cur.passage_text || '').trim() : '';
    if (!p) return null;
    var s = idx;
    var e = idx;
    while (s > 0 && String(QUESTIONS[s - 1].passage_text || '').trim() === p) s--;
    while (e < QUESTIONS.length - 1 && String(QUESTIONS[e + 1].passage_text || '').trim() === p) e++;
    return { start: QUESTIONS[s].number, end: QUESTIONS[e].number, count: e - s + 1 };
  }

  function renderQuestion() {
    var q = QUESTIONS[curIdx];
    if (!q) return;
    var entry = getAnswerEntry(q.question_id);
    if (!entry.is_visited) {
      entry.is_visited = true;
      entry.status = computeStatus(entry);
    }

    if (qTitleEl) qTitleEl.textContent = 'Question No. ' + q.number;
    if (qMarksPosEl) qMarksPosEl.textContent = '+' + Number(q.pos_marks || 0);
    if (qMarksNegEl) qMarksNegEl.textContent = '-' + Number(q.neg_marks || 0);
    if (qLangSel) qLangSel.value = activeLang;

    // Split-pane for Unseen Passages & Banking Seating Arrangement Puzzles
    var rawPassage = String(q.passage_text || '').trim();
    var hasPassage = Boolean(rawPassage);
    if (qScrollEl) qScrollEl.classList.toggle('has-passage', hasPassage);
    if (passagePaneEl) {
      passagePaneEl.style.display = hasPassage ? 'block' : 'none';
      if (hasPassage) {
        var rng = computePassageRange(curIdx);
        var isSeating = /seating|circular|parallel|row|table|floor|puzzle|बैठक|वृत्ताकार|पंक्ति/i.test(rawPassage + ' ' + (q.topic || ''));
        if (passageTitleEl) passageTitleEl.textContent = isSeating ? 'Directions / Seating Puzzle' : 'Reading Passage / Directions';
        if (passageRangeEl) passageRangeEl.textContent = rng ? ('Q.' + rng.start + '–Q.' + rng.end + ' (' + rng.count + ' Qs)') : '';
        if (passageBodyEl) {
          passageBodyEl.style.fontSize = (qFontScale * 0.94) + 'rem';
          passageBodyEl.innerHTML = renderRich(pickPassageLang(rawPassage), q.math_enabled);
        }
        if (passageMediaEl) {
          var pmHtml = '';
          var pImg = safeUrl(q.image_url);
          if (pImg) pmHtml += '<img class="cbt-qimg" src="' + escapeHtml(pImg) + '" alt="Passage or seating diagram" />';
          var pTbl = (activeLang === 'hi' && q.table_hi_json) ? q.table_hi_json : (q.table_en_json || q.table_hi_json || '');
          pmHtml += renderTableHtml(pTbl, q.math_enabled);
          passageMediaEl.innerHTML = pmHtml;
        }
      }
    }

    var stem = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || q.question_text_hi || '');
    if (qTextEl) {
      qTextEl.style.fontSize = (qFontScale * 1.03) + 'rem';
      qTextEl.innerHTML = renderRich(stem, q.math_enabled);
    }

    if (qMediaEl) {
      if (hasPassage) {
        qMediaEl.innerHTML = '';
      } else {
        var mHtml = '';
        var img = safeUrl(q.image_url);
        if (img) mHtml += '<img class="cbt-qimg" src="' + escapeHtml(img) + '" alt="Question diagram" />';
        var tblRaw = (activeLang === 'hi' && q.table_hi_json) ? q.table_hi_json : (q.table_en_json || q.table_hi_json || '');
        mHtml += renderTableHtml(tblRaw, q.math_enabled);
        qMediaEl.innerHTML = mHtml;
      }
    }

    // Highlight active section tab
    document.querySelectorAll('.cbt-sec-tab').forEach(function (tab) {
      tab.classList.toggle('is-active', String(tab.getAttribute('data-sec-id')) === String(q.section_id || 'all'));
    });
    if (palSecBanner) {
      var secObj = SECTIONS.find(function (s) { return String(s.id) === String(q.section_id); });
      palSecBanner.textContent = 'SECTION: ' + (secObj ? secObj.name : (q.subject || 'General'));
    }

    if (qOptionsEl) {
      qOptionsEl.innerHTML = '';
      var inputType = q.question_type === 'multi_mcq' ? 'checkbox' : 'radio';
      (q.options || []).forEach(function (opt) {
        var isSel = (entry.selected_options || []).indexOf(opt.option_key) !== -1;
        var label = document.createElement('label');
        label.className = 'cbt-opt' + (isSel ? ' is-selected' : '');
        var inp = document.createElement('input');
        inp.type = inputType;
        inp.name = 'cbt_opt_' + q.question_id;
        inp.value = opt.option_key;
        inp.checked = isSel;
        inp.style.marginTop = '3px';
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
          qOptionsEl.querySelectorAll('.cbt-opt').forEach(function (el) {
            var box = el.querySelector('input');
            el.classList.toggle('is-selected', !!(box && box.checked));
          });
        });

        var body = document.createElement('div');
        body.style.flex = '1';
        var txt = (activeLang === 'hi' && opt.option_text_hi) ? opt.option_text_hi : (opt.option_text_en || opt.option_text_hi || '');
        var span = document.createElement('span');
        span.innerHTML = renderRich(txt, q.math_enabled);
        span.style.fontSize = (qFontScale * 0.96) + 'rem';
        body.appendChild(span);
        var oImg = safeUrl(opt.image_url);
        if (oImg) {
          var imgEl = document.createElement('img');
          imgEl.src = oImg;
          imgEl.alt = 'Option ' + opt.option_key;
          imgEl.style.cssText = 'display:block;max-height:110px;max-width:100%;margin-top:6px;border-radius:6px;background:#fff;padding:2px;';
          body.appendChild(imgEl);
        }

        label.appendChild(inp);
        label.appendChild(body);
        qOptionsEl.appendChild(label);
      });
    }

    qOpenedAtMs = Date.now();
    renderCountsAndPalette();
    renderTimer();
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
    var nextQ = QUESTIONS[curIdx];
    renderQuestion();

    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/visit', {
      question_id: nextQ.question_id,
      question_index: curIdx,
      previous_question_id: prevQ ? prevQ.question_id : null,
      previous_delta_sec: delta
    }).then(function (res) {
      if (res.body && res.body.data && res.body.data.auto_submitted) {
        goToResult();
      } else if (res.body && res.body.data && typeof res.body.data.remaining_sec === 'number') {
        remainingSec = res.body.data.remaining_sec;
      } else if (!res.body || !res.body.ok) {
        handleSaveError(res);
      }
    }).catch(function () {
      if (offlineBanner) offlineBanner.style.display = 'flex';
    });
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
        if (res.body && res.body.data && res.body.data.auto_submitted) {
          goToResult();
        } else if (res.body && res.body.data && typeof res.body.data.remaining_sec === 'number') {
          remainingSec = res.body.data.remaining_sec;
        } else if (!res.body || !res.body.ok) {
          handleSaveError(res, doPost);
        }
      }).catch(function () {
        handleSaveError(null, doPost);
      });
    };
    doPost();

    if (opts.advance && curIdx < QUESTIONS.length - 1) {
      navigateTo(curIdx + 1);
    } else if (opts.advance && QUESTIONS.length > 1 && curIdx === QUESTIONS.length - 1) {
      renderQuestion();
      if (window.CMPUI) window.CMPUI.openModal('cbtLastQuestionModal');
    } else {
      renderQuestion();
    }
  }

  function buildSummaryRowsHtml() {
    var groups = SECTIONS.length ? SECTIONS : [{ id: null, name: (STATE.test && STATE.test.subject) || 'Test' }];
    return groups.map(function (sec) {
      var list = QUESTIONS.filter(function (q) {
        return sec.id === null || String(q.section_id) === String(sec.id);
      });
      var ans = 0, notAns = 0, mark = 0, notVis = 0;
      list.forEach(function (q) {
        var st = computeStatus(getAnswerEntry(q.question_id));
        if (st === 'answered') ans++;
        else if (st === 'not_answered') notAns++;
        else if (st === 'marked_for_review' || st === 'answered_and_marked') { mark++; if (st === 'answered_and_marked') ans++; }
        else notVis++;
      });
      return '<tr><td><strong>' + escapeHtml(sec.name) + '</strong></td><td>' + list.length + '</td><td>' + ans + '</td><td>' + notAns + '</td><td>' + mark + '</td><td>' + notVis + '</td></tr>';
    }).join('');
  }

  function goToResult() {
    window.location.href = RESULT_URL_BASE.replace('__UID__', encodeURIComponent(ATTEMPT_UID));
  }

  function finalSubmit(autoSub) {
    if (isSubmitting) return;
    isSubmitting = true;
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/submit', { auto_submitted: !!autoSub })
      .then(function (res) {
        if (res.status === 200 || res.status === 409) {
          goToResult();
        } else {
          isSubmitting = false;
          if (window.CMPUI) window.CMPUI.toast((res.body && res.body.error) || 'Submission failed. Please retry.', 'danger');
        }
      }).catch(function () {
        isSubmitting = false;
        if (window.CMPUI) window.CMPUI.toast('Network error submitting test. Please retry.', 'danger');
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
      if (res.body && res.body.data && res.body.data.auto_submitted) {
        goToResult();
        return;
      }
      if (res.body && res.body.ok) {
        isPaused = true;
        if (window.CMPUI) window.CMPUI.closeModal('cbtPauseConfirmModal');
        var tbody = document.getElementById('cbtPausedSummaryBody');
        if (tbody) tbody.innerHTML = buildSummaryRowsHtml();
        if (window.CMPUI) window.CMPUI.openModal('cbtPausedSummaryModal');
      } else if (window.CMPUI) {
        window.CMPUI.toast((res.body && res.body.error) || 'Pause not permitted.', 'warning');
      }
    }).catch(function () {
      if (window.CMPUI) window.CMPUI.toast('Network error while pausing.', 'danger');
    });
  }

  function doResume() {
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/resume', {})
      .then(function (res) {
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

  /* ---- Wire Controls ---- */
  function bind(id, ev, fn) { var el = document.getElementById(id); if (el) el.addEventListener(ev, fn); }

  bind('cbtSaveNextBtn', 'click', function () { saveCurrent({ advance: true }); });
  bind('cbtWrapFirstYesBtn', 'click', function () {
    if (window.CMPUI) window.CMPUI.closeModal('cbtLastQuestionModal');
    navigateTo(0);
  });
  bind('cbtMarkNextBtn', 'click', function () { saveCurrent({ markReview: true, advance: true }); });
  bind('cbtClearBtn', 'click', function () { saveCurrent({ clear: true, advance: false }); });
  bind('cbtPrevBtn', 'click', function () { if (curIdx > 0) navigateTo(curIdx - 1); });

  bind('cbtSubmitOpenBtn', 'click', function () {
    var tbody = document.getElementById('cbtSubmitSummaryBody');
    if (tbody) tbody.innerHTML = buildSummaryRowsHtml();
    if (window.CMPUI) window.CMPUI.openModal('cbtSubmitModal');
  });
  bind('cbtSubmitConfirmBtn', 'click', function () { finalSubmit(false); });

  bind('cbtPauseBtn', 'click', function () { if (window.CMPUI) window.CMPUI.openModal('cbtPauseConfirmModal'); });
  bind('cbtPauseConfirmYesBtn', 'click', doPause);
  bind('cbtResumeNowBtn', 'click', doResume);
  bind('cbtPausedGoTestsBtn', 'click', function () { window.location.href = DASHBOARD_URL; });

  bind('cbtFullScreenBtn', 'click', function () {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen && document.documentElement.requestFullscreen().catch(function () {});
    } else {
      document.exitFullscreen && document.exitFullscreen().catch(function () {});
    }
  });

  bind('cbtPalToggleHandle', 'click', function () {
    if (!workspaceEl) return;
    if (window.innerWidth <= 900) {
      workspaceEl.classList.toggle('is-mobile-palette-open');
    } else {
      workspaceEl.classList.toggle('is-palette-collapsed');
      var h = document.getElementById('cbtPalToggleHandle');
      if (h) h.textContent = workspaceEl.classList.contains('is-palette-collapsed') ? '‹' : '›';
    }
  });
  bind('cbtMobilePalBtn', 'click', function () {
    if (workspaceEl) workspaceEl.classList.toggle('is-mobile-palette-open');
  });

  bind('cbtQLangSelect', 'change', function () {
    activeLang = qLangSel.value === 'hi' ? 'hi' : 'en';
    renderQuestion();
  });

  bind('cbtFontDec', 'click', function () { qFontScale = Math.max(0.85, qFontScale - 0.1); renderQuestion(); });
  bind('cbtFontReset', 'click', function () { qFontScale = 1.0; renderQuestion(); });
  bind('cbtFontInc', 'click', function () { qFontScale = Math.min(1.4, qFontScale + 0.1); renderQuestion(); });

  // Section tabs
  document.querySelectorAll('.cbt-sec-tab').forEach(function (tab) {
    tab.addEventListener('click', function () {
      var sid = tab.getAttribute('data-sec-id');
      curSectionFilter = (!sid || sid === 'all') ? null : sid;
      var first = QUESTIONS.findIndex(function (q) { return curSectionFilter === null || String(q.section_id) === String(curSectionFilter); });
      if (first >= 0) navigateTo(first);
      else renderCountsAndPalette();
    });
  });

  // Question Paper Modal
  bind('cbtOpenPaperBtn', 'click', function () {
    var body = document.getElementById('cbtPaperList');
    if (body) {
      body.innerHTML = QUESTIONS.map(function (q) {
        var t = (activeLang === 'hi' && q.question_text_hi) ? q.question_text_hi : (q.question_text_en || '');
        return '<div style="padding:10px 0;border-bottom:1px solid var(--border-subtle);"><strong>Q' + q.number + '.</strong> ' + renderRich(t, q.math_enabled) + '</div>';
      }).join('');
    }
    if (window.CMPUI) window.CMPUI.openModal('cbtPaperModal');
  });

  // Report Question Modal
  bind('cbtReportBtn', 'click', function () {
    var inp = document.getElementById('cbtReportReason');
    if (inp) inp.value = '';
    if (window.CMPUI) window.CMPUI.openModal('cbtReportModal');
  });
  bind('cbtReportSubmitBtn', 'click', function () {
    var q = QUESTIONS[curIdx];
    var inp = document.getElementById('cbtReportReason');
    var reason = inp ? inp.value.trim() : '';
    if (!q || !reason) {
      if (window.CMPUI) window.CMPUI.toast('Please describe the issue briefly.', 'warning');
      return;
    }
    apiPost('/mocktest/api/attempts/' + ATTEMPT_UID + '/report', { question_id: q.question_id, reason: reason })
      .then(function (res) {
        if (window.CMPUI) {
          window.CMPUI.closeModal('cbtReportModal');
          window.CMPUI.toast((res.body && (res.body.message || res.body.error)) || 'Reported.', res.body && res.body.ok ? 'success' : 'danger');
        }
      });
  });

  // Claim Tab button
  bind('cbtClaimTabBtn', 'click', function () {
    fetch('/mocktest/api/attempts/' + ATTEMPT_UID + '/state?claim_tab=1')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok && d.data) {
          TAB_TOKEN = d.data.tab_token || TAB_TOKEN;
          if (window.CMPUI) window.CMPUI.closeModal('cbtTabConflictModal');
          if (window.CMPUI) window.CMPUI.toast('Active control moved to this tab.', 'success');
        }
      });
  });

  // Keyboard shortcuts
  document.addEventListener('keydown', function (ev) {
    if (ev.target && (ev.target.tagName === 'INPUT' || ev.target.tagName === 'TEXTAREA' || ev.target.tagName === 'SELECT')) return;
    if (ev.key === 'ArrowRight') navigateTo(curIdx + 1);
    else if (ev.key === 'ArrowLeft') navigateTo(curIdx - 1);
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
