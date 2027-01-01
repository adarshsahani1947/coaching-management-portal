/* ============================================================================
   Interactive Customizable Sidebar (`js/core/sidebar.js`)
   - Expand / Collapse icon-only rail + mobile off-canvas drawer
   - Live navigation search
   - Collapsible navigation groups
   - Pin frequently used items to "Pinned" section
   - Hide / Show items + Restore Defaults modal
   - HTML5 drag-and-drop item reordering
   - Persists to server (`/api/ui/sidebar-prefs`) + localStorage fallback
   SECURITY NOTE: Hiding/showing items is UX-only; backend enforces all RBAC.
   ============================================================================ */
(function () {
  'use strict';

  var PREF_URL = '/api/ui/sidebar-prefs';
  var html = document.documentElement;
  var sidebar, roleKey, storageKey;
  var prefs = { collapsed: false, pinnedExpanded: true, pinned: [], hidden: [], order: [], collapsedGroups: [] };
  var hasStoredLocal = false;

  function loadLocal() {
    try {
      var raw = localStorage.getItem(storageKey);
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          hasStoredLocal = true;
          prefs = Object.assign(prefs, parsed);
          if (typeof parsed.pinnedExpanded !== 'boolean') {
            prefs.pinnedExpanded = parsed.collapsed === false;
          }
        }
      }
    } catch (e) {}
  }

  function isMobileViewport() {
    return window.innerWidth <= 1024;
  }

  function savePrefs() {
    try { localStorage.setItem(storageKey, JSON.stringify(prefs)); } catch (e) {}
    if (document.body.dataset.isLoggedIn === '1') {
      fetch(PREF_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(prefs)
      }).catch(function () {});
    }
  }

  function applyCollapsed(flag) {
    prefs.collapsed = !!flag;
    if (isMobileViewport()) {
      html.classList.remove('cmp-sidebar-collapsed');
    } else {
      html.classList.toggle('cmp-sidebar-collapsed', prefs.collapsed);
    }
    var btn = document.getElementById('cmpSidebarCollapseBtn');
    if (btn) {
      btn.textContent = prefs.collapsed ? '»' : '«';
      btn.setAttribute('title', prefs.collapsed ? 'Pin sidebar expanded' : 'Auto-shrink sidebar');
    }
  }

  function applyPrefsToDom() {
    if (!sidebar) return;
    applyCollapsed(prefs.collapsed);

    // Collapsed groups
    sidebar.querySelectorAll('[data-nav-group]').forEach(function (grp) {
      var gId = grp.getAttribute('data-nav-group');
      var body = grp.querySelector('.cmp-nav-group-items');
      if (body) body.classList.toggle('is-collapsed', prefs.collapsedGroups.indexOf(gId) !== -1);
    });

    // Hidden & pinned states
    var pinnedWrap = document.getElementById('cmpPinnedItems');
    var pinnedSection = document.getElementById('cmpPinnedSection');
    if (pinnedWrap) pinnedWrap.innerHTML = '';

    var items = Array.prototype.slice.call(sidebar.querySelectorAll('.cmp-nav-row[data-nav-id]'));
    items.forEach(function (item) {
      var id = item.getAttribute('data-nav-id');
      var isHidden = prefs.hidden.indexOf(id) !== -1;
      var isPinned = prefs.pinned.indexOf(id) !== -1;
      item.classList.toggle('is-hidden-pref', isHidden);
      var pinBtn = item.querySelector('.cmp-nav-pin-btn');
      if (pinBtn) {
        pinBtn.classList.toggle('is-pinned', isPinned);
        pinBtn.textContent = isPinned ? '★' : '☆';
        pinBtn.title = isPinned ? 'Unpin item' : 'Pin item';
      }
      if (isPinned && !isHidden && pinnedWrap) {
        var clone = item.cloneNode(true);
        clone.removeAttribute('draggable');
        clone.classList.remove('cmp-nav-item-src');
        var cp = clone.querySelector('.cmp-nav-pin-btn');
        if (cp) cp.addEventListener('click', function (ev) { ev.preventDefault(); ev.stopPropagation(); togglePin(id); });
        pinnedWrap.appendChild(clone);
      }
    });

    if (pinnedSection && pinnedWrap) {
      pinnedSection.style.display = pinnedWrap.children.length > 0 ? '' : 'none';
    }

    // Ordering within each group
    if (prefs.order && prefs.order.length) {
      sidebar.querySelectorAll('.cmp-nav-group-items').forEach(function (container) {
        var children = Array.prototype.slice.call(container.querySelectorAll('.cmp-nav-row[data-nav-id]'));
        children.sort(function (a, b) {
          var ia = prefs.order.indexOf(a.getAttribute('data-nav-id'));
          var ib = prefs.order.indexOf(b.getAttribute('data-nav-id'));
          if (ia === -1 && ib === -1) return 0;
          if (ia === -1) return 1;
          if (ib === -1) return -1;
          return ia - ib;
        });
        children.forEach(function (c) { container.appendChild(c); });
      });
    }
  }

  function togglePin(id) {
    var idx = prefs.pinned.indexOf(id);
    if (idx === -1) prefs.pinned.push(id);
    else prefs.pinned.splice(idx, 1);
    applyPrefsToDom();
    savePrefs();
  }

  function initDragAndDrop() {
    var dragged = null;
    sidebar.querySelectorAll('.cmp-nav-row[data-nav-id]').forEach(function (item) {
      item.setAttribute('draggable', 'true');
      item.addEventListener('dragstart', function (ev) {
        dragged = item;
        item.classList.add('is-dragging');
        if (ev.dataTransfer) { ev.dataTransfer.effectAllowed = 'move'; ev.dataTransfer.setData('text/plain', item.getAttribute('data-nav-id')); }
      });
      item.addEventListener('dragend', function () {
        item.classList.remove('is-dragging');
        dragged = null;
        prefs.order = Array.prototype.slice.call(sidebar.querySelectorAll('.cmp-nav-group-items .cmp-nav-row[data-nav-id]')).map(function (el) {
          return el.getAttribute('data-nav-id');
        });
        savePrefs();
      });
      item.addEventListener('dragover', function (ev) {
        ev.preventDefault();
        if (!dragged || dragged === item) return;
        if (dragged.parentNode !== item.parentNode) return;
        var rect = item.getBoundingClientRect();
        var after = (ev.clientY - rect.top) > rect.height / 2;
        item.parentNode.insertBefore(dragged, after ? item.nextSibling : item);
      });
    });
  }

  function initSearch() {
    var search = document.getElementById('cmpSidebarSearch');
    if (!search) return;
    search.addEventListener('input', function () {
      var q = (search.value || '').trim().toLowerCase();
      sidebar.querySelectorAll('[data-nav-group]').forEach(function (grp) {
        var visibleInGrp = 0;
        grp.querySelectorAll('.cmp-nav-row[data-nav-id]').forEach(function (item) {
          var id = item.getAttribute('data-nav-id');
          if (prefs.hidden.indexOf(id) !== -1) { item.style.display = 'none'; return; }
          var text = (item.textContent || '').toLowerCase();
          var match = !q || text.indexOf(q) !== -1;
          item.style.display = match ? '' : 'none';
          if (match) visibleInGrp++;
        });
        var body = grp.querySelector('.cmp-nav-group-items');
        if (body && q) body.classList.remove('is-collapsed');
        grp.style.display = (!q || visibleInGrp > 0) ? '' : 'none';
      });
    });
  }

  function openCustomizeModal() {
    var listEl = document.getElementById('cmpCustomizeNavList');
    if (!listEl || !sidebar) return;
    listEl.innerHTML = '';
    sidebar.querySelectorAll('.cmp-nav-group-items .cmp-nav-row[data-nav-id]').forEach(function (item) {
      var id = item.getAttribute('data-nav-id');
      var label = (item.getAttribute('data-tooltip') || item.textContent || id).trim();
      var row = document.createElement('label');
      row.className = 'as-switch-card';
      row.style.marginBottom = '8px';
      var span = document.createElement('span');
      span.style.fontWeight = '650';
      span.textContent = label;
      var controls = document.createElement('span');
      controls.style.cssText = 'display:flex;align-items:center;gap:12px;';
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = prefs.hidden.indexOf(id) === -1;
      cb.addEventListener('change', function () {
        var idx = prefs.hidden.indexOf(id);
        if (!cb.checked && idx === -1) prefs.hidden.push(id);
        if (cb.checked && idx !== -1) prefs.hidden.splice(idx, 1);
        applyPrefsToDom();
        savePrefs();
      });
      var pinBtn = document.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'cmp-btn cmp-btn-sm ' + (prefs.pinned.indexOf(id) !== -1 ? 'cmp-btn-primary' : 'cmp-btn-secondary');
      pinBtn.textContent = prefs.pinned.indexOf(id) !== -1 ? '★ Pinned' : '☆ Pin';
      pinBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        togglePin(id);
        pinBtn.className = 'cmp-btn cmp-btn-sm ' + (prefs.pinned.indexOf(id) !== -1 ? 'cmp-btn-primary' : 'cmp-btn-secondary');
        pinBtn.textContent = prefs.pinned.indexOf(id) !== -1 ? '★ Pinned' : '☆ Pin';
      });
      controls.appendChild(pinBtn);
      controls.appendChild(cb);
      row.appendChild(span);
      row.appendChild(controls);
      listEl.appendChild(row);
    });
    if (window.CMPUI) window.CMPUI.openModal('cmpCustomizeNavModal');
  }

  function restoreDefaults() {
    prefs = { collapsed: false, pinnedExpanded: true, pinned: [], hidden: [], order: [], collapsedGroups: [] };
    try { localStorage.removeItem(storageKey); } catch (e) {}
    applyPrefsToDom();
    savePrefs();
    if (window.CMPUI) window.CMPUI.toast('Navigation restored to defaults.', 'success');
    openCustomizeModal();
  }

  document.addEventListener('DOMContentLoaded', function () {
    sidebar = document.getElementById('cmpSidebar');
    if (!sidebar) return;
    roleKey = (document.body.dataset.activeRole || 'user').toLowerCase();
    storageKey = 'cmp_sidebar_prefs_' + roleKey;

    loadLocal();
    if (isMobileViewport()) {
      html.classList.remove('cmp-mobile-nav-open');
      html.classList.remove('cmp-sidebar-collapsed');
    } else if (!hasStoredLocal) {
      var serverPrefCollapsed = (html.getAttribute('data-as-sidebar') || '').toLowerCase() === 'collapsed';
      prefs.collapsed = serverPrefCollapsed;
      prefs.pinnedExpanded = !serverPrefCollapsed;
    }
    applyPrefsToDom();

    // Sync server prefs silently
    if (document.body.dataset.isLoggedIn === '1') {
      fetch(PREF_URL)
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (d && d.ok && d.prefs && typeof d.prefs === 'object') {
            var serverHasCollapsed = Object.prototype.hasOwnProperty.call(d.prefs, 'collapsed');
            prefs = Object.assign(prefs, d.prefs);
            if (!serverHasCollapsed && !hasStoredLocal) {
              var cfgCollapsed = (html.getAttribute('data-as-sidebar') || '').toLowerCase() === 'collapsed';
              prefs.collapsed = cfgCollapsed;
              prefs.pinnedExpanded = !cfgCollapsed;
            }
            applyPrefsToDom();
          }
        }).catch(function () {});
    }

    // Collapse / pin-expand rail button (desktop only)
    var colBtn = document.getElementById('cmpSidebarCollapseBtn');
    if (colBtn) {
      colBtn.addEventListener('click', function () {
        var nextCollapsed = !prefs.collapsed;
        prefs.pinnedExpanded = !nextCollapsed;
        applyCollapsed(nextCollapsed);
        savePrefs();
      });
    }

    // Auto-shrink on desktop when clicking inside main content (unless pinned open)
    var mainEl = document.getElementById('mainContent');
    if (mainEl) {
      mainEl.addEventListener('click', function () {
        if (!isMobileViewport() && !prefs.pinnedExpanded && !prefs.collapsed) {
          applyCollapsed(true);
        }
      });
    }

    // Mobile drawer toggle, backdrop, nav link close, Escape, and resize handling
    var mobBtn = document.getElementById('cmpMobileMenuBtn');
    var bd = document.getElementById('cmpSidebarBackdrop');
    if (mobBtn) mobBtn.addEventListener('click', function () { html.classList.toggle('cmp-mobile-nav-open'); });
    if (bd) bd.addEventListener('click', function () { html.classList.remove('cmp-mobile-nav-open'); });
    sidebar.addEventListener('click', function (ev) {
      if (isMobileViewport() && ev.target.closest('a.cmp-nav-item') && !ev.target.closest('.cmp-nav-pin-btn')) {
        html.classList.remove('cmp-mobile-nav-open');
      }
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && html.classList.contains('cmp-mobile-nav-open')) {
        html.classList.remove('cmp-mobile-nav-open');
      }
    });
    window.addEventListener('resize', function () {
      if (isMobileViewport()) {
        html.classList.remove('cmp-sidebar-collapsed');
      } else {
        html.classList.remove('cmp-mobile-nav-open');
        applyCollapsed(prefs.collapsed);
      }
    });

    // Collapsible group headers
    sidebar.querySelectorAll('.cmp-nav-section-head[data-toggle-group]').forEach(function (head) {
      head.addEventListener('click', function () {
        var gId = head.getAttribute('data-toggle-group');
        var idx = prefs.collapsedGroups.indexOf(gId);
        if (idx === -1) prefs.collapsedGroups.push(gId);
        else prefs.collapsedGroups.splice(idx, 1);
        applyPrefsToDom();
        savePrefs();
      });
    });

    // Pin buttons inside sidebar items
    sidebar.querySelectorAll('.cmp-nav-pin-btn').forEach(function (btn) {
      btn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var navId = btn.getAttribute('data-pin-nav-id');
        if (!navId) {
          var item = btn.closest('.cmp-nav-row[data-nav-id], .cmp-nav-item[data-nav-id]');
          navId = item ? item.getAttribute('data-nav-id') : '';
        }
        if (navId) togglePin(navId);
      });
    });

    // Customize modal & restore button
    var custBtn = document.getElementById('cmpOpenCustomizeNav');
    if (custBtn) custBtn.addEventListener('click', openCustomizeModal);
    var resetBtn = document.getElementById('cmpRestoreNavDefaults');
    if (resetBtn) resetBtn.addEventListener('click', restoreDefaults);

    initDragAndDrop();
    initSearch();
  });
})();
