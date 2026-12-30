/* ============================================================================
   Redesigned Fee Collection Manager (`app/static/js/pages/fee_manager.js`)
   Shared by Admin and Teacher Fee pages. Reads config from `#feeWorkspaceRoot` data-*.
   ============================================================================ */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    var root = document.getElementById("feeWorkspaceRoot");
    if (!root) return;

    var currency = root.getAttribute("data-currency") || "₹";
    var baseYear = parseInt(root.getAttribute("data-current-year") || String(new Date().getFullYear()), 10);
    var currentMonth = root.getAttribute("data-current-month") || "";
    var searchEndpoint = root.getAttribute("data-search-endpoint") || "/api/search/students";
    var batchPrintUrl = root.getAttribute("data-batch-print-url") || "";
    var dossierTpl = root.getAttribute("data-dossier-url-tpl") || "";
    var printTpl = root.getAttribute("data-print-url-tpl") || "";

    var form = document.getElementById("feeCollectForm");
    var actionInput = document.getElementById("feeActionType");
    var studentIdInput = document.getElementById("feeStudentId");
    var detailsWrap = document.getElementById("feeDetailsWrap");
    var pickerHint = document.getElementById("feePickerHint");
    var banner = document.getElementById("feeStudentBanner");
    var bannerName = document.getElementById("feeBannerName");
    var bannerMeta = document.getElementById("feeBannerMeta");
    var bannerDossier = document.getElementById("feeBannerDossier");
    var bannerPrint = document.getElementById("feeBannerPrint");
    var bannerClear = document.getElementById("feeBannerClear");
    var yearInput = document.getElementById("feeYearInput");
    var modeSelect = document.getElementById("feeAmountMode");
    var tuitionInput = document.getElementById("feeTuitionInput");
    var busInput = document.getElementById("feeBusInput");
    var tuitionLbl = document.getElementById("feeTuitionLbl");
    var busLbl = document.getElementById("feeBusLbl");
    var yr1Lbl = document.getElementById("feeYr1Lbl");
    var yr2Lbl = document.getElementById("feeYr2Lbl");
    var totalMeta = document.getElementById("feeTotalMeta");
    var totalAmt = document.getElementById("feeTotalAmt");
    var nextYearBox = document.getElementById("feeNextYearBox");

    var MONTH_ORDER = [
      "January", "February", "March", "April", "May", "June",
      "July", "August", "September", "October", "November", "December"
    ];

    function syncYears() {
      var y1 = parseInt((yearInput && yearInput.value) || String(baseYear), 10);
      if (isNaN(y1) || y1 < 2000) return;
      var y2 = y1 + 1;
      if (yr1Lbl) yr1Lbl.textContent = String(y1);
      if (yr2Lbl) yr2Lbl.textContent = String(y2);
      document.querySelectorAll(".fee-yr1-short").forEach(function (el) { el.textContent = String(y1).slice(-2); });
      document.querySelectorAll(".fee-yr2-short").forEach(function (el) { el.textContent = String(y2).slice(-2); });
      document.querySelectorAll(".fee-m-chk").forEach(function (cb) {
        var m = cb.getAttribute("data-mname") || "";
        var yr = cb.getAttribute("data-yr-slot") === "2" ? y2 : y1;
        cb.value = m + " " + yr;
      });
      updatePreview();
    }

    function syncPillStates() {
      document.querySelectorAll(".fee-month-pill").forEach(function (pill) {
        var cb = pill.querySelector("input[type='checkbox']");
        pill.classList.toggle("is-selected", !!(cb && cb.checked));
      });
      document.querySelectorAll(".fee-paymode-pill").forEach(function (pill) {
        var rd = pill.querySelector("input[type='radio']");
        pill.classList.toggle("is-selected", !!(rd && rd.checked));
      });
    }

    function updatePreview() {
      syncPillStates();
      var checked = Array.prototype.slice.call(document.querySelectorAll(".fee-m-chk:checked"));
      var cnt = checked.length;
      var mode = (modeSelect && modeSelect.value) || "per_month";
      var t = parseFloat((tuitionInput && tuitionInput.value) || "0") || 0;
      var b = parseFloat((busInput && busInput.value) || "0") || 0;
      var total = mode === "combined" ? (t + b) : ((t + b) * Math.max(cnt, 0));
      if (tuitionLbl) {
        tuitionLbl.textContent = (mode === "combined" ? "Combined Tuition Total" : "Tuition Fee / Month") + " (" + currency + ")";
      }
      if (busLbl) {
        busLbl.textContent = (mode === "combined" ? "Combined Transport Total" : "Transport Fee / Month") + " (" + currency + ")";
      }
      if (totalMeta) {
        var names = checked.map(function (c) { return c.value; }).join(", ") || "No month selected";
        totalMeta.textContent = cnt + " month(s) selected: " + names;
      }
      if (totalAmt) {
        totalAmt.textContent = currency + total.toFixed(2);
      }
    }

    function setAmountMode(mode) {
      if (modeSelect) modeSelect.value = mode;
      document.querySelectorAll(".fee-seg-btn").forEach(function (btn) {
        btn.classList.toggle("is-active", btn.getAttribute("data-mode") === mode);
      });
      updatePreview();
    }

    function applyMonthPreset(preset) {
      var boxes = Array.prototype.slice.call(document.querySelectorAll(".fee-m-chk"));
      boxes.forEach(function (cb) { cb.checked = false; });
      if (preset === "clear") {
        updatePreview();
        return;
      }
      var curIdx = MONTH_ORDER.indexOf(currentMonth);
      if (curIdx < 0) curIdx = new Date().getMonth();
      if (preset === "current") {
        boxes.forEach(function (cb) {
          if (cb.getAttribute("data-yr-slot") === "1" && cb.getAttribute("data-mname") === MONTH_ORDER[curIdx]) {
            cb.checked = true;
          }
        });
      } else if (preset === "next3") {
        var needNextYr = false;
        for (var i = 0; i < 3; i++) {
          var idx = (curIdx + i) % 12;
          var slot = (curIdx + i) >= 12 ? "2" : "1";
          if (slot === "2") needNextYr = true;
          boxes.forEach(function (cb) {
            if (cb.getAttribute("data-yr-slot") === slot && cb.getAttribute("data-mname") === MONTH_ORDER[idx]) {
              cb.checked = true;
            }
          });
        }
        if (needNextYr && nextYearBox) nextYearBox.open = true;
      } else if (preset === "quarter") {
        var qStart = Math.floor(curIdx / 3) * 3;
        for (var q = qStart; q < qStart + 3; q++) {
          boxes.forEach(function (cb) {
            if (cb.getAttribute("data-yr-slot") === "1" && cb.getAttribute("data-mname") === MONTH_ORDER[q]) {
              cb.checked = true;
            }
          });
        }
      }
      updatePreview();
    }

    function showSelectedStudent(s) {
      if (detailsWrap) detailsWrap.style.display = "block";
      if (pickerHint) pickerHint.style.display = "none";
      if (banner) banner.style.display = "flex";
      if (bannerName) bannerName.textContent = s.name || ("Student #" + s.id);
      if (bannerMeta) {
        var parts = [];
        if (s.school_class) parts.push("Class " + s.school_class);
        if (s.batch) parts.push(s.batch);
        if (s.admission_number) parts.push("Adm #" + s.admission_number);
        if (s.monthly_fee > 0) parts.push("Tuition: " + currency + s.monthly_fee);
        bannerMeta.textContent = parts.join(" • ");
      }
      if (bannerDossier && dossierTpl && s.id) {
        bannerDossier.href = dossierTpl.replace("__ID__", String(s.id));
        bannerDossier.style.display = "inline-flex";
      }
      if (bannerPrint && printTpl && s.id) {
        bannerPrint.href = printTpl.replace("__ID__", String(s.id));
        bannerPrint.style.display = "inline-flex";
      }
      if (tuitionInput && s.monthly_fee > 0) tuitionInput.value = s.monthly_fee;
      if (busInput) busInput.value = s.bus_monthly_fee || 0;
      updatePreview();
    }

    function clearSelectedStudent() {
      if (studentIdInput) studentIdInput.value = "";
      if (detailsWrap) detailsWrap.style.display = "none";
      if (banner) banner.style.display = "none";
      if (pickerHint) pickerHint.style.display = "block";
      var sel = document.getElementById("feePickerSelected");
      if (sel) sel.style.display = "none";
      var inp = document.getElementById("feePickerInput");
      if (inp) { inp.value = ""; inp.focus(); }
    }

    if (bannerClear) bannerClear.addEventListener("click", clearSelectedStudent);

    // Snapshot scope switcher
    var snapSel = document.getElementById("feeSnapModeSel");
    function syncSnapInputs() {
      if (!snapSel) return;
      var m = snapSel.value;
      var mw = document.getElementById("feeSnapMonthWrap");
      var yw = document.getElementById("feeSnapYearWrap");
      var sw = document.getElementById("feeSnapSessWrap");
      if (mw) mw.style.display = (m === "month") ? "flex" : "none";
      if (yw) yw.style.display = (m === "session") ? "none" : "flex";
      if (sw) sw.style.display = (m === "session") ? "flex" : "none";
    }
    if (snapSel) snapSel.addEventListener("change", syncSnapInputs);

    // Student picker binding
    var searchBtnEl = document.querySelector("[data-picker-search-btn='1']") || document.getElementById("feePickerSearchBtn");
    if (window.ASUI && ASUI.initStudentPicker) {
      ASUI.initStudentPicker({
        inputId: "feePickerInput",
        searchBtnId: searchBtnEl ? searchBtnEl.id : "feePickerSearchBtn",
        resultsId: "feePickerResults",
        hiddenInputId: "feeStudentId",
        selectedDisplayId: "feePickerSelected",
        endpoint: searchEndpoint,
        onSelect: showSelectedStudent,
        onClear: clearSelectedStudent
      });
    }

    // Bind interactive controls
    if (yearInput) yearInput.addEventListener("input", syncYears);
    if (tuitionInput) tuitionInput.addEventListener("input", updatePreview);
    if (busInput) busInput.addEventListener("input", updatePreview);
    document.querySelectorAll(".fee-m-chk").forEach(function (cb) {
      cb.addEventListener("change", updatePreview);
    });
    document.querySelectorAll(".fee-paymode-pill input[type='radio']").forEach(function (rd) {
      rd.addEventListener("change", syncPillStates);
    });
    document.querySelectorAll(".fee-seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        setAmountMode(btn.getAttribute("data-mode") || "per_month");
      });
    });
    document.querySelectorAll(".fee-preset-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        applyMonthPreset(btn.getAttribute("data-preset") || "current");
      });
    });
    document.querySelectorAll("[data-fee-action]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (actionInput) actionInput.value = btn.getAttribute("data-fee-action") || "save";
      });
    });

    // Receipt batch print buttons
    var checkAll = document.getElementById("feeRcptCheckAll");
    if (checkAll) {
      checkAll.addEventListener("change", function () {
        document.querySelectorAll(".fee-rcpt-chk").forEach(function (c) { c.checked = checkAll.checked; });
      });
    }
    document.querySelectorAll("[data-batch-layout]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var layout = btn.getAttribute("data-batch-layout") || "2up";
        var ids = Array.prototype.slice.call(document.querySelectorAll(".fee-rcpt-chk:checked")).map(function (c) { return c.value; });
        if (!ids.length) {
          alert("Select at least one paid receipt checkbox below to print together on A4 sheets.");
          return;
        }
        window.open(batchPrintUrl + "?layout=" + encodeURIComponent(layout) + "&ids=" + encodeURIComponent(ids.join(",")), "_blank");
      });
    });

    if (form) {
      form.addEventListener("submit", function (e) {
        if (!studentIdInput || !studentIdInput.value) {
          e.preventDefault();
          alert("Please search and select a student first.");
          var inp = document.getElementById("feePickerInput");
          if (inp) inp.focus();
          return;
        }
        var act = (actionInput && actionInput.value) || "save";
        if (act === "save" && !document.querySelector(".fee-m-chk:checked")) {
          e.preventDefault();
          alert("Please select at least one month to collect fees for.");
        }
      });
    }

    setAmountMode((modeSelect && modeSelect.value) || "per_month");
    syncSnapInputs();
    updatePreview();
  });
})();
