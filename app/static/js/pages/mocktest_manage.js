/**
 * Mock Test Management Console (`app/static/js/pages/mocktest_manage.js`)
 * - 2-Stage JSON/HTML/CSV/XLSX Import: Zero-DB-write preview -> Edit config & questions -> Delete unwanted Qs -> Atomic seed to DB
 * - Edit Existing Mock Test metadata & remove/delete individual questions with live recalculation
 * - Admin-only Delete Test modal clearing all dependent DB rows cleanly
 */
(function () {
  'use strict';

  var stagedQuestions = [];
  var stagedFilename = '';
  var stagedSections = [];
  var deleteTargetId = null;

  function csrf() {
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : '';
  }

  function esc(s) {
    if (window.CMPUI && window.CMPUI.escapeHtml) return window.CMPUI.escapeHtml(s == null ? '' : String(s));
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function toast(msg, kind) {
    if (window.CMPUI && window.CMPUI.toast) window.CMPUI.toast(msg, kind || 'info');
    else if (window.console && console.warn) console.warn('[mocktest]', kind || 'info', msg);
  }

  function bind(id, ev, fn) {
    var el = document.getElementById(id);
    if (el) el.addEventListener(ev, fn);
  }

  // Category "Add New" toggle
  bind('mtCatSelect', 'change', function (e) {
    var inp = document.getElementById('mtNewCatInput');
    if (!inp) return;
    var isNew = e.target.value === '__NEW__';
    inp.style.display = isNew ? 'block' : 'none';
    inp.required = isNew;
    if (isNew) inp.focus();
  });

  // Table category filter chips
  document.querySelectorAll('#mtManageCatFilter [data-mcat]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var code = btn.getAttribute('data-mcat');
      document.querySelectorAll('#mtManageCatFilter [data-mcat]').forEach(function (b) { b.classList.toggle('is-active', b === btn); });
      document.querySelectorAll('#mtManageTable tbody tr').forEach(function (tr) {
        tr.style.display = (code === 'ALL' || tr.getAttribute('data-row-cat') === code) ? '' : 'none';
      });
    });
  });

  // ── Stage 1: Parse File / Raw JSON Preview (ZERO DB WRITES) ───────────────
  function populateConfigFromMeta(meta) {
    if (!meta || typeof meta !== 'object') return;
    var setV = function (id, val) { var el = document.getElementById(id); if (el && val != null && val !== '') el.value = val; };
    setV('mtTitle', meta.title);
    setV('mtSubject', meta.subject);
    if (meta.category_id) setV('mtCatSelect', String(meta.category_id));
    if (meta.test_type) setV('mtTestType', meta.test_type);
    if (meta.ui_mode) setV('mtUiMode', meta.ui_mode);
    setV('mtDuration', meta.duration_mins);
    if (meta.default_pos_marks != null || meta.pos_marks != null) setV('mtPosMarks', meta.default_pos_marks != null ? meta.default_pos_marks : meta.pos_marks);
    if (meta.default_neg_marks != null || meta.neg_marks != null) setV('mtNegMarks', meta.default_neg_marks != null ? meta.default_neg_marks : meta.neg_marks);
    if (meta.passing_marks != null) setV('mtPassingMarks', meta.passing_marks);
    setV('mtInstructions', meta.instructions);
    stagedSections = Array.isArray(meta.sections) ? meta.sections : [];
  }

  function renderStagedQuestions() {
    var panel = document.getElementById('mtStagedQuestionsPanel');
    var list = document.getElementById('mtStagedList');
    var sum = document.getElementById('mtStagedSummary');
    var badge = document.getElementById('mtStagedBadge');
    var clearBtn = document.getElementById('mtClearStageBtn');
    var createBtn = document.getElementById('mtCreateBtn');
    var qFilter = ((document.getElementById('mtStagedSearch') || {}).value || '').trim().toLowerCase();

    if (!stagedQuestions.length && !stagedFilename) {
      if (panel) panel.style.display = 'none';
      if (badge) badge.style.display = 'none';
      if (clearBtn) clearBtn.style.display = 'none';
      if (createBtn) createBtn.textContent = '🚀 Create Mock Test';
      return;
    }
    if (panel) panel.style.display = 'block';
    if (badge) badge.style.display = 'inline-flex';
    if (clearBtn) clearBtn.style.display = 'inline-flex';
    if (createBtn) createBtn.textContent = '💾 Seed Edited Test (' + stagedQuestions.length + ' Qs) to Database';

    var defPos = Number((document.getElementById('mtPosMarks') || {}).value || 4);
    var totalM = stagedQuestions.reduce(function (acc, q) {
      return acc + Number(q.pos_marks != null ? q.pos_marks : defPos);
    }, 0);
    if (sum) sum.textContent = stagedQuestions.length + ' question(s) staged • ~' + Math.round(totalM * 100) / 100 + ' total marks (edit or delete before seeding!)';

    if (!list) return;
    if (!stagedQuestions.length) {
      list.innerHTML = '<div style="padding:14px;text-align:center;color:var(--text-muted);">All staged questions were removed. Upload another file or add questions before seeding.</div>';
      return;
    }

    list.innerHTML = '';
    stagedQuestions.forEach(function (q, idx) {
      var stem = q.question_text_en || q.question_text_hi || '';
      if (qFilter && stem.toLowerCase().indexOf(qFilter) === -1 && String(q.topic || '').toLowerCase().indexOf(qFilter) === -1) return;

      var card = document.createElement('div');
      card.className = 'mt-q-item';
      card.style.cssText = 'border:1px solid var(--border-subtle);border-radius:10px;padding:10px 12px;margin-bottom:8px;background:var(--bg-surface);';
      var correctKey = q.correct_key || (Array.isArray(q.correct_options) ? q.correct_options.join(',') : '') || '';
      var hasMedia = (Array.isArray(q.figures) && q.figures.length) || q.image_url;
      var hasTable = (Array.isArray(q.tables) && q.tables.length) || q.table_en_json || q.table_hi_json;

      card.innerHTML =
        '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap;">' +
        '<div style="flex:1;min-width:200px;">' +
        '<div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:4px;">' +
        '<span class="cmp-badge cmp-badge-primary">Q' + (idx + 1) + '</span>' +
        (q.section_name ? '<span class="cmp-badge">' + esc(q.section_name) + '</span>' : '') +
        (q.topic ? '<span class="cmp-badge">' + esc(q.topic) + '</span>' : '') +
        '<span class="cmp-badge cmp-badge-success">Ans: ' + esc(correctKey || '?') + '</span>' +
        (hasMedia ? '<span class="cmp-badge">🖼 Figure</span>' : '') +
        (hasTable ? '<span class="cmp-badge">📊 Table</span>' : '') +
        '</div>' +
        '<div style="font-size:0.88rem;line-height:1.4;color:var(--text-primary);">' + esc(stem.slice(0, 220)) + (stem.length > 220 ? '…' : '') + '</div>' +
        '</div>' +
        '<div style="display:flex;gap:6px;flex-shrink:0;">' +
        '<button type="button" class="cmp-btn cmp-btn-outline cmp-btn-sm" data-toggle-qedit="' + idx + '">✏️ Edit</button>' +
        '<button type="button" class="cmp-btn cmp-btn-danger cmp-btn-sm" data-del-staged="' + idx + '">🗑️ Delete</button>' +
        '</div></div>' +
        '<div id="mtQEditBox_' + idx + '" style="display:none;margin-top:10px;padding-top:10px;border-top:1px dashed var(--border-subtle);">' +
        '<div class="cmp-form-grid">' +
        '<div class="cmp-field"><label>Question (EN)</label><textarea class="cmp-textarea" rows="2" data-qe-field="question_text_en" data-qe-idx="' + idx + '">' + esc(q.question_text_en || '') + '</textarea></div>' +
        '<div class="cmp-field"><label>Question (HI)</label><textarea class="cmp-textarea" rows="2" data-qe-field="question_text_hi" data-qe-idx="' + idx + '">' + esc(q.question_text_hi || '') + '</textarea></div>' +
        '<div class="cmp-field"><label>Section</label><input class="cmp-input" data-qe-field="section_name" data-qe-idx="' + idx + '" value="' + esc(q.section_name || '') + '" /></div>' +
        '<div class="cmp-field"><label>Topic</label><input class="cmp-input" data-qe-field="topic" data-qe-idx="' + idx + '" value="' + esc(q.topic || '') + '" /></div>' +
        '<div class="cmp-field"><label>Correct Key (e.g. A)</label><input class="cmp-input" data-qe-field="correct_key" data-qe-idx="' + idx + '" value="' + esc(correctKey) + '" /></div>' +
        '<div class="cmp-field"><label>Positive Marks</label><input class="cmp-input" type="number" step="0.25" data-qe-field="pos_marks" data-qe-idx="' + idx + '" value="' + esc(q.pos_marks != null ? q.pos_marks : defPos) + '" /></div>' +
        '</div>' +
        '<div class="cmp-field"><label>Explanation (EN)</label><textarea class="cmp-textarea" rows="2" data-qe-field="explanation_en" data-qe-idx="' + idx + '">' + esc(q.explanation_en || '') + '</textarea></div>' +
        '<div class="cmp-field" style="margin-top:6px;"><label>Explanation (HI)</label><textarea class="cmp-textarea" rows="2" data-qe-field="explanation_hi" data-qe-idx="' + idx + '">' + esc(q.explanation_hi || '') + '</textarea></div>' +
        (Array.isArray(q.options) && q.options.length ? (
          '<div style="margin-top:8px;"><div style="font-size:0.78rem;font-weight:700;margin-bottom:4px;">Options (EN / HI)</div>' +
          q.options.map(function (o, oi) {
            var rawK = String(o.option_key || o.key || String.fromCharCode(65 + oi)).trim().toUpperCase().replace(/^[\(\[\{\.\:\-\s]+|[\)\]\}\.\:\-\s]+$/g, '');
            var ok = (/^\d+$/.test(rawK) && Number(rawK) >= 1 && Number(rawK) <= 26) ? String.fromCharCode(64 + Number(rawK)) : rawK;
            return '<div class="mt-opt-edit-grid">' +
              '<span class="cmp-badge">' + esc(ok) + '</span>' +
              '<input class="cmp-input" placeholder="Option ' + esc(ok) + ' (EN)" data-qe-opt-en="' + idx + ':' + oi + '" value="' + esc(o.option_text_en || o.text_en || '') + '" />' +
              '<input class="cmp-input" placeholder="Option ' + esc(ok) + ' (HI)" data-qe-opt-hi="' + idx + ':' + oi + '" value="' + esc(o.option_text_hi || o.text_hi || '') + '" />' +
              '<label style="font-size:0.78rem;white-space:nowrap;"><input type="checkbox" data-qe-opt-ok="' + idx + ':' + oi + '"' + (o.is_correct ? ' checked' : '') + ' /> ✓</label>' +
              '</div>';
          }).join('') + '</div>'
        ) : '') +
        '</div>';
      list.appendChild(card);
    });

    list.querySelectorAll('[data-toggle-qedit]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var box = document.getElementById('mtQEditBox_' + btn.getAttribute('data-toggle-qedit'));
        if (box) box.style.display = box.style.display === 'none' ? 'block' : 'none';
      });
    });
    list.querySelectorAll('[data-del-staged]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var i = Number(btn.getAttribute('data-del-staged'));
        stagedQuestions.splice(i, 1);
        renderStagedQuestions();
        toast('Question removed from staging preview.', 'info');
      });
    });
    list.querySelectorAll('[data-qe-field]').forEach(function (inp) {
      inp.addEventListener('change', function () {
        var i = Number(inp.getAttribute('data-qe-idx'));
        var field = inp.getAttribute('data-qe-field');
        if (!stagedQuestions[i]) return;
        if (field === 'pos_marks') stagedQuestions[i][field] = Number(inp.value || 0);
        else if (field === 'correct_key') {
          var k = inp.value.trim().toUpperCase();
          stagedQuestions[i].correct_key = k;
          if (Array.isArray(stagedQuestions[i].options)) {
            stagedQuestions[i].options.forEach(function (o) {
              var ok = String(o.option_key || o.key || '').toUpperCase();
              o.is_correct = (ok === k);
            });
          }
        } else {
          stagedQuestions[i][field] = inp.value;
        }
      });
    });
    list.querySelectorAll('[data-qe-opt-en]').forEach(function (inp) {
      inp.addEventListener('change', function () {
        var parts = inp.getAttribute('data-qe-opt-en').split(':');
        var qi = Number(parts[0]), oi = Number(parts[1]);
        if (stagedQuestions[qi] && stagedQuestions[qi].options && stagedQuestions[qi].options[oi]) {
          stagedQuestions[qi].options[oi].option_text_en = inp.value;
        }
      });
    });
    list.querySelectorAll('[data-qe-opt-hi]').forEach(function (inp) {
      inp.addEventListener('change', function () {
        var parts = inp.getAttribute('data-qe-opt-hi').split(':');
        var qi = Number(parts[0]), oi = Number(parts[1]);
        if (stagedQuestions[qi] && stagedQuestions[qi].options && stagedQuestions[qi].options[oi]) {
          stagedQuestions[qi].options[oi].option_text_hi = inp.value;
        }
      });
    });
    list.querySelectorAll('[data-qe-opt-ok]').forEach(function (cb) {
      cb.addEventListener('change', function () {
        var parts = cb.getAttribute('data-qe-opt-ok').split(':');
        var qi = Number(parts[0]), oi = Number(parts[1]);
        if (!stagedQuestions[qi] || !stagedQuestions[qi].options || !stagedQuestions[qi].options[oi]) return;
        stagedQuestions[qi].options[oi].is_correct = cb.checked;
        var keys = stagedQuestions[qi].options.filter(function (o) { return o.is_correct; }).map(function (o) { return String(o.option_key || o.key || '').toUpperCase(); });
        stagedQuestions[qi].correct_key = keys.join(',');
      });
    });
  }

  function setSeedProgress(pct, text, stateCls) {
    var wrap = document.getElementById('mtSeedProgressWrap');
    var bar = document.getElementById('mtSeedProgressBar');
    var txt = document.getElementById('mtSeedProgressText');
    if (!wrap) return;
    wrap.style.display = 'block';
    wrap.classList.remove('is-success', 'is-error');
    if (stateCls) wrap.classList.add(stateCls);
    if (bar) bar.style.width = Math.max(0, Math.min(100, pct)) + '%';
    if (txt) txt.textContent = text;
  }

  function handleParsedResponse(d, fallbackName) {
    var st = document.getElementById('mtParseStatus');
    if (!d || !d.ok) {
      if (st) st.textContent = '❌ ' + ((d && d.error) || 'Failed to parse file.');
      return;
    }
    stagedFilename = d.filename || fallbackName || 'paper.json';
    stagedQuestions = Array.isArray(d.questions) ? d.questions : [];
    populateConfigFromMeta(d.paper_meta || {});

    var warnBox = document.getElementById('mtStagedWarnings');
    if (warnBox) {
      var ws = d.warnings || [];
      if (ws.length) {
        warnBox.style.display = 'block';
        warnBox.className = 'as-alert as-alert-warning';
        warnBox.innerHTML = '<strong>Warnings:</strong> ' + ws.slice(0, 6).map(esc).join(' • ');
      } else {
        warnBox.style.display = 'none';
      }
    }
    if (st) st.textContent = '✅ Loaded ' + stagedQuestions.length + ' question(s) into preview (ZERO DB writes yet). Edit details or delete unwanted questions below, then click Seed.';
    renderStagedQuestions();
  }

  bind('mtLoadPreviewBtn', 'click', function () {
    var loadBtn = document.getElementById('mtLoadPreviewBtn');
    var fileInp = document.getElementById('mtPaperFile');
    var st = document.getElementById('mtParseStatus');
    if (!fileInp || !fileInp.files || !fileInp.files.length) {
      if (st) st.textContent = '⚠ Please select a .json, .html, .csv, or .xlsx file first.';
      return;
    }
    var origLbl = loadBtn ? loadBtn.innerHTML : '';
    if (loadBtn) {
      loadBtn.disabled = true;
      loadBtn.classList.add('mt-btn-busy');
      loadBtn.innerHTML = '<span class="mt-spinner"></span> Loading Preview…';
    }
    setSeedProgress(35, 'Parsing question paper into staging preview (zero DB writes yet)…');
    if (st) st.textContent = '⏳ Parsing file into preview (no database changes)…';
    var fd = new FormData();
    fd.append('file', fileInp.files[0]);
    fetch('/mocktest/api/tests/parse-preview', {
      method: 'POST',
      headers: { 'X-CSRFToken': csrf() },
      body: fd
    }).then(function (r) { return r.json(); })
      .then(function (d) {
        handleParsedResponse(d, fileInp.files[0].name);
        if (d && d.ok) {
          setSeedProgress(100, '✅ Loaded ' + (d.questions ? d.questions.length : 0) + ' question(s) into preview. Review/edit below, then click Seed.', 'is-success');
          if (loadBtn) {
            loadBtn.classList.remove('mt-btn-busy');
            loadBtn.classList.add('mt-btn-done');
            loadBtn.innerHTML = '✓ Preview Loaded';
          }
        } else {
          setSeedProgress(100, '❌ ' + ((d && d.error) || 'Failed to parse file.'), 'is-error');
          if (loadBtn) { loadBtn.disabled = false; loadBtn.classList.remove('mt-btn-busy'); loadBtn.innerHTML = origLbl; }
        }
      })
      .catch(function () {
        if (st) st.textContent = '❌ Network error parsing file.';
        setSeedProgress(100, '❌ Network error parsing file.', 'is-error');
        if (loadBtn) { loadBtn.disabled = false; loadBtn.classList.remove('mt-btn-busy'); loadBtn.innerHTML = origLbl; }
      });
  });

  bind('mtParseRawJsonBtn', 'click', function () {
    var parseBtn = document.getElementById('mtParseRawJsonBtn');
    var raw = (document.getElementById('mtRawJsonInput') || {}).value || '';
    var st = document.getElementById('mtParseStatus');
    if (!raw.trim()) { if (st) st.textContent = '⚠ Paste JSON text first.'; return; }
    var origLbl = parseBtn ? parseBtn.innerHTML : '';
    if (parseBtn) {
      parseBtn.disabled = true;
      parseBtn.classList.add('mt-btn-busy');
      parseBtn.innerHTML = '<span class="mt-spinner"></span> Parsing JSON…';
    }
    setSeedProgress(35, 'Parsing pasted JSON text into staging preview…');
    if (st) st.textContent = '⏳ Parsing JSON text…';
    fetch('/mocktest/api/tests/parse-preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify({ json_text: raw, filename: 'pasted.json' })
    }).then(function (r) { return r.json(); })
      .then(function (d) {
        handleParsedResponse(d, 'pasted.json');
        if (d && d.ok) {
          setSeedProgress(100, '✅ Loaded ' + (d.questions ? d.questions.length : 0) + ' question(s) from pasted JSON.', 'is-success');
          if (parseBtn) { parseBtn.classList.remove('mt-btn-busy'); parseBtn.classList.add('mt-btn-done'); parseBtn.innerHTML = '✓ JSON Loaded'; }
        } else {
          setSeedProgress(100, '❌ ' + ((d && d.error) || 'Failed to parse JSON.'), 'is-error');
          if (parseBtn) { parseBtn.disabled = false; parseBtn.classList.remove('mt-btn-busy'); parseBtn.innerHTML = origLbl; }
        }
      })
      .catch(function () {
        if (st) st.textContent = '❌ Network error parsing JSON.';
        setSeedProgress(100, '❌ Network error parsing JSON.', 'is-error');
        if (parseBtn) { parseBtn.disabled = false; parseBtn.classList.remove('mt-btn-busy'); parseBtn.innerHTML = origLbl; }
      });
  });

  bind('mtClearStageBtn', 'click', function () {
    stagedQuestions = [];
    stagedFilename = '';
    stagedSections = [];
    var st = document.getElementById('mtParseStatus');
    if (st) st.textContent = '';
    var wrap = document.getElementById('mtSeedProgressWrap');
    if (wrap) wrap.style.display = 'none';
    var loadBtn = document.getElementById('mtLoadPreviewBtn');
    if (loadBtn) { loadBtn.disabled = false; loadBtn.classList.remove('mt-btn-busy', 'mt-btn-done'); loadBtn.innerHTML = '👁️ Load &amp; Preview'; }
    var parseBtn = document.getElementById('mtParseRawJsonBtn');
    if (parseBtn) { parseBtn.disabled = false; parseBtn.classList.remove('mt-btn-busy', 'mt-btn-done'); parseBtn.innerHTML = 'Parse Pasted JSON'; }
    renderStagedQuestions();
  });

  bind('mtStagedSearch', 'input', renderStagedQuestions);

  // ── Stage 2: Submit (Seed Staged Preview OR Create Manual Test) ───────────
  bind('mtCreateForm', 'submit', function (e) {
    e.preventDefault();
    var f = e.target;
    var msg = document.getElementById('mtCreateMsg');
    var btn = document.getElementById('mtCreateBtn');
    if (btn) btn.disabled = true;

    var catSel = f.category_id ? f.category_id.value : '';
    var config = {
      title: f.title.value,
      category_id: (catSel && catSel !== '__NEW__') ? parseInt(catSel, 10) : null,
      new_category_name: catSel === '__NEW__' ? (f.new_category_name.value || '') : '',
      subject: f.subject.value,
      test_type: f.test_type.value,
      ui_mode: f.ui_mode ? f.ui_mode.value : 'standard',
      duration_mins: parseInt(f.duration_mins.value || '60', 10),
      max_attempts: parseInt(f.max_attempts.value || '0', 10),
      default_pos_marks: parseFloat(f.default_pos_marks.value || '4'),
      default_neg_marks: parseFloat(f.default_neg_marks.value || '1'),
      passing_marks: parseFloat(f.passing_marks.value || '0'),
      result_visibility: f.result_visibility.value,
      explanation_visibility: f.explanation_visibility.value,
      negative_marking_enabled: f.negative_marking_enabled.checked,
      randomize_questions: f.randomize_questions.checked,
      randomize_options: f.randomize_options.checked,
      allow_pause: f.allow_pause.checked,
      allow_resume: f.allow_resume.checked,
      auto_submit_on_timeout: f.auto_submit_on_timeout.checked,
      instructions: f.instructions.value,
      status: f.status ? f.status.value : 'draft',
      sections: stagedSections
    };

    var origBtnTxt = btn ? btn.innerHTML : '';
    var succeeded = false;
    var req;
    if (btn) {
      btn.disabled = true;
      btn.classList.add('mt-btn-busy');
      btn.innerHTML = '<span class="mt-spinner"></span> Seeding Database…';
    }
    if (stagedFilename || stagedQuestions.length > 0) {
      if (!stagedQuestions.length) {
        if (msg) msg.textContent = '❌ Cannot seed a test with 0 questions.';
        setSeedProgress(100, '❌ Cannot seed a test with 0 questions.', 'is-error');
        if (btn) { btn.disabled = false; btn.classList.remove('mt-btn-busy'); btn.innerHTML = origBtnTxt; }
        return;
      }
      setSeedProgress(60, '⏳ Seeding ' + stagedQuestions.length + ' question(s), options, tables & figures into Exam DB…');
      if (msg) msg.textContent = '⏳ Seeding edited test & ' + stagedQuestions.length + ' question(s) atomically into Exam DB…';
      req = fetch('/mocktest/api/tests/seed-from-preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
        body: JSON.stringify({ config: config, questions: stagedQuestions, source_filename: stagedFilename })
      });
    } else {
      var qids = (f.question_ids.value || '').split(',').map(function (x) { return parseInt(x.trim(), 10); }).filter(function (n) { return !isNaN(n) && n > 0; });
      config.question_ids = qids;
      if (config.status === 'published' && !qids.length) config.status = 'draft';
      setSeedProgress(55, '⏳ Creating mock test in Exam DB…');
      if (msg) msg.textContent = '⏳ Creating mock test…';
      req = fetch('/mocktest/api/tests', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
        body: JSON.stringify(config)
      });
    }

    req.then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          succeeded = true;
          toast('Mock test saved to database!', 'success');
          setSeedProgress(100, '✅ Seeded successfully! Refreshing test list…', 'is-success');
          if (msg) msg.textContent = '✅ Saved! Reloading…';
          if (btn) {
            btn.classList.remove('mt-btn-busy');
            btn.classList.add('mt-btn-done');
            btn.innerHTML = '✓ Seeded to Database';
            btn.disabled = true;
          }
          setTimeout(function () { window.location.reload(); }, 650);
        } else {
          setSeedProgress(100, '❌ ' + ((d && d.error) || 'Failed to save test.'), 'is-error');
          if (msg) msg.textContent = '❌ ' + ((d && d.error) || 'Failed to save test.');
        }
      }).catch(function () {
        setSeedProgress(100, '❌ Network error saving test.', 'is-error');
        if (msg) msg.textContent = '❌ Network error saving test.';
      }).finally(function () {
        if (btn && !succeeded) {
          btn.disabled = false;
          btn.classList.remove('mt-btn-busy');
          btn.innerHTML = origBtnTxt;
        }
      });
  });

  // ── Existing Test Status & Duplicate ──────────────────────────────────────
  document.querySelectorAll('[data-status-test]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var id = btn.getAttribute('data-status-test');
      var status = btn.getAttribute('data-status-val');
      fetch('/mocktest/api/tests/' + id + '/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
        body: JSON.stringify({ status: status })
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d && d.ok) window.location.reload();
        else toast((d && d.error) || 'Status update failed.', 'danger');
      });
    });
  });

  document.querySelectorAll('[data-dup-test]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var id = btn.getAttribute('data-dup-test');
      fetch('/mocktest/api/tests/' + id + '/duplicate', {
        method: 'POST',
        headers: { 'X-CSRFToken': csrf() }
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d && d.ok) window.location.reload();
        else toast((d && d.error) || 'Duplicate failed.', 'danger');
      });
    });
  });

  // ── Edit Existing Test & Delete Individual Questions ──────────────────────
  function renderEditQuestions(testData) {
    var list = document.getElementById('mtEditQuestionsList');
    var qc = document.getElementById('mtEditQCount');
    var qm = document.getElementById('mtEditQMarks');
    var qs = testData.questions || [];
    if (qc) qc.textContent = String(testData.total_questions != null ? testData.total_questions : qs.length);
    if (qm) qm.textContent = String(testData.total_marks != null ? testData.total_marks : 0);
    if (!list) return;
    if (!qs.length) {
      list.innerHTML = '<p style="color:var(--text-muted);margin:8px 0;">No questions remain in this test.</p>';
      return;
    }
    list.innerHTML = qs.map(function (q, idx) {
      var stem = q.question_text_en || q.question_text_hi || '';
      var hiPrev = (q.question_text_hi && q.question_text_hi !== q.question_text_en) ? ('<div style="font-size:0.8rem;color:var(--text-secondary);margin-top:2px;">' + esc(q.question_text_hi.slice(0, 140)) + '</div>') : '';
      return '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;padding:9px 11px;border:1px solid var(--border-subtle);border-radius:8px;margin-bottom:6px;background:var(--bg-surface);">' +
        '<div style="flex:1;min-width:0;font-size:0.86rem;"><strong>Q' + (idx + 1) + '</strong> <span class="cmp-badge">#' + q.id + '</span> ' +
        '<span class="cmp-badge">+' + esc(q.pos_marks != null ? q.pos_marks : 4) + ' / -' + esc(q.neg_marks != null ? q.neg_marks : 0) + '</span> ' +
        esc(stem.slice(0, 180)) + hiPrev + '</div>' +
        '<div style="display:flex;gap:6px;flex-shrink:0;">' +
        '<button type="button" class="cmp-btn cmp-btn-outline cmp-btn-sm" data-edit-existing-q="' + q.id + '" data-test-id="' + testData.id + '">✏️ Edit</button>' +
        '<button type="button" class="cmp-btn cmp-btn-danger cmp-btn-sm" data-remove-existing-q="' + q.id + '" data-test-id="' + testData.id + '">🗑️ Remove</button>' +
        '</div></div>';
    }).join('');

    list.querySelectorAll('[data-edit-existing-q]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        openSingleQuestionEditor(btn.getAttribute('data-edit-existing-q'), btn.getAttribute('data-test-id'));
      });
    });

    list.querySelectorAll('[data-remove-existing-q]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var tid = btn.getAttribute('data-test-id');
        var qid = btn.getAttribute('data-remove-existing-q');
        var delOrph = (document.getElementById('mtDeleteOrphanChk') || {}).checked ? '1' : '0';
        fetch('/mocktest/api/tests/' + tid + '/questions/' + qid + '?delete_if_orphan=' + delOrph, {
          method: 'DELETE',
          headers: { 'X-CSRFToken': csrf() }
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) {
            toast('Question removed from test. Totals updated.', 'success');
            openEditModal(tid);
          } else {
            toast((d && d.error) || 'Failed to remove question.', 'danger');
          }
        });
      });
    });
  }

  // ── Full Bilingual Question Editor (GET / PUT /mocktest/api/questions/<id>) ──
  var EQ_KEYS = ['A', 'B', 'C', 'D', 'E'];

  function renderEqOptions(opts) {
    var wrap = document.getElementById('mtEqOptionsWrap');
    if (!wrap) return;
    var byKey = {};
    (opts || []).forEach(function (o) {
      var k = String(o.option_key || o.key || '').toUpperCase();
      if (k) byKey[k] = o;
    });
    wrap.innerHTML = EQ_KEYS.map(function (k) {
      var o = byKey[k] || {};
      var isCor = !!o.is_correct;
      return '<div class="mt-opt-edit-grid" data-eq-opt-row="' + k + '">' +
        '<span class="cmp-badge' + (isCor ? ' cmp-badge-success' : '') + '" style="justify-content:center;">' + k + '</span>' +
        '<input class="cmp-input" data-eq-opt-en="' + k + '" placeholder="Option ' + k + ' (English)' + (k === 'E' ? ' — optional' : '') + '" value="' + esc(o.option_text_en || '') + '" />' +
        '<input class="cmp-input" data-eq-opt-hi="' + k + '" placeholder="विकल्प ' + k + ' (हिन्दी)" value="' + esc(o.option_text_hi || '') + '" />' +
        '<label style="font-size:0.8rem;font-weight:700;white-space:nowrap;cursor:pointer;"><input type="checkbox" data-eq-opt-ok="' + k + '"' + (isCor ? ' checked' : '') + ' /> Correct</label>' +
        '<div style="grid-column:2 / -1;display:flex;gap:8px;align-items:center;"><input class="cmp-input" style="font-size:0.78rem;padding:6px 10px;" data-eq-opt-img="' + k + '" placeholder="Optional Option ' + k + ' Image URL / data:image/..." value="' + esc(o.image_url || '') + '" />' + ((o.image_url && window.CBTCommon && window.CBTCommon.safeUrl(o.image_url)) ? '<img src="' + esc(window.CBTCommon.safeUrl(o.image_url)) + '" alt="' + k + '" style="height:34px;max-width:60px;object-fit:contain;border:1px solid var(--border-subtle);border-radius:4px;background:#fff;" />' : '') + '</div>' +
        '</div>';
    }).join('');
  }

  function openSingleQuestionEditor(qid, parentTestId) {
    var msgEl = document.getElementById('mtEqMsg');
    if (msgEl) msgEl.textContent = '';
    fetch('/mocktest/api/questions/' + qid).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || !d.ok || !d.data) {
        toast((d && d.error) || 'Could not load question details.', 'danger');
        return;
      }
      var q = d.data;
      document.getElementById('mtEqId').value = q.id;
      document.getElementById('mtEqParentTestId').value = parentTestId || '';
      document.getElementById('mtEditQModalTitle').textContent = '✏️ Edit Question #' + q.id + ' (EN / हिन्दी)';
      document.getElementById('mtEqTextEn').value = q.question_text_en || '';
      document.getElementById('mtEqTextHi').value = q.question_text_hi || '';
      document.getElementById('mtEqPassage').value = q.passage_text || '';
      document.getElementById('mtEqSubject').value = q.subject || '';
      document.getElementById('mtEqTopic').value = q.topic || '';
      document.getElementById('mtEqChapter').value = q.chapter || '';
      document.getElementById('mtEqType').value = q.question_type || 'single_mcq';
      document.getElementById('mtEqDiff').value = q.difficulty || 'medium';
      document.getElementById('mtEqPos').value = q.pos_marks != null ? q.pos_marks : 4;
      document.getElementById('mtEqNeg').value = q.neg_marks != null ? q.neg_marks : 0;
      document.getElementById('mtEqStatus').value = q.status || 'published';
      document.getElementById('mtEqMath').checked = !!q.math_enabled;
      document.getElementById('mtEqExpEn').value = q.explanation_en || '';
      document.getElementById('mtEqExpHi').value = q.explanation_hi || '';
      document.getElementById('mtEqImg').value = q.image_url || '';
      document.getElementById('mtEqSolImg').value = q.solution_image_url || '';
      document.getElementById('mtEqTblEn').value = q.table_en_json || '';
      document.getElementById('mtEqTblHi').value = q.table_hi_json || '';
      renderEqOptions(q.options || []);
      if (window.CMPUI) window.CMPUI.openModal('mtEditSingleQModal');
    }).catch(function () { toast('Network error loading question.', 'danger'); });
  }

  bind('mtEditSingleQForm', 'submit', function (e) {
    e.preventDefault();
    var qid = document.getElementById('mtEqId').value;
    var parentTid = document.getElementById('mtEqParentTestId').value;
    var msgEl = document.getElementById('mtEqMsg');
    var saveBtn = document.getElementById('mtEqSaveBtn');
    var origLbl = saveBtn ? saveBtn.innerHTML : '';

    var options = [];
    EQ_KEYS.forEach(function (k, idx) {
      var enEl = document.querySelector('[data-eq-opt-en="' + k + '"]');
      var hiEl = document.querySelector('[data-eq-opt-hi="' + k + '"]');
      var okEl = document.querySelector('[data-eq-opt-ok="' + k + '"]');
      var imgEl = document.querySelector('[data-eq-opt-img="' + k + '"]');
      var ten = enEl ? enEl.value.trim() : '';
      var thi = hiEl ? hiEl.value.trim() : '';
      var oimg = imgEl ? imgEl.value.trim() : '';
      var isOk = okEl ? okEl.checked : false;
      if (ten || thi || oimg || isOk || idx < 4) {
        options.push({ option_key: k, option_text_en: ten, option_text_hi: thi, image_url: oimg, is_correct: isOk, display_order: idx + 1 });
      }
    });

    var payload = {
      question_text_en: document.getElementById('mtEqTextEn').value,
      question_text_hi: document.getElementById('mtEqTextHi').value,
      passage_text: document.getElementById('mtEqPassage').value,
      subject: document.getElementById('mtEqSubject').value,
      topic: document.getElementById('mtEqTopic').value,
      chapter: document.getElementById('mtEqChapter').value,
      question_type: document.getElementById('mtEqType').value,
      difficulty: document.getElementById('mtEqDiff').value,
      pos_marks: parseFloat(document.getElementById('mtEqPos').value || '4'),
      neg_marks: parseFloat(document.getElementById('mtEqNeg').value || '0'),
      status: document.getElementById('mtEqStatus').value,
      math_enabled: document.getElementById('mtEqMath').checked,
      explanation_en: document.getElementById('mtEqExpEn').value,
      explanation_hi: document.getElementById('mtEqExpHi').value,
      image_url: document.getElementById('mtEqImg').value,
      solution_image_url: document.getElementById('mtEqSolImg').value,
      table_en_json: document.getElementById('mtEqTblEn').value,
      table_hi_json: document.getElementById('mtEqTblHi').value,
      options: options
    };

    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.classList.add('mt-btn-busy');
      saveBtn.innerHTML = '<span class="mt-spinner"></span> Saving…';
    }
    if (msgEl) msgEl.textContent = '⏳ Saving question changes…';

    fetch('/mocktest/api/questions/' + qid, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify(payload)
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (d && d.ok) {
        toast('Question #' + qid + ' updated successfully!', 'success');
        if (window.CMPUI) window.CMPUI.closeModal('mtEditSingleQModal');
        if (parentTid) openEditModal(parentTid);
      } else {
        if (msgEl) msgEl.textContent = '❌ ' + ((d && d.error) || 'Failed to update question.');
      }
    }).catch(function () {
      if (msgEl) msgEl.textContent = '❌ Network error updating question.';
    }).finally(function () {
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.classList.remove('mt-btn-busy');
        saveBtn.innerHTML = origLbl;
      }
    });
  });

  function openEditModal(testId) {
    fetch('/mocktest/api/tests/' + testId).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || !d.ok || !d.data) { toast((d && d.error) || 'Could not load test.', 'danger'); return; }
      var t = d.data;
      document.getElementById('mtEditId').value = t.id;
      document.getElementById('mtEditModalTitle').textContent = 'Edit Test #' + t.id + ' — ' + t.title;
      document.getElementById('mtEditTitle').value = t.title || '';
      document.getElementById('mtEditSubject').value = t.subject || '';
      document.getElementById('mtEditDuration').value = Math.max(1, Math.round((t.duration_sec || 3600) / 60));
      document.getElementById('mtEditPos').value = t.default_pos_marks;
      document.getElementById('mtEditNeg').value = t.default_neg_marks;
      document.getElementById('mtEditStatus').value = t.status || 'draft';
      document.getElementById('mtEditInstr').value = t.instructions || '';
      document.getElementById('mtEditMetaMsg').textContent = '';
      renderEditQuestions(t);
      if (window.CMPUI) window.CMPUI.openModal('mtEditTestModal');
    });
  }

  document.querySelectorAll('[data-edit-test]').forEach(function (btn) {
    btn.addEventListener('click', function () { openEditModal(btn.getAttribute('data-edit-test')); });
  });

  bind('mtEditMetaForm', 'submit', function (e) {
    e.preventDefault();
    var tid = document.getElementById('mtEditId').value;
    var msg = document.getElementById('mtEditMetaMsg');
    fetch('/mocktest/api/tests/' + tid, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify({
        title: document.getElementById('mtEditTitle').value,
        subject: document.getElementById('mtEditSubject').value,
        duration_mins: parseInt(document.getElementById('mtEditDuration').value || '60', 10),
        default_pos_marks: parseFloat(document.getElementById('mtEditPos').value || '4'),
        default_neg_marks: parseFloat(document.getElementById('mtEditNeg').value || '1'),
        status: document.getElementById('mtEditStatus').value,
        instructions: document.getElementById('mtEditInstr').value
      })
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (d && d.ok) {
        if (msg) msg.textContent = '✅ Saved!';
        toast('Test updated.', 'success');
      } else {
        if (msg) msg.textContent = '❌ ' + ((d && d.error) || 'Update failed.');
      }
    });
  });

  // ── Admin-Only Delete Test Modal ──────────────────────────────────────────
  document.querySelectorAll('[data-delete-test]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      deleteTargetId = btn.getAttribute('data-delete-test');
      var title = btn.getAttribute('data-delete-title') || '';
      var qs = btn.getAttribute('data-delete-qs') || '0';
      var atts = btn.getAttribute('data-delete-atts') || '0';
      var desc = document.getElementById('mtDelDesc');
      if (desc) {
        desc.innerHTML = 'You are about to permanently delete <strong>' + esc(title) + '</strong> (' + esc(qs) + ' questions, ' + esc(atts) + ' attempt records). All results, answers, visits, events, reports, and sections for this test will be cleared from the database. This cannot be undone.';
      }
      if (window.CMPUI) window.CMPUI.openModal('mtDeleteTestModal');
    });
  });

  bind('mtDelConfirmBtn', 'click', function () {
    if (!deleteTargetId) return;
    var purge = (document.getElementById('mtDelPurgeOrphans') || {}).checked ? '1' : '0';
    fetch('/mocktest/api/tests/' + deleteTargetId + '?purge_orphan_questions=' + purge, {
      method: 'DELETE',
      headers: { 'X-CSRFToken': csrf() }
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (window.CMPUI) window.CMPUI.closeModal('mtDeleteTestModal');
      if (d && d.ok) {
        toast('Test and all its database records were deleted.', 'success');
        setTimeout(function () { window.location.reload(); }, 400);
      } else {
        toast((d && d.error) || 'Delete failed.', 'danger');
      }
    });
  });
})();
