/* ==========================================================================
   Coaching Management Portal — Client Core & UX Helpers (`static/js/core.js`)
   Handles:
     - XSS-safe HTML escaping (`ASUI.escapeHtml`)
     - CSRF auto-injection on fetch & POST forms
     - Live ticking server-synced clock + 10-min browser countdown + heartbeat
     - Global Aadhaar 12-Digit 4-4-4 Formatter (`XXXX XXXX XXXX`, digits only)
     - Global Mobile 10-Digit Normalizer (shows canonical 10 digits right below box)
     - Mandatory non-blank 6-digit numeric OTP guard
     - Reusable 5-Minute Cached 15/Page Student Picker (`ASUI.initStudentPicker`)
     - Grouped Nav Dropdown controls, DOB live Age, File Preview, Auto-save Drafts
     - Offline Service Worker Registration (`/sw.js`)
   ========================================================================== */

(function () {
  "use strict";

  function escapeHtml(raw) {
    if (raw === null || raw === undefined) return "";
    return String(raw)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getCsrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? (meta.getAttribute("content") || "") : "";
  }

  if (typeof window.fetch === "function") {
    var origFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      var opts = Object.assign({}, init || {});
      var method = (opts.method || (input && typeof input === "object" && input.method) || "GET").toUpperCase();
      if (["POST", "PUT", "PATCH", "DELETE"].indexOf(method) !== -1) {
        var urlStr = typeof input === "string" ? input : (input && input.url ? input.url : "");
        var sameOrigin = false;
        try {
          sameOrigin = !urlStr || new URL(urlStr, window.location.href).origin === window.location.origin;
        } catch (_e) {
          sameOrigin = false;
        }
        if (sameOrigin) {
          var tok = getCsrfToken();
          if (tok) {
            var baseHdrs = opts.headers || (input && typeof input === "object" ? input.headers : undefined) || {};
            var headers = new Headers(baseHdrs);
            if (!headers.has("X-CSRFToken")) headers.set("X-CSRFToken", tok);
            opts.headers = headers;
          }
        }
      }
      return origFetch(input, opts);
    };
  }

  function applyA11y() {
    var html = document.documentElement;
    var scale = "normal";
    var contrast = "0";
    try {
      scale = localStorage.getItem("as_text_scale") || "normal";
      contrast = localStorage.getItem("as_high_contrast") || "0";
    } catch (_e) {}
    html.classList.remove("as-a11y-large", "as-a11y-xlarge");
    if (scale === "large") html.classList.add("as-a11y-large");
    if (scale === "xlarge") html.classList.add("as-a11y-xlarge");
    html.classList.toggle("as-a11y-contrast", contrast === "1");
    document.querySelectorAll("[data-a11y-scale]").forEach(function (b) {
      b.classList.toggle("is-active", b.dataset.a11yScale === scale);
    });
    var cBtn = document.querySelector("[data-a11y-contrast]");
    if (cBtn) cBtn.classList.toggle("is-active", contrast === "1");
  }

  function setTextScale(scale) {
    try { localStorage.setItem("as_text_scale", scale || "normal"); } catch (_e) {}
    applyA11y();
  }

  function toggleContrast() {
    try {
      var cur = localStorage.getItem("as_high_contrast") === "1";
      localStorage.setItem("as_high_contrast", cur ? "0" : "1");
    } catch (_e) {}
    applyA11y();
  }

  function openModal(id) {
    var el = document.getElementById(id);
    if (el) el.classList.add("is-open");
  }

  function closeModal(id) {
    var el = document.getElementById(id);
    if (el) el.classList.remove("is-open");
  }

  function togglePassword(inputId, btn) {
    var inp = document.getElementById(inputId);
    if (!inp) return;
    var reveal = inp.type === "password";
    inp.type = reveal ? "text" : "password";
    if (btn) btn.textContent = reveal ? "🙈" : "👁️";
  }

  function copyText(text, btn) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(function () {});
    }
    if (btn) {
      var orig = btn.textContent;
      btn.textContent = "✓ Copied!";
      setTimeout(function () { btn.textContent = orig; }, 1600);
    }
  }

  /* ------------------------------------------------------------------------
     Global Aadhaar (12-digit 4-4-4) & Global Mobile (10-digit preview)
     ------------------------------------------------------------------------ */
  function formatAadhaarValue(raw) {
    var d = String(raw || "").replace(/\D/g, "").slice(0, 12);
    var parts = [];
    for (var i = 0; i < d.length; i += 4) parts.push(d.slice(i, i + 4));
    return { digits: d, formatted: parts.join(" ") };
  }

  function normalizeMobile10(raw) {
    var s = String(raw || "").trim();
    if (!s) return { valid: true, digits: "", error: "" };
    if (/[A-Za-z]/.test(s)) return { valid: false, digits: "", error: "Letters are not allowed in mobile numbers." };
    var d = s.replace(/\D/g, "");
    if (d.length === 10) return { valid: true, digits: d, error: "" };
    if (d.length === 11 && d.charAt(0) === "0") return { valid: true, digits: d.slice(1), error: "" };
    if (d.length === 12 && d.slice(0, 2) === "91") return { valid: true, digits: d.slice(2), error: "" };
    if (d.length >= 11 && d.length <= 15) return { valid: true, digits: d.slice(-10), error: "" };
    return { valid: false, digits: d.slice(-10), error: "Enter a valid 10-digit mobile (e.g. +919876543210, 09876543210, or 9876543210)." };
  }

  function initFieldFormatters() {
    // 1. Optional ID / Aadhaar inputs -> enforce 12-digit 4-4-4 formatting ONLY when id_type is 'aadhaar' (or absent)
    document.querySelectorAll('input[name="national_id"], input[data-aadhaar-input]').forEach(function (inp) {
      inp.setAttribute("autocomplete", "off");
      var form = inp.form || inp.closest("form");
      var idTypeSel = form ? form.querySelector('select[name="id_type"]') : null;

      var badge = inp.parentElement.querySelector(".as-aadhaar-badge");
      if (!badge) {
        badge = document.createElement("div");
        badge.className = "as-field-helper as-aadhaar-badge";
        inp.parentElement.appendChild(badge);
      }

      function isAadhaarMode() {
        if (inp.hasAttribute("data-aadhaar-input") && !idTypeSel) return true;
        if (!idTypeSel) return false;
        return String(idTypeSel.value || "").toLowerCase() === "aadhaar";
      }

      function syncAadhaar() {
        var raw = String(inp.value || "").trim();
        // Preserve already-masked stored Aadhaar values (e.g. XXXX XXXX 1234) without blocking form submit
        if (/^X{4}\s*X{4}\s*\d{4}$/i.test(raw)) {
          badge.className = "as-field-helper as-aadhaar-badge";
          badge.textContent = "Masked ID on file (enter a new value to replace)";
          inp.setCustomValidity("");
          return;
        }
        if (!isAadhaarMode()) {
          inp.removeAttribute("inputmode");
          inp.setAttribute("maxlength", "40");
          badge.className = "as-field-helper as-aadhaar-badge";
          badge.textContent = raw ? "✓ Optional ID reference recorded" : "";
          inp.setCustomValidity("");
          return;
        }
        inp.setAttribute("inputmode", "numeric");
        inp.setAttribute("maxlength", "14");
        var res = formatAadhaarValue(inp.value);
        if (inp.value !== res.formatted) inp.value = res.formatted;
        if (!res.digits.length) {
          badge.className = "as-field-helper as-aadhaar-badge";
          badge.textContent = inp.required ? "Required: exact 12 numeric digits (XXXX XXXX XXXX)" : "";
          inp.setCustomValidity(inp.required ? "12-digit Aadhaar number is required." : "");
        } else if (res.digits.length < 12) {
          badge.className = "as-field-helper as-aadhaar-badge is-error";
          badge.textContent = "⚠ " + res.digits.length + "/12 digits — exact 12 digits required (" + res.formatted + ")";
          inp.setCustomValidity("Aadhaar / ID number must be exactly 12 digits.");
        } else {
          badge.className = "as-field-helper as-aadhaar-badge is-ok";
          badge.textContent = "✓ Formatted: " + res.formatted + " (12/12 digits)";
          inp.setCustomValidity("");
        }
      }

      inp.addEventListener("input", syncAadhaar);
      inp.addEventListener("blur", syncAadhaar);
      if (idTypeSel) idTypeSel.addEventListener("change", syncAadhaar);
      syncAadhaar();
    });

    // 2. Global Mobile inputs -> accepts +91 / +CC / 0 / 10-digit, shows canonical 10 digits right below box
    document.querySelectorAll('input[name="phone"], input[name="emergency_phone"], input[name="driver_phone"], input[name="mobile"], input[data-mobile-input]').forEach(function (inp) {
      inp.setAttribute("inputmode", "tel");
      if (!inp.placeholder) inp.placeholder = "+91 9876543210, 09876543210, or 9876543210";

      var preview = inp.parentElement.querySelector(".as-mobile-preview");
      if (!preview) {
        preview = document.createElement("div");
        preview.className = "as-field-helper as-mobile-preview";
        preview.style.display = "none";
        inp.parentElement.appendChild(preview);
      }

      function syncMobile() {
        var val = (inp.value || "").trim();
        if (!val) {
          preview.style.display = "none";
          preview.textContent = "";
          inp.setCustomValidity(inp.required ? "Mobile number is required." : "");
          return;
        }
        var res = normalizeMobile10(val);
        preview.style.display = "inline-flex";
        if (res.valid && res.digits.length === 10) {
          preview.className = "as-field-helper as-mobile-preview";
          preview.textContent = "📱 10-Digit Mobile: " + res.digits;
          inp.setCustomValidity("");
        } else {
          preview.className = "as-field-helper as-mobile-preview is-error";
          preview.textContent = "⚠ " + (res.error || "Enter a valid 10-digit mobile number.");
          inp.setCustomValidity(res.error || "Invalid mobile number.");
        }
      }

      inp.addEventListener("input", syncMobile);
      inp.addEventListener("blur", syncMobile);
      syncMobile();
    });

    // 3. Mandatory 6-digit numeric OTP inputs
    document.querySelectorAll("input[data-otp-input]").forEach(function (inp) {
      inp.setAttribute("inputmode", "numeric");
      inp.setAttribute("maxlength", "6");
      inp.addEventListener("input", function () {
        var d = inp.value.replace(/\D/g, "").slice(0, 6);
        if (inp.value !== d) inp.value = d;
        inp.setCustomValidity(d.length === 6 ? "" : "Enter the 6-digit numeric OTP code.");
      });
    });
  }

  /* ------------------------------------------------------------------------
     Grouped Dropdown Navigation & Live Server Clock
     ------------------------------------------------------------------------ */
  function initNavDropdowns() {
    document.querySelectorAll(".as-nav-dropdown > button").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var wrap = btn.parentElement;
        var wasOpen = wrap.classList.contains("is-open");
        document.querySelectorAll(".as-nav-dropdown.is-open").forEach(function (d) { d.classList.remove("is-open"); });
        if (!wasOpen) wrap.classList.add("is-open");
      });
    });
    document.addEventListener("click", function () {
      document.querySelectorAll(".as-nav-dropdown.is-open").forEach(function (d) { d.classList.remove("is-open"); });
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        document.querySelectorAll(".as-nav-dropdown.is-open").forEach(function (d) { d.classList.remove("is-open"); });
      }
    });
  }

  function initLiveClock() {
    var timeEl = document.getElementById("asLiveClockTime");
    var dateEl = document.getElementById("asLiveClockDate");
    if (!timeEl) return;
    function tick() {
      var now = new Date();
      timeEl.textContent = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
      if (dateEl && !dateEl.dataset.serverLocked) {
        dateEl.textContent = now.toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric" });
      }
    }
    setInterval(tick, 1000);
  }

  function initBrowserSessionTimer() {
    var body = document.body;
    if (!body || body.dataset.isLoggedIn !== "1") return;
    var timeoutSec = parseInt(body.dataset.timeoutSec || "600", 10) || 600;
    var remSec = parseInt(body.dataset.remainingSec || String(timeoutSec), 10);
    if (isNaN(remSec)) remSec = timeoutSec;
    var countdownEl = document.getElementById("asSessionCountdown");
    var pillEl = document.getElementById("asSessionPill");
    var heartbeatUrl = body.dataset.heartbeatUrl || "/api/session/heartbeat";
    var logoutUrl = body.dataset.logoutUrl || body.dataset.loginUrl || "/";
    var activeRole = body.dataset.activeRole || "";
    var lastHeartbeat = Date.now();

    function render() {
      if (!countdownEl) return;
      var m = Math.floor(Math.max(0, remSec) / 60);
      var s = Math.max(0, remSec) % 60;
      countdownEl.textContent = String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
      if (pillEl) {
        pillEl.classList.toggle("is-warning", remSec <= 120 && remSec > 30);
        pillEl.classList.toggle("is-critical", remSec <= 30);
      }
    }

    function sendHeartbeat() {
      var now = Date.now();
      if (now - lastHeartbeat < 15000) return;
      lastHeartbeat = now;
      fetch(heartbeatUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
        body: JSON.stringify({ role: activeRole, active: true })
      })
        .then(function (r) {
          if (r.status === 401) { window.location.href = logoutUrl; return null; }
          return r.ok ? r.json() : null;
        })
        .then(function (d) {
          if (d && d.ok && typeof d.remaining_seconds === "number") {
            remSec = d.remaining_seconds;
            render();
          }
        })
        .catch(function () {});
    }

    ["click", "keydown", "scroll", "touchstart"].forEach(function (ev) {
      window.addEventListener(ev, sendHeartbeat, { passive: true });
    });

    render();
    setInterval(function () {
      remSec -= 1;
      render();
      if (remSec <= 0) window.location.href = logoutUrl;
    }, 1000);
  }

  /* ------------------------------------------------------------------------
     Reusable 5-Minute Cached 15/Page Typo-Search Student Picker
     ------------------------------------------------------------------------ */
  function renderPaginationHtml(data, pageAttr) {
    if (!data || !data.total) return "";
    var attr = pageAttr || "data-pk-page";
    var p = parseInt(data.page, 10) || 1;
    var tp = parseInt(data.total_pages, 10) || 1;
    var startIdx = (data.start_index != null) ? data.start_index : 1;
    var endIdx = (data.end_index != null) ? data.end_index : data.total;
    var html = '<nav class="as-pagination-wrap as-no-print" aria-label="Pagination">';
    if (tp > 1) {
      html += '<div class="as-pagination-bar">';
      html += '<button type="button" class="as-pg-btn' + (p <= 1 ? " is-disabled" : "") + '" ' + (p <= 1 ? 'disabled aria-disabled="true" ' : "") + attr + '="1" title="First page">&laquo;</button>';
      html += '<button type="button" class="as-pg-btn' + (p <= 1 ? " is-disabled" : "") + '" ' + (p <= 1 ? 'disabled aria-disabled="true" ' : "") + attr + '="' + Math.max(1, p - 1) + '" title="Previous page">&lsaquo;</button>';
      (data.page_numbers || []).forEach(function (pn) {
        if (pn === "...") html += '<span class="as-pg-ellipsis">&hellip;</span>';
        else {
          var isCur = (pn === p);
          html += '<button type="button" class="as-pg-btn' + (isCur ? " is-active" : "") + '" ' + (isCur ? 'aria-current="page" ' : "") + attr + '="' + pn + '">' + pn + "</button>";
        }
      });
      html += '<button type="button" class="as-pg-btn' + (p >= tp ? " is-disabled" : "") + '" ' + (p >= tp ? 'disabled aria-disabled="true" ' : "") + attr + '="' + Math.min(tp, p + 1) + '" title="Next page">&rsaquo;</button>';
      html += '<button type="button" class="as-pg-btn' + (p >= tp ? " is-disabled" : "") + '" ' + (p >= tp ? 'disabled aria-disabled="true" ' : "") + attr + '="' + tp + '" title="Last page">&raquo;</button>';
      html += "</div>";
    }
    html += '<div class="as-pagination-meta">Showing <strong>' + startIdx + "&ndash;" + endIdx + "</strong> of <strong>" + data.total + "</strong> record(s) &bull; Page " + p + " of " + tp + (data.from_cache ? ' &bull; <span class="as-badge as-badge-sky">⚡ 5-Min Cached Search</span>' : "") + "</div></nav>";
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
      : (inputEl.closest(".as-field") ? inputEl.closest(".as-field").querySelector("[data-picker-search-btn]") : null);
    var endpoint = opts.endpoint || "/api/search/students";
    var curQuery = "";
    var curSearchId = "";

    function clearSelection() {
      hiddenIdEl.value = "";
      inputEl.value = "";
      curQuery = "";
      curSearchId = "";
      if (selectedEl) { selectedEl.style.display = "none"; selectedEl.innerHTML = ""; }
      resultsEl.style.display = "none";
      resultsEl.innerHTML = "";
      if (typeof opts.onClear === "function") opts.onClear();
      inputEl.focus();
    }

    function loadPage(q, page) {
      var trimmed = String(q || "").trim();
      if (!trimmed) {
        resultsEl.innerHTML = '<div class="as-suggest-item" style="color:var(--as-muted);">Please enter a student name, admission number, roll number, or mobile, then click <strong>Search</strong>.</div>';
        resultsEl.style.display = "block";
        inputEl.focus();
        return;
      }
      if (trimmed !== curQuery) curSearchId = "";
      var url = endpoint + "?q=" + encodeURIComponent(trimmed) + "&page=" + encodeURIComponent(page) + (curSearchId ? "&search_id=" + encodeURIComponent(curSearchId) : "");
      resultsEl.innerHTML = '<div class="as-suggest-item" style="color:var(--as-muted);">⏳ Searching students&hellip;</div>';
      resultsEl.style.display = "block";
      if (searchBtn) searchBtn.disabled = true;
      fetch(url)
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data || !data.ok) return;
          if (data.requires_query) {
            resultsEl.innerHTML = '<div class="as-suggest-item" style="color:var(--as-muted);">' + escapeHtml(data.message || "Enter a search term and click Search.") + "</div>";
            resultsEl.style.display = "block";
            return;
          }
          curQuery = trimmed;
          curSearchId = data.search_id || "";
          var items = data.items || data.suggestions || [];
          if (!items.length) {
            resultsEl.innerHTML = '<div class="as-suggest-item" style="color:var(--as-muted);">No matching students found.</div>';
            resultsEl.style.display = "block";
            return;
          }
          var rowsHtml = items.map(function (s, idx) {
            return (
              '<div class="as-suggest-item" data-pk-idx="' + idx + '">' +
                "<div><strong>" + escapeHtml(s.name) + '</strong> <span style="color:var(--as-muted);">(@' + escapeHtml(s.username) + ")</span><br>" +
                "<small>" + escapeHtml(s.school_class || "-") + " / " + escapeHtml(s.batch || "-") +
                " &bull; Adm #" + escapeHtml(s.admission_number || "-") +
                " &bull; Roll " + escapeHtml(s.roll_number || "-") +
                (s.phone ? " &bull; 📱 " + escapeHtml(s.phone) : "") + "</small></div>" +
                '<span class="as-badge as-badge-sky">Select</span>' +
              "</div>"
            );
          }).join("");
          resultsEl.innerHTML = rowsHtml + renderPaginationHtml(data, "data-pk-page");
          resultsEl.style.display = "block";

          resultsEl.querySelectorAll("[data-pk-idx]").forEach(function (el) {
            el.addEventListener("click", function () {
              var s = items[parseInt(el.dataset.pkIdx, 10)];
              if (!s) return;
              hiddenIdEl.value = s.id;
              inputEl.value = s.name + " (@" + s.username + ")";
              resultsEl.style.display = "none";
              if (selectedEl) {
                selectedEl.style.display = "flex";
                selectedEl.innerHTML =
                  "<div>✅ <strong>" + escapeHtml(s.name) + "</strong> (@" + escapeHtml(s.username) + ") &mdash; " +
                  escapeHtml(s.school_class || "-") + " / " + escapeHtml(s.batch || "-") +
                  " &bull; Adm #" + escapeHtml(s.admission_number || "-") + "</div>" +
                  '<button type="button" class="as-btn as-btn-outline as-btn-sm" data-pk-clear="1">✕ Change</button>';
                var clr = selectedEl.querySelector("[data-pk-clear]");
                if (clr) clr.addEventListener("click", clearSelection);
              }
              if (typeof opts.onSelect === "function") opts.onSelect(s);
            });
          });

          resultsEl.querySelectorAll("[data-pk-page]").forEach(function (btn) {
            btn.addEventListener("click", function (e) {
              e.stopPropagation();
              if (btn.disabled || btn.classList.contains("is-disabled")) return;
              var nextP = parseInt(btn.getAttribute("data-pk-page"), 10) || 1;
              loadPage(curQuery, nextP);
            });
          });
        })
        .catch(function () {
          resultsEl.innerHTML = '<div class="as-suggest-item" style="color:var(--as-danger);">Network error while searching students.</div>';
          resultsEl.style.display = "block";
        })
        .finally(function () {
          if (searchBtn) searchBtn.disabled = false;
        });
    }

    if (searchBtn) {
      searchBtn.addEventListener("click", function (e) {
        e.preventDefault();
        loadPage(inputEl.value, 1);
      });
    }
    inputEl.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        loadPage(inputEl.value, 1);
      }
    });

    return { reload: function () { loadPage(curQuery, 1); }, clear: clearSelection };
  }

  function initDobAgeAndPreviews() {
    var todayIso = new Date().toISOString().slice(0, 10);
    document.querySelectorAll('input[type="date"][name="dob"]').forEach(function (dob) {
      dob.min = "1950-01-01";
      dob.max = todayIso;
      var badge = dob.parentElement.querySelector(".as-dob-age");
      if (!badge) {
        badge = document.createElement("div");
        badge.className = "as-dob-age";
        badge.style.cssText = "font-size:0.76rem;font-weight:700;color:#0f766e;margin-top:3px;";
        dob.parentElement.appendChild(badge);
      }
      function updateAge() {
        if (!dob.value) { badge.textContent = ""; return; }
        var b = new Date(dob.value + "T00:00:00");
        var now = new Date();
        if (isNaN(b.getTime()) || b > now) {
          badge.style.color = "#dc2626";
          badge.textContent = "Future DOB not allowed";
          dob.setCustomValidity("Date of birth cannot be in the future.");
          return;
        }
        dob.setCustomValidity("");
        var yrs = now.getFullYear() - b.getFullYear();
        var m = now.getMonth() - b.getMonth();
        if (m < 0 || (m === 0 && now.getDate() < b.getDate())) yrs--;
        badge.style.color = "#0f766e";
        badge.textContent = "Age: " + yrs + " years";
      }
      dob.addEventListener("change", updateAge);
      updateAge();
    });

    document.querySelectorAll('input[type="file"][name="photo"], input[type="file"][name="id_doc"], input[type="file"][name="proof_doc"]').forEach(function (finp) {
      var maxBytes = finp.name === "photo" ? 1024 * 1024 : 1536 * 1024;
      var box = finp.parentElement.querySelector(".as-file-preview");
      if (!box) {
        box = document.createElement("div");
        box.className = "as-file-preview";
        box.style.cssText = "margin-top:5px;font-size:0.78rem;font-weight:600;";
        finp.parentElement.appendChild(box);
      }
      finp.addEventListener("change", function () {
        box.innerHTML = "";
        var f = finp.files && finp.files[0];
        if (!f) { finp.setCustomValidity(""); return; }
        if (f.size > maxBytes) {
          finp.setCustomValidity("File exceeds size limit.");
          box.innerHTML = '<span style="color:#dc2626;">❌ File too large (' + Math.round(f.size / 1024) + " KB).</span>";
          return;
        }
        finp.setCustomValidity("");
        if (f.type.startsWith("image/")) {
          var reader = new FileReader();
          reader.onload = function (e) {
            box.textContent = "";
            var img = document.createElement("img");
            img.src = String(e.target.result || "");
            img.alt = "Preview";
            img.style.cssText = "max-height:76px;border-radius:8px;border:1px solid #bae6fd;display:block;margin-bottom:4px;";
            var cap = document.createElement("span");
            cap.style.color = "#16a34a";
            cap.textContent = "✅ " + f.name + " (" + Math.round(f.size / 1024) + " KB)";
            box.appendChild(img);
            box.appendChild(cap);
          };
          reader.readAsDataURL(f);
        } else {
          box.innerHTML = '<span style="color:#16a34a;">✅ ' + escapeHtml(f.name) + " (" + Math.round(f.size / 1024) + " KB)</span>";
        }
      });
    });
  }

  function initAutosaveDrafts() {
    document.querySelectorAll("form[data-autosave-key]").forEach(function (form) {
      var key = form.dataset.autosaveKey;
      if (!key) return;
      fetch("/api/draft/load?page_key=" + encodeURIComponent(key))
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.ok && d.payload) {
            Object.keys(d.payload).forEach(function (k) {
              var el = form.elements[k];
              if (el && el.type !== "file" && el.type !== "password" && el.type !== "hidden" && !el.value) {
                el.value = d.payload[k];
              }
            });
          }
        }).catch(function () {});

      var timer = null;
      function save() {
        clearTimeout(timer);
        timer = setTimeout(function () {
          var payload = {};
          Array.from(form.elements).forEach(function (el) {
            if (!el.name || el.type === "file" || el.type === "password" || el.name === "csrf_token") return;
            payload[el.name] = el.value;
          });
          fetch("/api/draft/save", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ page_key: key, payload: payload })
          }).catch(function () {});
        }, 700);
      }
      form.addEventListener("input", save);
      form.addEventListener("change", save);
      form.addEventListener("submit", function () {
        clearTimeout(timer);
        fetch("/api/draft/save", {
          method: "POST",
          keepalive: true,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ page_key: key, payload: {} })
        }).catch(function () {});
      });
    });
  }

  function syncAllSubjectDropdowns(subjects, excludeSel) {
    if (!Array.isArray(subjects) || !subjects.length) return;
    document.querySelectorAll("[data-subject-picker] select.as-sub-sel").forEach(function (sel) {
      if (sel === excludeSel) return;
      var prev = sel.value;
      var emptyLabel = sel.dataset.emptyLabel || "";
      var html = "";
      if (emptyLabel) html += '<option value="">' + escapeHtml(emptyLabel) + "</option>";
      subjects.forEach(function (s) {
        html += '<option value="' + escapeHtml(s) + '">' + escapeHtml(s) + "</option>";
      });
      html += '<option value="__NEW__">➕ Add New Subject...</option>';
      sel.innerHTML = html;
      if (prev && Array.from(sel.options).some(function (o) { return o.value === prev; })) {
        sel.value = prev;
      }
    });
  }

  function setSubjectPickerValue(container, val) {
    if (!container) return;
    var sel = container.querySelector("select.as-sub-sel");
    var newWrap = container.querySelector(".as-sub-new-wrap");
    var newInp = container.querySelector("input.as-sub-new-inp");
    var realInp = container.querySelector("input.as-sub-real");
    var statusEl = container.querySelector(".as-sub-status");
    if (statusEl) { statusEl.style.display = "none"; statusEl.textContent = ""; }
    var target = String(val || "").trim();
    if (!sel) return;
    if (!target) {
      sel.value = "";
      if (newWrap) newWrap.style.display = "none";
      if (newInp) { newInp.value = ""; newInp.required = false; }
      if (realInp) realInp.value = "";
      return;
    }
    var low = target.toLowerCase();
    var matchOpt = Array.from(sel.options).find(function (o) {
      return o.value && o.value !== "__NEW__" && o.value.toLowerCase() === low;
    });
    if (matchOpt) {
      sel.value = matchOpt.value;
      if (newWrap) newWrap.style.display = "none";
      if (newInp) { newInp.value = ""; newInp.required = false; }
      if (realInp) realInp.value = matchOpt.value;
    } else {
      sel.value = "__NEW__";
      if (newWrap) newWrap.style.display = "flex";
      if (newInp) { newInp.value = target; }
      if (realInp) realInp.value = target;
    }
  }

  function initSubjectPickers() {
    document.querySelectorAll("[data-subject-picker]").forEach(function (box) {
      if (box.dataset.asSubBound === "1") return;
      box.dataset.asSubBound = "1";
      var sel = box.querySelector("select.as-sub-sel");
      var newWrap = box.querySelector(".as-sub-new-wrap");
      var newInp = box.querySelector("input.as-sub-new-inp");
      var addBtn = box.querySelector("button.as-sub-add-btn");
      var realInp = box.querySelector("input.as-sub-real");
      var statusEl = box.querySelector(".as-sub-status");
      var apiUrl = box.dataset.apiUrl || "";
      var isReq = box.dataset.required === "1";

      function syncHidden() {
        if (!sel || !realInp) return;
        if (sel.value === "__NEW__") {
          if (newWrap) newWrap.style.display = "flex";
          if (newInp) newInp.required = isReq;
          realInp.value = (newInp ? newInp.value : "").trim();
        } else {
          if (newWrap) newWrap.style.display = "none";
          if (newInp) newInp.required = false;
          realInp.value = sel.value || "";
        }
      }

      if (sel) {
        sel.addEventListener("change", function () {
          if (statusEl) { statusEl.style.display = "none"; statusEl.textContent = ""; }
          syncHidden();
          if (sel.value === "__NEW__" && newInp) newInp.focus();
        });
      }
      if (newInp) {
        newInp.addEventListener("input", syncHidden);
        newInp.addEventListener("keydown", function (e) {
          if (e.key === "Enter" && addBtn) {
            e.preventDefault();
            addBtn.click();
          }
        });
      }
      if (addBtn && apiUrl) {
        addBtn.addEventListener("click", function () {
          var rawName = (newInp ? newInp.value : "").trim();
          if (!rawName) {
            if (newInp) newInp.focus();
            return;
          }
          addBtn.disabled = true;
          fetch(apiUrl, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-CSRFToken": getCsrfToken() },
            body: JSON.stringify({ name: rawName })
          }).then(function (r) { return r.json(); }).then(function (d) {
            addBtn.disabled = false;
            if (!d || !d.ok) {
              if (statusEl) {
                statusEl.style.display = "block";
                statusEl.style.color = "#b91c1c";
                statusEl.textContent = (d && d.error) ? d.error : "Could not save subject.";
              }
              return;
            }
            if (Array.isArray(d.subjects)) {
              syncAllSubjectDropdowns(d.subjects, null);
            }
            setSubjectPickerValue(box, d.name);
            if (statusEl) {
              statusEl.style.display = "block";
              statusEl.style.color = d.existed ? "#0369a1" : "#15803d";
              statusEl.textContent = d.message || ("Saved: " + d.name);
            }
          }).catch(function () {
            addBtn.disabled = false;
            if (statusEl) {
              statusEl.style.display = "block";
              statusEl.style.color = "#b91c1c";
              statusEl.textContent = "Network error saving subject.";
            }
          });
        });
      }

      var form = box.closest("form");
      if (form) {
        form.addEventListener("submit", syncHidden);
      }

      // Apply initial value
      var initVal = box.dataset.initValue || "";
      if (initVal) {
        setSubjectPickerValue(box, initVal);
      } else {
        syncHidden();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    applyA11y();
    initNavDropdowns();
    initLiveClock();
    initBrowserSessionTimer();
    initFieldFormatters();
    initDobAgeAndPreviews();
    initAutosaveDrafts();
    initSubjectPickers();

    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(function () {});
    }

    var tok = getCsrfToken();
    if (tok) {
      document.querySelectorAll('form[method="POST"], form[method="post"]').forEach(function (form) {
        if (!form.querySelector('input[name="csrf_token"]')) {
          var inp = document.createElement("input");
          inp.type = "hidden";
          inp.name = "csrf_token";
          inp.value = tok;
          form.appendChild(inp);
        }
      });
    }

    document.querySelectorAll("[data-confirm]").forEach(function (el) {
      el.addEventListener("click", function (e) {
        if (!window.confirm(el.dataset.confirm || "Are you sure?")) e.preventDefault();
      });
    });

    document.querySelectorAll("[data-table-filter]").forEach(function (inp) {
      var tbl = document.querySelector(inp.dataset.tableFilter);
      if (!tbl) return;
      inp.addEventListener("input", function () {
        var term = (inp.value || "").trim().toLowerCase();
        tbl.querySelectorAll("tbody tr").forEach(function (tr) {
          tr.style.display = (tr.textContent || "").toLowerCase().indexOf(term) !== -1 ? "" : "none";
        });
      });
    });
  });

  window.ASUI = {
    escapeHtml: escapeHtml,
    formatAadhaarValue: formatAadhaarValue,
    normalizeMobile10: normalizeMobile10,
    setTextScale: setTextScale,
    toggleContrast: toggleContrast,
    openModal: openModal,
    closeModal: closeModal,
    togglePassword: togglePassword,
    copyText: copyText,
    initStudentPicker: initStudentPicker,
    renderPaginationHtml: renderPaginationHtml,
    initSubjectPickers: initSubjectPickers,
    setSubjectPickerValue: setSubjectPickerValue
  };
})();
