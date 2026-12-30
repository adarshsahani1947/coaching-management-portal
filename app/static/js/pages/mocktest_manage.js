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
    else alert(msg);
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
    var fileInp = document.getElementById('mtPaperFile');
    var st = document.getElementById('mtParseStatus');
    if (!fileInp || !fileInp.files || !fileInp.files.length) {
      if (st) st.textContent = '⚠ Please select a .json, .html, .csv, or .xlsx file first.';
      return;
    }
    if (st) st.textContent = '⏳ Parsing file into preview (no database changes)…';
    var fd = new FormData();
    fd.append('file', fileInp.files[0]);
    fetch('/mocktest/api/tests/parse-preview', {
      method: 'POST',
      headers: { 'X-CSRFToken': csrf() },
      body: fd
    }).then(function (r) { return r.json(); })
      .then(function (d) { handleParsedResponse(d, fileInp.files[0].name); })
      .catch(function () { if (st) st.textContent = '❌ Network error parsing file.'; });
  });

  bind('mtParseRawJsonBtn', 'click', function () {
    var raw = (document.getElementById('mtRawJsonInput') || {}).value || '';
    var st = document.getElementById('mtParseStatus');
    if (!raw.trim()) { if (st) st.textContent = '⚠ Paste JSON text first.'; return; }
    if (st) st.textContent = '⏳ Parsing JSON text…';
    fetch('/mocktest/api/tests/parse-preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify({ json_text: raw, filename: 'pasted.json' })
    }).then(function (r) { return r.json(); })
      .then(function (d) { handleParsedResponse(d, 'pasted.json'); })
      .catch(function () { if (st) st.textContent = '❌ Network error parsing JSON.'; });
  });

  bind('mtClearStageBtn', 'click', function () {
    stagedQuestions = [];
    stagedFilename = '';
    stagedSections = [];
    var st = document.getElementById('mtParseStatus');
    if (st) st.textContent = '';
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

    var req;
    if (stagedFilename || stagedQuestions.length > 0) {
      if (!stagedQuestions.length) {
        if (msg) msg.textContent = '❌ Cannot seed a test with 0 questions.';
        if (btn) btn.disabled = false;
        return;
      }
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
          toast('Mock test saved to database!', 'success');
          if (msg) msg.textContent = '✅ Saved! Reloading…';
          setTimeout(function () { window.location.reload(); }, 500);
        } else {
          if (msg) msg.textContent = '❌ ' + ((d && d.error) || 'Failed to save test.');
        }
      }).catch(function () {
        if (msg) msg.textContent = '❌ Network error saving test.';
      }).finally(function () {
        if (btn) btn.disabled = false;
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
      return '<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;padding:8px 10px;border:1px solid var(--border-subtle);border-radius:8px;margin-bottom:6px;background:var(--bg-surface);">' +
        '<div style="flex:1;min-width:0;font-size:0.86rem;"><strong>Q' + (idx + 1) + '</strong> <span class="cmp-badge">#' + q.id + '</span> ' +
        esc(stem.slice(0, 180)) + '</div>' +
        '<button type="button" class="cmp-btn cmp-btn-danger cmp-btn-sm" data-remove-existing-q="' + q.id + '" data-test-id="' + testData.id + '">🗑️ Remove</button>' +
        '</div>';
    }).join('');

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
