/* Modern 4-Role Portal Home Switcher (`js/pages/portal_home.js`) */
(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', function () {
    var tabs = document.querySelectorAll('[data-role-tab]');
    var panels = document.querySelectorAll('[data-role-panel]');
    function activate(role) {
      tabs.forEach(function (t) {
        var active = t.getAttribute('data-role-tab') === role;
        t.classList.toggle('is-active', active);
        t.setAttribute('aria-selected', active ? 'true' : 'false');
      });
      panels.forEach(function (p) {
        p.style.display = p.getAttribute('data-role-panel') === role ? '' : 'none';
      });
    }
    tabs.forEach(function (t) {
      t.addEventListener('click', function () {
        activate(t.getAttribute('data-role-tab'));
      });
    });
    var params = new URLSearchParams(window.location.search);
    var pre = (params.get('role') || 'student').toLowerCase();
    if (pre === 'admin' || pre === 'teacher' || pre === 'student') {
      activate(pre);
    } else if (tabs.length) {
      activate(tabs[0].getAttribute('data-role-tab'));
    }
  });
})();
