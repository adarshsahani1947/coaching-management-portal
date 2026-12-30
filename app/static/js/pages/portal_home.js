/* Portal Home Role Switcher & OTP Recovery/Reset (`js/pages/portal_home.js`) */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    var root = document.getElementById("portalHomeRoot");
    if (!root) return;

    var endpoints = {
      recoverSearch: root.getAttribute("data-recover-search") || "",
      recoverResend: root.getAttribute("data-recover-resend") || "",
      recoverVerify: root.getAttribute("data-recover-verify") || "",
      resetSearch: root.getAttribute("data-reset-search") || "",
      resetResend: root.getAttribute("data-reset-resend") || "",
      resetVerify: root.getAttribute("data-reset-verify") || "",
      resetConfirm: root.getAttribute("data-reset-confirm") || ""
    };

    var esc = function (v) {
      return String(v || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    };

    var roleTabs = document.querySelectorAll("[data-role-tab]");
    roleTabs.forEach(function (btn) {
      btn.addEventListener("click", function () {
        roleTabs.forEach(function (b) { b.classList.remove("is-active"); });
        btn.classList.add("is-active");
        var r = btn.dataset.roleTab;
        var lr = document.getElementById("asLoginRole");
        var rr = document.getElementById("recRole");
        var sr = document.getElementById("rstRole");
        if (lr) lr.value = r;
        if (rr) rr.value = r;
        if (sr) sr.value = r;
        var lu = document.getElementById("loginUsername");
        if (lu) {
          var isHi = document.documentElement.lang === "hi";
          var ph = {
            student: isHi ? "प्रवेश संख्या, यूज़रनेम या मोबाइल" : "Admission No, Username, or Mobile",
            teacher: isHi ? "शिक्षक यूज़रनेम या मोबाइल" : "Faculty Username or Mobile",
            admin: isHi ? "प्रशासक यूज़रनेम" : "Admin Username"
          };
          lu.placeholder = ph[r] || ph.student;
        }
      });
    });

    function bindOtpBtn(inpId, btnId) {
      var inp = document.getElementById(inpId);
      var btn = document.getElementById(btnId);
      if (!inp || !btn) return;
      var sync = function () { btn.disabled = !/^\d{6}$/.test((inp.value || "").trim()); };
      inp.addEventListener("input", sync);
      sync();
    }
    bindOtpBtn("recOtp", "recVerifyBtn");
    bindOtpBtn("rstOtp", "rstVerifyBtn");

    function postJson(url, payload) {
      return fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      }).then(function (r) { return r.json(); });
    }

    var recSend = document.getElementById("recSendOtpBtn");
    if (recSend && endpoints.recoverSearch) {
      recSend.addEventListener("click", function () {
        var out = document.getElementById("recResult");
        if (out) out.innerHTML = "";
        postJson(endpoints.recoverSearch, {
          role: document.getElementById("recRole").value,
          method: "auto",
          query: document.getElementById("recQuery").value.trim(),
          channel: document.getElementById("recChannel").value
        }).then(function (d) {
          if (!d.ok) {
            if (out) out.innerHTML = '<div class="as-alert as-alert-danger">' + esc(d.error) + "</div>";
            return;
          }
          document.getElementById("recInfo").textContent = d.delivery_message || "If an account matches, a 6-digit OTP has been sent.";
          document.getElementById("recStep2").style.display = "block";
        });
      });
    }

    var recResend = document.getElementById("recResendBtn");
    if (recResend && endpoints.recoverResend) {
      recResend.addEventListener("click", function () {
        postJson(endpoints.recoverResend, {
          channel: document.getElementById("recChannel").value
        }).then(function (d) {
          document.getElementById("recInfo").textContent = d.delivery_message || d.error || "OTP resent.";
        });
      });
    }

    var recVerify = document.getElementById("recVerifyBtn");
    if (recVerify && endpoints.recoverVerify) {
      recVerify.addEventListener("click", function () {
        var out = document.getElementById("recResult");
        postJson(endpoints.recoverVerify, {
          otp: document.getElementById("recOtp").value.trim()
        }).then(function (d) {
          if (!d.ok) {
            if (out) out.innerHTML = '<div class="as-alert as-alert-danger">' + esc(d.error) + "</div>";
            return;
          }
          if (out) out.innerHTML = '<div class="as-alert as-alert-success"><div><strong>Username:</strong> <code>' + esc(d.username) + "</code></div></div>";
          var lu = document.getElementById("loginUsername");
          if (lu) lu.value = d.username || "";
        });
      });
    }

    var rstStart = document.getElementById("btnRstStart");
    if (rstStart && endpoints.resetSearch) {
      rstStart.addEventListener("click", function () {
        var out = document.getElementById("rstResult");
        if (out) out.innerHTML = "";
        postJson(endpoints.resetSearch, {
          role: document.getElementById("rstRole").value,
          identifier: document.getElementById("rstIdent").value.trim(),
          method: "otp",
          channel: document.getElementById("rstChannel").value
        }).then(function (d) {
          if (!d.ok) {
            if (out) out.innerHTML = '<div class="as-alert as-alert-danger">' + esc(d.error) + "</div>";
            return;
          }
          document.getElementById("rstInfo").textContent = d.delivery_message || "If an account matches, a reset OTP has been sent.";
          document.getElementById("rstStep2").style.display = "block";
        });
      });
    }

    var rstResend = document.getElementById("rstResendBtn");
    if (rstResend && endpoints.resetResend) {
      rstResend.addEventListener("click", function () {
        postJson(endpoints.resetResend, {
          channel: document.getElementById("rstChannel").value
        }).then(function (d) {
          document.getElementById("rstInfo").textContent = d.delivery_message || d.error || "OTP resent.";
        });
      });
    }

    var rstVerify = document.getElementById("rstVerifyBtn");
    if (rstVerify && endpoints.resetVerify) {
      rstVerify.addEventListener("click", function () {
        var out = document.getElementById("rstResult");
        postJson(endpoints.resetVerify, {
          otp: document.getElementById("rstOtp").value.trim()
        }).then(function (d) {
          if (!d.ok) {
            if (out) out.innerHTML = '<div class="as-alert as-alert-danger">' + esc(d.error) + "</div>";
            return;
          }
          document.getElementById("rstStep3").style.display = "block";
          if (out) out.innerHTML = '<div class="as-alert as-alert-success">' + esc(d.message) + "</div>";
        });
      });
    }

        var rstConfirm = document.getElementById("rstConfirmBtn");
        if (rstConfirm && endpoints.resetConfirm) {
          rstConfirm.addEventListener("click", function () {
            var out = document.getElementById("rstResult");
            postJson(endpoints.resetConfirm, {
              new_password: document.getElementById("rstNewPw").value,
              confirm_password: document.getElementById("rstConfirmPw").value
            }).then(function (d) {
              if (!d.ok) {
                if (out) out.innerHTML = '<div class="as-alert as-alert-danger">' + esc(d.error) + "</div>";
                return;
              }
              if (out) out.innerHTML = '<div class="as-alert as-alert-success">' + esc(d.message) + "</div>";
              document.getElementById("rstStep2").style.display = "none";
              document.getElementById("rstStep3").style.display = "none";
            });
          });
        }

        // Quick QR / Token Verification form on versatile landing page
        var qvForm = document.getElementById("quickVerifyForm");
        if (qvForm) {
          qvForm.addEventListener("submit", function (ev) {
            ev.preventDefault();
            var kindEl = document.getElementById("quickVerifyKind");
            var tokEl = document.getElementById("quickVerifyToken");
            var errEl = document.getElementById("quickVerifyErr");
            var kind = kindEl ? kindEl.value : "receipt";
            var tok = tokEl ? tokEl.value.trim() : "";
            if (!tok || tok.length < 4 || !/^[A-Za-z0-9._-]+$/.test(tok)) {
              if (errEl) {
                errEl.style.display = "block";
                errEl.textContent = "Please enter a valid verification token (letters, digits, -, _).";
              }
              return;
            }
            if (errEl) errEl.style.display = "none";
            var base = kind === "admit" ? "/verify/admit/" : "/verify/receipt/";
            window.location.href = base + encodeURIComponent(tok);
          });
        }
  });
})();
