/* ============================================================================
   Coaching Management Portal — Unified Client Runtime (`js/core/app.js`)
   CSRF injection, Light/Dark theme persistence, modals, confirm dialogs,
   toasts, dropdowns, tabs, accordions, live server clock, heartbeat/idle
   countdown, password toggles, file upload previews, and SW registration.
   Exposes window.CMPUI and window.ASUI (backward-compatible alias).
   ============================================================================ */
(function () {
  'use strict';

  function getCsrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') || '' : '';
  }

  /* ---- 1. Automatic CSRF Header Injection for Same-Origin Fetch ---- */
  var _origFetch = window.fetch;
  if (typeof _origFetch === 'function') {
    window.fetch = function (input, init) {
      init = init || {};
      var method = (init.method || 'GET').toUpperCase();
      if (method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS') {
        var url = typeof input === 'string' ? input : (input && input.url ? input.url : '');
        var sameOrigin = true;
        if (url) {
          try {
            sameOrigin = new URL(url, window.location.origin).origin === window.location.origin;
          } catch (e) {
            sameOrigin = false;
          }
        }
        if (sameOrigin) {
          var token = getCsrfToken();
          if (token) {
            if (init.headers instanceof Headers) {
              if (!init.headers.has('X-CSRF-Token')) init.headers.set('X-CSRF-Token', token);
            } else {
              init.headers = Object.assign({}, init.headers || {}, { 'X-CSRF-Token': token });
            }
          }
        }
      }
      return _origFetch.call(this, input, init);
    };
  }

  /* ---- 1.5. Legacy ASUI Helpers (XSS Escaping, Copy, Formatters, Pickers) ---- */
  function escapeHtml(raw) {
    if (raw === null || raw === undefined) return '';
    return String(raw)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function copyText(text, btn) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(function () {});
    }
    if (btn) {
      var orig = btn.textContent;
      btn.textContent = '✓ Copied!';
      setTimeout(function () { btn.textContent = orig; }, 1600);
    }
  }

  function formatAadhaarValue(raw) {
    var d = String(raw || '').replace(/\D/g, '').slice(0, 12);
    var parts = [];
    for (var i = 0; i < d.length; i += 4) parts.push(d.slice(i, i + 4));
    return { digits: d, formatted: parts.join(' ') };
  }

  function normalizeMobile10(raw) {
    var s = String(raw || '').trim();
    if (!s) return { valid: true, digits: '', error: '' };
    if (/[A-Za-z]/.test(s)) return { valid: false, digits: '', error: 'Letters are not allowed in mobile numbers.' };
    var d = s.replace(/\D/g, '');
    if (d.length === 12 && d.startsWith('91')) d = d.slice(2);
    else if (d.length === 11 && d.startsWith('0')) d = d.slice(1);
    return { valid: d.length === 10, digits: d, error: d.length === 10 ? '' : 'Enter a valid 10-digit mobile number.' };
  }

  function setSubjectPickerValue(container, val) {
    if (!container) return;
    var sel = container.querySelector('select.as-sub-sel');
    var newWrap = container.querySelector('.as-sub-new-wrap');
    var newInp = container.querySelector('input.as-sub-new-inp');
    var realInp = container.querySelector('input.as-sub-real');
    var statusEl = container.querySelector('.as-sub-status');
    if (statusEl) { statusEl.style.display = 'none'; statusEl.textContent = ''; }
    var target = String(val || '').trim();
    if (!sel) return;
    if (!target) {
      sel.value = '';
      if (newWrap) newWrap.style.display = 'none';
      if (newInp) { newInp.value = ''; newInp.required = false; }
      if (realInp) realInp.value = '';
      return;
    }
    var low = target.toLowerCase();
    var matchOpt = Array.from(sel.options).find(function (o) {
      return o.value && o.value !== '__NEW__' && o.value.toLowerCase() === low;
    });
    if (matchOpt) {
      sel.value = matchOpt.value;
      if (newWrap) newWrap.style.display = 'none';
      if (newInp) { newInp.value = ''; newInp.required = false; }
      if (realInp) realInp.value = matchOpt.value;
    } else {
      var opt = document.createElement('option');
      opt.value = target;
      opt.textContent = target;
      var newOpt = sel.querySelector('option[value="__NEW__"]');
      if (newOpt) sel.insertBefore(opt, newOpt);
      else sel.appendChild(opt);
      sel.value = target;
      if (newWrap) newWrap.style.display = 'none';
      if (newInp) { newInp.value = ''; newInp.required = false; }
      if (realInp) realInp.value = target;
    }
  }

  function initSubjectPickers() {
    document.querySelectorAll('[data-subject-picker]').forEach(function (box) {
      if (box.dataset.asSubBound === '1') return;
      box.dataset.asSubBound = '1';
      var sel = box.querySelector('select.as-sub-sel');
      var newWrap = box.querySelector('.as-sub-new-wrap');
      var newInp = box.querySelector('input.as-sub-new-inp');
      var addBtn = box.querySelector('button.as-sub-add-btn');
      var realInp = box.querySelector('input.as-sub-real');
      var statusEl = box.querySelector('.as-sub-status');
      var apiUrl = box.dataset.apiUrl || '';
      var isReq = box.dataset.required === '1';

      function syncHidden() {
        if (!sel || !realInp) return;
        if (sel.value === '__NEW__') {
          if (newWrap) newWrap.style.display = 'flex';
          if (newInp) newInp.required = isReq;
          realInp.value = (newInp ? newInp.value : '').trim();
        } else {
          if (newWrap) newWrap.style.display = 'none';
          if (newInp) newInp.required = false;
          realInp.value = sel.value || '';
        }
      }

      if (sel) sel.addEventListener('change', syncHidden);
      if (newInp) newInp.addEventListener('input', syncHidden);
      if (addBtn && apiUrl) {
        addBtn.addEventListener('click', function () {
          var name = (newInp ? newInp.value : '').trim();
          if (!name) return;
          addBtn.disabled = true;
          fetch(apiUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: name })
          }).then(function (r) { return r.json(); }).then(function (d) {
            addBtn.disabled = false;
            if (!d || !d.ok) {
              if (statusEl) { statusEl.style.display = 'block'; statusEl.style.color = '#b91c1c'; statusEl.textContent = (d && d.error) || 'Could not save subject.'; }
              return;
            }
            setSubjectPickerValue(box, d.name);
            if (statusEl) {
              statusEl.style.display = 'block';
              statusEl.style.color = d.existed ? '#0369a1' : '#15803d';
              statusEl.textContent = d.message || ('Saved: ' + d.name);
            }
          }).catch(function () {
            addBtn.disabled = false;
            if (statusEl) { statusEl.style.display = 'block'; statusEl.style.color = '#b91c1c'; statusEl.textContent = 'Network error saving subject.'; }
          });
        });
      }
      var form = box.closest('form');
      if (form) form.addEventListener('submit', syncHidden);
      var initVal = box.dataset.initValue || '';
      if (initVal) setSubjectPickerValue(box, initVal);
      else syncHidden();
    });
  }

  function renderPaginationHtml(data, pageAttr) {
    if (!data || !data.total) return '';
    var attr = pageAttr || 'data-pk-page';
    var ppAttr = 'data-pk-per-page';
    var p = parseInt(data.page, 10) || 1;
    var tp = parseInt(data.total_pages, 10) || 1;
    var curPp = parseInt(data.per_page, 10) || 15;
    var ppOpts = Array.isArray(data.per_page_options) && data.per_page_options.length ? data.per_page_options : [10, 15, 25, 50, 100];
    if (ppOpts.indexOf(curPp) === -1) ppOpts = ppOpts.concat([curPp]).sort(function (a, b) { return a - b; });
    var startIdx = (data.start_index != null) ? data.start_index : 1;
    var endIdx = (data.end_index != null) ? data.end_index : data.total;
    var html = '<nav class="as-pagination-wrap as-no-print" aria-label="Pagination">';
    if (tp > 1) {
      html += '<div class="as-pagination-bar">';
      html += '<button type="button" class="as-pg-btn' + (p <= 1 ? ' is-disabled' : '') + '" ' + (p <= 1 ? 'disabled aria-disabled="true" ' : '') + attr + '="1" title="First page">&laquo;</button>';
      html += '<button type="button" class="as-pg-btn' + (p <= 1 ? ' is-disabled' : '') + '" ' + (p <= 1 ? 'disabled aria-disabled="true" ' : '') + attr + '="' + Math.max(1, p - 1) + '" title="Previous page">&lsaquo;</button>';
      (data.page_numbers || []).forEach(function (pn) {
        if (pn === '...') {
          html += '<span class="as-pg-ellipsis">&hellip;</span>';
        } else {
          var isCur = (pn === p);
          html += '<button type="button" class="as-pg-btn' + (isCur ? ' is-active' : '') + '" ' + (isCur ? 'aria-current="page" ' : '') + attr + '="' + pn + '">' + pn + '</button>';
        }
      });
      html += '<button type="button" class="as-pg-btn' + (p >= tp ? ' is-disabled' : '') + '" ' + (p >= tp ? 'disabled aria-disabled="true" ' : '') + attr + '="' + Math.min(tp, p + 1) + '" title="Next page">&rsaquo;</button>';
      html += '<button type="button" class="as-pg-btn' + (p >= tp ? ' is-disabled' : '') + '" ' + (p >= tp ? 'disabled aria-disabled="true" ' : '') + attr + '="' + tp + '" title="Last page">&raquo;</button>';
      html += '</div>';
    }
    html += '<div class="as-pagination-meta" style="display:flex;align-items:center;justify-content:center;gap:10px;flex-wrap:wrap;">';
    html += '<span>Showing <strong>' + startIdx + '&ndash;' + endIdx + '</strong> of <strong>' + data.total + '</strong> record(s) &bull; Page ' + p + ' of ' + tp + '</span>';
    html += '<label style="display:inline-flex;align-items:center;gap:5px;font-weight:600;color:var(--text-secondary);">Show <select class="cmp-select as-pg-size-select-js" ' + ppAttr + '="1" aria-label="Records per page" style="width:auto;min-width:62px;padding:2px 20px 2px 7px;font-size:0.78rem;height:28px;">';
    ppOpts.forEach(function (opt) {
      html += '<option value="' + opt + '"' + (opt === curPp ? ' selected' : '') + '>' + opt + '</option>';
    });
    html += '</select> / page</label>';
    if (data.from_cache) html += '<span class="as-badge as-badge-sky">⚡ 5-Min Cached Search</span>';
    html += '</div></nav>';
    return html;
  }

  function initStudentPicker(opts) {
    var inputEl = document.getElementById(opts.inputId);
    var resultsEl = document.getElementById(opts.resultsId);
    var hiddenIdEl = document.getElementById(opts.hiddenInputId);
    var selectedEl = document.getElementById(opts.selectedDisplayId);
    if (!inputEl || !resultsEl || !hiddenIdEl) return null;

    var searchBtn = opts.searchBtnId
      ? document.getElementById(opts.searchBtnId)
      : (inputEl.closest('.as-field') ? inputEl.closest('.as-field').querySelector('[data-picker-search-btn]') : null);
    var endpoint = opts.endpoint || '/api/search/students';
    var curQuery = '';
    var curSearchId = '';
    function _readSavedPerPage(fallback) {
      var v = '';
      try { v = localStorage.getItem('cmp_per_page') || ''; } catch (e) {}
      if (!v) {
        var m = document.cookie.match(/(?:^|;\s*)cmp_per_page=([^;]+)/);
        if (m) v = decodeURIComponent(m[1] || '');
      }
      var n = parseInt(v, 10);
      if (isFinite(n) && n >= 5 && n <= 500) return n;
      return fallback;
    }
    var curPerPage = _readSavedPerPage(parseInt(opts.perPage || '15', 10) || 15);

    function clearSelection() {
      hiddenIdEl.value = '';
      if (selectedEl) {
        selectedEl.style.display = 'none';
        selectedEl.innerHTML = '';
      }
      resultsEl.style.display = 'none';
      resultsEl.innerHTML = '';
      inputEl.value = '';
      curQuery = '';
      curSearchId = '';
      if (typeof opts.onClear === 'function') opts.onClear();
      inputEl.focus();
    }

    function runSearch(page) {
      var q = (inputEl.value || '').trim();
      if (!q) {
        resultsEl.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:0.83rem;">Please enter a student name, admission number, roll number, or mobile, then click <strong>Search</strong>.</div>';
        resultsEl.style.display = 'block';
        inputEl.focus();
        return;
      }
      var isSame = (q === curQuery && !!curSearchId && (page || 1) > 1);
      var params = new URLSearchParams();
      params.set('q', q);
      params.set('page', String(page || 1));
      params.set('per_page', String(curPerPage));
      if (q === curQuery && curSearchId) params.set('search_id', curSearchId);
      if (!isSame && q !== curQuery) curSearchId = '';

      resultsEl.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:0.83rem;">⏳ Searching students&hellip;</div>';
      resultsEl.style.display = 'block';
      if (searchBtn) searchBtn.disabled = true;

      fetch(endpoint + '?' + params.toString(), { credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data || !data.ok) {
            resultsEl.innerHTML = '<div style="padding:12px;color:var(--danger,#dc2626);font-size:0.83rem;">' + escapeHtml((data && data.error) || 'Could not fetch students.') + '</div>';
            resultsEl.style.display = 'block';
            return;
          }
          if (data.requires_query) {
            resultsEl.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:0.83rem;">' + escapeHtml(data.message || 'Enter a search term and click Search.') + '</div>';
            resultsEl.style.display = 'block';
            return;
          }
          curQuery = q;
          curSearchId = data.search_id || '';
          var items = data.items || data.suggestions || [];
          if (!items.length) {
            resultsEl.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:0.84rem;">No students found matching &ldquo;' + escapeHtml(q) + '&rdquo;.</div>';
            resultsEl.style.display = 'block';
            return;
          }
          var matchHdr = '<div style="padding:6px 12px;font-size:0.74rem;font-weight:700;color:var(--text-secondary);background:var(--bg-subtle,#f8fafc);border-bottom:1px solid var(--border-subtle);display:flex;justify-content:space-between;align-items:center;">' +
            '<span>Top matches for &ldquo;' + escapeHtml(q) + '&rdquo; (best first)</span>' +
            '<span>' + escapeHtml(String(data.total || items.length)) + ' found</span></div>';
          var html = matchHdr + items.map(function (st) {
            var meta = [
              st.admission_number ? ('Adm #' + st.admission_number) : '',
              st.school_class || '',
              st.batch || '',
              st.roll_number ? ('Roll ' + st.roll_number) : '',
              st.phone ? ('📱 ' + st.phone) : ''
            ].filter(Boolean).join(' • ');
            return '<button type="button" class="as-picker-item" data-pk-id="' + escapeHtml(st.id) + '" style="display:flex;align-items:center;justify-content:space-between;gap:10px;width:100%;text-align:left;padding:9px 12px;border:0;border-bottom:1px solid var(--border-subtle);background:var(--bg-surface);color:var(--text-primary);cursor:pointer;font-family:inherit;">' +
              '<span><strong>' + escapeHtml(st.name || '') + '</strong>' +
              '<span style="display:block;font-size:0.76rem;color:var(--text-secondary);">' + escapeHtml(meta) + '</span></span>' +
              '<span class="as-badge as-badge-sky">Select</span></button>';
          }).join('') + renderPaginationHtml(data, 'data-pk-page');
          resultsEl.innerHTML = html;
          resultsEl.style.display = 'block';
          resultsEl.querySelectorAll('[data-pk-id]').forEach(function (btn) {
            btn.addEventListener('click', function () {
              var chosen = items.find(function (x) { return String(x.id) === String(btn.dataset.pkId); });
              if (!chosen) return;
              hiddenIdEl.value = String(chosen.id);
              if (selectedEl) {
                var smeta = [
                  chosen.admission_number ? ('Adm #' + chosen.admission_number) : '',
                  chosen.school_class || '',
                  chosen.batch || ''
                ].filter(Boolean).join(' • ');
                selectedEl.innerHTML =
                  '<span>✅ <strong>' + escapeHtml(chosen.name || '') + '</strong>' +
                  (smeta ? (' <small style="font-weight:600;opacity:0.85;">(' + escapeHtml(smeta) + ')</small>') : '') + '</span>' +
                  '<button type="button" class="as-btn as-btn-outline as-btn-sm" data-pk-clear="1">✕ Change</button>';
                selectedEl.style.display = 'flex';
                var clr = selectedEl.querySelector('[data-pk-clear]');
                if (clr) clr.addEventListener('click', clearSelection);
              }
              inputEl.value = chosen.name || '';
              resultsEl.style.display = 'none';
              if (typeof opts.onSelect === 'function') opts.onSelect(chosen);
            });
          });
          resultsEl.querySelectorAll('[data-pk-page]').forEach(function (pb) {
            pb.addEventListener('click', function (e) {
              e.stopPropagation();
              if (pb.disabled || pb.classList.contains('is-disabled')) return;
              var np = parseInt(pb.getAttribute('data-pk-page'), 10) || 1;
              runSearch(np);
            });
          });
          resultsEl.querySelectorAll('[data-pk-per-page]').forEach(function (sel) {
            sel.addEventListener('change', function (e) {
              e.stopPropagation();
              curPerPage = Math.max(5, Math.min(500, parseInt(sel.value, 10) || 15));
              try { localStorage.setItem('cmp_per_page', String(curPerPage)); } catch (err) {}
              try {
                var sec = window.location.protocol === 'https:' ? '; Secure' : '';
                document.cookie = 'cmp_per_page=' + encodeURIComponent(String(curPerPage)) + '; path=/; max-age=31536000; SameSite=Lax' + sec;
              } catch (err) {}
              runSearch(1);
            });
          });
        })
        .catch(function () {
          resultsEl.innerHTML = '<div style="padding:12px;color:var(--danger,#dc2626);font-size:0.83rem;">Network error while searching students.</div>';
          resultsEl.style.display = 'block';
        })
        .finally(function () {
          if (searchBtn) searchBtn.disabled = false;
        });
    }

    if (searchBtn) {
      searchBtn.addEventListener('click', function (e) {
        e.preventDefault();
        runSearch(1);
      });
    }
    inputEl.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        runSearch(1);
      }
    });
    return { refresh: function () { runSearch(1); }, clear: clearSelection };
  }

  /* ---- 1.6. Live Lockout Countdown Banners (Max 2 mins) ---- */
  function initLockoutCountdowns() {
    document.querySelectorAll('[data-lockout-seconds]').forEach(function (box) {
      if (box.dataset.lockoutBound === '1') return;
      box.dataset.lockoutBound = '1';
      var rem = parseInt(box.getAttribute('data-lockout-seconds') || '0', 10);
      if (rem <= 0) return;
      var formId = box.getAttribute('data-lockout-form') || '';
      var form = formId ? document.getElementById(formId) : null;
      var timerEl = box.querySelector('[data-lockout-timer]');
      var setBtnsDisabled = function (dis) {
        if (!form) return;
        form.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]').forEach(function (b) {
          b.disabled = dis;
        });
      };
      var fmt = function (s) {
        s = Math.max(0, s);
        return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
      };
      if (timerEl) timerEl.textContent = fmt(rem);
      setBtnsDisabled(true);
      var iv = setInterval(function () {
        rem -= 1;
        if (timerEl) timerEl.textContent = fmt(rem);
        if (rem <= 0) {
          clearInterval(iv);
          setBtnsDisabled(false);
          box.classList.remove('as-alert-danger', 'as-alert-warning');
          box.classList.add('as-alert-success');
          box.textContent = '✅ Wait finished — you may try again now.';
        }
      }, 1000);
    });
  }

  /* ---- 1.7. Global 5-Second Duplicate-Submit Lock ---- */
  function lockButton5s(btn) {
    if (!btn || btn.dataset.cmpLocking === '1') return;
    btn.dataset.cmpLocking = '1';
    var isInput = btn.tagName === 'INPUT';
    var origText = isInput ? btn.value : btn.innerHTML;
    var left = 5;
    btn.disabled = true;
    var renderLeft = function () {
      var label = '⏳ ' + left + 's';
      if (isInput) btn.value = label;
      else btn.textContent = label;
    };
    renderLeft();
    var iv = setInterval(function () {
      left -= 1;
      if (left <= 0) {
        clearInterval(iv);
        if (isInput) btn.value = origText;
        else btn.innerHTML = origText;
        btn.disabled = false;
        delete btn.dataset.cmpLocking;
      } else {
        renderLeft();
      }
    }, 1000);
  }

  function initSubmitLocks() {
    document.addEventListener('submit', function (ev) {
      var form = ev.target;
      if (!form || form.tagName !== 'FORM') return;
      if (ev.defaultPrevented || form.dataset.noSubmitLock === '1') return;
      if (form.dataset.cmpSubmitLocked === '1') {
        ev.preventDefault();
        return;
      }
      form.dataset.cmpSubmitLocked = '1';
      var submitter = ev.submitter || null;
      // Preserve clicked submit button's name=value before disabling so Flask receives it!
      if (submitter && submitter.name) {
        form.querySelectorAll('input[data-cmp-submitter-mirror="1"]').forEach(function (el) { el.remove(); });
        var mirror = document.createElement('input');
        mirror.type = 'hidden';
        mirror.name = submitter.name;
        mirror.value = submitter.value || '';
        mirror.setAttribute('data-cmp-submitter-mirror', '1');
        form.appendChild(mirror);
      }
      var allBtns = Array.from(form.querySelectorAll('button[type="submit"], button:not([type]), input[type="submit"]'));
      var savedStates = allBtns.map(function (b) {
        return { el: b, wasDisabled: b.disabled, isInput: b.tagName === 'INPUT', orig: b.tagName === 'INPUT' ? b.value : b.innerHTML };
      });
      // Disable on microtask so browser completes form submission cleanly
      setTimeout(function () {
        var left = 5;
        savedStates.forEach(function (st) { st.el.disabled = true; });
        var updateLabel = function () {
          if (!submitter) return;
          var txt = (left > 0 ? ('⏳ Please wait ' + left + 's…') : '');
          if (!txt) return;
          if (submitter.tagName === 'INPUT') submitter.value = txt;
          else submitter.textContent = txt;
        };
        updateLabel();
        var iv = setInterval(function () {
          left -= 1;
          if (left <= 0) {
            clearInterval(iv);
            savedStates.forEach(function (st) {
              st.el.disabled = st.wasDisabled;
              if (st.isInput) st.el.value = st.orig;
              else st.el.innerHTML = st.orig;
            });
            form.querySelectorAll('input[data-cmp-submitter-mirror="1"]').forEach(function (el) { el.remove(); });
            delete form.dataset.cmpSubmitLocked;
          } else {
            updateLabel();
          }
        }, 1000);
      }, 0);
    });

    document.addEventListener('click', function (ev) {
      var lbtn = ev.target.closest('[data-lock-5s="1"]');
      if (lbtn && !lbtn.disabled) {
        setTimeout(function () { lockButton5s(lbtn); }, 0);
      }
    });
  }

  /* ---- 2. Toast Notifications ---- */
  function ensureToastStack() {
    var stack = document.getElementById('cmpToastStack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'cmpToastStack';
      stack.className = 'cmp-toast-stack as-no-print';
      document.body.appendChild(stack);
    }
    return stack;
  }

  function toast(message, type, durationMs) {
    if (!message) return;
    var stack = ensureToastStack();
    var el = document.createElement('div');
    el.className = 'cmp-toast' + (type ? ' is-' + type : '');
    el.setAttribute('role', 'status');
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(function () {
      el.style.opacity = '0';
      el.style.transform = 'translateY(8px)';
      el.style.transition = 'opacity 180ms ease, transform 180ms ease';
      setTimeout(function () { el.remove(); }, 200);
    }, durationMs || 3400);
  }

  /* ---- 3. Modals & Confirm Dialog (LIFO Stack + Focus Trap + Restore) ---- */
  var _activeModal = null;
  var _modalStack = [];
  var _modalPrevFocus = typeof WeakMap === 'function' ? new WeakMap() : null;
  var FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function getFocusableIn(el) {
    if (!el) return [];
    return Array.prototype.slice.call(el.querySelectorAll(FOCUSABLE_SEL)).filter(function (node) {
      return node.offsetParent !== null || node === document.activeElement;
    });
  }

  function openModal(id) {
    var el = typeof id === 'string' ? document.getElementById(id) : id;
    if (!el) return;
    if (_modalPrevFocus && document.activeElement && !_modalStack.includes(el)) {
      _modalPrevFocus.set(el, document.activeElement);
    }
    el.classList.add('is-open');
    el.setAttribute('aria-hidden', 'false');
    var idx = _modalStack.indexOf(el);
    if (idx !== -1) _modalStack.splice(idx, 1);
    _modalStack.push(el);
    _activeModal = el;
    var focusables = getFocusableIn(el);
    var first = focusables[0] || el.querySelector('button, [href], input, select, textarea');
    if (first) setTimeout(function () { try { first.focus(); } catch (e) {} }, 20);
  }

  function closeModal(id) {
    var el = id ? (typeof id === 'string' ? document.getElementById(id) : id) : (_modalStack.length ? _modalStack[_modalStack.length - 1] : _activeModal);
    if (!el) return;
    el.classList.remove('is-open');
    el.setAttribute('aria-hidden', 'true');
    var idx = _modalStack.indexOf(el);
    if (idx !== -1) _modalStack.splice(idx, 1);
    _activeModal = _modalStack.length ? _modalStack[_modalStack.length - 1] : null;
    if (_modalPrevFocus) {
      var prev = _modalPrevFocus.get(el);
      _modalPrevFocus.delete(el);
      if (prev && typeof prev.focus === 'function' && document.contains(prev)) {
        setTimeout(function () { try { prev.focus(); } catch (e) {} }, 10);
      }
    }
  }

  function confirmDialog(opts) {
    opts = typeof opts === 'string' ? { message: opts } : (opts || {});
    return new Promise(function (resolve) {
      var id = 'cmpDynamicConfirm';
      var old = document.getElementById(id);
      if (old) old.remove();
      var bd = document.createElement('div');
      bd.id = id;
      bd.className = 'cmp-modal-backdrop is-open as-no-print';
      var box = document.createElement('div');
      box.className = 'cmp-modal-box';
      box.style.maxWidth = '420px';
      box.setAttribute('role', 'alertdialog');
      box.setAttribute('aria-modal', 'true');
      var h = document.createElement('h3');
      h.style.margin = '0 0 8px';
      h.textContent = opts.title || 'Please confirm';
      var p = document.createElement('p');
      p.style.cssText = 'margin:0 0 18px;color:var(--text-secondary);font-size:0.9rem;';
      p.textContent = opts.message || 'Are you sure you want to proceed?';
      var row = document.createElement('div');
      row.style.cssText = 'display:flex;justify-content:flex-end;gap:10px;';
      var cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'cmp-btn cmp-btn-secondary';
      cancelBtn.textContent = opts.cancelLabel || 'Cancel';
      var okBtn = document.createElement('button');
      okBtn.type = 'button';
      okBtn.className = 'cmp-btn ' + (opts.danger ? 'cmp-btn-danger' : 'cmp-btn-primary');
      okBtn.textContent = opts.confirmLabel || 'Confirm';
      function onKey(ev) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          done(false);
        }
      }
      function done(val) {
        document.removeEventListener('keydown', onKey);
        bd.remove();
        resolve(val);
      }
      document.addEventListener('keydown', onKey);
      cancelBtn.addEventListener('click', function () { done(false); });
      okBtn.addEventListener('click', function () { done(true); });
      bd.addEventListener('click', function (ev) { if (ev.target === bd) done(false); });
      row.appendChild(cancelBtn);
      row.appendChild(okBtn);
      box.appendChild(h);
      box.appendChild(p);
      box.appendChild(row);
      bd.appendChild(box);
      document.body.appendChild(bd);
      okBtn.focus();
    });
  }

  /* ---- 4. Light / Dark & Color Theme Manager ---- */
  var THEME_KEY = 'cmp_theme_mode';
  function getStoredTheme() {
    try { return localStorage.getItem(THEME_KEY) || ''; } catch (e) { return ''; }
  }
  function _hexToRgbArr(hex) {
    var h = String(hex || '#5e35f2').trim().replace(/^#/, '');
    if (!/^[0-9a-fA-F]{6}$/.test(h)) h = '5e35f2';
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }
  function _shadeHex(hex, factor) {
    var rgb = _hexToRgbArr(hex);
    var out = rgb.map(function (c) {
      var v = factor >= 1.0 ? Math.round(c + (255 - c) * Math.min(1, factor - 1)) : Math.round(c * Math.max(0, factor));
      return Math.max(0, Math.min(255, v)).toString(16).padStart(2, '0');
    });
    return '#' + out.join('');
  }
  function _isValidHex(h) {
    return /^#[0-9a-fA-F]{6}$/.test(String(h || '').trim());
  }
  function applyPalettePreview(opts) {
    opts = opts || {};
    var html = document.documentElement;
    if (opts.preset) html.setAttribute('data-as-preset', opts.preset);
    if (opts.font) html.setAttribute('data-as-font', opts.font);
    if (opts.spacing) html.setAttribute('data-as-spacing', opts.spacing);
    if (opts.mode === 'dark' || opts.mode === 'light' || opts.mode === 'original') {
      applyTheme(opts.mode === 'original' ? 'light' : opts.mode, false);
    }
    var primary = _isValidHex(opts.primary) ? opts.primary : '#5e35f2';
    var secondary = _isValidHex(opts.secondary) ? opts.secondary : '#3ed598';
    var accent = _isValidHex(opts.accent) ? opts.accent : '#ff5c8d';
    var sidebar = _isValidHex(opts.sidebar) ? opts.sidebar : primary;
    var bg = _isValidHex(opts.bg) ? opts.bg : '#f4f6fc';
    var radius = opts.radius ? (String(opts.radius).replace(/[^0-9]/g, '') + 'px') : '';

    var prgb = _hexToRgbArr(primary).join(', ');
    var pHover = _shadeHex(primary, 0.84);
    var sbTo = _shadeHex(sidebar, 1.12);
    var sbAct = _shadeHex(sidebar, 0.74);

    var dPri = _shadeHex(primary, 1.28);
    var dRgb = _hexToRgbArr(dPri).join(', ');
    var dHov = _shadeHex(primary, 1.42);
    var dSbFrom = _shadeHex(sidebar, 0.56);
    var dSbTo = _shadeHex(sidebar, 0.36);

    var styleEl = document.getElementById('cmpDynamicThemeStyle');
    if (!styleEl) {
      styleEl = document.createElement('style');
      styleEl.id = 'cmpDynamicThemeStyle';
      document.head.appendChild(styleEl);
    }
    styleEl.textContent =
      ':root {' +
      '--primary:' + primary + ';--primary-hover:' + pHover + ';--primary-rgb:' + prgb + ';' +
      '--primary-soft:rgba(' + prgb + ',0.10);' +
      '--sidebar-from:' + sidebar + ';--sidebar-to:' + sbTo + ';--sidebar-active:' + sbAct + ';' +
      '--bg-canvas:' + bg + ';--mint:' + secondary + ';--pink:' + accent + ';' +
      (radius ? ('--radius-lg:' + radius + ';') : '') +
      '--border-subtle:rgba(' + prgb + ',0.11);--border-strong:rgba(' + prgb + ',0.24);' +
      '--shadow-focus:0 0 0 3px rgba(' + prgb + ',0.22);' +
      '--as-primary:' + primary + ';--as-primary-dark:' + pHover + ';--as-bg:' + bg + ';' +
      '--as-navy-top:' + sidebar + ';--as-navy-bot:' + sbTo + ';' +
      '}' +
      'html[data-theme="dark"],html[data-as-theme="dark"]{' +
      '--primary:' + dPri + ';--primary-hover:' + dHov + ';--primary-rgb:' + dRgb + ';' +
      '--primary-soft:rgba(' + dRgb + ',0.18);' +
      '--sidebar-from:' + dSbFrom + ';--sidebar-to:' + dSbTo + ';--sidebar-active:' + primary + ';' +
      '--bg-canvas:#0f1222;--border-subtle:rgba(180,188,216,0.14);--border-strong:rgba(180,188,216,0.28);' +
      '--shadow-focus:0 0 0 3px rgba(' + dRgb + ',0.32);' +
      '--as-primary:' + dPri + ';--as-primary-dark:' + dHov + ';--as-bg:#0f1222;' +
      '--as-navy-top:' + dSbFrom + ';--as-navy-bot:' + dSbTo + ';' +
      '}';
    var metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute('content', primary);
  }

  function applyTheme(mode, persistServer) {
    var html = document.documentElement;
    var resolved = mode;
    if (mode === 'original') resolved = 'light';
    if (mode === 'auto' || !mode) {
      resolved = (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
    }
    html.setAttribute('data-theme', resolved);
    html.setAttribute('data-as-theme', resolved);
    var toggleBtn = document.getElementById('cmpThemeToggleBtn');
    if (toggleBtn) {
      toggleBtn.textContent = resolved === 'dark' ? '☀️' : '🌙';
      toggleBtn.setAttribute('title', resolved === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
      toggleBtn.setAttribute('aria-pressed', resolved === 'dark' ? 'true' : 'false');
    }
    if (html.getAttribute('data-allow-user-theme') !== '0') {
      try { localStorage.setItem(THEME_KEY, resolved); } catch (e) {}
    }
    if (persistServer && document.body && document.body.dataset.isLoggedIn === '1' && html.getAttribute('data-allow-user-theme') === '1') {
      fetch('/api/appearance/preference', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ theme_mode: resolved })
      }).catch(function () {});
    }
  }

  function toggleTheme() {
    var cur = document.documentElement.getAttribute('data-theme') || 'light';
    applyTheme(cur === 'dark' ? 'light' : 'dark', true);
  }

  function initTheme() {
    var html = document.documentElement;
    var serverMode = (html.getAttribute('data-as-theme') || '').toLowerCase();
    var allowUser = html.getAttribute('data-allow-user-theme') !== '0';
    var isLoggedIn = document.body && document.body.dataset.isLoggedIn === '1';
    var stored = getStoredTheme();
    if (!allowUser || isLoggedIn) {
      // Server-side effective appearance already merges institute defaults + user DB preference
      applyTheme(serverMode === 'dark' ? 'dark' : 'light', false);
    } else if (stored === 'dark' || stored === 'light') {
      applyTheme(stored, false);
    } else if (serverMode === 'dark' || serverMode === 'light') {
      applyTheme(serverMode, false);
    } else {
      applyTheme('light', false);
    }
  }

  function initUserThemePicker() {
    var modal = document.getElementById('cmpUserThemeModal');
    if (!modal || modal.dataset.utBound === '1') return;
    modal.dataset.utBound = '1';

    var modeBtns = Array.from(modal.querySelectorAll('[data-ut-mode]'));
    var presetBtns = Array.from(modal.querySelectorAll('[data-ut-preset]'));
    var customPri = document.getElementById('cmpUtCustomPrimary');
    var customSb = document.getElementById('cmpUtCustomSidebar');
    var spacingSel = document.getElementById('cmpUtSpacing');
    var saveBtn = document.getElementById('cmpUtSaveBtn');
    var resetBtn = document.getElementById('cmpUtResetBtn');

    var draft = {
      theme_mode: 'inherit',
      theme_preset: 'inherit',
      custom_primary: '',
      custom_sidebar: '',
      spacing_mode: 'inherit',
      _secondary: '#3ed598',
      _accent: '#ff5c8d',
      _bg: '#f4f6fc'
    };

    function syncUI() {
      modeBtns.forEach(function (b) {
        var active = b.getAttribute('data-ut-mode') === draft.theme_mode;
        b.classList.toggle('cmp-btn-primary', active);
        b.classList.toggle('cmp-btn-secondary', !active);
      });
      presetBtns.forEach(function (b) {
        b.classList.toggle('is-selected', b.getAttribute('data-ut-preset') === draft.theme_preset);
      });
      if (spacingSel) spacingSel.value = draft.spacing_mode || 'inherit';
    }

    function previewDraft() {
      applyPalettePreview({
        mode: draft.theme_mode === 'inherit' ? undefined : draft.theme_mode,
        preset: draft.theme_preset === 'inherit' ? undefined : draft.theme_preset,
        primary: (customPri && customPri.value) || draft.custom_primary,
        sidebar: (customSb && customSb.value) || draft.custom_sidebar || (customPri && customPri.value),
        secondary: draft._secondary,
        accent: draft._accent,
        bg: draft._bg,
        spacing: draft.spacing_mode === 'inherit' ? undefined : draft.spacing_mode
      });
    }

    function loadCurrentPreference() {
      fetch('/api/appearance/preference', { credentials: 'same-origin' })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data || !data.ok) return;
          var pref = data.preference || {};
          var eff = data.effective || {};
          draft.theme_mode = pref.theme_mode || 'inherit';
          draft.theme_preset = pref.theme_preset || 'inherit';
          draft.custom_primary = pref.custom_primary || '';
          draft.custom_sidebar = pref.custom_sidebar || '';
          draft.spacing_mode = pref.spacing_mode || 'inherit';
          draft._secondary = eff.theme_secondary || '#3ed598';
          draft._accent = eff.theme_accent || '#ff5c8d';
          draft._bg = eff.theme_bg || '#f4f6fc';
          if (customPri && _isValidHex(eff.theme_primary)) customPri.value = eff.theme_primary;
          if (customSb && _isValidHex(eff.theme_sidebar)) customSb.value = eff.theme_sidebar;
          syncUI();
        })
        .catch(function () {});
    }

    document.addEventListener('click', function (ev) {
      var opener = ev.target.closest('[data-open-modal="cmpUserThemeModal"]');
      if (opener) loadCurrentPreference();
    });

    modeBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        draft.theme_mode = btn.getAttribute('data-ut-mode') || 'inherit';
        syncUI();
        if (draft.theme_mode === 'light' || draft.theme_mode === 'dark') {
          applyTheme(draft.theme_mode, false);
        }
      });
    });

    presetBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        draft.theme_preset = btn.getAttribute('data-ut-preset') || 'indigo';
        draft.custom_primary = '';
        draft.custom_sidebar = '';
        draft._secondary = btn.getAttribute('data-ut-secondary') || '#3ed598';
        draft._accent = btn.getAttribute('data-ut-accent') || '#ff5c8d';
        draft._bg = btn.getAttribute('data-ut-bg') || '#f4f6fc';
        if (customPri) customPri.value = btn.getAttribute('data-ut-primary') || '#5e35f2';
        if (customSb) customSb.value = btn.getAttribute('data-ut-sidebar') || '#5e35f2';
        syncUI();
        previewDraft();
      });
    });

    if (customPri) {
      customPri.addEventListener('input', function () {
        draft.custom_primary = customPri.value;
        if (!draft.custom_sidebar && customSb) {
          customSb.value = customPri.value;
          draft.custom_sidebar = customPri.value;
        }
        previewDraft();
      });
    }
    if (customSb) {
      customSb.addEventListener('input', function () {
        draft.custom_sidebar = customSb.value;
        previewDraft();
      });
    }
    if (spacingSel) {
      spacingSel.addEventListener('change', function () {
        draft.spacing_mode = spacingSel.value;
        previewDraft();
      });
    }

    if (saveBtn) {
      saveBtn.addEventListener('click', function () {
        saveBtn.disabled = true;
        fetch('/api/appearance/preference', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            theme_mode: draft.theme_mode,
            theme_preset: draft.theme_preset,
            custom_primary: draft.custom_primary,
            custom_sidebar: draft.custom_sidebar,
            spacing_mode: draft.spacing_mode
          })
        })
          .then(function (r) { return r.json(); })
          .then(function (data) {
            if (!data || !data.ok) {
              toast((data && data.error) || 'Could not save theme preference.', 'danger');
              return;
            }
            var eff = data.effective || {};
            applyPalettePreview({
              mode: eff.theme_mode,
              preset: eff.theme_preset,
              primary: eff.theme_primary,
              secondary: eff.theme_secondary,
              accent: eff.theme_accent,
              sidebar: eff.theme_sidebar,
              bg: eff.theme_bg,
              radius: eff.theme_radius,
              spacing: eff.theme_spacing
            });
            toast('Personal color theme saved!', 'success');
            closeModal('cmpUserThemeModal');
          })
          .catch(function () { toast('Network error while saving theme.', 'danger'); })
          .finally(function () { saveBtn.disabled = false; });
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener('click', function () {
        resetBtn.disabled = true;
        fetch('/api/appearance/preference', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ reset: true })
        })
          .then(function (r) { return r.json(); })
          .then(function (data) {
            if (!data || !data.ok) {
              toast((data && data.error) || 'Could not reset theme.', 'danger');
              return;
            }
            try { localStorage.removeItem(THEME_KEY); } catch (e) {}
            var eff = data.effective || {};
            draft.theme_mode = 'inherit';
            draft.theme_preset = 'inherit';
            draft.custom_primary = '';
            draft.custom_sidebar = '';
            draft.spacing_mode = 'inherit';
            if (customPri && _isValidHex(eff.theme_primary)) customPri.value = eff.theme_primary;
            if (customSb && _isValidHex(eff.theme_sidebar)) customSb.value = eff.theme_sidebar;
            syncUI();
            applyPalettePreview({
              mode: eff.theme_mode,
              preset: eff.theme_preset,
              primary: eff.theme_primary,
              secondary: eff.theme_secondary,
              accent: eff.theme_accent,
              sidebar: eff.theme_sidebar,
              bg: eff.theme_bg,
              radius: eff.theme_radius,
              spacing: eff.theme_spacing
            });
            toast('Restored institute default theme.', 'success');
            closeModal('cmpUserThemeModal');
          })
          .catch(function () { toast('Network error while resetting theme.', 'danger'); })
          .finally(function () { resetBtn.disabled = false; });
      });
    }
  }

  /* ---- 5. Accessibility Helpers ---- */
  function setTextScale(scale) {
    document.documentElement.setAttribute('data-a11y-scale', scale === 'large' ? 'large' : 'normal');
    try { localStorage.setItem('as_text_scale', scale); } catch (e) {}
  }

  function toggleContrast() {
    var html = document.documentElement;
    var next = html.getAttribute('data-a11y-contrast') === 'high' ? 'normal' : 'high';
    html.setAttribute('data-a11y-contrast', next);
    try { localStorage.setItem('as_contrast', next); } catch (e) {}
  }

  /* ---- 6. Password Eye Toggle ---- */
  function togglePassword(inputId, btnEl) {
    var inp = document.getElementById(inputId);
    if (!inp) return;
    var show = inp.type === 'password';
    inp.type = show ? 'text' : 'password';
    if (btnEl) btnEl.textContent = show ? '🙈' : '👁️';
  }

  /* ---- 7. Per-Tab Identity, 2-Min Takeover Cooldown & 10-Min Session Heartbeat ---- */
  function getOrCreateTabId() {
    var tid = '';
    try {
      tid = sessionStorage.getItem('cmp_tab_id') || '';
      if (!tid) {
        if (window.crypto && typeof window.crypto.randomUUID === 'function') {
          tid = window.crypto.randomUUID().replace(/-/g, '').slice(0, 24);
        } else {
          tid = 't' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
        }
        sessionStorage.setItem('cmp_tab_id', tid);
      }
    } catch (e) {
      tid = 't' + Date.now().toString(36);
    }
    return tid;
  }

  function initClientTabId() {
    var tid = getOrCreateTabId();
    document.querySelectorAll('input.as-client-tab-id').forEach(function (inp) {
      if (!inp.value) inp.value = tid;
    });
  }

  function initTakeoverCountdown() {
    var box = document.querySelector('[data-takeover-countdown]');
    if (!box) return;
    var rem = parseInt(box.getAttribute('data-takeover-countdown') || '0', 10);
    var timerEl = box.querySelector('[data-takeover-timer]');
    var statusEl = box.querySelector('[data-takeover-status]');
    var confirmBtn = document.getElementById('asTakeoverConfirmBtn');

    function fmt(sec) {
      var m = String(Math.floor(sec / 60)).padStart(2, '0');
      var s = String(sec % 60).padStart(2, '0');
      return m + ':' + s;
    }

    function render() {
      if (timerEl) timerEl.textContent = fmt(rem);
      if (rem > 0) {
        if (confirmBtn) {
          confirmBtn.disabled = true;
          confirmBtn.textContent = '⏳ Wait ' + fmt(rem) + ' to Sign In';
        }
      } else {
        box.classList.remove('as-alert-warning');
        box.classList.add('as-alert-success');
        if (statusEl) statusEl.textContent = '✅ Cooldown complete — you can sign in now:';
        if (confirmBtn) {
          confirmBtn.disabled = false;
          confirmBtn.textContent = '✅ Confirm & Sign In Here';
        }
      }
    }

    render();
    if (rem <= 0) return;
    var iv = setInterval(function () {
      rem = Math.max(0, rem - 1);
      render();
      if (rem <= 0) clearInterval(iv);
    }, 1000);
  }

  var _savePageStateFn = null;

  function initClockAndSession() {
    var body = document.body;
    if (!body) return;
    var timeEl = document.getElementById('asLiveClockTime');
    if (timeEl) {
      var parts = (timeEl.textContent || '').trim().split(':');
      if (parts.length >= 2) {
        var secsNow = (parseInt(parts[0], 10) || 0) * 3600 + (parseInt(parts[1], 10) || 0) * 60 + (parseInt(parts[2], 10) || 0);
        setInterval(function () {
          secsNow = (secsNow + 1) % 86400;
          var hh = String(Math.floor(secsNow / 3600)).padStart(2, '0');
          var mm = String(Math.floor((secsNow % 3600) / 60)).padStart(2, '0');
          var ss = String(secsNow % 60).padStart(2, '0');
          timeEl.textContent = hh + ':' + mm + ':' + ss;
        }, 1000);
      }
    }

    if (body.dataset.isLoggedIn !== '1') return;
    var timeoutSec = parseInt(body.dataset.timeoutSec || '600', 10) || 600;
    var remaining = parseInt(body.dataset.remainingSec || String(timeoutSec), 10);
    if (isNaN(remaining) || remaining <= 0) remaining = timeoutSec;
    var activeRole = (body.dataset.activeRole || '').trim();
    var pill = document.getElementById('asSessionPill');
    var cdEl = document.getElementById('asSessionCountdown');
    var hbUrl = body.dataset.heartbeatUrl || '/api/session/heartbeat';
    var logoutUrl = body.dataset.logoutUrl || '/logout?reason=timeout';
    var lastActivity = Date.now();
    var lastBeat = Date.now();
    var warnedAt60 = false;
    var loggingOut = false;

    function markActive() {
      lastActivity = Date.now();
      if (remaining < timeoutSec) warnedAt60 = false;
    }
    ['click', 'keydown', 'input', 'change', 'touchstart', 'scroll'].forEach(function (ev) {
      document.addEventListener(ev, markActive, { passive: true });
    });

    function buildTimeoutRedirect() {
      var curPath = (window.location.pathname || '/') + (window.location.search || '');
      var sep = logoutUrl.indexOf('?') === -1 ? '?' : '&';
      return logoutUrl + sep + 'next=' + encodeURIComponent(curPath);
    }

    function triggerSafeAutoLogout(redirectOverride) {
      if (loggingOut) return;
      loggingOut = true;
      try {
        document.dispatchEvent(new CustomEvent('cmp:before-auto-logout'));
      } catch (e) {}
      // Blur focused input so attendance/inline blur auto-savers flush immediately
      try {
        var ae = document.activeElement;
        if (ae && typeof ae.blur === 'function' && /^(INPUT|TEXTAREA|SELECT)$/i.test(ae.tagName)) {
          ae.blur();
        }
      } catch (e) {}
      var target = redirectOverride || buildTimeoutRedirect();
      var savePromise = (typeof _savePageStateFn === 'function')
        ? _savePageStateFn({ autoLogout: true, keepalive: true })
        : Promise.resolve();
      Promise.race([
        savePromise,
        new Promise(function (resolve) { setTimeout(resolve, 650); })
      ]).finally(function () {
        window.location.href = target;
      });
    }

    function sendHeartbeat() {
      if (loggingOut) return;
      lastBeat = Date.now();
      var isActive = (Date.now() - lastActivity) < 55000;
      var headers = { 'Content-Type': 'application/json' };
      var csrf = getCsrfToken();
      if (csrf) headers['X-CSRFToken'] = csrf;
      fetch(hbUrl, {
        method: 'POST',
        headers: headers,
        credentials: 'same-origin',
        body: JSON.stringify({ active: isActive, role: activeRole })
      })
        .then(function (r) {
          if (r.status === 401) {
            return r.json().catch(function () { return {}; }).then(function (d) {
              var loginTarget = activeRole === 'developer'
                ? '/developer/login'
                : ('/login' + (activeRole ? ('?role=' + encodeURIComponent(activeRole)) : ''));
              triggerSafeAutoLogout(d && d.kicked_out ? loginTarget : buildTimeoutRedirect());
              return null;
            });
          }
          return r.ok ? r.json() : null;
        })
        .then(function (d) {
          if (!d) return;
          if (typeof d.remaining_seconds === 'number') {
            remaining = Math.max(0, Math.floor(d.remaining_seconds));
          } else if (typeof d.remaining_sec === 'number') {
            remaining = Math.max(0, Math.floor(d.remaining_sec));
          } else if (d.ok && isActive) {
            remaining = timeoutSec;
          }
        })
        .catch(function () {});
    }

    setInterval(function () {
      if (loggingOut) return;
      remaining = Math.max(0, remaining - 1);
      if (cdEl) {
        var m = String(Math.floor(remaining / 60)).padStart(2, '0');
        var s = String(remaining % 60).padStart(2, '0');
        cdEl.textContent = m + ':' + s;
      }
      if (pill) {
        pill.classList.toggle('is-warn', remaining <= 120);
      }
      if (remaining === 60 && !warnedAt60) {
        warnedAt60 = true;
        if (typeof _savePageStateFn === 'function') {
          _savePageStateFn({ autoLogout: true, keepalive: false });
        }
        toast('⏳ 1 minute until auto-logout. Your page & unsaved edits have been backed up.', 'warning');
      }
      if (Date.now() - lastBeat >= 60000) {
        sendHeartbeat();
      }
      if (remaining <= 1) {
        triggerSafeAutoLogout();
      }
    }, 1000);
  }

  /* ---- 8. Global UI Delegation (CSP-Safe Declarative Actions, Dropdowns, Tabs, Modals, Confirms) ---- */
  function initDelegation() {
    // Capture-phase image error handling (replaces inline onerror="...")
    document.addEventListener('error', function (ev) {
      var tgt = ev.target;
      if (!tgt || tgt.tagName !== 'IMG') return;
      if (tgt.hasAttribute('data-remove-on-error')) {
        tgt.remove();
      } else if (tgt.hasAttribute('data-hide-on-error')) {
        tgt.style.display = 'none';
      }
    }, true);

    document.addEventListener('click', function (ev) {
      // Declarative password visibility toggle
      var pwBtn = ev.target.closest('[data-toggle-pw]');
      if (pwBtn) {
        ev.preventDefault();
        togglePassword(pwBtn.getAttribute('data-toggle-pw'), pwBtn);
        return;
      }

      // Declarative copy text / copy element target
      var copyTargetBtn = ev.target.closest('[data-copy-target]');
      if (copyTargetBtn) {
        ev.preventDefault();
        var srcEl = document.getElementById(copyTargetBtn.getAttribute('data-copy-target'));
        var val = srcEl ? (typeof srcEl.value === 'string' ? srcEl.value : (srcEl.textContent || '')) : '';
        copyText(val, copyTargetBtn);
        return;
      }
      var copyBtn = ev.target.closest('[data-copy-text]');
      if (copyBtn) {
        ev.preventDefault();
        copyText(copyBtn.getAttribute('data-copy-text') || '', copyBtn);
        return;
      }

      // Declarative WhatsApp sharing
      var waBtn = ev.target.closest('[data-wa-share]');
      if (waBtn) {
        ev.preventDefault();
        var rawWa = waBtn.getAttribute('data-wa-share') || '';
        if (rawWa && rawWa.trim().charAt(0) === '{') {
          try {
            shareWhatsApp(JSON.parse(rawWa));
            return;
          } catch (e) {}
        }
        if (waBtn.hasAttribute('data-wa-text') || waBtn.hasAttribute('data-wa-pdf-url') || waBtn.hasAttribute('data-wa-pdf') || waBtn.hasAttribute('data-wa-phone')) {
          shareWhatsApp({
            text: waBtn.getAttribute('data-wa-text') || '',
            phone: waBtn.getAttribute('data-wa-phone') || '',
            gender: waBtn.getAttribute('data-wa-gender') || '',
            pdfUrl: waBtn.getAttribute('data-wa-pdf-url') || waBtn.getAttribute('data-wa-pdf') || '',
            pdfFilename: waBtn.getAttribute('data-wa-pdf-filename') || waBtn.getAttribute('data-wa-filename') || undefined,
            title: waBtn.getAttribute('data-wa-title') || undefined,
            preferFileShare: waBtn.getAttribute('data-wa-prefer-file') === '1'
          });
        } else if (rawWa && rawWa !== '1') {
          shareWhatsApp(rawWa);
        }
        return;
      }

      // Declarative window/navigation helpers
      if (ev.target.closest('[data-print-page]')) { ev.preventDefault(); window.print(); return; }
      if (ev.target.closest('[data-reload-page]')) { ev.preventDefault(); window.location.reload(); return; }
      if (ev.target.closest('[data-history-back]')) { ev.preventDefault(); window.history.back(); return; }
      if (ev.target.closest('[data-window-close]')) { ev.preventDefault(); window.close(); return; }

      // Declarative input value setter
      var setBtn = ev.target.closest('[data-set-value-target][data-set-value]');
      if (setBtn) {
        ev.preventDefault();
        var dstEl = document.getElementById(setBtn.getAttribute('data-set-value-target'));
        if (dstEl) {
          dstEl.value = setBtn.getAttribute('data-set-value') || '';
          dstEl.dispatchEvent(new Event('input', { bubbles: true }));
          dstEl.dispatchEvent(new Event('change', { bubbles: true }));
          try { dstEl.focus(); } catch (e) {}
        }
        return;
      }

      // Declarative display toggle
      var togBtn = ev.target.closest('[data-toggle-display]');
      if (togBtn) {
        ev.preventDefault();
        var tEl = document.getElementById(togBtn.getAttribute('data-toggle-display'));
        if (tEl) {
          var mode = togBtn.getAttribute('data-toggle-display-mode') || '';
          tEl.style.display = (tEl.style.display === 'none') ? mode : 'none';
        }
        return;
      }

      // Dropdown toggle
      var ddBtn = ev.target.closest('[data-dropdown-toggle]');
      if (ddBtn) {
        ev.preventDefault();
        var wrap = ddBtn.closest('.cmp-dropdown');
        document.querySelectorAll('.cmp-dropdown.is-open').forEach(function (el) {
          if (el !== wrap) el.classList.remove('is-open');
        });
        if (wrap) wrap.classList.toggle('is-open');
        return;
      }
      if (!ev.target.closest('.cmp-dropdown')) {
        document.querySelectorAll('.cmp-dropdown.is-open').forEach(function (el) {
          el.classList.remove('is-open');
        });
      }

      // Accordion toggle
      var accBtn = ev.target.closest('.cmp-accordion-btn');
      if (accBtn) {
        var item = accBtn.closest('.cmp-accordion-item');
        if (item) item.classList.toggle('is-open');
        return;
      }

      // Tabs
      var tabBtn = ev.target.closest('[data-tab-target]');
      if (tabBtn) {
        var group = tabBtn.closest('[data-tab-group]') || document;
        var targetId = tabBtn.getAttribute('data-tab-target');
        group.querySelectorAll('[data-tab-target]').forEach(function (b) { b.classList.remove('is-active'); });
        tabBtn.classList.add('is-active');
        group.querySelectorAll('[data-tab-panel]').forEach(function (p) {
          p.style.display = p.id === targetId ? '' : 'none';
        });
        return;
      }

      // Modal open/close triggers
      var mo = ev.target.closest('[data-open-modal]');
      if (mo) { ev.preventDefault(); openModal(mo.getAttribute('data-open-modal')); return; }
      var mc = ev.target.closest('[data-close-modal]');
      if (mc) { ev.preventDefault(); closeModal(mc.getAttribute('data-close-modal')); return; }
      if (ev.target.classList && (ev.target.classList.contains('cmp-modal-backdrop') || ev.target.classList.contains('as-modal-backdrop'))) {
        if (ev.target.id && ev.target.id !== 'cmpDynamicConfirm') closeModal(ev.target.id);
      }

      // Theme toggle button
      if (ev.target.closest('#cmpThemeToggleBtn')) {
        toggleTheme();
        return;
      }

      // Declarative confirm buttons/links
      var cEl = ev.target.closest('[data-confirm]');
      if (cEl && !cEl.dataset.confirmed) {
        if (cEl.tagName === 'BUTTON' && cEl.type === 'submit') {
          ev.preventDefault();
          confirmDialog({ message: cEl.getAttribute('data-confirm'), danger: cEl.classList.contains('cmp-btn-danger') || cEl.classList.contains('as-btn-danger') })
            .then(function (ok) {
              if (ok) {
                cEl.dataset.confirmed = '1';
                cEl.click();
                delete cEl.dataset.confirmed;
              }
            });
        } else if (cEl.tagName === 'A' && cEl.href) {
          ev.preventDefault();
          var targetHref = cEl.href;
          confirmDialog({ message: cEl.getAttribute('data-confirm'), danger: cEl.classList.contains('cmp-btn-danger') || cEl.classList.contains('as-btn-danger') })
            .then(function (ok) {
              if (ok) {
                window.location.href = targetHref;
              }
            });
        }
      }
    });

    // Declarative form auto-submit
    document.addEventListener('change', function (ev) {
      var autoEl = ev.target.closest('select[data-autosubmit="1"], input[data-autosubmit="1"]');
      if (autoEl && autoEl.form) {
        if (typeof autoEl.form.requestSubmit === 'function') autoEl.form.requestSubmit();
        else autoEl.form.submit();
      }
    });

    // Declarative confirm dialog on form submit
    document.addEventListener('submit', function (ev) {
      var form = ev.target;
      if (!form || form.tagName !== 'FORM' || !form.hasAttribute('data-confirm-submit')) return;
      if (form.dataset.confirmed === '1') {
        delete form.dataset.confirmed;
        return;
      }
      ev.preventDefault();
      confirmDialog({
        message: form.getAttribute('data-confirm-submit') || 'Are you sure you want to proceed?',
        danger: form.hasAttribute('data-confirm-danger')
      }).then(function (ok) {
        if (ok) {
          form.dataset.confirmed = '1';
          if (typeof form.requestSubmit === 'function') form.requestSubmit();
          else form.submit();
        }
      });
    });

    document.addEventListener('keydown', function (ev) {
      var topModal = _modalStack.length ? _modalStack[_modalStack.length - 1] : _activeModal;
      if (!topModal) return;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        closeModal(topModal);
        return;
      }
      if (ev.key === 'Tab') {
        var focusables = getFocusableIn(topModal);
        if (!focusables.length) return;
        var first = focusables[0];
        var last = focusables[focusables.length - 1];
        if (ev.shiftKey) {
          if (document.activeElement === first || !topModal.contains(document.activeElement)) {
            ev.preventDefault();
            last.focus();
          }
        } else {
          if (document.activeElement === last || !topModal.contains(document.activeElement)) {
            ev.preventDefault();
            first.focus();
          }
        }
      }
    });

    // Inject CSRF hidden field on every POST form missing one
    document.querySelectorAll('form').forEach(function (f) {
      var m = (f.getAttribute('method') || 'GET').toUpperCase();
      if (m === 'POST' && !f.querySelector('input[name="csrf_token"], input[name="_csrf_token"]')) {
        var tok = getCsrfToken();
        if (tok) {
          var inp = document.createElement('input');
          inp.type = 'hidden';
          inp.name = 'csrf_token';
          inp.value = tok;
          f.appendChild(inp);
        }
      }
    });

    // Auto-preview file uploads with data-preview-target
    document.querySelectorAll('input[type="file"][data-preview-target]').forEach(function (inp) {
      inp.addEventListener('change', function () {
        var target = document.getElementById(inp.getAttribute('data-preview-target'));
        var file = inp.files && inp.files[0];
        if (!target || !file || !file.type.startsWith('image/')) return;
        var reader = new FileReader();
        reader.onload = function (e) { target.src = e.target.result; target.style.display = 'block'; };
        reader.readAsDataURL(file);
      });
    });

    function _savePerPagePref(val) {
      var n = parseInt(val, 10);
      if (isNaN(n)) return 15;
      n = Math.max(5, Math.min(500, n));
      try { localStorage.setItem('cmp_per_page', String(n)); } catch (e) {}
      try {
        var sec = window.location.protocol === 'https:' ? '; Secure' : '';
        document.cookie = 'cmp_per_page=' + encodeURIComponent(String(n)) + '; path=/; max-age=31536000; SameSite=Lax' + sec;
      } catch (e) {}
      return n;
    }

    function _applyServerPerPage(ctrl, rawVal) {
      var sel = ctrl ? ctrl.querySelector('select.as-pg-size-select') : null;
      if (!sel) return;
      var n = _savePerPagePref(rawVal);
      var pageParam = sel.getAttribute('data-page-param') || 'page';
      var ppParam = sel.getAttribute('data-per-page-param') || 'per_page';
      var url = new URL(window.location.href);
      url.searchParams.set(ppParam, String(n));
      url.searchParams.set(pageParam, '1');
      window.location.href = url.toString();
    }

    // Global server-side pagination rows-per-page dropdown (presets + Custom 5..500, persisted)
    document.addEventListener('change', function (ev) {
      var pgSel = ev.target.closest('select.as-pg-size-select');
      if (!pgSel) return;
      var ctrl = pgSel.closest('.as-pg-size-ctrl');
      var customWrap = ctrl ? ctrl.querySelector('.as-pg-custom-wrap') : null;
      var customInp = ctrl ? ctrl.querySelector('.as-pg-custom-input') : null;
      if (pgSel.value === '__custom__') {
        if (customWrap) {
          customWrap.style.display = 'inline-flex';
          if (customInp) { customInp.focus(); customInp.select(); }
        }
        return;
      }
      if (customWrap) customWrap.style.display = 'none';
      _applyServerPerPage(ctrl, pgSel.value);
    });

    document.addEventListener('click', function (ev) {
      var btn = ev.target.closest('.as-pg-custom-apply');
      if (!btn) return;
      var ctrl = btn.closest('.as-pg-size-ctrl');
      var inp = ctrl ? ctrl.querySelector('.as-pg-custom-input') : null;
      if (inp) _applyServerPerPage(ctrl, inp.value);
    });

    document.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      var inp = ev.target.closest('.as-pg-custom-input');
      if (!inp) return;
      ev.preventDefault();
      _applyServerPerPage(inp.closest('.as-pg-size-ctrl'), inp.value);
    });

    // Auto-format 5-to-6-digit YYNNN/YYNNNN admission number fields
    document.querySelectorAll('input[data-adm5="1"]').forEach(function (inp) {
      inp.addEventListener('input', function () {
        inp.value = inp.value.replace(/\D/g, '').slice(0, 6);
      });
    });
  }

  function shareWhatsApp(optsOrText, maybeUrl) {
    var opts = {};
    if (typeof optsOrText === 'string') {
      var joined = optsOrText.trim();
      if (maybeUrl) joined = joined ? (joined + '\n' + String(maybeUrl).trim()) : String(maybeUrl).trim();
      opts = { text: joined, phone: '' };
    } else {
      opts = optsOrText || {};
    }
    var text = String(opts.text || '').trim();
    var pdfUrl = String(opts.pdfUrl || '').trim();
    var pdfFilename = String(opts.pdfFilename || 'fee_receipt.pdf').trim();
    var shareTitle = String(opts.title || 'Official Fee Receipt').trim();
    var preferFileShare = !!opts.preferFileShare;

    // Ensure WhatsApp text always carries the direct PDF link when available
    if (pdfUrl && text.indexOf(pdfUrl) === -1) {
      text = text ? (text + '\n📄 Download PDF Receipt: ' + pdfUrl) : ('📄 Download PDF Receipt: ' + pdfUrl);
    }

    var g = String(opts.gender || '').trim().toLowerCase();
    var isFemale = (g === 'female' || g === 'f' || g === 'girl' || g === 'woman');
    var rawStr = String(opts.phone || '');
    var rawPhone = (isFemale || rawStr.indexOf('*') !== -1) ? '' : rawStr.replace(/\D/g, '');
    if (rawPhone.length === 11 && rawPhone.startsWith('0')) rawPhone = rawPhone.slice(1);
    if (rawPhone.length === 10) rawPhone = '91' + rawPhone;

    function openWaLink() {
      var base = rawPhone.length >= 11 ? ('https://wa.me/' + rawPhone) : 'https://wa.me/';
      var url = base + (text ? ('?text=' + encodeURIComponent(text)) : '');
      var win = window.open(url, '_blank', 'noopener,noreferrer');
      if (!win) window.location.href = url;
      return url;
    }

    // Native PDF File + Text sharing (WhatsApp on Mobile / Web Share Level 2)
    var canNativeFiles = !!(pdfUrl && navigator.share && typeof navigator.canShare === 'function' && (preferFileShare || !rawPhone));
    if (canNativeFiles) {
      fetch(pdfUrl, { credentials: 'same-origin' })
        .then(function (r) {
          if (!r.ok) throw new Error('PDF fetch failed');
          return r.blob();
        })
        .then(function (blob) {
          var file = new File([blob], pdfFilename, { type: 'application/pdf' });
          if (navigator.canShare({ files: [file] })) {
            return navigator.share({ title: shareTitle, text: text, files: [file] });
          }
          openWaLink();
        })
        .catch(function (err) {
          if (err && err.name === 'AbortError') return;
          openWaLink();
        });
      return pdfUrl;
    }

    return openWaLink();
  }

  /* ---- 9. Service Worker Registration ---- */
  function registerSW() {
    if ('serviceWorker' in navigator && window.location.protocol === 'https:') {
      navigator.serviceWorker.register('/sw.js').catch(function () {});
    }
  }

  /* ---- Boot ---- */
  initTheme();
  document.addEventListener('DOMContentLoaded', function () {
    initTheme();
    try {
      var sc = localStorage.getItem('as_text_scale');
      if (sc === 'large') setTextScale('large');
      var ct = localStorage.getItem('as_contrast');
      if (ct === 'high') document.documentElement.setAttribute('data-a11y-contrast', 'high');
    } catch (e) {}
    initClientTabId();
    initTakeoverCountdown();
    initDelegation();
    initUserThemePicker();
    initSubjectPickers();
    initLockoutCountdowns();
    initSubmitLocks();
    // Universal page, form, marks-sheet & attendance draft persistence (strips sensitive fields)
    initFormAutosave();
    initClockAndSession();
    initCmdPalette();
    registerSW();
  });

  function initFormAutosave() {
    var SENSITIVE_RE = /(pass(word|wd)?|otp|mfa|totp|csrf|secret|token|pin|cvv|auth_code|recovery|master_key)/i;
    var SKIP_TYPES = { password: 1, hidden: 1, file: 1, submit: 1, button: 1, reset: 1, image: 1 };

    // 1. Legacy guest/explicit form[data-autosave-key] support when not logged in
    var body = document.body;
    if (!body || body.dataset.isLoggedIn !== '1') {
      document.querySelectorAll('form[data-autosave-key]').forEach(function (form) {
        var key = 'cmp_draft_' + (form.getAttribute('data-autosave-key') || '').trim();
        if (!key || key === 'cmp_draft_') return;
        function saveDraft() {
          try {
            var data = {};
            form.querySelectorAll('input, select, textarea').forEach(function (el) {
              if (!el.name || SENSITIVE_RE.test(el.name)) return;
              var t = (el.type || '').toLowerCase();
              if (SKIP_TYPES[t]) return;
              if (t === 'checkbox' || t === 'radio') {
                if (el.checked) data[el.name] = el.value;
              } else {
                data[el.name] = el.value;
              }
            });
            localStorage.setItem(key, JSON.stringify(data));
          } catch (e) {}
        }
        try {
          var raw = localStorage.getItem(key);
          if (raw) {
            var saved = JSON.parse(raw);
            if (saved && typeof saved === 'object') {
              Object.keys(saved).forEach(function (name) {
                if (SENSITIVE_RE.test(name)) return;
                var el = form.querySelector('[name="' + name.replace(/"/g, '') + '"]');
                if (!el || SKIP_TYPES[(el.type || '').toLowerCase()]) return;
                if (!el.value) el.value = saved[name];
              });
            }
          }
        } catch (e) {}
        form.addEventListener('input', saveDraft);
        form.addEventListener('change', saveDraft);
        form.addEventListener('submit', function () {
          try { localStorage.removeItem(key); } catch (e) {}
        });
      });
      return;
    }

    // 2. Universal Authenticated Page, Form, Marks Sheet & Attendance State Persistence
    var activeRole = (body.dataset.activeRole || '').trim();
    var activeUid = (body.dataset.activeUserId || '0').trim();
    var saveUrl = body.dataset.saveStateUrl || '/api/session/save-state';
    var restoreUrl = body.dataset.restoreStateUrl || '/api/session/restore-state';
    var clearUrl = body.dataset.clearStateUrl || '/api/session/clear-state';

    function getCanonicalPageKey() {
      var p = (window.location.pathname || '/').replace(/\/{2,}/g, '/');
      var qs = (window.location.search || '').replace(/^\?/, '');
      if (!qs) return p;
      var kept = [];
      qs.split('&').forEach(function (seg) {
        if (!seg) return;
        var k = seg.split('=')[0].trim().toLowerCase();
        if (!k || SENSITIVE_RE.test(k) || k === 'msg' || k === 'flash' || k === 'reason' || k === 'next') return;
        kept.push(seg);
      });
      kept.sort();
      return kept.length ? (p + '?' + kept.join('&')) : p;
    }

    var pageKey = getCanonicalPageKey();
    var fullUrl = (window.location.pathname || '/') + (window.location.search || '');
    var lsKey = 'cmp_state:' + activeRole + ':' + activeUid + ':' + pageKey;
    var dirty = false;
    var debounceTimer = null;
    var isRestoring = false;

    function isTrackableForm(form) {
      if (!form || form.hasAttribute('data-no-autosave')) return false;
      var method = (form.getAttribute('method') || 'GET').toUpperCase();
      if (method !== 'POST' && !form.hasAttribute('data-autosave-key')) return false;
      var act = (form.getAttribute('action') || '').toLowerCase();
      if (act.indexOf('/logout') !== -1 || act.indexOf('/login') !== -1 || act.indexOf('/auth/') !== -1) return false;
      if (form.hasAttribute('data-confirm-danger') && form.querySelectorAll('input:not([type="hidden"]), textarea, select').length === 0) return false;
      return true;
    }

    function getFormKey(form, idx) {
      var explicit = (form.getAttribute('data-autosave-key') || '').trim();
      if (explicit) return 'k:' + explicit;
      if (form.id) return 'id:' + form.id;
      var actInput = form.querySelector('input[name="action"]');
      var subInput = form.querySelector('input[name="subject_id"]');
      if (actInput && actInput.value) {
        return 'act:' + actInput.value + (subInput && subInput.value ? (':' + subInput.value) : '') + ':' + idx;
      }
      return 'f:' + idx;
    }

    function getStandaloneKey(el, idx) {
      if (el.id) return 'id:' + el.id;
      var remSid = el.getAttribute('data-rem-sid');
      if (remSid) return 'att_rem:' + remSid;
      var tremSid = el.getAttribute('data-trem');
      if (tremSid) return 't_att_rem:' + tremSid;
      if (el.name) return 'name:' + el.name + ':' + idx;
      return 'el:' + (el.tagName || 'INP').toLowerCase() + ':' + idx;
    }

    function isFieldSensitive(el) {
      if (!el) return true;
      var t = (el.type || '').toLowerCase();
      if (SKIP_TYPES[t]) return true;
      var nm = (el.name || el.id || '').trim();
      if (nm && SENSITIVE_RE.test(nm)) return true;
      if (el.hasAttribute('data-no-autosave') || el.closest('[data-no-autosave]')) return true;
      if (el.closest('#cmpCmdPaletteModal')) return true;
      return false;
    }

    function isControlModifiedFromDefault(el) {
      var tag = (el.tagName || '').toUpperCase();
      var t = (el.type || '').toLowerCase();
      if (tag === 'INPUT' && (t === 'checkbox' || t === 'radio')) {
        return el.checked !== el.defaultChecked;
      }
      if (tag === 'SELECT') {
        for (var i = 0; i < el.options.length; i++) {
          if (el.options[i].selected !== el.options[i].defaultSelected) return true;
        }
        return false;
      }
      if (tag === 'INPUT' || tag === 'TEXTAREA') {
        return String(el.value || '') !== String(el.defaultValue || '');
      }
      if (el.isContentEditable) {
        var orig = el.getAttribute('data-cmp-init-text');
        return orig !== null && (el.textContent || '') !== orig;
      }
      return false;
    }

    // Snapshot initial text for contenteditable nodes
    document.querySelectorAll('[contenteditable="true"]').forEach(function (el) {
      if (!el.hasAttribute('data-cmp-init-text')) {
        el.setAttribute('data-cmp-init-text', el.textContent || '');
      }
    });

    function collectFormsData() {
      var formsMap = {};
      var allForms = Array.prototype.slice.call(document.querySelectorAll('form'));
      allForms.forEach(function (form, idx) {
        if (!isTrackableForm(form)) return;
        var fKey = getFormKey(form, idx);
        var fields = {};
        var groupedNames = {};
        var controls = Array.prototype.slice.call(form.querySelectorAll('input, select, textarea'));
        controls.forEach(function (el) {
          if (el.disabled || !el.name || isFieldSensitive(el)) return;
          groupedNames[el.name] = (groupedNames[el.name] || 0) + 1;
        });

        var handledMulti = {};
        controls.forEach(function (el) {
          if (el.disabled || !el.name || isFieldSensitive(el)) return;
          var t = (el.type || '').toLowerCase();
          var nm = el.name;
          if (t === 'checkbox') {
            if (groupedNames[nm] > 1 || nm.slice(-2) === '[]') {
              if (handledMulti[nm]) return;
              handledMulti[nm] = true;
              var boxes = Array.prototype.slice.call(form.querySelectorAll('input[type="checkbox"]')).filter(function (b) { return b.name === nm && !b.disabled; });
              var anyChanged = boxes.some(function (b) { return b.checked !== b.defaultChecked; });
              if (anyChanged) {
                fields[nm] = boxes.filter(function (b) { return b.checked; }).map(function (b) { return b.value; });
              }
            } else if (el.checked !== el.defaultChecked) {
              fields[nm] = !!el.checked;
            }
          } else if (t === 'radio') {
            if (handledMulti[nm]) return;
            handledMulti[nm] = true;
            var radios = Array.prototype.slice.call(form.querySelectorAll('input[type="radio"]')).filter(function (r) { return r.name === nm && !r.disabled; });
            var anyRChanged = radios.some(function (r) { return r.checked !== r.defaultChecked; });
            if (anyRChanged) {
              var checked = radios.find(function (r) { return r.checked; });
              if (checked) fields[nm] = checked.value;
            }
          } else if (el.tagName === 'SELECT' && el.multiple) {
            if (isControlModifiedFromDefault(el)) {
              fields[nm] = Array.prototype.slice.call(el.options).filter(function (o) { return o.selected; }).map(function (o) { return o.value; });
            }
          } else if (isControlModifiedFromDefault(el)) {
            fields[nm] = el.value;
          }
        });
        if (Object.keys(fields).length > 0) {
          formsMap[fKey] = fields;
        }
      });
      return formsMap;
    }

    function collectStandaloneData() {
      var out = {};
      var idx = 0;
      document.querySelectorAll('input, select, textarea, [contenteditable="true"]').forEach(function (el) {
        if (el.disabled || isFieldSensitive(el)) return;
        var parentForm = el.closest('form');
        if (parentForm && isTrackableForm(parentForm)) return;
        if (parentForm && (parentForm.getAttribute('method') || 'GET').toUpperCase() === 'GET') return;
        var key = getStandaloneKey(el, idx++);
        if (!isControlModifiedFromDefault(el)) return;
        var t = (el.type || '').toLowerCase();
        if (t === 'checkbox') {
          out[key] = !!el.checked;
        } else if (t === 'radio') {
          if (el.checked) out[key] = el.value;
        } else if (el.isContentEditable) {
          out[key] = el.textContent || '';
        } else {
          out[key] = el.value;
        }
      });
      return out;
    }

    function collectWidgetsData() {
      var widgets = {};
      // Capture active attendance buttons (Admin student, Teacher student, Admin faculty)
      var att = {};
      document.querySelectorAll('.as-att-btn.is-active[data-att-sid]').forEach(function (b) {
        att['adm_stu:' + b.getAttribute('data-att-sid')] = b.getAttribute('data-att-st') || '';
      });
      document.querySelectorAll('.as-att-btn.is-active[data-tsid]').forEach(function (b) {
        att['tchr_stu:' + b.getAttribute('data-tsid')] = b.getAttribute('data-tst') || '';
      });
      document.querySelectorAll('.as-att-btn.is-active[data-fac-mark-id]').forEach(function (b) {
        att['adm_fac:' + b.getAttribute('data-fac-mark-id')] = b.getAttribute('data-fac-mark-status') || '';
      });
      if (Object.keys(att).length > 0) widgets.attendance = att;

      var openDetails = [];
      document.querySelectorAll('details').forEach(function (d, i) {
        if (d.open) openDetails.push(d.id || ('d:' + i));
      });
      if (openDetails.length > 0) widgets.open_details = openDetails;
      return widgets;
    }

    function buildSnapshot(autoLogoutFlag) {
      var forms = collectFormsData();
      var standalone = collectStandaloneData();
      var widgets = collectWidgetsData();
      return {
        url: fullUrl,
        path: pageKey,
        role: activeRole,
        scroll_y: Math.max(0, Math.round(window.scrollY || document.documentElement.scrollTop || 0)),
        auto_logout: !!autoLogoutFlag,
        saved_at: Date.now() / 1000,
        forms: forms,
        standalone: standalone,
        widgets: widgets
      };
    }

    function hasDraftEdits(snap) {
      if (!snap || typeof snap !== 'object') return false;
      var hasForms = snap.forms && Object.keys(snap.forms).length > 0;
      var hasStandalone = snap.standalone && Object.keys(snap.standalone).length > 0;
      return !!(hasForms || hasStandalone);
    }

    function saveLocalSnapshot(snap) {
      try {
        if (hasDraftEdits(snap) || snap.auto_logout) {
          localStorage.setItem(lsKey, JSON.stringify(snap));
        } else {
          localStorage.removeItem(lsKey);
        }
      } catch (e) {}
    }

    function syncServerSnapshot(opts) {
      opts = opts || {};
      var snap = buildSnapshot(!!opts.autoLogout);
      saveLocalSnapshot(snap);
      if (!hasDraftEdits(snap) && !opts.autoLogout) {
        return Promise.resolve();
      }
      var headers = { 'Content-Type': 'application/json' };
      var csrf = getCsrfToken();
      if (csrf) headers['X-CSRFToken'] = csrf;
      dirty = false;
      return fetch(saveUrl, {
        method: 'POST',
        headers: headers,
        credentials: 'same-origin',
        keepalive: !!opts.keepalive,
        body: JSON.stringify(snap)
      }).catch(function () {});
    }

    _savePageStateFn = syncServerSnapshot;

    function clearDraftState(keepalive) {
      dirty = false;
      try { localStorage.removeItem(lsKey); } catch (e) {}
      var headers = { 'Content-Type': 'application/json' };
      var csrf = getCsrfToken();
      if (csrf) headers['X-CSRFToken'] = csrf;
      return fetch(clearUrl, {
        method: 'POST',
        headers: headers,
        credentials: 'same-origin',
        keepalive: !!keepalive,
        body: JSON.stringify({ path: pageKey, role: activeRole })
      }).catch(function () {});
    }

    function scheduleSave() {
      if (isRestoring) return;
      dirty = true;
      if (debounceTimer) clearTimeout(debounceTimer);
      debounceTimer = setTimeout(function () {
        saveLocalSnapshot(buildSnapshot(false));
      }, 600);
    }

    // Track edits on ALL forms, standalone inputs, contenteditable, and attendance buttons
    document.addEventListener('input', function (ev) {
      var t = ev.target;
      if (!t || isFieldSensitive(t)) return;
      scheduleSave();
    }, true);

    document.addEventListener('change', function (ev) {
      var t = ev.target;
      if (!t || isFieldSensitive(t)) return;
      scheduleSave();
    }, true);

    document.addEventListener('click', function (ev) {
      var attBtn = ev.target && ev.target.closest ? ev.target.closest('.as-att-btn') : null;
      if (attBtn) {
        setTimeout(scheduleSave, 120);
      }
    }, true);

    // Clear saved draft automatically when user submits a tracked POST form
    document.addEventListener('submit', function (ev) {
      var form = ev.target;
      if (form && form.tagName === 'FORM' && isTrackableForm(form)) {
        clearDraftState(true);
      }
    }, true);

    // Periodic server sync if dirty (does NOT extend 10-min inactivity timer)
    setInterval(function () {
      if (dirty) syncServerSnapshot({ autoLogout: false, keepalive: false });
    }, 25000);

    // Save state cleanly on tab hide / unload if dirty
    window.addEventListener('pagehide', function () {
      if (dirty) syncServerSnapshot({ autoLogout: false, keepalive: true });
    });

    function showRestoreBanner(restoredCount) {
      if (document.getElementById('cmpDraftRestoreBanner')) return;
      var host = document.querySelector('main, .cmp-main, .as-main, .cmp-content') || document.body;
      if (!host) return;
      var bar = document.createElement('div');
      bar.id = 'cmpDraftRestoreBanner';
      bar.className = 'as-alert as-alert-info';
      bar.style.cssText = 'display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;margin:0 0 14px;padding:10px 14px;border-radius:10px;';
      bar.innerHTML =
        '<span>💾 <strong>Unsaved work restored</strong> (' + escapeHtml(String(restoredCount)) + ' field' + (restoredCount === 1 ? '' : 's') + ' recovered automatically). Review and save when ready.</span>' +
        '<span style="display:flex;gap:8px;flex-wrap:wrap;">' +
          '<button type="button" class="as-btn as-btn-primary as-btn-sm" data-cmp-keep-draft="1">Keep Editing</button>' +
          '<button type="button" class="as-btn as-btn-outline as-btn-sm" data-cmp-discard-draft="1">Discard Draft</button>' +
        '</span>';
      host.insertBefore(bar, host.firstChild);
      var keepBtn = bar.querySelector('[data-cmp-keep-draft]');
      var discBtn = bar.querySelector('[data-cmp-discard-draft]');
      if (keepBtn) keepBtn.addEventListener('click', function () { bar.remove(); });
      if (discBtn) {
        discBtn.addEventListener('click', function () {
          clearDraftState(false).finally(function () { window.location.reload(); });
        });
      }
    }

    function applySnapshot(snap) {
      if (!snap || typeof snap !== 'object') return;
      // Ignore drafts older than 24 hours
      if (snap.saved_at && ((Date.now() / 1000) - Number(snap.saved_at)) > 86400) return;

      isRestoring = true;
      var restoredCount = 0;
      try {
        // 1. Restore forms (marks sheets, fee updates, admissions, etc.)
        if (snap.forms && typeof snap.forms === 'object') {
          var allForms = Array.prototype.slice.call(document.querySelectorAll('form'));
          allForms.forEach(function (form, idx) {
            if (!isTrackableForm(form)) return;
            var fKey = getFormKey(form, idx);
            var fields = snap.forms[fKey];
            if (!fields || typeof fields !== 'object') return;
            Object.keys(fields).forEach(function (nm) {
              if (SENSITIVE_RE.test(nm)) return;
              var val = fields[nm];
              var matches = Array.prototype.slice.call(form.querySelectorAll('input, select, textarea')).filter(function (el) {
                return el.name === nm && !el.disabled && !isFieldSensitive(el);
              });
              if (!matches.length) return;
              var first = matches[0];
              var t = (first.type || '').toLowerCase();
              if (t === 'checkbox') {
                if (Array.isArray(val)) {
                  var setMap = {};
                  val.forEach(function (v) { setMap[String(v)] = true; });
                  matches.forEach(function (b) {
                    var should = !!setMap[String(b.value)];
                    if (b.checked !== should) {
                      b.checked = should;
                      b.dispatchEvent(new Event('change', { bubbles: true }));
                      restoredCount++;
                    }
                  });
                } else {
                  var wantBool = !!val;
                  if (first.checked !== wantBool) {
                    first.checked = wantBool;
                    first.dispatchEvent(new Event('change', { bubbles: true }));
                    restoredCount++;
                  }
                }
              } else if (t === 'radio') {
                matches.forEach(function (r) {
                  if (String(r.value) === String(val) && !r.checked) {
                    r.checked = true;
                    r.dispatchEvent(new Event('change', { bubbles: true }));
                    restoredCount++;
                  }
                });
              } else if (first.tagName === 'SELECT' && first.multiple && Array.isArray(val)) {
                var sMap = {};
                val.forEach(function (v) { sMap[String(v)] = true; });
                Array.prototype.slice.call(first.options).forEach(function (o) { o.selected = !!sMap[String(o.value)]; });
                first.dispatchEvent(new Event('change', { bubbles: true }));
                restoredCount++;
              } else {
                var strVal = String(val);
                if (String(first.value) !== strVal) {
                  first.value = strVal;
                  first.dispatchEvent(new Event('input', { bubbles: true }));
                  first.dispatchEvent(new Event('change', { bubbles: true }));
                  restoredCount++;
                }
              }
            });
          });
        }

        // 2. Restore standalone controls (attendance remarks, inline editors, contenteditable)
        if (snap.standalone && typeof snap.standalone === 'object') {
          var sIdx = 0;
          document.querySelectorAll('input, select, textarea, [contenteditable="true"]').forEach(function (el) {
            if (el.disabled || isFieldSensitive(el)) return;
            var parentForm = el.closest('form');
            if (parentForm && isTrackableForm(parentForm)) return;
            if (parentForm && (parentForm.getAttribute('method') || 'GET').toUpperCase() === 'GET') return;
            var key = getStandaloneKey(el, sIdx++);
            if (!Object.prototype.hasOwnProperty.call(snap.standalone, key)) return;
            var val = snap.standalone[key];
            var t = (el.type || '').toLowerCase();
            if (t === 'checkbox') {
              if (el.checked !== !!val) {
                el.checked = !!val;
                el.dispatchEvent(new Event('change', { bubbles: true }));
                restoredCount++;
              }
            } else if (el.isContentEditable) {
              if ((el.textContent || '') !== String(val)) {
                el.textContent = String(val);
                restoredCount++;
              }
            } else if (String(el.value) !== String(val)) {
              el.value = String(val);
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              restoredCount++;
            }
          });
        }

        // 3. Restore attendance button states if any row came back unmarked on reload
        if (snap.widgets && snap.widgets.attendance && typeof snap.widgets.attendance === 'object') {
          var attMap = snap.widgets.attendance;
          Object.keys(attMap).forEach(function (k) {
            var st = String(attMap[k] || '');
            if (!st) return;
            var parts = k.split(':');
            if (parts.length !== 2) return;
            var kind = parts[0];
            var idVal = parts[1].replace(/[^0-9]/g, '');
            if (!idVal) return;
            var grp = null;
            var targetBtn = null;
            if (kind === 'adm_stu') {
              grp = document.querySelector('[data-row-sid="' + idVal + '"]');
              targetBtn = grp && grp.querySelector('.as-att-btn[data-att-st="' + st + '"]');
            } else if (kind === 'tchr_stu') {
              grp = document.querySelector('[data-t-row="' + idVal + '"]');
              targetBtn = grp && grp.querySelector('.as-att-btn[data-tst="' + st + '"]');
            } else if (kind === 'adm_fac') {
              grp = document.querySelector('[data-f-row="' + idVal + '"]');
              targetBtn = grp && grp.querySelector('.as-att-btn[data-fac-mark-status="' + st + '"]');
            }
            if (grp && targetBtn && !grp.querySelector('.as-att-btn.is-active')) {
              targetBtn.click();
              restoredCount++;
            }
          });
        }

        // 4. Restore open <details> & scroll offset
        if (snap.widgets && Array.isArray(snap.widgets.open_details)) {
          var dSet = {};
          snap.widgets.open_details.forEach(function (x) { dSet[String(x)] = true; });
          document.querySelectorAll('details').forEach(function (d, i) {
            if (dSet[d.id || ('d:' + i)]) d.open = true;
          });
        }
        if (snap.auto_logout && typeof snap.scroll_y === 'number' && snap.scroll_y > 40) {
          setTimeout(function () { window.scrollTo({ top: snap.scroll_y, behavior: 'auto' }); }, 80);
        }
      } finally {
        isRestoring = false;
      }

      if (restoredCount > 0) {
        dirty = true;
        showRestoreBanner(restoredCount);
      }
    }

    // Load freshest draft from localStorage + backend /api/session/restore-state
    var localSnap = null;
    try {
      var rawLs = localStorage.getItem(lsKey);
      if (rawLs) localSnap = JSON.parse(rawLs);
    } catch (e) { localSnap = null; }

    fetch(restoreUrl + '?path=' + encodeURIComponent(pageKey) + '&role=' + encodeURIComponent(activeRole), {
      method: 'GET',
      credentials: 'same-origin'
    })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        var srvSnap = (d && d.ok && d.state && typeof d.state === 'object' && Object.keys(d.state).length > 0) ? d.state : null;
        var chosen = null;
        var lsTs = localSnap && Number(localSnap.saved_at || 0) || 0;
        var srvTs = srvSnap && Number(srvSnap.saved_at || 0) || 0;
        if (srvSnap && (!localSnap || srvTs >= lsTs)) chosen = srvSnap;
        else if (localSnap) chosen = localSnap;
        if (chosen) applySnapshot(chosen);
      })
      .catch(function () {
        if (localSnap) applySnapshot(localSnap);
      });
  }

  /* ---- 10. Global Ctrl+K / Cmd+K Quick Command Palette ---- */
  function initCmdPalette() {
    var btn = document.getElementById('cmpCmdPaletteBtn');
    if (!btn && !document.querySelector('.cmp-nav-item')) return;

    var modal = null;
    var items = [];
    var activeIdx = 0;

    function buildItems() {
      var list = [];
      var seen = {};
      document.querySelectorAll('.cmp-sidebar .cmp-nav-item[href], .cmp-topbar-pills a[href]').forEach(function (a) {
        var navRow = a.closest('.cmp-nav-row');
        if (a.classList.contains('is-hidden-pref') || (navRow && navRow.classList.contains('is-hidden-pref')) || a.style.display === 'none') return;
        var href = a.getAttribute('href') || '';
        var lbl = (a.textContent || '').replace(/\s+/g, ' ').trim();
        if (!href || !lbl || href.startsWith('#') || seen[href]) return;
        seen[href] = true;
        list.push({ type: 'link', label: lbl, url: href, icon: '→' });
      });
      list.push({ type: 'action', label: 'Toggle Dark / Light Theme', action: 'theme', icon: '🌙' });
      if (document.getElementById('asAiFab')) {
        list.push({ type: 'action', label: 'Open Multi-Source AI Copilot', action: 'ai', icon: '✨' });
      }
      var hiLink = document.querySelector('.cmp-lang-pill a[href*="/lang/hi"]');
      var enLink = document.querySelector('.cmp-lang-pill a[href*="/lang/en"]');
      if (hiLink) list.push({ type: 'link', label: 'Switch Portal Language: हिंदी (Hindi)', url: hiLink.getAttribute('href'), icon: '🌐' });
      if (enLink) list.push({ type: 'link', label: 'Switch Portal Language: English', url: enLink.getAttribute('href'), icon: '🌐' });
      return list;
    }

    function ensureModal() {
      if (modal) return modal;
      modal = document.createElement('div');
      modal.id = 'cmpCmdPaletteModal';
      modal.className = 'cmp-modal-backdrop';
      modal.setAttribute('aria-hidden', 'true');
      modal.innerHTML =
        '<div class="cmp-modal-box cmp-cmd-box" role="dialog" aria-modal="true" aria-label="Quick command palette">' +
          '<input type="search" id="cmpCmdInput" class="cmp-input cmp-cmd-input" placeholder="Jump to any page or action… (↑↓ Enter Esc)" autocomplete="off" />' +
          '<div id="cmpCmdList" class="cmp-cmd-list"></div>' +
        '</div>';
      document.body.appendChild(modal);
      modal.addEventListener('click', function (ev) {
        if (ev.target === modal) closePalette();
      });
      var inp = modal.querySelector('#cmpCmdInput');
      inp.addEventListener('input', function () { activeIdx = 0; renderList(inp.value); });
      inp.addEventListener('keydown', function (ev) {
        var visible = modal.querySelectorAll('.cmp-cmd-item');
        if (ev.key === 'ArrowDown') { ev.preventDefault(); activeIdx = Math.min(visible.length - 1, activeIdx + 1); highlight(visible); }
        else if (ev.key === 'ArrowUp') { ev.preventDefault(); activeIdx = Math.max(0, activeIdx - 1); highlight(visible); }
        else if (ev.key === 'Enter' && visible[activeIdx]) { ev.preventDefault(); visible[activeIdx].click(); }
        else if (ev.key === 'Escape') { closePalette(); }
      });
      return modal;
    }

    function highlight(nodes) {
      nodes.forEach(function (el, i) { el.classList.toggle('is-active', i === activeIdx); });
      if (nodes[activeIdx] && nodes[activeIdx].scrollIntoView) nodes[activeIdx].scrollIntoView({ block: 'nearest' });
    }

    function renderList(q) {
      var listEl = modal.querySelector('#cmpCmdList');
      var needle = String(q || '').trim().toLowerCase();
      var matches = items.filter(function (it) { return !needle || it.label.toLowerCase().indexOf(needle) !== -1; }).slice(0, 14);
      listEl.innerHTML = '';
      if (!matches.length) {
        listEl.innerHTML = '<div style="padding:16px;text-align:center;color:var(--text-muted);font-size:0.86rem;">No matching pages or actions.</div>';
        return;
      }
      matches.forEach(function (it, i) {
        var row = document.createElement('button');
        row.type = 'button';
        row.className = 'cmp-cmd-item' + (i === activeIdx ? ' is-active' : '');
        row.innerHTML = '<span>' + escapeHtml(it.icon) + ' ' + escapeHtml(it.label) + '</span><span class="cmp-cmd-kind">' + (it.type === 'action' ? 'Action' : 'Page') + '</span>';
        row.addEventListener('click', function () {
          closePalette();
          if (it.type === 'link') { window.location.href = it.url; }
          else if (it.action === 'theme') { var tBtn = document.getElementById('cmpThemeToggleBtn'); if (tBtn) tBtn.click(); }
          else if (it.action === 'ai') { var fab = document.getElementById('asAiFab'); if (fab) fab.click(); }
        });
        listEl.appendChild(row);
      });
    }

    function openPalette() {
      items = buildItems();
      activeIdx = 0;
      ensureModal();
      modal.classList.add('is-open');
      modal.setAttribute('aria-hidden', 'false');
      var inp = modal.querySelector('#cmpCmdInput');
      inp.value = '';
      renderList('');
      setTimeout(function () { inp.focus(); }, 30);
    }

    function closePalette() {
      if (!modal) return;
      modal.classList.remove('is-open');
      modal.setAttribute('aria-hidden', 'true');
    }

    if (btn) btn.addEventListener('click', openPalette);
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && modal && modal.classList.contains('is-open')) {
        ev.preventDefault();
        closePalette();
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault();
        if (modal && modal.classList.contains('is-open')) closePalette();
        else openPalette();
      }
    });
  }

  var api = {
    getCsrfToken: getCsrfToken,
    escapeHtml: escapeHtml,
    copyText: copyText,
    shareWhatsApp: shareWhatsApp,
    formatAadhaarValue: formatAadhaarValue,
    normalizeMobile10: normalizeMobile10,
    initStudentPicker: initStudentPicker,
    renderPaginationHtml: renderPaginationHtml,
    initSubjectPickers: initSubjectPickers,
    setSubjectPickerValue: setSubjectPickerValue,
    initLockoutCountdowns: initLockoutCountdowns,
    lockButton5s: lockButton5s,
    toast: toast,
    openModal: openModal,
    closeModal: closeModal,
    confirm: confirmDialog,
    toggleTheme: toggleTheme,
    applyTheme: applyTheme,
    applyPalettePreview: applyPalettePreview,
    setTextScale: setTextScale,
    toggleContrast: toggleContrast,
    togglePassword: togglePassword
  };
  window.CMPUI = api;
  window.ASUI = api;
})();
