/* DeClankify review page: app.js (served as /app.js; no framework, no build step, no inline script needed).
 *
 * The page works without this file: every action is an ordinary form POST and the server answers with a 303 back to
 * the page. This file only upgrades that:
 *   1. intercepts the POST forms (/mark, /accept, /send), sends the SAME form with fetch(), and swaps the freshly
 *      rendered regions (#banners, #progress, #runbar, the one recording card, or the whole #queue after a send)
 *      out of the response. Nothing here invents state the server does not render.
 *   2. swipe gestures on unmarked rows (right = Accept, left = Cancel), Pointer Events, one path for touch and mouse;
 *   3. the Edit / "Wrong name?" bottom sheet (<dialog>), built from the form the server already put in a <details>;
 *   4. toasts with Undo (Undo submits the row's own server-rendered "clear" form, so the CSRF token + fingerprint are right);
 *   5. the progress ring count-up, run bar unlock / sending / sent, the celebration, small confetti bursts.
 *
 * Server contract (see design-spec.md "DOM contract"): ids #banners #progress #runbar #queue #cards #attention,
 * article.rec#m-<memo>[data-state], li.item#r-<row>[data-row][data-mark][data-swipe], buttons [data-action],
 * details[data-sheet][data-sheet-title], an info banner after a send carrying data-sent + data-changes.
 *
 * CSP the server sends (web.py CSP): script-src 'self'; connect-src 'self'; style-src 'self'. So: no eval, no inline
 * script, and styles only through the CSSOM (el.style.x = ...), never a style attribute. innerHTML is used only for this
 * file's own constant icon markup; server text arrives as a page from this origin, parsed with DOMParser and moved in whole.
 *
 * Failure rule: whenever the answer is not a normal page from this origin (a 403 for an expired form token, the login
 * page, an expired Cloudflare Access session redirecting off-site, the network gone), the SAME form is submitted
 * natively, so the browser shows the real page: its message, or the sign-in.
 */
(function () {
  'use strict';
  document.documentElement.classList.add('js');

  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
  const RM = window.matchMedia('(prefers-reduced-motion: reduce)');
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const nextFrame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  const ICON = {
    check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>', x: '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>', undo: '<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 010 11H11"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
  };
  const svg = (n) => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true" focusable="false">${ICON[n]}</svg>`;

  // ---------------------------------------------------------------------------------------------------------------
  // 1. transport: POST the form, get the re-rendered page back (fetch follows the server's 303 to the page).

  const TIMEOUT = 10000;     // ms: no answer by then (a phone in a lift) = give up on fetch and post the form natively
  const SLOW = 2500;         // ms: no answer by then = say so, so a row that flew off is not silently gone

  function authError(msg) { const e = new Error(msg); e.auth = true; return e; }

  async function transport(action, body) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), TIMEOUT);
    try {
      const res = await fetch(action, {
        method: 'POST', body, credentials: 'same-origin', redirect: 'follow', signal: ctl.signal,
        // URLSearchParams => application/x-www-form-urlencoded, the only body web.py accepts (FormData would be multipart)
        headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
      });
      // An expired Cloudflare Access session redirects off-site: fetch either throws (CORS) or lands elsewhere. Either way
      // the caller falls back to a normal form submit, which lets the browser follow the sign-in properly.
      const url = new URL(res.url || action, location.href);
      if (url.origin !== location.origin) throw authError('left the origin');
      if (url.pathname === '/login') throw authError('signed out');         // the password session ended: show the login
      if (!res.ok) throw new Error('HTTP ' + res.status);                   // 403 (form expired), 4xx/5xx: let the browser show it
      if (!(res.headers.get('Content-Type') || '').startsWith('text/html')) throw new Error('not a page');
      return { url: res.url, html: await res.text() };
    } finally {
      clearTimeout(timer);
    }
  }

  /* One request at a time PER RECORDING, applied in order: two quick swipes in one card never race (the second form's
   * fingerprint still matches, because only its own row decides it), and a stalled request in one card never holds up
   * another card. A Run waits for everything already in flight, so it sees every decision made before it. */
  const chains = new Map();
  function enqueue(key, fn) {
    const prev = key === '*' ? Promise.all([...chains.values()]) : (chains.get(key) || Promise.resolve());
    const p = prev.then(fn, fn);
    chains.set(key, p.catch(() => {}));
    return p;
  }

  let keyboardUser = false;
  document.addEventListener('keydown', (e) => { if (e.key === 'Tab' || e.key === 'Enter' || e.key === ' ') keyboardUser = true; }, true);
  document.addEventListener('pointerdown', () => { keyboardUser = false; }, true);

  const pending = new Map();      // row id -> 'accept' | 'cancel': rows already flown off, waiting for their answer

  async function post(form, key) {
    const body = new URLSearchParams(new FormData(form));
    const res = await enqueue(key, () => transport(form.getAttribute('action'), body));
    const doc = new DOMParser().parseFromString(res.html, 'text/html');
    if (doc.querySelector('form[action="/login"]') || !doc.querySelector('#queue')) throw authError('signed out');
    return doc;
  }

  // A row that flew off comes back: used whenever its answer did not arrive or was not a page.
  function restoreRow(rowId) {
    if (!rowId) return;
    pending.delete(rowId);
    const r = document.querySelector(`[data-row="${CSS.escape(rowId)}"]`);
    if (!r) return;
    r.classList.remove('is-flying', 'is-armed', 'is-dragging', 'is-settling');
    delete r.dataset.dir;
    r.style.removeProperty('--p');
    const fg = $('.item-fg', r);
    if (fg) { fg.style.transform = ''; fg.style.opacity = ''; }
  }

  /* Native fallback: whatever went wrong, do what the page does without JS, so the browser shows the real page (its
   * message, the 403 "form expired", the sign-in). A form that is no longer in the page (its card was re-rendered by an
   * earlier answer) cannot be submitted: then a lost sign-in reloads the page, and anything else is said in a toast, with
   * the row back on screen. Nothing is ever re-posted with a fingerprint the person did not see. */
  function fallback(form, err, rowId) {
    restoreRow(rowId);
    if (form.isConnected) return HTMLFormElement.prototype.submit.call(form);
    if (err && err.auth) return location.reload();
    toast({ kind: 'info', msg: 'That didn’t go through. Please look at it again.', ms: 6000 });
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 2. swapping server-rendered regions in

  function replaceEl(cur, nu) { if (cur && nu) cur.replaceWith(nu); else if (cur) cur.remove(); }

  function swapBanners(doc) {
    const cur = $('#banners'), nu = doc.querySelector('#banners');
    if (!cur || !nu) return null;
    cur.replaceWith(nu);
    $$('.banner', nu).forEach((b) => b.classList.add('is-new'));
    return nu.querySelector('.banner--error');
  }

  function swapProgress(doc) {
    const cur = $('#progress'), nu = doc.querySelector('#progress');
    if (!cur || !nu) return replaceEl(cur, nu);
    const from = +cur.dataset.reviewed || 0, to = +nu.dataset.reviewed || 0;
    const oldFill = $('.ring-fill', cur);
    const oldOffset = oldFill ? oldFill.getAttribute('stroke-dashoffset') : null;
    cur.replaceWith(nu);
    const fill = $('.ring-fill', nu), count = $('[data-count]', nu), ring = $('.ring', nu);
    if (!fill || RM.matches) return;
    // ring: start at the old value, then let the CSS transition run to the new one
    const target = fill.getAttribute('stroke-dashoffset');
    if (oldOffset !== null) { fill.style.strokeDashoffset = oldOffset; fill.getBoundingClientRect(); }
    requestAnimationFrame(() => (fill.style.strokeDashoffset = target));
    if (count && from !== to) countUp(count, from, to, 450);
    if (ring && to !== from) { ring.classList.remove('is-bump'); void ring.offsetWidth; ring.classList.add('is-bump'); }
  }

  function swapRunbar(doc) {
    const cur = $('#runbar'), nu = doc.querySelector('#runbar');
    if (!cur && nu) { $('#queue').appendChild(nu); return; }
    if (!cur || !nu) return replaceEl(cur, nu);
    const rank = { none: 0, queued: 0, some: 1, all: 2 };
    const up = (rank[nu.dataset.state] || 0) > (rank[cur.dataset.state] || 0);
    const countChanged = cur.dataset.ready !== nu.dataset.ready;
    cur.replaceWith(nu);
    if (up && !RM.matches) {
      nu.classList.add('is-unlocked');
      const r = $('.run', nu).getBoundingClientRect();
      if (r.top < innerHeight) burst(r.left + r.width - 36, r.top + r.height / 2, 34);
    }
    const c = $('.run-count', nu);
    if (c && countChanged && !RM.matches) c.animate([{ transform: 'scale(1.35)' }, { transform: 'scale(1)' }], { duration: 380, easing: 'cubic-bezier(.34,1.56,.64,1)' });
  }

  /* Replace one recording card. `rowId` is the row acted on: its new version tweens from the old row's height and plays
   * its "marked" pop. Rows still waiting for their own answer stay hidden so they do not flash back in between. */
  function swapCard(doc, memoId, opts = {}) {
    const id = 'm-' + memoId;
    const cur = document.getElementById(id), nu = doc.getElementById(id);
    // only move focus for keyboard users (a finger or mouse does not need, and should not see, a focus ring jump)
    const hadFocus = keyboardUser && cur && (cur.contains(document.activeElement) || document.activeElement === document.body);
    if (!cur) return;
    if (!nu) { collapseAway(cur); return; }
    const oldRow = opts.rowId ? cur.querySelector(`[data-row="${CSS.escape(opts.rowId)}"]`) : null;
    const h0 = oldRow ? oldRow.offsetHeight : 0;
    const wasReady = cur.dataset.state === 'ready';
    cur.replaceWith(nu);
    for (const [rid] of pending) {
      const r = nu.querySelector(`[data-row="${CSS.escape(rid)}"][data-swipe]`);
      if (r) r.classList.add('is-flying');
    }
    if (opts.rowId) {
      const row = nu.querySelector(`[data-row="${CSS.escape(opts.rowId)}"]`);
      if (row) { row.classList.add('is-new'); tweenHeight(row, h0); }
    }
    (opts.newRows || []).forEach((rid, i) => {
      const row = nu.querySelector(`[data-row="${CSS.escape(rid)}"]`);
      if (row) { row.classList.add('is-new'); row.style.setProperty('animation-delay', `${i * 70}ms`); $$('.item-fg,.state-pill', row).forEach((el) => (el.style.animationDelay = `${i * 70}ms`)); }
    });
    if (!wasReady && nu.dataset.state === 'ready') {
      const done = $('.rec-done', nu); if (done) done.classList.add('is-new');
      const chip = $('.rec-status', nu);
      if (chip && !RM.matches) { const r = chip.getBoundingClientRect(); burst(r.left + r.width / 2, r.top + r.height / 2, 26); chip.animate([{ transform: 'scale(.5)' }, { transform: 'scale(1.15)' }, { transform: 'scale(1)' }], { duration: 420, easing: 'cubic-bezier(.34,1.56,.64,1)' }); }
    }
    if (hadFocus) restoreFocus(nu, opts.rowId);
  }

  // Keyboard users keep their place: the next row still to decide, else the card's own button, else the row's Undo.
  function restoreFocus(card, rowId) {
    const next = $('.item[data-swipe] .btn--accept', card) || $('.rec-foot .btn, .rec-done', card) || (rowId && $(`[data-row="${CSS.escape(rowId)}"] [data-action="clear"]`, card));
    if (!next) return;
    if (!next.matches('button, a, summary')) next.setAttribute('tabindex', '-1');
    next.focus({ preventScroll: true });
  }

  function tweenHeight(el, from) {
    if (RM.matches || !from) return;
    const to = el.offsetHeight;
    if (Math.abs(to - from) < 2) return;
    el.style.height = from + 'px'; el.style.overflow = 'hidden';
    el.getBoundingClientRect();
    el.style.transition = 'height 260ms cubic-bezier(.2,.8,.2,1)';
    el.style.height = to + 'px';
    const done = () => { el.style.height = el.style.overflow = el.style.transition = ''; };
    el.addEventListener('transitionend', done, { once: true });
    setTimeout(done, 400);
  }

  function collapseAway(el) {
    if (RM.matches) { el.remove(); return; }
    el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'scale(.96)' }], { duration: 200, easing: 'ease-in' }).finished.then(() => el.remove());
  }

  function swapCommon(doc) { const err = swapBanners(doc); swapProgress(doc); swapRunbar(doc); return err; }

  // ---------------------------------------------------------------------------------------------------------------
  // 3. form submits (all POST forms of the queue go through here)

  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (!(form instanceof HTMLFormElement) || (form.getAttribute('method') || '').toLowerCase() !== 'post') return;
    const action = form.getAttribute('action');
    if (!['/mark', '/accept', '/send'].includes(action)) return;          // login / logout stay native
    e.preventDefault();
    if (action === '/send') return runQueued(form);
    if (action === '/accept') return acceptAll(form);
    mark(form);
  });

  async function mark(form, opts = {}) {
    const what = (form.elements.action || {}).value;                     // accept | remove | fix | clear
    const origin = sheetOrigin && sheet && sheet.contains(form) ? sheetOrigin : form;
    const row = origin.closest('[data-row]');
    const card = origin.closest('.rec');
    if (!card) return fallback(form);
    const rowId = row ? row.dataset.row : null;
    if (rowId && pending.has(rowId)) return;                            // this row is already waiting for its answer
    const isName = (form.elements.row_id || {}).value?.endsWith(':name:0');
    const isPick = (form.elements.row_id || {}).value?.endsWith(':pick:0');          // which of several same-named leads (D14)
    const dir = what === 'accept' ? 'accept' : what === 'remove' ? 'cancel' : null;
    const recheck = row && row.querySelector('.item-flag');

    if (what === 'fix' || what === 'to_reminder' || what === 'drop') closeSheet({ keepForm: true });
    if (dir && row && !opts.alreadyFlown) await flyOff(row, dir);
    if (dir && rowId) pending.set(rowId, dir);
    const slow = setTimeout(() => toast({ kind: 'info', msg: 'Still sending… the connection is slow.', ms: TIMEOUT }), SLOW);
    try {
      const doc = await post(form, card.dataset.memo);
      clearTimeout(slow);
      pending.delete(rowId);
      if (sheet && sheet.contains(form) && !sheet.open) form.remove();     // a submitted edit form: its card is re-rendered
      const err = swapCommon(doc);
      swapCard(doc, card.dataset.memo, { rowId: isName || isPick ? null : rowId });
      if (err) return toast({ kind: 'info', msg: err.textContent.trim(), ms: 6000 });
      const undo = () => {
        const sel = isName ? `#m-${CSS.escape(card.dataset.memo)} .namefix-state form` : isPick ? `#m-${CSS.escape(card.dataset.memo)} .pick-state form`
          : `[data-row="${CSS.escape(rowId)}"] [data-action="clear"]`;
        const el = $(sel); const f = el && (el.form || el.closest('form'));
        if (f) mark(f);
      };
      if (what === 'accept') toast({ kind: 'accept', msg: recheck ? 'OK. Kept as it is. It will be sent.' : 'Accepted. It will be sent.', undo });
      else if (what === 'remove') toast({ kind: 'cancel', msg: 'Cancelled. It won’t be sent.', undo });
      else if (what === 'fix' && isName) {
        const flagged = $$(`#m-${CSS.escape(card.dataset.memo)} .item-flag`).length;
        toast({ kind: 'edit', msg: flagged ? `Name fixed. ${flagged} item${flagged === 1 ? '' : 's'} still say${flagged === 1 ? 's' : ''} the old name.` : 'Name fixed.', undo, ms: 6500 });
      } else if (what === 'fix' && isPick) toast({ kind: 'accept', msg: 'Lead chosen. That one is used when you send.', undo });
      else if (what === 'fix') toast({ kind: 'edit', msg: 'Edit saved. Your version will be sent.', undo });
      else if (what === 'to_note') toast({ kind: 'edit', msg: 'It will go into the note instead.', undo });
      else if (what === 'to_reminder') toast({ kind: 'edit', msg: 'It will be sent as a reminder instead.', undo });
      else if (what === 'clear') toast({ kind: 'info', msg: 'Undone. Back to look at.', ms: 2200 });
      else if (what === 'drop') {                                         // D18: the card has left; no Undo (the sheet asked first)
        if (!doc.querySelector('#cards .rec')) replaceEl($('#queue'), doc.querySelector('#queue'));   // the last one: show "All caught up"
        toast({ kind: 'cancel', msg: 'Recording removed. Nothing from it goes to Lofty.' });
      }
    } catch (err) {
      clearTimeout(slow);
      fallback(form, err, rowId);
    }
  }

  async function acceptAll(form) {
    const card = form.closest('.rec');
    const ids = $$('input[name="row_id"]', form).map((i) => i.value);
    const btn = $('button', form);
    if (btn) btn.disabled = true;
    // optimistic: each unmarked row gets a quick green wash, top to bottom
    if (!RM.matches) ids.forEach((id, i) => {
      const fg = card.querySelector(`[data-row="${CSS.escape(id)}"] .item-fg`);
      if (fg) fg.animate([{ transform: 'none' }, { transform: 'translateX(10px)', boxShadow: '0 0 0 3px var(--accept)' }, { transform: 'none' }], { duration: 320, delay: i * 70, easing: 'ease-out' });
    });
    try {
      const doc = await post(form, card.dataset.memo);
      // How many the SERVER accepted (#banners[data-accepted]): rows another tab decided, or that changed, are skipped there.
      // Read before the swap: swapping MOVES #banners out of the parsed page.
      const got = doc.querySelector('#banners')?.dataset.accepted;
      const err = swapCommon(doc);
      swapCard(doc, card.dataset.memo, { newRows: ids });
      if (err) return toast({ kind: 'info', msg: err.textContent.trim(), ms: 6000 });
      const n = got === undefined ? ids.length : +got;
      if (!n) return toast({ kind: 'info', msg: 'Nothing new was accepted: those items had changed. Please look again.', ms: 6000 });
      // One request marked N rows; there is no single undo for it. Each row shows its own Undo. (Open question for Will.)
      toast({ kind: 'accept', msg: `${n} item${n === 1 ? '' : 's'} accepted. Each one has its own Undo.` });
    } catch (err) { fallback(form, err); }
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 4. "Run queued changes now"

  async function runQueued(form) {
    const bar = form.closest('.runbar');
    const btn = $('.run', form);
    // a second press (double-click) while sending, or during the celebration, does nothing: one Run, one request
    if (['sending', 'sent'].includes(bar.dataset.state) || $('.celebrate')) return;
    if (btn.getAttribute('aria-disabled') === 'true') {        // nothing ready: say why instead of failing quietly
      bar.classList.remove('is-shake'); void bar.offsetWidth; bar.classList.add('is-shake');
      const firstOpen = $('.item[data-swipe]');
      toast({ kind: 'info', msg: ($('.run-sub', bar)?.textContent || 'Look at each item first') + '.', ms: 3500 });
      if (firstOpen) firstOpen.scrollIntoView({ behavior: RM.matches ? 'auto' : 'smooth', block: 'center' });
      return;
    }
    setRun(bar, 'sending', 'Sending…', 'Handing your changes to Lofty');
    btn.setAttribute('aria-busy', 'true');
    try {
      const doc = await post(form, '*');
      const info = doc.querySelector('#banners [data-sent]');
      if (!info) {                                              // refused (nothing ready any more): show the truth
        const err = swapCommon(doc);
        replaceEl($('#queue'), doc.querySelector('#queue'));
        return toast({ kind: 'info', msg: (err || {}).textContent?.trim() || 'Nothing was sent.', ms: 6000 });
      }
      setRun(bar, 'sent', 'Sent!', 'On the way to Lofty');
      $('.run-icon', bar).innerHTML = svg('check');           // (drops the count badge too: it has gone)
      const n = +info.dataset.sent || 0, changes = +info.dataset.changes || 0;
      const shown = celebrate(n, changes);
      await wait(RM.matches ? 0 : 700);                         // swap behind the overlay
      swapBanners(doc);
      replaceEl($('#queue'), doc.querySelector('#queue'));
      replaceEl($('#attention'), doc.querySelector('#attention'));
      $$('#cards .rec').forEach((c, i) => { c.classList.add('is-enter'); c.style.animationDelay = `${i * 50}ms`; });
      await shown;
    } catch (_) { fallback(form); }
  }

  function setRun(bar, state, label, sub) {
    bar.dataset.state = state;
    $('.run-label', bar).textContent = label;
    $('.run-sub', bar).textContent = sub;
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 5. swipe: Pointer Events, one path for touch, pen and mouse

  const EDGE = 24;          // iOS back-swipe zone: a drag that starts this close to the left edge is not ours
  const SLOP = 8;           // px before we decide horizontal vs vertical
  const COMMIT = 0.32;      // of the row width ...
  const COMMIT_MIN = 96;    // ... but at least this many px
  const FLICK = 0.55;       // px/ms: a quick flick commits even when short (needs 40px of travel)
  const LIMIT = 0.55;       // beyond this share of the width the row rubber-bands (moves at 22%)
  let drag = null;

  document.addEventListener('pointerdown', (e) => {
    if (drag || (e.pointerType === 'mouse' && e.button !== 0) || !e.isPrimary) return;
    const item = e.target.closest('.item[data-swipe]');
    if (!item || pending.has(item.dataset.row) || item.classList.contains('is-flying')) return;
    // a press on a control is a tap on that control, never the start of a swipe (a drag off Cancel must not Accept)
    if (e.target.closest('button, summary, input, textarea, select, a, label, details[open], .no-swipe')) return;
    if (e.clientX < EDGE) return;
    const fg = $('.item-fg', item);
    drag = { item, fg, id: e.pointerId, x0: e.clientX, y0: e.clientY, w: fg.offsetWidth, on: false, armed: false, dx: 0, hist: [[e.timeStamp, e.clientX]] };
  }, { passive: true });

  document.addEventListener('pointermove', (e) => {
    if (!drag || e.pointerId !== drag.id) return;
    const dx = e.clientX - drag.x0, dy = e.clientY - drag.y0;
    if (!drag.on) {
      if (Math.abs(dy) > SLOP && Math.abs(dy) >= Math.abs(dx)) { drag = null; return; }   // a scroll: let it go
      if (Math.abs(dx) < SLOP || Math.abs(dx) < Math.abs(dy) * 1.2) return;
      drag.on = true;
      drag.x0 += Math.sign(dx) * SLOP;                  // no jump when the drag starts
      try { drag.fg.setPointerCapture(e.pointerId); } catch (_) { /* old Safari */ }
      drag.item.classList.add('is-dragging');
    }
    e.preventDefault();
    drag.dx = e.clientX - drag.x0;
    drag.hist.push([e.timeStamp, e.clientX]);
    // velocity window: the last 100 ms, plus the one sample just before it (so a quick flick is measured over its whole span,
    // not cut to a shorter piece that happens to read just under the flick speed)
    while (drag.hist.length > 2 && e.timeStamp - drag.hist[1][0] > 100) drag.hist.shift();
    paint(drag);
  }, { passive: false });

  function paint(d) {
    const lim = d.w * LIMIT;
    let x = d.dx;
    if (Math.abs(x) > lim) x = Math.sign(x) * (lim + (Math.abs(x) - lim) * 0.22);     // rubber band
    const thr = Math.max(COMMIT_MIN, d.w * COMMIT);
    const p = Math.min(1, Math.abs(x) / thr);
    if (RM.matches) d.fg.style.opacity = String(1 - p * 0.35);
    d.fg.style.transform = `translate3d(${x}px,0,0) rotate(${(x / d.w) * 3}deg)`;
    d.item.style.setProperty('--p', p.toFixed(3));
    d.item.dataset.dir = x > 0 ? 'accept' : 'cancel';
    const armed = Math.abs(x) >= thr;
    if (armed !== d.armed) { d.armed = armed; d.item.classList.toggle('is-armed', armed); }   // the "click" moment: icon pops
  }

  function velocity(d) {
    const a = d.hist[0], b = d.hist[d.hist.length - 1];
    return b[0] > a[0] ? (b[1] - a[1]) / (b[0] - a[0]) : 0;
  }

  function endDrag(e, cancelled) {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag; drag = null;
    if (!d.on) return;                                         // a tap: the click goes through untouched
    swallowClick();
    const v = velocity(d);
    const flick = Math.abs(v) > FLICK && Math.abs(d.dx) > 40 && Math.sign(v) === Math.sign(d.dx);
    if (!cancelled && (d.armed || flick)) {
      const dir = d.dx > 0 ? 'accept' : 'cancel';
      const form = $(`.act--${dir === 'accept' ? 'accept' : 'cancel'}`, d.item);
      flyOff(d.item, dir).then(() => mark(form, { alreadyFlown: true }));
    } else settle(d.item);
  }
  document.addEventListener('pointerup', (e) => endDrag(e, false));
  document.addEventListener('pointercancel', (e) => endDrag(e, true));

  // After a drag the browser still fires a click on whatever is under the finger: eat exactly that one.
  function swallowClick() {
    const eat = (ev) => { ev.stopPropagation(); ev.preventDefault(); };
    document.addEventListener('click', eat, { capture: true, once: true });
    setTimeout(() => document.removeEventListener('click', eat, { capture: true }), 350);
  }

  function settle(item) {
    const fg = $('.item-fg', item);
    item.classList.remove('is-dragging', 'is-armed');
    item.classList.add('is-settling');
    fg.style.transform = ''; fg.style.opacity = '';            // the CSS spring transition carries it home
    const done = () => { item.classList.remove('is-settling'); delete item.dataset.dir; item.style.removeProperty('--p'); };
    fg.addEventListener('transitionend', done, { once: true });
    setTimeout(done, 450);
  }

  function flyOff(item, dir) {
    const fg = $('.item-fg', item);
    item.dataset.dir = dir;
    item.style.setProperty('--p', '1');
    item.classList.remove('is-dragging');
    item.classList.add('is-armed', 'is-flying');
    if (RM.matches) { fg.style.transform = ''; return wait(160); }     // reduced motion: a fade, no travel
    const s = dir === 'accept' ? 1 : -1;
    requestAnimationFrame(() => { fg.style.transform = `translate3d(${s * (item.offsetWidth + 80)}px,0,0) rotate(${s * 8}deg)`; });
    return wait(240);
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 6. the bottom sheet: the server's <details><summary>Edit</summary><form>…</form></details> becomes a <dialog>

  let sheet = null, sheetOrigin = null, sheetHome = null;

  function getSheet() {
    if (sheet) return sheet;
    sheet = document.createElement('dialog');
    sheet.className = 'sheet';
    sheet.setAttribute('aria-labelledby', 'sheet-title');
    sheet.innerHTML = '<div class="sheet-inner"><div class="sheet-grab" aria-hidden="true"></div><div class="sheet-head">' +
      '<h2 class="sheet-title" id="sheet-title"></h2><button type="button" class="btn-link" data-sheet-close>Close</button></div>' +
      '<div class="sheet-body"></div></div>';
    document.body.appendChild(sheet);
    sheet.addEventListener('cancel', (e) => { e.preventDefault(); closeSheet(); });            // Escape
    sheet.addEventListener('click', (e) => {
      if (e.target === sheet || e.target.closest('[data-sheet-close]')) closeSheet();           // backdrop tap, or Close
    });
    return sheet;
  }

  document.addEventListener('click', (e) => {
    const summary = e.target.closest('details[data-sheet] > summary');
    if (!summary || typeof HTMLDialogElement !== 'function') return;     // no <dialog>: the inline <details> still works
    e.preventDefault();
    openSheet(summary.parentElement);
  });

  function openSheet(details) {
    const d = getSheet();
    const form = $('form', details);
    if (!form) return;
    sheetOrigin = details;
    sheetHome = document.createComment('sheet-form');
    form.before(sheetHome);
    $('.sheet-title', d).textContent = details.dataset.sheetTitle || 'Edit';
    $$('.sheet-body form', d).forEach((f) => f.remove());     // a stray form from an earlier, already answered save
    $('.sheet-body', d).appendChild(form);
    d.classList.remove('is-closing');
    d.showModal();                                               // focus trap, Escape, inert page: all native
    document.documentElement.classList.add('sheet-open');        // and the page behind does not scroll
    startFit();                                                  // and it stays above the on-screen keyboard (6b)
    const first = $('input:not([type=hidden]), textarea', form);
    if (first) {
      first.focus({ preventScroll: true });
      // caret at the end, not everything selected: one stray tap must not wipe the text
      if (first.setSelectionRange && /^(text|tel|email|search|textarea)$|^$/.test(first.type || '')) { const n = first.value.length; try { first.setSelectionRange(n, n); } catch (_) {} }
    }
  }

  function closeSheet({ keepForm = false } = {}) {
    if (!sheet || !sheet.open) return;
    const d = sheet, origin = sheetOrigin, home = sheetHome, form = $('.sheet-body form', d);
    const finish = () => {
      stopFit();
      document.documentElement.classList.remove('sheet-open');
      d.classList.remove('is-closing');
      d.close();
      // keepForm: the form is being submitted; the card will be re-rendered, so the old form is simply dropped.
      if (!keepForm && form && home && home.isConnected) home.replaceWith(form); else if (home) home.remove();
      // keepForm: the submitted form stays in the (closed) sheet until the answer is in: on failure the native submit
      // still has a connected form to send; on success mark() drops it.
      const summary = origin && origin.isConnected && $('summary', origin);
      if (summary) summary.focus({ preventScroll: true });      // focus goes back to the Edit button
      sheetOrigin = sheetHome = null;
    };
    if (RM.matches) return finish();
    d.classList.add('is-closing');
    setTimeout(finish, 210);
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 6b. the sheet sits on top of the on-screen keyboard, not under it (Will, 2026-11-29, on his iPhone).
  // iOS Safari does not shrink the page, dvh or position:fixed when the keyboard opens: only the VISUAL viewport shrinks, so a sheet
  // at bottom:0 stays behind the keyboard. While the sheet is open, and only while a keyboard covers part of the screen, the sheet is
  // placed by the visual viewport instead: its bottom on the keyboard's top edge, its height capped to what is still visible, and the
  // focused field scrolled into view inside it. Chrome on Android resizes the page itself (viewport meta interactive-widget), so there
  // nothing is covered and this does nothing. Styles are set through the CSSOM (allowed by the CSP), never a style="" attribute.

  const KEYBOARD_MIN = 80;          // px of screen covered before we call it a keyboard (toolbar changes are smaller)
  let fitRaf = 0, fitRO = null;

  // Pure: where the sheet goes. layoutH: the page's own height (does not change with the keyboard); vv: {height, offsetTop, scale};
  // sheetH: the sheet's natural height. null = leave the stylesheet's placement alone.
  function sheetPlacement(layoutH, vv, sheetH) {
    if (!vv || !(vv.height > 0) || (vv.scale || 1) > 1.05) return null;          // zoomed in: the reader is panning on purpose
    if (layoutH - vv.height < KEYBOARD_MIN) return null;
    const maxH = Math.max(160, Math.floor(vv.height - 12));
    const top = Math.max(vv.offsetTop, Math.round(vv.offsetTop + vv.height - Math.min(sheetH, maxH)));
    return { top, maxH };
  }

  function clearFit() {
    if (!sheet) return;
    ['top', 'bottom', 'max-height'].forEach((p) => sheet.style.removeProperty(p));
  }

  function fitSheet() {
    fitRaf = 0;
    const vv = window.visualViewport;
    if (!sheet || !sheet.open || !vv) return;
    const layoutH = document.documentElement.clientHeight;
    if (!sheetPlacement(layoutH, vv, 0)) return clearFit();
    sheet.style.setProperty('max-height', `${Math.max(160, Math.floor(vv.height - 12))}px`);
    sheet.style.setProperty('bottom', 'auto');
    const place = sheetPlacement(layoutH, vv, sheet.offsetHeight);
    sheet.style.setProperty('top', `${place.top}px`);
    const f = document.activeElement;
    if (f && sheet.contains(f) && f.matches('input, textarea, select')) f.scrollIntoView({ block: 'nearest' });
  }
  const queueFit = () => { if (!fitRaf) fitRaf = requestAnimationFrame(fitSheet); };

  function startFit() {
    const vv = window.visualViewport;
    if (!vv || !sheet) return;
    vv.addEventListener('resize', queueFit);
    vv.addEventListener('scroll', queueFit);                     // iOS pans the visual viewport (offsetTop) to show a focused field
    sheet.addEventListener('focusin', queueFit);
    if (typeof ResizeObserver === 'function') { fitRO = new ResizeObserver(queueFit); fitRO.observe(sheet); }
    queueFit();
  }

  function stopFit() {
    const vv = window.visualViewport;
    if (vv) { vv.removeEventListener('resize', queueFit); vv.removeEventListener('scroll', queueFit); }
    if (sheet) sheet.removeEventListener('focusin', queueFit);
    if (fitRO) { fitRO.disconnect(); fitRO = null; }
    if (fitRaf) { cancelAnimationFrame(fitRaf); fitRaf = 0; }
    clearFit();
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 7. toasts (one at a time, polite live region, Undo inside)

  let toastEl = null, toastTimer = 0;
  function region() {
    let r = $('#toasts');
    if (!r) { r = document.createElement('div'); r.id = 'toasts'; r.className = 'toasts'; r.setAttribute('role', 'status'); r.setAttribute('aria-live', 'polite'); document.body.appendChild(r); }
    placeToasts(r);
    return r;
  }
  // sit just above the run bar while it is on screen (it is sticky, so this changes only near the end of the queue)
  function placeToasts(r = $('#toasts')) {
    if (!r) return;
    const bar = $('#runbar .run');
    const top = bar ? bar.getBoundingClientRect().top : innerHeight;
    r.style.bottom = top < innerHeight ? `${Math.max(16, innerHeight - top + 10)}px` : '';
  }
  window.addEventListener('scroll', () => { if (toastEl) placeToasts(); }, { passive: true });

  function toast({ kind = 'info', msg, undo = null, ms = 5000 }) {
    const r = region();
    if (toastEl) dismissToast(toastEl, true);
    const el = document.createElement('div');
    el.className = `toast toast--${kind}`;
    const ic = { accept: 'check', cancel: 'x', edit: 'edit', info: 'info' }[kind];
    el.innerHTML = `<span class="toast-icon">${svg(ic)}</span><span class="toast-msg"></span>` +
      (undo ? `<button type="button" class="toast-undo">${svg('undo')}Undo</button>` : '') + '<span class="toast-timer" aria-hidden="true"></span>';
    $('.toast-msg', el).textContent = msg;
    $('.toast-timer', el).style.animationDuration = ms + 'ms';
    if (undo) $('.toast-undo', el).addEventListener('click', () => { dismissToast(el); undo(); });
    // hovering or focusing the toast pauses it (time to reach Undo)
    const pause = () => { clearTimeout(toastTimer); $('.toast-timer', el).style.animationPlayState = 'paused'; };
    const resume = () => { $('.toast-timer', el).style.animationPlayState = 'running'; toastTimer = setTimeout(() => dismissToast(el), 1800); };
    el.addEventListener('pointerenter', pause); el.addEventListener('pointerleave', resume);
    el.addEventListener('focusin', pause); el.addEventListener('focusout', resume);
    r.appendChild(el);
    toastEl = el;
    setTimeout(placeToasts, 320);                             // again once the row's height tween has finished
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => dismissToast(el), ms);
  }
  function dismissToast(el, now) {
    if (toastEl === el) toastEl = null;
    if (now || RM.matches) return el.remove();
    el.classList.add('is-leaving');
    setTimeout(() => el.remove(), 200);
  }

  // ---------------------------------------------------------------------------------------------------------------
  // 8. delight: count-up, confetti, the Run celebration

  function countUp(el, from, to, ms) {
    if (RM.matches) { el.textContent = to; return; }
    const t0 = performance.now();
    const step = (t) => {
      const k = Math.min(1, (t - t0) / ms), e = 1 - Math.pow(1 - k, 3);
      el.textContent = Math.round(from + (to - from) * e);
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  function palette() {
    const cs = getComputedStyle(document.documentElement);
    return ['--accept', '--accept-2', '--edit', '--property-ink', '--reminder-ink', '--note-ink', '--contact-ink', '--avatar-a']
      .map((v) => cs.getPropertyValue(v).trim()).filter(Boolean);
  }

  /* Confetti on a <canvas>: rectangles + circles, gravity, drag, spin, fade. Runs ~1.6 s, then removes itself. */
  function confetti(canvas, origins) {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const W = canvas.clientWidth, H = canvas.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    const ctx = canvas.getContext('2d'); ctx.scale(dpr, dpr);
    const colors = palette();
    const parts = [];
    for (const o of origins) for (let i = 0; i < o.count; i++) {
      const a = o.angle + (Math.random() - 0.5) * o.spread, sp = o.power * (0.55 + Math.random() * 0.6);
      parts.push({ x: o.x, y: o.y, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp, r: Math.random() * Math.PI, vr: (Math.random() - 0.5) * 0.3,
        w: 6 + Math.random() * 6, h: 4 + Math.random() * 5, c: colors[(Math.random() * colors.length) | 0], round: Math.random() < 0.3, life: 0 });
    }
    let last = performance.now();
    return new Promise((resolve) => {
      const tick = (t) => {
        const dt = Math.min(32, t - last) / 16.67; last = t;
        ctx.clearRect(0, 0, W, H);
        let alive = 0;
        for (const p of parts) {
          p.life += dt; p.vy += 0.32 * dt; p.vx *= Math.pow(0.985, dt); p.vy *= Math.pow(0.985, dt);
          p.x += p.vx * dt; p.y += p.vy * dt; p.r += p.vr * dt;
          const alpha = Math.max(0, 1 - p.life / 95);
          if (alpha <= 0 || p.y > H + 20) continue;
          alive++;
          ctx.save(); ctx.globalAlpha = alpha; ctx.translate(p.x, p.y); ctx.rotate(p.r); ctx.fillStyle = p.c;
          if (p.round) { ctx.beginPath(); ctx.arc(0, 0, p.h / 1.6, 0, 6.283); ctx.fill(); }
          else ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h * Math.abs(Math.cos(p.r * 2)) + 1);   // the flutter
          ctx.restore();
        }
        if (alive) requestAnimationFrame(tick); else resolve();
      };
      requestAnimationFrame(tick);
    });
  }

  let burstCanvas = null;
  function burst(x, y, count) {
    if (RM.matches) return;
    if (!burstCanvas) {
      burstCanvas = document.createElement('canvas');
      burstCanvas.setAttribute('aria-hidden', 'true');
      Object.assign(burstCanvas.style, { position: 'fixed', inset: '0', width: '100%', height: '100%', pointerEvents: 'none', zIndex: '70' });
      document.body.appendChild(burstCanvas);
    }
    confetti(burstCanvas, [{ x, y, count, angle: -Math.PI / 2, spread: Math.PI * 1.1, power: 7 }]);
  }

  function celebrate(n, changes) {
    return new Promise((resolve) => {
      const prevFocus = document.activeElement;
      const o = document.createElement('div');
      o.className = 'celebrate';
      o.setAttribute('role', 'alertdialog');
      o.setAttribute('aria-labelledby', 'cel-title');
      o.innerHTML = (RM.matches ? '' : '<canvas aria-hidden="true"></canvas>') + '<div class="celebrate-card">' +
        `<div class="celebrate-badge" aria-hidden="true">${svg('check')}</div>` +
        `<p class="celebrate-title" id="cel-title"><span class="num">${RM.matches ? n : 0}</span> recording${n === 1 ? '' : 's'} on ${n === 1 ? 'its' : 'their'} way to Lofty</p>` +
        `<p class="celebrate-sub">${changes} change${changes === 1 ? '' : 's'}. ${n === 1 ? 'It' : 'They'}’ll show under “Sent to Lofty” in a few minutes.</p>` +
        '<button type="button" class="btn btn--all">Nice!</button></div>';
      document.body.appendChild(o);
      const btn = $('button', o);
      btn.focus({ preventScroll: true });
      if (!RM.matches) {
        countUp($('.num', o), 0, n, 500);
        const W = innerWidth, H = innerHeight;
        confetti($('canvas', o), [
          { x: W * 0.5, y: H * 0.42, count: 90, angle: -Math.PI / 2, spread: Math.PI * 1.6, power: 13 },
          { x: -10, y: H * 0.75, count: 45, angle: -Math.PI / 3, spread: 0.7, power: 17 },
          { x: W + 10, y: H * 0.75, count: 45, angle: -Math.PI * 2 / 3, spread: 0.7, power: 17 },
        ]);
      }
      let closed = false;
      const close = () => {
        if (closed) return; closed = true;
        o.classList.add('is-leaving');
        setTimeout(() => { o.remove(); const h = $('#progress h1') || prevFocus; if (h) { h.setAttribute('tabindex', '-1'); h.focus({ preventScroll: true }); } resolve(); }, RM.matches ? 0 : 250);
      };
      btn.addEventListener('click', close);
      o.addEventListener('click', (e) => { if (e.target === o || e.target.tagName === 'CANVAS') close(); });
      o.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); if (e.key === 'Tab') { e.preventDefault(); btn.focus(); } });
      setTimeout(close, 4200);
    });
  }

  // the toast live region exists from the start: a region created together with its first message is often not announced
  region();

  // first paint: cards rise in, once per page load (not on swaps)
  if (!RM.matches) $$('#cards .rec').forEach((c, i) => { c.classList.add('is-enter'); c.style.animationDelay = `${60 + i * 60}ms`; });
})();
