/**
 * Live GK & Math AI Assistant (`app/static/js/ai_assistant.js`)
 *  - Hindi default (`hi`), switchable to English (`en`) or Bilingual (`both`)
 *  - Powered by live backend GK search (Hindi/English Wikipedia + DuckDuckGo) + optional LLM
 *  - Draggable Floating FAB & Draggable Drawer (mouse + touch, persisted in localStorage)
 *  - Auto-shrinks & turns translucent when idle (restores on hover/touch/focus)
 */
(function () {
  'use strict';

  const FAB_POS_KEY = 'cmp_ai_fab_pos_v1';
  const LANG_KEY = 'cmp_ai_lang_v1';
  const DOCK_KEY = 'cmp_ai_dock_v1';
  const IDLE_MS = 3500;

  let currentLang = 'hi';
  let idleTimer = null;
  let lastPrompt = '';
  let isBusy = false;

  const SUGGESTIONS = {
    hi: [
      'बिहार की प्रमुख नदियाँ',
      '1857 की क्रांति',
      'अनुच्छेद 32 क्या है?',
      'चंपारण सत्याग्रह',
      'solve 2x + 5 = 13',
      '15% of 800',
    ],
    en: [
      'Champaran Satyagraha',
      'Article 32 Indian Constitution',
      'Ganga River',
      'Revolt of 1857',
      'solve 2x + 5 = 13',
      '15% of 800',
    ],
    both: [
      'चंपारण सत्याग्रह',
      'Article 32',
      'Bihar',
      'solve 3x + 7 = 22',
    ],
  };

  function getCsrf() {
    const m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : '';
  }

  function loadPref(key, fallback) {
    try { return localStorage.getItem(key) || fallback; } catch (_) { return fallback; }
  }
  function savePref(key, val) {
    try { localStorage.setItem(key, val); } catch (_) {}
  }

  function setStatus(text) {
    const el = document.getElementById('asAiStatusPill');
    if (el) el.textContent = text;
  }

  function renderSuggestions() {
    const box = document.getElementById('asAiSuggestions');
    if (!box) return;
    box.innerHTML = '';
    (SUGGESTIONS[currentLang] || SUGGESTIONS.hi).forEach(txt => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'as-ai-chip';
      btn.textContent = txt;
      btn.addEventListener('click', () => {
        const inp = document.getElementById('asAiInput');
        if (inp) { inp.value = txt; handleSend(); }
      });
      box.appendChild(btn);
    });
  }

  function setLang(lang) {
    if (lang !== 'hi' && lang !== 'en' && lang !== 'both') lang = 'hi';
    currentLang = lang;
    savePref(LANG_KEY, lang);
    document.querySelectorAll('[data-ai-lang]').forEach(btn => {
      btn.classList.toggle('is-active', btn.getAttribute('data-ai-lang') === lang);
    });
    const inp = document.getElementById('asAiInput');
    const sendBtn = document.getElementById('asAiSendBtn');
    if (inp) {
      inp.placeholder = lang === 'en'
        ? 'Ask any GK question, topic, or math (e.g. Revolt of 1857)...'
        : (lang === 'both'
          ? 'Ask in Hindi or English (reply in HI+EN)...'
          : 'GK प्रश्न, विषय या गणित पूछें (जैसे: 1857 की क्रांति)...');
    }
    if (sendBtn) sendBtn.textContent = lang === 'en' ? 'Send' : 'भेजें';
    const labelMap = { hi: 'Live GK Search • हिंदी', en: 'Live GK Search • English', both: 'Live GK Search • HI + EN' };
    setStatus(labelMap[lang] || labelMap.hi);
    renderSuggestions();
  }

  function appendMsg(role, text, badge, sources) {
    const box = document.getElementById('asAiMessages');
    if (!box) return null;
    const card = document.createElement('div');
    card.className = 'as-ai-msg ' + (role === 'user' ? 'as-ai-msg-user' : 'as-ai-msg-bot');

    if (role !== 'user' && badge) {
      const b = document.createElement('div');
      b.className = 'as-ai-msg-badge';
      b.textContent = badge;
      card.appendChild(b);
    }
    const body = document.createElement('div');
    body.textContent = text;
    card.appendChild(body);

    if (role !== 'user' && Array.isArray(sources) && sources.length) {
      const sBox = document.createElement('div');
      sBox.className = 'as-ai-sources';
      sources.slice(0, 3).forEach(s => {
        if (!s || !s.url) return;
        const a = document.createElement('a');
        a.href = s.url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.textContent = '🔗 ' + (s.title || s.url);
        sBox.appendChild(a);
      });
      card.appendChild(sBox);
    }

    if (role !== 'user') {
      const acts = document.createElement('div');
      acts.className = 'as-ai-msg-actions';
      const copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'as-ai-copy-btn';
      copyBtn.textContent = currentLang === 'en' ? 'Copy' : 'कॉपी';
      copyBtn.addEventListener('click', () => {
        if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
        copyBtn.textContent = '✓';
        setTimeout(() => { copyBtn.textContent = currentLang === 'en' ? 'Copy' : 'कॉपी'; }, 1200);
      });
      acts.appendChild(copyBtn);
      card.appendChild(acts);
    }

    box.appendChild(card);
    box.scrollTop = box.scrollHeight;
    return card;
  }

  function showGreeting() {
    const box = document.getElementById('asAiMessages');
    if (!box || box.children.length > 0) return;
    if (currentLang === 'en') {
      appendMsg('bot', 'Hello! Ask any GK question (History, Geography, Polity, Science, Bihar GK) or math problem. I search live sources and answer instantly.', 'Live GK AI • Ready');
    } else {
      appendMsg('bot', 'नमस्ते! कोई भी GK प्रश्न (इतिहास, भूगोल, संविधान, विज्ञान, बिहार GK) या गणित प्रश्न पूछें — मैं लाइव वेब स्रोत से खोजकर तुरंत हिंदी (या English / HI+EN) में उत्तर दूँगा।', 'लाइव GK AI • तैयार');
    }
  }

  async function handleSend() {
    if (isBusy) return;
    const inp = document.getElementById('asAiInput');
    const q = (inp ? inp.value : '').trim();
    if (!q) return;
    lastPrompt = q;
    if (inp) inp.value = '';
    appendMsg('user', q);

    // Quick client-side math fallback only for calculus if ASMathEngine is loaded
    if (/\b(d\/dx|derivative|integrate)\b/i.test(q) && window.ASMathEngine && typeof window.ASMathEngine.solve === 'function') {
      try {
        const mRes = window.ASMathEngine.solve(q);
        if (mRes && mRes.ok && mRes.formatted) {
          appendMsg('bot', mRes.formatted, 'Math Engine • Step-by-Step');
          return;
        }
      } catch (_) {}
    }

    isBusy = true;
    const sendBtn = document.getElementById('asAiSendBtn');
    if (sendBtn) sendBtn.disabled = true;
    const waitEl = appendMsg('bot', currentLang === 'en' ? 'Searching live sources…' : 'लाइव स्रोत से खोज रहा हूँ…', '⏳ Live Search');

    try {
      const resp = await fetch('/ai/api/server-chat', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': getCsrf(),
        },
        body: JSON.stringify({ query: q, lang: currentLang }),
      });
      if (waitEl) waitEl.remove();
      if (resp.status === 401) {
        appendMsg('bot', currentLang === 'en' ? 'Please sign in to use the Live GK AI Assistant.' : 'लाइव GK AI सहायक उपयोग करने के लिए कृपया लॉगिन करें।', 'Auth Notice');
        return;
      }
      const data = await resp.json();
      const d = (data && data.data) || {};
      appendMsg('bot', d.reply || (currentLang === 'en' ? 'No answer found.' : 'उत्तर नहीं मिला।'), d.badge || 'Live GK AI', d.sources || []);
      if (d.badge) setStatus(d.badge);
    } catch (_) {
      if (waitEl) waitEl.remove();
      appendMsg('bot', currentLang === 'en' ? 'Network error reaching Live GK AI.' : 'नेटवर्क त्रुटि — कृपया पुनः प्रयास करें।', 'Notice');
    } finally {
      isBusy = false;
      if (sendBtn) sendBtn.disabled = false;
    }
  }

  /* ---- Draggable FAB + Auto-Idle Transparency ---- */
  function clampFabPos(x, y, fab) {
    const rect = fab.getBoundingClientRect();
    const maxX = Math.max(8, window.innerWidth - rect.width - 8);
    const maxY = Math.max(8, window.innerHeight - rect.height - 8);
    return {
      x: Math.min(Math.max(8, x), maxX),
      y: Math.min(Math.max(8, y), maxY),
    };
  }

  function applyFabPos(fab, pos) {
    if (!pos || typeof pos.x !== 'number' || typeof pos.y !== 'number') return;
    const c = clampFabPos(pos.x, pos.y, fab);
    fab.style.left = c.x + 'px';
    fab.style.top = c.y + 'px';
    fab.style.right = 'auto';
    fab.style.bottom = 'auto';
  }

  function resetFabAndDrawer() {
    const fab = document.getElementById('asAiFab');
    const drawer = document.getElementById('asAiDrawer');
    if (fab) {
      fab.style.left = ''; fab.style.top = ''; fab.style.right = '16px'; fab.style.bottom = '16px';
    }
    if (drawer) {
      drawer.style.left = ''; drawer.style.top = ''; drawer.style.right = '16px'; drawer.style.bottom = '68px';
      drawer.classList.remove('is-dock-left');
    }
    try { localStorage.removeItem(FAB_POS_KEY); localStorage.removeItem(DOCK_KEY); } catch (_) {}
  }

  function wakeFab(fab) {
    if (!fab) return;
    fab.classList.remove('is-idle');
    clearTimeout(idleTimer);
    const drawer = document.getElementById('asAiDrawer');
    if (drawer && drawer.classList.contains('is-open')) return;
    idleTimer = setTimeout(() => {
      if (drawer && drawer.classList.contains('is-open')) return;
      if (!fab.classList.contains('is-dragging')) fab.classList.add('is-idle');
    }, IDLE_MS);
  }

  function initDraggableFab(fab, drawer) {
    // Restore saved position
    try {
      const saved = JSON.parse(loadPref(FAB_POS_KEY, 'null'));
      if (saved) applyFabPos(fab, saved);
    } catch (_) {}

    let dragging = false;
    let moved = false;
    let startX = 0, startY = 0, origX = 0, origY = 0;

    fab.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 && e.pointerType === 'mouse') return;
      wakeFab(fab);
      dragging = true;
      moved = false;
      const r = fab.getBoundingClientRect();
      startX = e.clientX;
      startY = e.clientY;
      origX = r.left;
      origY = r.top;
      fab.setPointerCapture(e.pointerId);
    });

    fab.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;
      if (!moved && Math.hypot(dx, dy) >= 6) {
        moved = true;
        fab.classList.add('is-dragging');
      }
      if (moved) {
        applyFabPos(fab, { x: origX + dx, y: origY + dy });
      }
    });

    const endDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      fab.classList.remove('is-dragging');
      try { fab.releasePointerCapture(e.pointerId); } catch (_) {}
      if (moved) {
        const r = fab.getBoundingClientRect();
        savePref(FAB_POS_KEY, JSON.stringify({ x: Math.round(r.left), y: Math.round(r.top) }));
        fab.dataset.justDragged = '1';
        setTimeout(() => { delete fab.dataset.justDragged; }, 120);
      }
      wakeFab(fab);
    };
    fab.addEventListener('pointerup', endDrag);
    fab.addEventListener('pointercancel', endDrag);

    fab.addEventListener('mouseenter', () => wakeFab(fab));
    fab.addEventListener('focus', () => wakeFab(fab));
    fab.addEventListener('mouseleave', () => wakeFab(fab));

    window.addEventListener('resize', () => {
      if (fab.style.left) {
        const r = fab.getBoundingClientRect();
        applyFabPos(fab, { x: r.left, y: r.top });
      }
    });

    // Initial auto-idle shrink & transparency after IDLE_MS
    wakeFab(fab);

    fab.addEventListener('click', () => {
      if (fab.dataset.justDragged === '1') return;
      const open = drawer.classList.toggle('is-open');
      if (open) {
        clearTimeout(idleTimer);
        fab.classList.remove('is-idle');
        showGreeting();
        const inp = document.getElementById('asAiInput');
        if (inp) setTimeout(() => inp.focus(), 60);
      } else {
        wakeFab(fab);
      }
    });
  }

  function initDraggableDrawer(drawer) {
    const head = document.getElementById('asAiDragHead');
    if (!head) return;
    if (loadPref(DOCK_KEY, 'right') === 'left') drawer.classList.add('is-dock-left');

    let dragging = false, startX = 0, startY = 0, origX = 0, origY = 0;
    head.addEventListener('pointerdown', (e) => {
      if (window.innerWidth <= 640 || e.target.closest('button')) return;
      dragging = true;
      const r = drawer.getBoundingClientRect();
      startX = e.clientX;
      startY = e.clientY;
      origX = r.left;
      origY = r.top;
      drawer.classList.remove('is-dock-left');
      head.setPointerCapture(e.pointerId);
    });
    head.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const r = drawer.getBoundingClientRect();
      const nx = Math.min(Math.max(8, origX + (e.clientX - startX)), Math.max(8, window.innerWidth - r.width - 8));
      const ny = Math.min(Math.max(8, origY + (e.clientY - startY)), Math.max(8, window.innerHeight - r.height - 8));
      drawer.style.left = nx + 'px';
      drawer.style.top = ny + 'px';
      drawer.style.right = 'auto';
      drawer.style.bottom = 'auto';
    });
    const stop = (e) => {
      if (!dragging) return;
      dragging = false;
      try { head.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    head.addEventListener('pointerup', stop);
    head.addEventListener('pointercancel', stop);
  }

  function boot() {
    const fab = document.getElementById('asAiFab');
    const drawer = document.getElementById('asAiDrawer');
    if (!fab || !drawer) return;

    setLang(loadPref(LANG_KEY, 'hi'));
    initDraggableFab(fab, drawer);
    initDraggableDrawer(drawer);

    document.querySelectorAll('[data-ai-lang]').forEach(btn => {
      btn.addEventListener('click', () => setLang(btn.getAttribute('data-ai-lang') || 'hi'));
    });

    const closeBtn = document.getElementById('asAiCloseBtn');
    if (closeBtn) closeBtn.addEventListener('click', () => { drawer.classList.remove('is-open'); wakeFab(fab); });

    const clearBtn = document.getElementById('asAiClearBtn');
    if (clearBtn) clearBtn.addEventListener('click', () => {
      const box = document.getElementById('asAiMessages');
      if (box) box.innerHTML = '';
      showGreeting();
    });

    const expBtn = document.getElementById('asAiExpandBtn');
    if (expBtn) expBtn.addEventListener('click', () => drawer.classList.toggle('is-expanded'));

    const dockBtn = document.getElementById('asAiDockBtn');
    if (dockBtn) dockBtn.addEventListener('click', () => {
      drawer.style.left = ''; drawer.style.top = ''; drawer.style.right = ''; drawer.style.bottom = '';
      const isLeft = drawer.classList.toggle('is-dock-left');
      savePref(DOCK_KEY, isLeft ? 'left' : 'right');
    });

    const resetBtn = document.getElementById('asAiResetPosBtn');
    if (resetBtn) resetBtn.addEventListener('click', resetFabAndDrawer);

    const sendBtn = document.getElementById('asAiSendBtn');
    if (sendBtn) sendBtn.addEventListener('click', handleSend);

    const inp = document.getElementById('asAiInput');
    if (inp) inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
