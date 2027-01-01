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
    var studentStatusTpl = root.getAttribute("data-student-status-tpl") || "";
    var receiptUrlTpl = root.getAttribute("data-receipt-url-tpl") || "";
    var batchPrintUrl = root.getAttribute("data-batch-print-url") || "";
    var dossierTpl = root.getAttribute("data-dossier-url-tpl") || "";
    var printTpl = root.getAttribute("data-print-url-tpl") || "";
    var revertUrl = root.getAttribute("data-revert-url") || "";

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
    var yearPaidStrip = document.getElementById("feeYearPaidSummary");
    var paidNoticeBox = document.getElementById("feePaidNotice");
    var revertFeedbackBox = document.getElementById("feeRevertFeedback");
    var primarySubmitBtn = document.getElementById("feePrimarySubmitBtn");

    var currentStudentPeriods = {};
    var currentStudentIdLoaded = 0;

    function getCsrfToken() {
      var meta = document.querySelector("meta[name='csrf-token']");
      if (meta && meta.getAttribute("content")) return meta.getAttribute("content");
      var inp = form && form.querySelector("input[name='csrf_token']");
      return inp ? inp.value : "";
    }

    function showRevertFeedback(msg, isError) {
      if (!revertFeedbackBox) return;
      if (!msg) {
        revertFeedbackBox.style.display = "none";
        revertFeedbackBox.textContent = "";
        revertFeedbackBox.classList.remove("is-error");
        return;
      }
      revertFeedbackBox.style.display = "block";
      revertFeedbackBox.textContent = (isError ? "⚠️ " : "✅ ") + msg;
      revertFeedbackBox.classList.toggle("is-error", !!isError);
    }

    function revertSingleMonthInline(info, triggerBtn) {
      if (!revertUrl || !currentStudentIdLoaded || !info || !info.month_year) return;
      var confirmMsg = "Revert " + info.month_year + " (" + currency + fmtAmt(info.amount) + ") back to Unpaid?" +
        (info.receipt_no ? "\nReceipt: " + info.receipt_no : "") +
        "\nIf other months share this receipt, they will remain Paid and the receipt total will update automatically.";
      var ask = (window.ASUI && window.ASUI.confirm)
        ? window.ASUI.confirm({ message: confirmMsg, danger: true })
        : Promise.resolve(false);
      ask.then(function (ok) {
        if (!ok) return;
        doRevertSingleMonthInline(info, triggerBtn);
      });
    }

    function doRevertSingleMonthInline(info, triggerBtn) {
      var prevTxt = triggerBtn.textContent;
      triggerBtn.disabled = true;
      triggerBtn.textContent = "Reverting...";
      showRevertFeedback("", false);
      fetch(revertUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "Accept": "application/json",
          "X-CSRFToken": getCsrfToken()
        },
        body: JSON.stringify({
          student_id: currentStudentIdLoaded,
          month: info.month_year,
          reason: "Reverted from Fee Update screen"
        })
      })
        .then(function (resp) {
          return resp.json().catch(function () { return { ok: false, error: "Unexpected server response." }; })
            .then(function (body) { return { status: resp.status, body: body }; });
        })
        .then(function (res) {
          if (!res.body || !res.body.ok) {
            triggerBtn.disabled = false;
            triggerBtn.textContent = prevTxt;
            showRevertFeedback((res.body && (res.body.error || res.body.message)) || "Could not revert month.", true);
            return;
          }
          if (res.body.status && res.body.status.periods) {
            currentStudentPeriods = res.body.status.periods;
          } else {
            delete currentStudentPeriods[info.month_year];
          }
          document.querySelectorAll(".fee-m-chk").forEach(function (cb) {
            if (cb.value === info.month_year) cb.checked = false;
          });
          applyPaidPillIndicators();
          updatePreview();
          showRevertFeedback(res.body.message || ("Reverted " + info.month_year + " back to unpaid."), false);
        })
        .catch(function () {
          triggerBtn.disabled = false;
          triggerBtn.textContent = prevTxt;
          showRevertFeedback("Network error while reverting fee month.", true);
        });
    }

    var MONTH_ORDER = [
      "January", "February", "March", "April", "May", "June",
      "July", "August", "September", "October", "November", "December"
    ];

    function fmtAmt(val) {
      var n = parseFloat(val || 0) || 0;
      return (Math.abs(n - Math.round(n)) < 0.005) ? String(Math.round(n)) : n.toFixed(2);
    }

    function applyPaidPillIndicators() {
      var y1 = parseInt((yearInput && yearInput.value) || String(baseYear), 10) || baseYear;
      var y1PaidList = [];
      var y1PaidSum = 0;

      document.querySelectorAll(".fee-month-pill").forEach(function (pill) {
        var cb = pill.querySelector("input[type='checkbox']");
        var sub = pill.querySelector(".fee-pill-sub");
        if (!cb) return;
        var info = currentStudentPeriods[cb.value] || null;
        var st = info ? String(info.status || "").toLowerCase() : "";
        var isPaid = (st === "paid");
        var isBreak = (st === "break" || st === "not attending");

        pill.classList.toggle("is-paid", isPaid);
        pill.classList.toggle("is-break", isBreak);

        if (sub) {
          if (isPaid) {
            sub.textContent = "✓ Paid " + currency + fmtAmt(info.amount);
            pill.title = cb.value + " — Already Paid " + currency + fmtAmt(info.amount) +
              (info.receipt_no ? (" (Receipt " + info.receipt_no + ")") : "") +
              (info.payment_mode ? (" via " + info.payment_mode) : "");
          } else if (isBreak) {
            sub.textContent = "⏸ " + (info.status || "Break");
            pill.title = cb.value + " — " + (info.status || "Break") + (info.notes ? (": " + info.notes) : "");
          } else {
            sub.textContent = "";
            pill.title = cb.value + " — Unpaid";
          }
        }

        if (isPaid && cb.getAttribute("data-yr-slot") === "1") {
          y1PaidSum += parseFloat(info.amount || 0) || 0;
          y1PaidList.push((cb.getAttribute("data-mname") || "").slice(0, 3) + " (" + currency + fmtAmt(info.amount) + ")");
        }
      });

      if (yearPaidStrip) {
        if (y1PaidList.length > 0) {
          yearPaidStrip.style.display = "block";
          yearPaidStrip.textContent = "✅ Already Paid in " + y1 + " (" + y1PaidList.length + " month" + (y1PaidList.length > 1 ? "s" : "") +
            " · Total " + currency + fmtAmt(y1PaidSum) + "): " + y1PaidList.join(", ");
        } else {
          yearPaidStrip.style.display = "none";
          yearPaidStrip.textContent = "";
        }
      }
    }

    function applyPaidRecordToInputs(recs) {
      if (!recs || !recs.length) return;
      if (recs.length === 1) {
        setAmountMode("per_month");
        if (tuitionInput) tuitionInput.value = recs[0].tuition_fee;
        if (busInput) busInput.value = recs[0].bus_fee || 0;
      } else {
        var sumT = 0;
        var sumB = 0;
        recs.forEach(function (r) {
          sumT += parseFloat(r.tuition_fee || 0) || 0;
          sumB += parseFloat(r.bus_fee || 0) || 0;
        });
        setAmountMode("combined");
        if (tuitionInput) tuitionInput.value = sumT.toFixed(2);
        if (busInput) busInput.value = sumB.toFixed(2);
      }
      var modeVal = recs[0].payment_mode || "";
      if (modeVal) {
        document.querySelectorAll(".fee-paymode-pill input[type='radio']").forEach(function (rd) {
          rd.checked = (rd.value === modeVal);
        });
      }
      updatePreview();
    }

    function renderSelectedPaidNotice(checkedBoxes) {
      if (!paidNoticeBox) return;
      var paidSelected = [];
      checkedBoxes.forEach(function (cb) {
        var info = currentStudentPeriods[cb.value];
        if (info && String(info.status || "").toLowerCase() === "paid") {
          paidSelected.push(info);
        }
      });

      if (primarySubmitBtn) {
        primarySubmitBtn.textContent = paidSelected.length > 0
          ? "✏️ Update Existing Fee & Generate Receipt"
          : "💳 Collect Fee & Generate Receipt";
      }

      if (!paidSelected.length) {
        paidNoticeBox.style.display = "none";
        paidNoticeBox.textContent = "";
        return;
      }

      var paidSum = 0;
      paidSelected.forEach(function (r) { paidSum += parseFloat(r.amount || 0) || 0; });

      paidNoticeBox.textContent = "";
      paidNoticeBox.style.display = "block";

      var head = document.createElement("div");
      head.className = "fee-paid-notice-head";

      var title = document.createElement("strong");
      title.textContent = "⚠️ Fee Already Paid for " + paidSelected.length + " Selected Month" +
        (paidSelected.length > 1 ? "s" : "") + " (Previously Paid: " + currency + fmtAmt(paidSum) + ")";
      head.appendChild(title);

      var loadBtn = document.createElement("button");
      loadBtn.type = "button";
      loadBtn.className = "as-btn as-btn-outline as-btn-sm";
      loadBtn.textContent = "↩️ Load Paid Amount to Edit";
      loadBtn.addEventListener("click", function () {
        applyPaidRecordToInputs(paidSelected);
      });
      head.appendChild(loadBtn);
      paidNoticeBox.appendChild(head);

      var ul = document.createElement("ul");
      ul.className = "fee-paid-notice-list";
      paidSelected.forEach(function (r) {
        var li = document.createElement("li");
        var detail = r.month_year + ": Already Paid " + currency + fmtAmt(r.amount);
        if (r.bus_fee > 0) {
          detail += " (Tuition " + currency + fmtAmt(r.tuition_fee) + " + Transport " + currency + fmtAmt(r.bus_fee) + ")";
        }
        detail += " via " + (r.payment_mode || "Cash");
        if (r.payment_date) detail += " on " + r.payment_date;
        if (r.receipt_no) detail += " · Receipt " + r.receipt_no;
        var textSpan = document.createElement("span");
        textSpan.textContent = detail;
        li.appendChild(textSpan);

        var actionsSpan = document.createElement("span");
        actionsSpan.className = "fee-paid-notice-actions";
        if (receiptUrlTpl && r.fee_id) {
          var a = document.createElement("a");
          a.href = receiptUrlTpl.replace("__ID__", String(r.fee_id));
          a.target = "_blank";
          a.style.fontWeight = "800";
          a.style.textDecoration = "underline";
          a.textContent = "View Receipt";
          actionsSpan.appendChild(a);
        }
        if (revertUrl && r.fee_id) {
          var revBtn = document.createElement("button");
          revBtn.type = "button";
          revBtn.className = "as-btn as-btn-danger as-btn-sm fee-revert-inline-btn";
          revBtn.textContent = "↩️ Revert " + r.month_year.split(" ")[0];
          revBtn.title = "Revert " + r.month_year + " back to unpaid";
          revBtn.addEventListener("click", function () {
            revertSingleMonthInline(r, revBtn);
          });
          actionsSpan.appendChild(revBtn);
        }
        if (actionsSpan.childNodes.length > 0) li.appendChild(actionsSpan);
        ul.appendChild(li);
      });
      paidNoticeBox.appendChild(ul);

      var hint = document.createElement("div");
      hint.style.marginTop = "6px";
      hint.style.fontSize = "0.76rem";
      hint.style.opacity = "0.9";
      hint.textContent = revertUrl
        ? "Submitting below updates the selected month(s), or click Revert to undo a wrongly paid month."
        : "Submitting below will update the existing payment record for the selected month(s) with the new amount.";
      paidNoticeBox.appendChild(hint);
    }

    function loadStudentFeeStatus(sid) {
      currentStudentPeriods = {};
      currentStudentIdLoaded = parseInt(sid || 0, 10) || 0;
      applyPaidPillIndicators();
      updatePreview();
      if (!currentStudentIdLoaded || !studentStatusTpl) return;
      var url = studentStatusTpl.replace("__ID__", String(currentStudentIdLoaded));
      fetch(url, { credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (resp) { return resp.ok ? resp.json() : null; })
        .then(function (data) {
          if (!data || !data.ok || parseInt(data.student_id || 0, 10) !== currentStudentIdLoaded) return;
          currentStudentPeriods = data.periods || {};
          applyPaidPillIndicators();
          updatePreview();
        })
        .catch(function () { /* non-blocking status preview */ });
    }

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
      applyPaidPillIndicators();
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
        if (cnt === 0) {
          totalMeta.textContent = "No month selected";
        } else {
          var names = checked.map(function (c) { return c.value; }).join(", ");
          totalMeta.textContent = cnt + " month(s) selected: " + names;
        }
      }
      if (totalAmt) {
        totalAmt.textContent = currency + total.toFixed(2);
      }
      renderSelectedPaidNotice(checked);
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
      document.querySelectorAll(".fee-m-chk").forEach(function (cb) { cb.checked = false; });
      showRevertFeedback("", false);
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
      loadStudentFeeStatus(s.id);
    }

    function clearSelectedStudent() {
      currentStudentPeriods = {};
      currentStudentIdLoaded = 0;
      document.querySelectorAll(".fee-m-chk").forEach(function (cb) { cb.checked = false; });
      showRevertFeedback("", false);
      if (studentIdInput) studentIdInput.value = "";
      if (detailsWrap) detailsWrap.style.display = "none";
      if (banner) banner.style.display = "none";
      if (pickerHint) pickerHint.style.display = "block";
      applyPaidPillIndicators();
      updatePreview();
      if (paidNoticeBox) { paidNoticeBox.style.display = "none"; paidNoticeBox.textContent = ""; }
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
          if (window.ASUI && window.ASUI.toast) window.ASUI.toast("Select at least one paid receipt checkbox below to print together on A4 sheets.", "warning");
          return;
        }
        window.open(batchPrintUrl + "?layout=" + encodeURIComponent(layout) + "&ids=" + encodeURIComponent(ids.join(",")), "_blank", "noopener,noreferrer");
      });
    });

    if (form) {
      form.addEventListener("submit", function (e) {
        if (!studentIdInput || !studentIdInput.value) {
          e.preventDefault();
          if (window.ASUI && window.ASUI.toast) window.ASUI.toast("Please search and select a student first.", "warning");
          var inp = document.getElementById("feePickerInput");
          if (inp) inp.focus();
          return;
        }
        var checkedBoxes = Array.prototype.slice.call(document.querySelectorAll(".fee-m-chk:checked"));
        if (!checkedBoxes.length) {
          e.preventDefault();
          if (window.ASUI && window.ASUI.toast) window.ASUI.toast("Please select at least one month first.", "warning");
          return;
        }
        var act = (actionInput && actionInput.value) || "save";
        if ((act === "clear_unpaid" || act === "revert_paid") && form.dataset.feeRevertConfirmed !== "1") {
          var paidSel = checkedBoxes
            .map(function (cb) { return currentStudentPeriods[cb.value]; })
            .filter(function (info) { return info && String(info.status || "").toLowerCase() === "paid"; });
          if (paidSel.length > 0 && revertUrl) {
            e.preventDefault();
            var pNames = paidSel.map(function (r) { return r.month_year + " (" + currency + fmtAmt(r.amount) + ")"; }).join(", ");
            var msg = "Revert paid fee record(s) back to Unpaid?\n\n" + pNames +
              "\n\nAny remaining months sharing the same receipt will stay Paid and recalculate automatically.";
            var ask = (window.ASUI && window.ASUI.confirm) ? window.ASUI.confirm({ message: msg, danger: true }) : Promise.resolve(false);
            ask.then(function (ok) {
              if (!ok) return;
              form.dataset.feeRevertConfirmed = "1";
              if (typeof form.requestSubmit === "function") form.requestSubmit();
              else form.submit();
            });
            return;
          }
        }
        delete form.dataset.feeRevertConfirmed;
      });
    }

    setAmountMode((modeSelect && modeSelect.value) || "per_month");
    syncSnapInputs();
    updatePreview();
  });
})();
