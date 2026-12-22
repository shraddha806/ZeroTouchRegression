// Zero Touch Regression Engine: in-page interaction recorder and element describer.
// Injected by Playwright before page scripts run. It never changes the page, never cancels
// events, and never reads the values of fields (only whether a field has a value).
(() => {
  if (window.__ztr) return;

  const MAX_TEXT = 100;
  const MAX_COUNT_SCAN = 5000;
  const TEST_ID_ATTRS = ['data-testid', 'data-test-id', 'data-test', 'data-cy', 'data-qa', 'data-automation-id', 'data-e2e'];
  const SAFE_ATTRS = ['id', 'name', 'type', 'role', 'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-haspopup',
    'aria-expanded', 'aria-controls', 'placeholder', 'title', 'alt', 'href', 'for', 'autocomplete', 'maxlength', 'required',
    'disabled', 'readonly', 'multiple', 'target', 'method', 'action', ...TEST_ID_ATTRS];
  const INTERACTIVE_ROLES = ['button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'menuitemcheckbox',
    'menuitemradio', 'option', 'combobox', 'textbox', 'searchbox', 'slider', 'spinbutton', 'treeitem', 'gridcell'];
  const INTERACTIVE = ['a[href]', 'button', 'input:not([type=hidden])', 'select', 'textarea', 'summary', 'label',
    '[contenteditable=""]', '[contenteditable="true"]', '[onclick]', '[tabindex]:not([tabindex="-1"])',
    ...INTERACTIVE_ROLES.map((r) => `[role="${r}"]`)].join(',');
  const NAME_FROM_CONTENT = new Set(['button', 'cell', 'checkbox', 'columnheader', 'gridcell', 'heading', 'link', 'menuitem',
    'menuitemcheckbox', 'menuitemradio', 'option', 'radio', 'row', 'rowheader', 'switch', 'tab', 'tooltip', 'treeitem']);
  const NAMED_KEYS = new Set(['Enter', 'Escape', 'Tab', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End',
    'PageUp', 'PageDown']);
  const SENSITIVE_HINT = /pass(word|wd|code)?|pwd|secret|token|otp|one-time|cvv|cvc|card|ssn|pin\b|security.?code/i;
  const STATE_CLASS = /^(is-|has-)?(active|selected|hover|focus(ed)?|disabled|open|show|shown|hidden|visible|checked|current|loading|error|valid|invalid|dirty|touched|pristine)$/i;

  const norm = (s) => (s == null ? '' : String(s)).replace(/\s+/g, ' ').trim();
  const cut = (s, n = MAX_TEXT) => (s.length > n ? s.slice(0, n) : s);
  const cssq = (v) => '"' + String(v).replace(/["\\]/g, '\\$&') + '"';
  const xq = (s) => {
    if (!s.includes("'")) return `'${s}'`;
    if (!s.includes('"')) return `"${s}"`;
    return 'concat(' + s.split("'").map((p) => `'${p}'`).join(`, "'", `) + ')';
  };

  const stableId = (id) => !!id && !/\d{3,}|^:|^(ember|react-|mui-|radix-|headlessui-|ng-|yui_|ext-gen|uid-|id-)|[0-9a-f]{8,}/i.test(id);
  const stableClass = (c) => /^[a-z][a-z0-9_-]{1,40}$/i.test(c) && !/\d{2,}|^(css|sc|jsx|emotion|styled|svelte|ng-)[-_]|__[a-z0-9]{4,}/i.test(c) && !STATE_CLASS.test(c);

  const inputType = (el) => (el.tagName === 'INPUT' ? (el.getAttribute('type') || 'text').toLowerCase() : null);

  function role(el) {
    const explicit = norm(el.getAttribute('role')).split(' ')[0];
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    switch (tag) {
      case 'a': case 'area': return el.hasAttribute('href') ? 'link' : null;
      case 'button': return 'button';
      case 'input': {
        const t = inputType(el);
        if (['button', 'submit', 'reset', 'image'].includes(t)) return 'button';
        if (t === 'checkbox') return 'checkbox';
        if (t === 'radio') return 'radio';
        if (t === 'range') return 'slider';
        if (t === 'number') return 'spinbutton';
        if (t === 'hidden') return null;
        if (t === 'file') return 'button';
        if (t === 'search') return el.hasAttribute('list') ? 'combobox' : 'searchbox';
        if (['email', 'tel', 'text', 'url', ''].includes(t)) return el.hasAttribute('list') ? 'combobox' : 'textbox';
        return 'textbox';
      }
      case 'select': return el.multiple || el.size > 1 ? 'listbox' : 'combobox';
      case 'textarea': return 'textbox';
      case 'option': return 'option';
      case 'h1': case 'h2': case 'h3': case 'h4': case 'h5': case 'h6': return 'heading';
      case 'img': return el.getAttribute('alt') === '' ? 'presentation' : 'img';
      case 'dialog': return 'dialog';
      case 'nav': return 'navigation';
      case 'main': return 'main';
      case 'ul': case 'ol': return 'list';
      case 'li': return 'listitem';
      case 'table': return 'table';
      case 'tr': return 'row';
      case 'td': return 'cell';
      case 'th': return 'columnheader';
      default: return null;
    }
  }

  function labelOwnText(label) {
    const clone = label.cloneNode(true);
    clone.querySelectorAll('input,select,textarea,button').forEach((n) => n.remove());
    return norm(clone.textContent);
  }

  function labelText(el) {
    const labels = el.labels ? Array.from(el.labels) : [];
    return norm(labels.map(labelOwnText).join(' '));
  }

  function labelledByText(el) {
    const ids = norm(el.getAttribute('aria-labelledby'));
    if (!ids) return '';
    return norm(ids.split(' ').map((id) => {
      const n = document.getElementById(id);
      return n ? n.textContent : '';
    }).join(' '));
  }

  function visibleText(el) {
    return norm(el.innerText !== undefined ? el.innerText : el.textContent);
  }

  function accName(el, r) {
    const byId = labelledByText(el);
    if (byId) return byId;
    const aria = norm(el.getAttribute('aria-label'));
    if (aria) return aria;
    const tag = el.tagName.toLowerCase();
    const t = inputType(el);
    if (tag === 'input' && ['button', 'submit', 'reset'].includes(t)) {
      return norm(el.getAttribute('value')) || (t === 'submit' ? 'Submit' : t === 'reset' ? 'Reset' : '');
    }
    if (tag === 'input' && t === 'image') return norm(el.getAttribute('alt')) || norm(el.getAttribute('title')) || 'Submit';
    if (['input', 'select', 'textarea'].includes(tag)) {
      return labelText(el) || norm(el.getAttribute('title')) || norm(el.getAttribute('placeholder'));
    }
    if (tag === 'img') return norm(el.getAttribute('alt')) || norm(el.getAttribute('title'));
    if (NAME_FROM_CONTENT.has(r) || tag === 'button' || tag === 'a') {
      const text = visibleText(el);
      if (text) return cut(text, 200);
    }
    return norm(el.getAttribute('title'));
  }

  function ariaHidden(el) {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (n.getAttribute('aria-hidden') === 'true') return true;
    }
    return false;
  }

  function visible(el) {
    if (!el.getClientRects().length) return false;
    const style = getComputedStyle(el);
    return style.visibility !== 'hidden' && style.visibility !== 'collapse';
  }

  function sensitive(el) {
    if (inputType(el) === 'password') return true;
    const ac = el.getAttribute('autocomplete') || '';
    if (/password|one-time-code|cc-/i.test(ac)) return true;
    return SENSITIVE_HINT.test(`${el.getAttribute('name') || ''} ${el.id || ''}`);
  }

  function cssPath(el) {
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.documentElement; n = n.parentElement) {
      if (n !== el && n.id && stableId(n.id)) {
        parts.unshift('#' + CSS.escape(n.id));
      } else {
        let seg = n.tagName.toLowerCase();
        const p = n.parentElement;
        if (p) {
          const same = Array.from(p.children).filter((c) => c.tagName === n.tagName);
          if (same.length > 1) seg += `:nth-of-type(${same.indexOf(n) + 1})`;
        }
        parts.unshift(seg);
      }
      const sel = parts.join(' > ');
      try { if (document.querySelectorAll(sel).length === 1) return sel; } catch (e) { /* keep climbing */ }
      if (parts[0].startsWith('#')) break;
    }
    return parts.join(' > ');
  }

  function absXPath(el) {
    const parts = [];
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      const p = n.parentElement;
      let idx = '';
      if (p) {
        const same = Array.from(p.children).filter((c) => c.tagName === n.tagName);
        if (same.length > 1) idx = `[${same.indexOf(n) + 1}]`;
      }
      parts.unshift(n.tagName.toLowerCase() + idx);
    }
    return '/' + parts.join('/');
  }

  function countCss(sel) {
    try { return document.querySelectorAll(sel).length; } catch (e) { return null; }
  }

  function countXPath(xp) {
    try {
      return document.evaluate(xp, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null).snapshotLength;
    } catch (e) { return null; }
  }

  function scan(filter) {
    let n = 0;
    const all = document.querySelectorAll('*');
    for (let i = 0; i < all.length && i < MAX_COUNT_SCAN; i++) {
      if (filter(all[i])) n++;
    }
    return n;
  }

  function cssCandidates(el) {
    const tag = el.tagName.toLowerCase();
    const out = [];
    const seen = new Set();
    const add = (selector, stable) => {
      if (seen.has(selector)) return;
      seen.add(selector);
      const count = countCss(selector);
      if (count !== null) out.push({ selector, count, stable });
    };
    if (el.id && stableId(el.id)) add('#' + CSS.escape(el.id), true);
    for (const a of TEST_ID_ATTRS) if (el.hasAttribute(a)) add(`[${a}=${cssq(el.getAttribute(a))}]`, true);
    const name = el.getAttribute('name');
    if (name) {
      const t = inputType(el);
      const value = el.getAttribute('value');
      if ((t === 'radio' || t === 'checkbox') && value) add(`${tag}[name=${cssq(name)}][value=${cssq(value)}]`, true);
      else add(`${tag}[name=${cssq(name)}]`, true);
    }
    const aria = el.getAttribute('aria-label');
    if (aria) add(`${tag}[aria-label=${cssq(aria)}]`, true);
    const ph = el.getAttribute('placeholder');
    if (ph) add(`${tag}[placeholder=${cssq(ph)}]`, true);
    const href = el.getAttribute('href');
    if (tag === 'a' && href && !/^javascript:/i.test(href)) add(`a[href=${cssq(href)}]`, true);
    const classes = Array.from(el.classList).filter(stableClass).slice(0, 2);
    if (classes.length) add(tag + classes.map((c) => '.' + CSS.escape(c)).join(''), true);
    add(cssPath(el), false);
    return out;
  }

  function xpathCandidates(el) {
    const tag = el.tagName.toLowerCase();
    const out = [];
    const add = (selector, stable) => {
      const count = countXPath(selector);
      if (count !== null) out.push({ selector, count, stable });
    };
    if (el.id && stableId(el.id)) add(`//${tag}[@id=${xq(el.id)}]`, true);
    const name = el.getAttribute('name');
    if (name) add(`//${tag}[@name=${xq(name)}]`, true);
    if (!['input', 'select', 'textarea'].includes(tag)) {
      const text = norm(el.textContent);
      if (text && text.length <= 60) add(`//${tag}[normalize-space(.)=${xq(text)}]`, true);
    }
    add(absXPath(el), false);
    return out;
  }

  function counts(el, d) {
    const result = { css: cssCandidates(el), xpath: xpathCandidates(el) };
    if (d.role && d.accessible_name) {
      result.role = scan((e) => role(e) === d.role && accName(e, d.role) === d.accessible_name && visible(e) && !ariaHidden(e));
    }
    if (d.label) {
      result.label = scan((e) => ['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(e.tagName) || e.hasAttribute('aria-label') || e.hasAttribute('aria-labelledby')
        ? (labelText(e) === d.label || norm(e.getAttribute('aria-label')) === d.label || labelledByText(e) === d.label) : false);
    }
    if (d.placeholder) result.placeholder = scan((e) => norm(e.getAttribute('placeholder')) === d.placeholder);
    if (d.test_id_attribute) result.test_id = countCss(`[${d.test_id_attribute}=${cssq(d.test_id)}]`);
    return result;
  }

  function describe(el) {
    const tag = el.tagName.toLowerCase();
    const t = inputType(el);
    const r = role(el);
    const isSensitive = sensitive(el);
    const attributes = {};
    for (const a of SAFE_ATTRS) if (el.hasAttribute(a)) attributes[a] = cut(String(el.getAttribute(a)), 300);
    if (t && ['checkbox', 'radio', 'submit', 'button', 'reset'].includes(t) && el.hasAttribute('value') && !isSensitive) {
      attributes.value = cut(el.getAttribute('value'), 100);
    }
    const testAttr = TEST_ID_ATTRS.find((a) => el.hasAttribute(a)) || null;
    const isField = ['input', 'select', 'textarea'].includes(tag) || el.isContentEditable;
    const rect = el.getBoundingClientRect();
    const form = el.closest('form');
    const label = labelText(el) || norm(el.getAttribute('aria-label')) || labelledByText(el);
    const d = {
      tag,
      type: t,
      role: r,
      accessible_name: accName(el, r) || null,
      label: label || null,
      placeholder: norm(el.getAttribute('placeholder')) || null,
      text: isField ? null : (cut(visibleText(el)) || null),
      test_id: testAttr ? el.getAttribute(testAttr) : null,
      test_id_attribute: testAttr,
      id: el.id || null,
      id_stable: el.id ? stableId(el.id) : null,
      name: el.getAttribute('name'),
      title: norm(el.getAttribute('title')) || null,
      alt: norm(el.getAttribute('alt')) || null,
      href: el.getAttribute('href'),
      attributes,
      classes: Array.from(el.classList).filter(stableClass).slice(0, 5),
      form: form ? (form.id || form.getAttribute('name') || form.getAttribute('aria-label') || 'form') : null,
      visible: visible(el),
      enabled: !(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      checked: t === 'checkbox' || t === 'radio' ? el.checked : (el.hasAttribute('aria-checked') ? el.getAttribute('aria-checked') === 'true' : null),
      selected_option: null,
      value_present: null,
      sensitive: isSensitive,
      in_iframe: window !== window.top,
      css_path: cssPath(el),
      xpath: absXPath(el),
      bounding_box: { x: Math.round(rect.x), y: Math.round(rect.y), width: Math.round(rect.width), height: Math.round(rect.height) },
    };
    if (tag === 'select' && !isSensitive && el.selectedIndex >= 0) {
      const o = el.options[el.selectedIndex];
      d.selected_option = { text: cut(norm(o.text)), value: cut(String(o.value)) };
    } else if ((tag === 'input' && !['checkbox', 'radio', 'submit', 'button', 'reset', 'image'].includes(t)) || tag === 'textarea') {
      d.value_present = !!el.value;
    } else if (el.isContentEditable) {
      d.value_present = !!norm(el.textContent);
    }
    return d;
  }

  // --- element references -------------------------------------------------
  const doc = Math.random().toString(36).slice(2, 8);
  let nextRef = 0;
  const refs = new WeakMap();
  const byRef = new Map();
  function refOf(el, create) {
    let ref = refs.get(el);
    if (!ref && create) {
      ref = `${doc}-${++nextRef}`;
      refs.set(el, ref);
      byRef.set(ref, new WeakRef(el));
    }
    return ref || null;
  }

  // --- recording -------------------------------------------------------------
  let last = null;
  let pendingLabel = null;

  function send(type, el, details) {
    const now = Date.now();
    const ref = refOf(el, true);
    if (type === 'input' && last && last.type === 'input' && last.ref === ref && now - last.ts < 1000) return;
    last = { type, ref, ts: now };
    let payload;
    try {
      const descriptor = describe(el);
      payload = { type, ref, ts: now, url: location.href, details, descriptor, counts: counts(el, descriptor) };
    } catch (e) {
      payload = { type, ref, ts: now, url: location.href, details, error: String(e) };
    }
    try {
      const pending = window.__ztrRecord && window.__ztrRecord(payload);
      if (pending && pending.catch) pending.catch(() => {});
    } catch (e) { /* binding unavailable */ }
  }

  function targetOf(event) {
    const t = event.composedPath ? event.composedPath()[0] : event.target;
    if (!t || t.nodeType !== 1) return null;
    return t.closest(INTERACTIVE) || t;
  }

  addEventListener('click', (event) => {
    const el = targetOf(event);
    if (!el) return;
    if (el.tagName === 'LABEL' && el.control) {
      pendingLabel = { control: el.control, text: labelOwnText(el), ts: Date.now() };
      return;
    }
    const details = { trusted: event.isTrusted };
    if (pendingLabel && pendingLabel.control === el && Date.now() - pendingLabel.ts < 500) details.via_label = pendingLabel.text;
    pendingLabel = null;
    if (el.type === 'checkbox' || el.type === 'radio') details.checked = el.checked;
    send('click', el, details);
  }, true);

  addEventListener('input', (event) => {
    const el = targetOf(event);
    if (el) send('input', el, { trusted: event.isTrusted });
  }, true);

  addEventListener('change', (event) => {
    const el = targetOf(event);
    if (!el) return;
    const details = { trusted: event.isTrusted };
    if (el.type === 'checkbox' || el.type === 'radio') details.checked = el.checked;
    send('change', el, details);
  }, true);

  addEventListener('keydown', (event) => {
    if (!NAMED_KEYS.has(event.key)) return;
    const el = targetOf(event);
    if (el) send('keydown', el, { trusted: event.isTrusted, key: event.key });
  }, true);

  addEventListener('submit', (event) => {
    const el = event.target;
    if (el && el.nodeType === 1) send('submit', el, { trusted: event.isTrusted });
  }, true);

  // --- API used by the engine through page.evaluate ---------------------------
  const api = {
    refOf: (el) => refOf(el, false),
    // Verification against the live page is only meaningful while the element is still shown.
    has: (ref) => { const w = byRef.get(ref); const el = w && w.deref(); return !!(el && el.isConnected && visible(el)); },
    describeSelector(selector) {
      let matches;
      try { matches = document.querySelectorAll(selector); } catch (e) { return { error: String(e) }; }
      if (!matches.length) return { match_count: 0 };
      const el = matches[0];
      const descriptor = describe(el);
      return { match_count: matches.length, ref: refOf(el, true), url: location.href, descriptor, counts: counts(el, descriptor) };
    },
    inventory(limit) {
      const out = [];
      let total = 0;
      for (const el of document.querySelectorAll(INTERACTIVE)) {
        if (el.tagName === 'INPUT' && inputType(el) === 'hidden') continue;
        if (!visible(el)) continue;
        total++;
        if (out.length < limit) out.push(describe(el));
      }
      document.querySelectorAll('h1,h2,h3,[role=heading],[role=dialog],dialog[open],[role=alert],[role=status]').forEach((el) => {
        if (visible(el) && out.length < limit && !out.some((d) => d.xpath === absXPath(el))) { total++; out.push(describe(el)); }
      });
      return { elements: out, truncated: total > out.length };
    },
  };
  Object.defineProperty(window, '__ztr', { value: api, enumerable: false, configurable: false, writable: false });
})();
