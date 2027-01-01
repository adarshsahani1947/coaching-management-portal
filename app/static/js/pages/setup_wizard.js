/**
 * First-Time Web UI Setup Wizard (`app/static/js/pages/setup_wizard.js`)
 */
(function () {
  'use strict';

  var step = 1;
  var maxStep = 4;

  function esc(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function renderReview() {
    var box = document.getElementById('setupReviewSummary');
    if (!box) return;
    var val = function (id) { var el = document.getElementById(id); return el ? el.value.trim() : ''; };
    var modCount = document.querySelectorAll('.setup-mod-card input:checked').length;
    var preset = (document.querySelector('input[name="theme_preset"]:checked') || {}).value || 'indigo';
    box.innerHTML =
      '<div><strong>Admin Username:</strong><br/>@' + esc(val('suAdminUser')) + '</div>' +
      '<div><strong>Admin Name:</strong><br/>' + esc(val('suAdminName')) + '</div>' +
      '<div><strong>Password Change:</strong><br/>' + (val('suNewPw') ? 'Will be rotated securely' : 'Keep existing') + '</div>' +
      '<div><strong>Institute:</strong><br/>' + esc(val('suInstFull') || val('suInstShort')) + '</div>' +
      '<div><strong>Session / Lang:</strong><br/>' + esc(val('suSession')) + ' &bull; ' + esc(val('suLang').toUpperCase()) + '</div>' +
      '<div><strong>Theme / Modules:</strong><br/>' + esc(val('suThemeMode')) + ' / ' + esc(preset) + ' &bull; ' + modCount + ' active</div>';
  }

  function showStep(n) {
    step = Math.max(1, Math.min(maxStep, n));
    document.querySelectorAll('.setup-panel').forEach(function (p) {
      p.classList.toggle('is-active', Number(p.getAttribute('data-step-panel')) === step);
    });
    document.querySelectorAll('.setup-step-pill').forEach(function (b) {
      var sn = Number(b.getAttribute('data-step'));
      b.classList.toggle('is-active', sn === step);
      b.classList.toggle('is-done', sn < step);
    });
    var prev = document.getElementById('setupPrevBtn');
    var next = document.getElementById('setupNextBtn');
    var fin = document.getElementById('setupFinishBtn');
    if (prev) prev.style.visibility = step === 1 ? 'hidden' : 'visible';
    if (next) next.style.display = step === maxStep ? 'none' : 'inline-flex';
    if (fin) fin.style.display = step === maxStep ? 'inline-flex' : 'none';
    if (step === 4) renderReview();
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  document.querySelectorAll('.setup-step-pill').forEach(function (b) {
    b.addEventListener('click', function () { showStep(Number(b.getAttribute('data-step'))); });
  });
  var prevBtn = document.getElementById('setupPrevBtn');
  var nextBtn = document.getElementById('setupNextBtn');
  var wizardForm = document.getElementById('setupWizardForm');
  function validateAllPanels() {
    if (!wizardForm) return true;
    var requiredEls = wizardForm.querySelectorAll('input[required], select[required], textarea[required]');
    for (var i = 0; i < requiredEls.length; i++) {
      var el = requiredEls[i];
      if (!el.checkValidity()) {
        var panel = el.closest('.setup-panel');
        if (panel) {
          showStep(Number(panel.getAttribute('data-step-panel')) || 1);
        }
        setTimeout(function () { try { el.focus(); el.reportValidity(); } catch (e) {} }, 40);
        return false;
      }
    }
    return true;
  }
  function validateCurrentPanel() {
    var activePanel = document.querySelector('.setup-panel.is-active');
    if (!activePanel) return true;
    var reqs = activePanel.querySelectorAll('input[required], select[required], textarea[required]');
    for (var i = 0; i < reqs.length; i++) {
      if (!reqs[i].checkValidity()) {
        reqs[i].focus();
        reqs[i].reportValidity();
        return false;
      }
    }
    return true;
  }
  if (prevBtn) prevBtn.addEventListener('click', function () { showStep(step - 1); });
  if (nextBtn) nextBtn.addEventListener('click', function () { if (validateCurrentPanel()) showStep(step + 1); });
  if (wizardForm) {
    wizardForm.addEventListener('submit', function (ev) {
      if (!validateAllPanels()) {
        ev.preventDefault();
      }
    });
  }

  // Live password strength indicator
  var pwInp = document.getElementById('suNewPw');
  var pwBar = document.getElementById('setupPwBar');
  var pwTxt = document.getElementById('setupPwText');
  if (pwInp && pwBar && pwTxt) {
    pwInp.addEventListener('input', function () {
      var p = pwInp.value;
      var score = 0;
      if (p.length >= 8) score++;
      if (p.length >= 12) score++;
      if (/[A-Z]/.test(p) && /[a-z]/.test(p)) score++;
      if (/\d/.test(p)) score++;
      if (/[^A-Za-z0-9]/.test(p)) score++;
      var pct = Math.min(100, score * 20);
      var col = score <= 2 ? '#ef4444' : (score <= 3 ? '#f59e0b' : '#10b981');
      pwBar.style.width = p ? (pct + '%') : '0%';
      pwBar.style.background = col;
      pwTxt.textContent = p ? (score <= 2 ? 'Weak — add length, numbers & symbols' : (score <= 3 ? 'Good password' : 'Strong password ✓')) : '';
    });
  }

  showStep(1);
})();
