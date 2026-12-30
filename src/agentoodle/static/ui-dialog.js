/* Agentoodle custom in-app modal dialogs & non-blocking toast notifications.
 * Replaces native browser confirm()/prompt()/alert() popups with sleek theme-aware UI. */
(() => {
  'use strict';

  const DANGER_RE = /\b(stop|delete|remove|revoke|disconnect|uninstall|kill|clear|shred|cancel|discard|free use|amend|overwrite)\b/i;

  let activeBackdrop = null;
  let toastWrap = null;

  function ensureToastWrap() {
    if (toastWrap && document.body.contains(toastWrap)) return toastWrap;
    toastWrap = document.createElement('div');
    toastWrap.className = 'ag-toast-wrap';
    toastWrap.setAttribute('role', 'region');
    toastWrap.setAttribute('aria-label', 'Notifications');
    document.body.appendChild(toastWrap);
    return toastWrap;
  }

  function guessTitle(kind, message, opts) {
    if (opts && opts.title) return opts.title;
    const m = String(message || '');
    if (/^stop\b/i.test(m)) return 'Stop job';
    if (/^delete\b/i.test(m)) return 'Delete item';
    if (/^remove\b/i.test(m)) return 'Remove item';
    if (/^revoke\b/i.test(m)) return 'Revoke permission';
    if (/^disconnect\b/i.test(m)) return 'Disconnect';
    if (/^uninstall\b/i.test(m)) return 'Uninstall';
    if (/^install\b/i.test(m)) return 'Install capability';
    if (/kill switch/i.test(m)) return 'Kill switch';
    if (/^clear\b/i.test(m)) return 'Clear saved rules';
    if (/^dismiss\b/i.test(m)) return 'Dismiss items';
    if (/^what should this job/i.test(m)) return 'Send instruction';
    if (kind === 'prompt') return 'Input needed';
    if (kind === 'confirm') return 'Please confirm';
    return 'Notice';
  }

  function guessConfirmLabel(message, opts) {
    if (opts && opts.confirmLabel) return opts.confirmLabel;
    const m = String(message || '');
    if (/^stop\b/i.test(m)) return 'Stop job';
    if (/^delete\b/i.test(m)) return 'Delete';
    if (/^remove\b/i.test(m)) return 'Remove';
    if (/^revoke\b/i.test(m)) return 'Revoke';
    if (/^disconnect\b/i.test(m)) return 'Disconnect';
    if (/^uninstall\b/i.test(m)) return 'Uninstall';
    if (/^install\b/i.test(m)) return 'Install';
    if (/^clear\b/i.test(m)) return 'Clear';
    if (/^dismiss\b/i.test(m)) return 'Dismiss';
    if (/^cancel\b/i.test(m)) return 'Cancel plan';
    if (/^take back\b/i.test(m)) return 'Undo changes';
    return 'Confirm';
  }

  function toast(message, kind = 'info', duration = 4500) {
    const text = String(message ?? '').trim();
    if (!text) return;
    const wrap = ensureToastWrap();
    const el = document.createElement('div');
    const inferred = kind === 'info' && /\b(error|failed|could not|invalid|cannot|blocked|denied|needed)\b/i.test(text) ? 'error' : kind;
    el.className = `ag-toast ag-toast-${inferred}`;
    el.setAttribute('role', inferred === 'error' ? 'alert' : 'status');

    const msg = document.createElement('div');
    msg.className = 'ag-toast-msg';
    msg.textContent = text;

    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'ag-toast-close';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';

    let timer = null;
    const dismiss = () => {
      if (timer) clearTimeout(timer);
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 180);
    };
    close.addEventListener('click', dismiss);
    el.appendChild(msg);
    el.appendChild(close);
    wrap.appendChild(el);
    requestAnimationFrame(() => el.classList.add('is-visible'));
    timer = setTimeout(dismiss, inferred === 'error' ? Math.max(duration, 6000) : duration);
    // Cap stacked toasts so the corner stays clean
    while (wrap.children.length > 4) wrap.firstElementChild.remove();
  }

  function openDialog(kind, message, defaultValue = '', opts = {}) {
    if (activeBackdrop) {
      activeBackdrop.remove();
      activeBackdrop = null;
    }
    const prevFocus = document.activeElement;
    const isDanger = typeof opts.danger === 'boolean' ? opts.danger : (kind === 'confirm' && DANGER_RE.test(String(message || '')));
    const titleText = guessTitle(kind, message, opts);
    const confirmLabel = kind === 'alert' ? (opts.okLabel || 'OK') : guessConfirmLabel(message, opts);
    const cancelLabel = opts.cancelLabel || 'Cancel';

    return new Promise(resolve => {
      const backdrop = document.createElement('div');
      backdrop.className = 'ag-modal-backdrop';
      activeBackdrop = backdrop;

      const dialog = document.createElement('div');
      dialog.className = 'ag-modal';
      dialog.setAttribute('role', kind === 'alert' ? 'alertdialog' : 'dialog');
      dialog.setAttribute('aria-modal', 'true');
      dialog.setAttribute('aria-labelledby', 'agModalTitle');

      const head = document.createElement('div');
      head.className = 'ag-modal-head';
      const title = document.createElement('h3');
      title.id = 'agModalTitle';
      title.className = 'ag-modal-title';
      title.textContent = titleText;
      const xBtn = document.createElement('button');
      xBtn.type = 'button';
      xBtn.className = 'ag-modal-x';
      xBtn.setAttribute('aria-label', 'Close');
      xBtn.textContent = '×';
      head.append(title, xBtn);

      const body = document.createElement('div');
      body.className = 'ag-modal-body';
      const p = document.createElement('p');
      p.className = 'ag-modal-msg';
      p.textContent = String(message ?? '');
      body.appendChild(p);

      let input = null;
      if (kind === 'prompt') {
        input = document.createElement(String(message || '').length > 140 || /\n/.test(String(defaultValue || '')) ? 'textarea' : 'input');
        if (input.tagName === 'INPUT') input.type = 'text';
        else input.rows = 3;
        input.className = 'ag-modal-input';
        input.value = defaultValue == null ? '' : String(defaultValue);
        if (opts.placeholder) input.placeholder = opts.placeholder;
        body.appendChild(input);
      }

      const actions = document.createElement('div');
      actions.className = 'ag-modal-actions';

      let cancelBtn = null;
      if (kind !== 'alert') {
        cancelBtn = document.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'ag-modal-btn ag-modal-btn-ghost';
        cancelBtn.textContent = cancelLabel;
        actions.appendChild(cancelBtn);
      }

      const okBtn = document.createElement('button');
      okBtn.type = 'button';
      okBtn.className = `ag-modal-btn ${isDanger ? 'ag-modal-btn-danger' : 'ag-modal-btn-primary'}`;
      okBtn.textContent = confirmLabel;
      actions.appendChild(okBtn);

      dialog.append(head, body, actions);
      backdrop.appendChild(dialog);
      document.body.appendChild(backdrop);

      let done = false;
      const finish = value => {
        if (done) return;
        done = true;
        document.removeEventListener('keydown', onKey, true);
        backdrop.classList.remove('is-visible');
        setTimeout(() => {
          backdrop.remove();
          if (activeBackdrop === backdrop) activeBackdrop = null;
          if (prevFocus && typeof prevFocus.focus === 'function' && document.contains(prevFocus)) {
            try { prevFocus.focus({ preventScroll: true }); } catch {}
          }
        }, 140);
        resolve(value);
      };

      const cancelVal = kind === 'confirm' ? false : kind === 'prompt' ? null : undefined;
      const okVal = () => (kind === 'confirm' ? true : kind === 'prompt' ? input.value : undefined);

      const onKey = e => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          finish(cancelVal);
        } else if (e.key === 'Enter' && (!input || input.tagName === 'INPUT' || e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          e.stopPropagation();
          finish(okVal());
        }
      };

      xBtn.addEventListener('click', () => finish(cancelVal));
      if (cancelBtn) cancelBtn.addEventListener('click', () => finish(cancelVal));
      okBtn.addEventListener('click', () => finish(okVal()));
      backdrop.addEventListener('click', e => { if (e.target === backdrop) finish(cancelVal); });
      document.addEventListener('keydown', onKey, true);

      requestAnimationFrame(() => {
        backdrop.classList.add('is-visible');
        if (input) {
          input.focus();
          if (input.select) input.select();
        } else if (isDanger && cancelBtn) {
          cancelBtn.focus();
        } else {
          okBtn.focus();
        }
      });
    });
  }

  const UI = {
    confirm: (message, opts) => openDialog('confirm', message, '', opts),
    prompt: (message, defaultValue = '', opts) => openDialog('prompt', message, defaultValue, opts),
    alert: (message, opts) => {
      if (opts && opts.modal) return openDialog('alert', message, '', opts);
      toast(message, (opts && opts.kind) || 'info');
      return Promise.resolve();
    },
    toast,
  };

  window.AgentoodleUI = UI;
  // Upgrade all legacy fire-and-forget alert() calls to non-blocking themed toasts.
  window.alert = msg => toast(msg, 'info');
})();
