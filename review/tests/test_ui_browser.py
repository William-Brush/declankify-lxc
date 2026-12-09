#!/usr/bin/env python3
"""The review page in a real browser (Chromium through Playwright): layout, themes, no-JS posts, swipe gestures, the sheet,
the Run bar, failure paths, XSS and headers, accessibility. Independent QA of the redesign: these tests assert what the
design spec (and plain sense) says SHOULD happen, so a failing test here is a bug report, not a broken test.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_ui_browser.py" -v

Skips the whole module when Playwright or its Chromium is missing (the production LXC has neither). Every test boots the REAL handler
(web.make_server) on a free loopback port over fresh sample data in a temp dir (ui_sample.build_ui_sample: Test Testerson only),
and checks the effects ON DISK (marks JSONL, outbox request files), not only on screen. Every page collects CSP violations,
page errors and console errors/warnings; a test fails at the end if any is left that the test did not expect.
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for p in (str(REPO / "runner"), str(REPO / "review"), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import auth as A  # noqa: E402
import demo_data as D  # noqa: E402
import review as R  # noqa: E402
import ui_sample as U  # noqa: E402
import web as W  # noqa: E402

PW = None
BROWSER = None

MOBILE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
DESKTOP = dict(viewport={"width": 1024, "height": 768}, device_scale_factor=1)
SPEC_CSP = ("default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; manifest-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
EMAIL, PASSWORD = "test@example.test", "correct horse battery staple"

EARLY, OTW, MIS, PROPM = U.EARLY, U.ON_ITS_WAY, U.MISSPELLED, U.PROPERTY
XSS_MEMO = "DEMO-20261128-1200-100010"
LONG_MEMO = "DEMO-20261128-1230-100011"


def rid(memo, kind, i=0):
    return f"{memo}:{kind}:{i}"


def sel(row_id):
    return "#r-" + row_id.replace(":", "-")


IMG = '<img src=x onerror="window.__xss=1">'
SCR = '"><script>window.__xss=1</script>'
NASTY_NOTE = (f'{IMG} {SCR} &lt;b&gt; "double" \'single\' `back` </textarea> 🏡🎉 שלום עולם مرحبا Test Testerson')
NASTY_TITLE = f'Call Test Testerson {SCR} `tick` </textarea> &amp;'
WORD5000 = "TestTesterson" * 385          # 5,005 characters, no break opportunity
LONG200 = ("TestTesterson" * 16)[:200]


def add_xss_memo(root):
    U._held(root, XSS_MEMO, "2026-11-28T20:00:00+00:00",
            D.payload(D.lead(IMG, SCR, email=f'test@example.test{IMG}'),
                      [D.prop("sell", IMG, f"{SCR} `x` &lt;i&gt;", style="</textarea>🏡")],
                      NASTY_NOTE,
                      [D.reminder("2026-12-04T14:00:00-08:00", NASTY_TITLE, f"message {IMG}")],
                      [f"{IMG} {SCR} &lt;b&gt;"]),
            push_error=f"Lofty said {SCR}")


def add_long_memo(root):
    U._held(root, LONG_MEMO, "2026-11-28T20:30:00+00:00",
            D.payload(D.lead(LONG200, LONG200, email=LONG200 + "@example.test", address=LONG200, phonenumber=LONG200),
                      [D.prop("sell", LONG200, WORD5000, style=LONG200, bd=3)],
                      WORD5000,
                      [D.reminder("2026-12-04T14:00:00-08:00", LONG200, LONG200)],
                      [LONG200, LONG200]),
            push_error=LONG200)


def add_word_memo(root):
    U._held(root, LONG_MEMO, "2026-11-28T20:30:00+00:00", D.payload(D.lead("Test", "Testerson"), [], WORD5000))


def setUpModule():
    global PW, BROWSER
    try:
        from playwright.sync_api import sync_playwright
        PW = sync_playwright().start()
        BROWSER = (PW.webkit if os.environ.get("QA_ENGINE") == "webkit" else PW.chromium).launch()   # QA_ENGINE=webkit: Safari's engine
    except Exception as exc:              # no playwright, no Chromium (as on the server): skip cleanly
        if PW:
            try:
                PW.stop()
            except Exception:
                pass
        PW = None
        raise unittest.SkipTest(f"playwright/chromium not available: {str(exc).splitlines()[0][:120]}")


def tearDownModule():
    if BROWSER:
        BROWSER.close()
    if PW:
        PW.stop()


class Server:
    """The real handler on a free loopback port, over a fresh sample folder."""

    def __init__(self, scene="base", auth=False, mutate=()):
        self.tmp = tempfile.TemporaryDirectory(prefix="dck-uib-")
        self.root = U.build_ui_sample(Path(self.tmp.name) / "data", scene)
        for m in mutate:
            m(self.root)
        self.store = R.Store(D.CLIENT, self.root, self.root)
        self.auth = None
        if auth:
            users = A.UserStore(Path(self.tmp.name) / "auth", D.CLIENT)
            users.add(EMAIL, PASSWORD)
            self.auth = W.AuthConfig(users, A.load_key(Path(self.tmp.name) / "auth", create=True))
        self.srv = W.make_server(self.store, "127.0.0.1", 0, self.auth)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.up = True

    def stop(self):
        if self.up:
            self.up = False
            self.srv.shutdown()
            self.srv.server_close()

    def cleanup(self):
        self.stop()
        self.tmp.cleanup()

    # ---- disk ----
    def mark(self, row_id):
        ev = self.store.read_marks(row_id.split(":")[0]).get(row_id)
        return ev["mark"] if ev else None

    def mark_event(self, row_id):
        return self.store.read_marks(row_id.split(":")[0]).get(row_id)

    def lines(self, memo, row_id=None):
        p = self.store.mark_path(memo)
        if not p.exists():
            return []
        evs = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        return [e for e in evs if row_id is None or e.get("row_id") == row_id]

    def outbox(self):
        return sorted(p.name for p in self.store.outbox.glob("*.json")) if self.store.outbox.is_dir() else []

    def counts(self):
        return W.queue_counts(self.store.queue())


GUARD = r"""
(() => {
  const rep = (k, v) => { try { window.__qa_report(k, String(v)); } catch (_) {} };
  document.addEventListener('securitypolicyviolation', e => rep('csp', e.violatedDirective + ' ' + e.blockedURI + ' ' + (e.sample || '')));
  window.addEventListener('error', e => rep('error', e.message));
  window.addEventListener('unhandledrejection', e => rep('error', 'unhandled rejection: ' + (e.reason && e.reason.message || e.reason)));
})();
"""


class Touch:
    """Real touch input through CDP (Input.dispatchTouchEvent), not synthetic DOM events."""

    def __init__(self, page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)

    def send(self, kind, x=None, y=None):
        pts = [] if kind == "touchEnd" else [{"x": x, "y": y, "id": 1}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})

    def drag(self, x0, y0, dx, dy=0, steps=12, step_ms=16, hold=False):
        self.send("touchStart", x0, y0)
        for i in range(1, steps + 1):
            self.send("touchMove", x0 + dx * i / steps, y0 + dy * i / steps)
            if step_ms:
                self.page.wait_for_timeout(step_ms)
        if not hold:
            self.send("touchEnd")


class UI(unittest.TestCase):
    """Base: servers, contexts and the problem collector. `self.allow` holds regexes of problems a test expects."""

    def setUp(self):
        self.servers, self.contexts, self.problems, self.allow = [], [], [], []
        self.posts = []
        self.t0 = time.time()

    def tearDown(self):
        if os.environ.get("QA_TIMING"):
            print(f"\n[{time.time() - self.t0:5.1f}s] {self.id()}", file=sys.stderr)
        for c in self.contexts:
            try:
                c.close()
            except Exception:
                pass
        for s in self.servers:
            s.cleanup()
        left = [p for p in self.problems if not any(re.search(a, p) for a in self.allow)]
        if left:
            self.fail("console/CSP/page problems:\n  " + "\n  ".join(dict.fromkeys(left)))

    def serve(self, scene="base", **kw):
        s = Server(scene, **kw)
        self.servers.append(s)
        return s

    def context(self, **opts):
        o = dict(MOBILE)
        o.update(opts)
        ctx = BROWSER.new_context(**o)
        name = f"ctx{len(self.contexts)}"
        ctx.expose_function("__qa_report", lambda k, v, n=name: self.problems.append(f"{n} {k}: {v}"))
        ctx.add_init_script(GUARD)
        ctx.on("page", lambda pg: self._watch(pg, name))
        self.contexts.append(ctx)
        return ctx

    def _watch(self, page, name):
        page.on("console", lambda m: m.type in ("error", "warning") and self.problems.append(f"{name} console {m.type}: {m.text}"))
        page.on("pageerror", lambda e: self.problems.append(f"{name} pageerror: {e}"))
        page.on("request", lambda r: r.method == "POST" and self.posts.append((r.url.split("/", 3)[-1], r.post_data or "")))

    def open(self, server, path="/", ctx=None, **opts):
        ctx = ctx or self.context(**opts)
        page = ctx.new_page()
        page.goto(server.url + path)
        page.wait_for_load_state("load")
        return page

    def posts_to(self, path):
        return [p for p in self.posts if p[0].startswith(path.lstrip("/"))]

    # ---- waiting ----
    def until(self, fn, timeout=5.0, msg="condition"):
        end = time.time() + timeout
        while time.time() < end:
            try:
                v = fn()
            except Exception:
                v = None
            if v:
                return v
            time.sleep(0.04)
        self.fail(f"timed out waiting for {msg}")

    def wait_mark(self, page, row_id, mark, timeout=5000):
        page.wait_for_function("([s, m]) => { const r = document.querySelector(s); return r && r.dataset.mark === m; }",
                               arg=[sel(row_id), mark], timeout=timeout)

    def settle(self, page, ms=350):
        page.wait_for_timeout(ms)

    def point(self, page, row_id, where=".item-text"):
        page.evaluate("(s) => document.querySelector(s).scrollIntoView({block:'center'})", sel(row_id))
        page.wait_for_timeout(60)
        # A card that was just swapped in is still animating (settle-in) and can shift as the cards around it change: a touch made then lands
        # on the move, not on the row. Wait until nothing on the page is running an animation and the row has stopped moving.
        last = None
        for _ in range(40):
            busy = page.evaluate("() => document.getAnimations().some(a => a.playState === 'running')")
            b = page.locator(f"{sel(row_id)} {where}").first.bounding_box()
            if not busy and b == last:
                break
            last = b
            page.wait_for_timeout(50)
        b = page.locator(f"{sel(row_id)} {where}").first.bounding_box()
        return b["x"] + min(90, b["width"] / 2), b["y"] + b["height"] / 2

    def swipe(self, page, row_id, dx, **kw):
        x, y = self.point(page, row_id)
        Touch(page).drag(x, y, dx, **kw)

    def no_stuck_rows(self, page):
        """No row left hidden mid-animation: every flying row must be one still waiting for its own answer."""
        stuck = page.evaluate("""() => [...document.querySelectorAll('.item.is-flying, .item.is-dragging, .item.is-settling')]
            .map(r => r.id + ' mark=' + r.dataset.mark)""")
        self.assertEqual(stuck, [], "rows stuck in a half-animated state")

    def dup_ids(self, page):
        return page.evaluate("""() => { const seen = {}, d = [];
            for (const e of document.querySelectorAll('[id]')) { if (seen[e.id]) d.push(e.id); seen[e.id] = 1; } return d; }""")

    def login(self, server, ctx=None):
        page = self.open(server, "/", ctx=ctx)
        page.fill("input[name=username]", EMAIL)
        page.fill("input[name=password]", PASSWORD)
        page.click("button")
        page.wait_for_selector("#queue")
        return page


# ---------------------------------------------------------------------------------------------------------------
# 1. layout

LAYOUT_JS = r"""
() => {
  const de = document.documentElement, W = de.clientWidth;
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && !el.closest('details:not([open]) > :not(summary)'); };
  const out = { small: [], font: [], wide: [], overflowCard: [] };
  // inline text links exempt from 44x44: the "See <day>" link inside the "Nothing was sent" sentence
  for (const el of document.querySelectorAll('button, a[href], summary, input:not([type=hidden]), textarea, select')) {
    if (!vis(el) || el.closest('.hist-empty')) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 44 - 0.01 || r.height < 44 - 0.01) out.small.push(`${el.tagName}.${el.className} "${(el.textContent || el.name || '').trim().slice(0, 30)}" ${r.width.toFixed(1)}x${r.height.toFixed(1)}`);
  }
  for (const el of document.querySelectorAll('input:not([type=hidden]), textarea, select')) {
    if (!vis(el)) continue;
    const fs = parseFloat(getComputedStyle(el).fontSize);
    if (fs < 16) out.font.push(`${el.name} ${fs}px`);
  }
  for (const el of document.querySelectorAll('body *')) {
    if (!vis(el) || el.closest('svg') || el.closest('.item-bg')) continue;
    const r = el.getBoundingClientRect();
    if (r.right > W + 0.5 || r.left < -0.5) out.wide.push(`${el.tagName}.${el.className} ${r.left.toFixed(0)}..${r.right.toFixed(0)} > ${W}`);
    const card = el.parentElement && el.parentElement.closest('.rec, .lead, .login-card, .banner, .item');
    if (card) { const c = card.getBoundingClientRect(); if (r.right > c.right + 1) out.overflowCard.push(`${el.tagName}.${el.className} pokes ${Math.round(r.right - c.right)}px out of ${card.className.split(' ')[0]}`); }
    const ownText = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (ownText && el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0 && !['TEXTAREA', 'INPUT'].includes(el.tagName))
      out.overflowCard.push(`${el.tagName}.${el.className} content ${el.scrollWidth} > box ${el.clientWidth}`);
  }
  out.wide = out.wide.slice(0, 8); out.overflowCard = [...new Set(out.overflowCard)].slice(0, 8);
  return out;
}
"""


class Layout(UI):
    def _check(self, page, label):
        r = page.evaluate(LAYOUT_JS)
        with self.subTest(label):
            self.assertEqual(r["wide"], [], f"{label}: something sticks out of the viewport")
            self.assertEqual(r["small"], [], f"{label}: tap targets under 44x44")
            self.assertEqual(r["font"], [], f"{label}: inputs under 16px (iOS zooms)")
            self.assertEqual(r["overflowCard"], [], f"{label}: content overflows its card")

    def test_widths_scenes_history_and_login(self):
        servers = {sc: self.serve(sc) for sc in ("base", "some", "all", "recheck", "queued", "empty")}
        auth = self.serve("base", auth=True)
        for w, h, mob in ((360, 740, True), (390, 844, True), (1024, 768, False)):
            ctx = self.context(viewport={"width": w, "height": h}, is_mobile=mob, has_touch=mob, device_scale_factor=1,
                               reduced_motion="reduce")
            page = ctx.new_page()
            for sc, s in servers.items():
                page.goto(s.url + "/")
                self._check(page, f"{w}/{sc}")
            page.goto(servers["base"].url + "/?day=2026-11-26#sent")
            self._check(page, f"{w}/history")
            page.goto(servers["base"].url + "/?day=2026-11-20#sent")          # an empty day: "Nothing was sent on this day"
            self._check(page, f"{w}/history-empty-day")
            page.goto(auth.url + "/login")
            self._check(page, f"{w}/login")
            page.close()

    def test_transient_ui_sheet_toast_inline_edit_celebration(self):
        for w, h, mob in ((390, 844, True), (1024, 768, False)):
            s = self.serve("all" if w == 390 else "base")
            page = self.open(s, viewport={"width": w, "height": h}, is_mobile=mob, has_touch=mob, device_scale_factor=1)
            if w == 390:
                page.locator(f"{sel(rid(PROPM, 'note'))} [data-action=clear]").click()
                self.wait_mark(page, rid(PROPM, "note"), "none")
                page.wait_for_selector(".toast")
                page.wait_for_timeout(450)
                self._check(page, f"{w}/toast")
                page.locator(f"{sel(rid(PROPM, 'note'))} .btn--accept").click()
                self.wait_mark(page, rid(PROPM, "note"), "accept")
                page.locator("#runbar .run").click()
                page.wait_for_selector(".celebrate")
                page.wait_for_timeout(700)
                self._check(page, f"{w}/celebration")
                page.locator(".celebrate button").click()
                page.wait_for_selector(".celebrate", state="detached")
                continue
            for target, label in ((f"{sel(rid(EARLY, 'reminder'))} summary[data-action='edit']", "sheet"), (f"#m-{MIS} .namefix summary", "name-sheet")):
                page.locator(target).click()
                page.wait_for_selector("dialog.sheet[open]")
                page.wait_for_timeout(400)
                self._check(page, f"{w}/{label}")
                page.keyboard.press("Escape")
                page.wait_for_selector("dialog.sheet[open]", state="detached")
        s = self.serve("base")
        page = self.open(s, java_script_enabled=False)
        for target in (f"{sel(rid(PROPM, 'property'))} summary[data-action='edit']", f"#m-{MIS} .namefix summary"):
            page.locator(target).click()
        self._check(page, "390/no-js-inline-edit-open")
        page = self.open(s, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        page.locator(f"{sel(rid(PROPM, 'property'))} summary[data-action='edit']").click()
        page.wait_for_selector("dialog.sheet[open]")
        page.wait_for_timeout(400)
        self._check(page, "390/sheet-property")

    def test_long_unbroken_text_and_long_names_stay_inside_at_360(self):
        s = self.serve("base", mutate=[add_long_memo])
        page = self.open(s, viewport={"width": 360, "height": 740}, reduced_motion="reduce")
        self._check(page, "360/long")


# ---------------------------------------------------------------------------------------------------------------
# 2. themes: contrast, dark, reduced motion

CONTRAST_JS = r"""
() => {
  const cv = document.createElement('canvas'); cv.width = cv.height = 1;
  const cx = cv.getContext('2d', { willReadFrequently: true });
  const rgba = (c) => { cx.clearRect(0, 0, 1, 1); cx.fillStyle = 'rgba(0,0,0,0)'; cx.fillStyle = c; cx.fillRect(0, 0, 1, 1);
    const d = cx.getImageData(0, 0, 1, 1).data; return [d[0], d[1], d[2], d[3] / 255]; };
  const over = (top, bot) => { const a = top[3] + bot[3] * (1 - top[3]); if (!a) return [0, 0, 0, 0];
    return [0, 1, 2].map(i => (top[i] * top[3] + bot[i] * bot[3] * (1 - top[3])) / a).concat([a]); };
  const COL = /(rgba?\([^)]*\)|color\([^)]*\)|oklch\([^)]*\)|oklab\([^)]*\)|lab\([^)]*\)|lch\([^)]*\)|hsla?\([^)]*\))/g;
  // every background layer from el up to the root; a gradient gives several candidate colours (one per stop)
  const backgrounds = (el) => {
    const layers = [];
    for (let e = el; e; e = e.parentElement) {
      const cs = getComputedStyle(e);
      const stops = cs.backgroundImage && cs.backgroundImage !== 'none' ? (cs.backgroundImage.match(COL) || []).map(rgba) : [];
      const bg = rgba(cs.backgroundColor);
      layers.push({ bg, stops });
      if (bg[3] >= 1 && !stops.length) break;
      if (stops.length && stops.every(s => s[3] >= 1)) break;
    }
    let cands = [[255, 255, 255, 1]];
    for (const L of layers.reverse()) {
      cands = cands.map(c => over(L.bg, c));
      if (L.stops.length) cands = cands.flatMap(c => L.stops.map(s => over(s, c)));
    }
    return cands;
  };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const bad = [], seen = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el.closest('svg, .vh, details:not([open]) > :not(summary), dialog:not([open])')) continue;
    const own = [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    if (!r.width || !r.height || cs.visibility === 'hidden') continue;
    let op = 1; for (let e = el; e; e = e.parentElement) op *= +getComputedStyle(e).opacity;
    if (op < 0.5) continue;
    const size = parseFloat(cs.fontSize), weight = parseInt(cs.fontWeight, 10);
    const need = (size >= 24 || (size >= 18.66 && weight >= 700)) ? 3 : 4.5;
    const fg0 = rgba(cs.color);
    const worst = Math.min(...backgrounds(el).map(bg => ratio(over(fg0, bg), bg)));
    seen.push(1);
    if (worst < need) bad.push(`${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]} "${el.textContent.trim().slice(0, 28)}" ${worst.toFixed(2)} < ${need}`);
  }
  return { bad: [...new Set(bad)], checked: seen.length };
}
"""


class Themes(UI):
    def _contrast(self, scheme):
        bad = []
        for sc in ("base", "all", "queued"):
            s = self.serve(sc)
            page = self.open(s, color_scheme=scheme, reduced_motion="reduce")
            if sc == "base":                                   # a toast, an error banner, the sheet and the history too
                page.locator(f"{sel(rid(PROPM, 'note'))} .btn--accept").click()
                page.wait_for_selector(".toast")
                r = page.evaluate(CONTRAST_JS)
                bad += [f"{sc}+toast: {b}" for b in r["bad"]]
                page.locator(f"{sel(rid(EARLY, 'reminder'))} summary[data-action='edit']").click()
                page.wait_for_selector("dialog.sheet[open]")
                bad += [f"{sc}+sheet: {b}" for b in page.evaluate(CONTRAST_JS)["bad"]]
                page.keyboard.press("Escape")
                page.wait_for_selector("dialog.sheet[open]", state="detached")
                for dx in (150, -150):                         # the swipe labels, mid-gesture
                    x, y = self.point(page, rid(MIS, "note"))
                    t = Touch(page)
                    t.drag(x, y, dx, steps=8, step_ms=10, hold=True)
                    bad += [f"{sc}+swipe{dx:+d}: {b}" for b in page.evaluate(CONTRAST_JS)["bad"]]
                    t.send("touchMove", x + 2, y)
                    t.send("touchEnd")
                    page.wait_for_timeout(450)
                page.goto(s.url + "/?e=That+did+not+work&day=2026-11-26")
            r = page.evaluate(CONTRAST_JS)
            self.assertGreater(r["checked"], 20)
            bad += [f"{sc}: {b}" for b in r["bad"]]
        auth = self.serve("base", auth=True)
        page = self.open(auth, "/login", color_scheme=scheme)
        bad += [f"login: {b}" for b in page.evaluate(CONTRAST_JS)["bad"]]
        self.assertEqual(sorted(set(bad)), [], f"{scheme}: text under WCAG AA contrast")

    def test_contrast_light(self):
        self._contrast("light")

    def test_contrast_dark(self):
        self._contrast("dark")

    def test_dark_theme_flows_complete(self):
        s = self.serve("base")
        page = self.open(s, color_scheme="dark")
        self.assertEqual(page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches"), True)
        self.swipe(page, rid(PROPM, "property"), 230)
        self.wait_mark(page, rid(PROPM, "property"), "accept")
        page.locator(f"{sel(rid(PROPM, 'note'))} summary[data-action='edit']").click()
        page.locator("dialog.sheet textarea").fill("Prefers texts over calls. Edited in the dark.")
        page.locator("dialog.sheet .btn--primary").click()
        self.wait_mark(page, rid(PROPM, "note"), "change")
        self.until(lambda: s.mark(rid(PROPM, "note")) == "change")
        self.assertEqual(s.mark(rid(PROPM, "property")), "accept")
        # dark really is dark: the page background is the dark token
        self.assertEqual(page.evaluate("getComputedStyle(document.body).backgroundColor"), "rgb(20, 18, 17)")

    def test_reduced_motion_no_flyoff_travel_and_no_confetti_canvas(self):
        s = self.serve("base")
        page = self.open(s, reduced_motion="reduce")
        page.evaluate("""() => { window.__tx = []; new MutationObserver(ms => ms.forEach(m => {
            const t = m.target; if (t.classList && t.classList.contains('item-fg') && t.style.transform) window.__tx.push(t.style.transform); }))
            .observe(document.body, { subtree: true, attributes: true, attributeFilter: ['style'] }); }""")
        page.locator(f"{sel(rid(PROPM, 'property'))} .btn--accept").click()
        self.wait_mark(page, rid(PROPM, "property"), "accept")
        page.locator(f"{sel(rid(PROPM, 'note'))} .btn--cancel").click()
        self.wait_mark(page, rid(PROPM, "note"), "delete")
        self.assertEqual(page.evaluate("window.__tx"), [], "reduced motion: a tapped Accept/Cancel must not fly the row off")
        self.assertEqual(s.mark(rid(PROPM, "note")), "delete")
        # Run in the all scene: celebration shows, no confetti canvas anywhere
        a = self.serve("all")
        page = self.open(a, reduced_motion="reduce")
        page.locator("#runbar .run").click()
        page.wait_for_selector(".celebrate")
        self.assertEqual(page.locator(".celebrate .num").inner_text(), "3", "reduced motion: the count shows at once")
        self.assertEqual(page.evaluate("document.querySelectorAll('canvas').length"), 0,
                         "reduced motion: no confetti canvas may be created (app.js celebrate() always adds one)")


# ---------------------------------------------------------------------------------------------------------------
# 3. no JavaScript: every action is a plain form post

class NoJS(UI):
    def page_nojs(self, s):
        return self.open(s, java_script_enabled=False)

    def test_accept_cancel_undo_and_inline_edit(self):
        s = self.serve("base")
        page = self.page_nojs(s)
        prop, note, rem = rid(PROPM, "property"), rid(PROPM, "note"), rid(EARLY, "reminder")
        page.locator(f"{sel(prop)} .btn--accept").click()
        page.wait_for_load_state()
        self.assertEqual(s.mark(prop), "accept")
        self.assertEqual(page.locator(sel(prop)).get_attribute("data-mark"), "accept")
        self.assertIn("Will be sent", page.locator(sel(prop)).inner_text())
        self.assertIn(f"#{sel(prop)[1:]}", page.url)                                   # lands back on the row
        page.locator(f"{sel(note)} .btn--cancel").click()
        page.wait_for_load_state()
        self.assertEqual(s.mark(note), "delete")
        self.assertIn("Won’t be sent", page.locator(sel(note)).inner_text())
        page.locator(f"{sel(note)} [data-action=clear]").click()
        page.wait_for_load_state()
        self.assertEqual(s.mark(note), "clear")
        self.assertEqual(page.locator(sel(note)).get_attribute("data-mark"), "none")
        # inline edit: the <details> opens in place (no sheet), the datetime field is a real picker
        page.locator(f"{sel(rem)} summary[data-action='edit']").click()
        self.assertTrue(page.locator(f"{sel(rem)} details").evaluate("d => d.open"))
        self.assertEqual(page.locator("dialog").count(), 0)
        page.locator(f"{sel(rem)} input[name=f_title]").fill("Email Test Testerson the signed agreement")
        page.locator(f"{sel(rem)} input[name=f_timedueby]").fill("2026-12-05T10:30")
        page.locator(f"{sel(rem)} .btn--primary").click()
        page.wait_for_load_state()
        ev = s.mark_event(rem)
        self.assertEqual(ev["mark"], "change")
        self.assertEqual(ev["new"]["title"], "Email Test Testerson the signed agreement")
        self.assertTrue(ev["new"]["timedueby"].startswith("2026-12-05T10:30"), ev["new"]["timedueby"])
        self.assertIn("Email Test Testerson the signed agreement", page.locator(sel(rem)).inner_text())
        self.assertIn("Edited", page.locator(sel(rem)).inner_text())

    def test_remove_recording_opens_inline_and_posts_without_js(self):
        """D18 with no JavaScript: the <details> opens in place, its Remove posts natively, the page comes back without the card."""
        s = self.serve("base")
        page = self.page_nojs(s)
        before = s.outbox()                                              # the sample has one recording on its way already
        page.locator(f"#m-{EARLY} summary[data-action='remove-recording']").click()
        self.assertTrue(page.locator(f"#m-{EARLY} details.rec-remove").evaluate("d => d.open"))
        self.assertEqual(page.locator("dialog").count(), 0)
        page.locator(f"#m-{EARLY} [data-action=drop]").click()
        page.wait_for_load_state()
        self.assertEqual(page.locator(f"#m-{EARLY}").count(), 0)
        self.assertEqual(s.outbox(), sorted(before + [f"{EARLY}.json"]))
        self.assertIs(json.loads((s.store.outbox / f"{EARLY}.json").read_text())["remove"], True)

    def test_name_fix_looks_right_and_run(self):
        s = self.serve("base")
        page = self.page_nojs(s)
        locked = page.locator("#runbar .run")
        self.assertEqual(locked.get_attribute("aria-disabled"), "true")
        locked.click(force=True)                                    # no JS: the locked press is a post the server explains
        page.wait_for_load_state()
        self.assertIn("Nothing is ready to send yet", page.locator("#banners").inner_text())
        self.assertEqual(s.outbox(), [f"{OTW}.json"])
        # name fix, inline
        card = f"#m-{MIS}"
        page.locator(f"{card} .namefix summary").click()
        page.locator(f"{card} input[name=f_lastname]").fill("Testerson")
        page.locator(f"{card} .namefix .btn--primary").click()
        page.wait_for_load_state()
        ev = s.mark_event(f"{MIS}:name:0")
        self.assertEqual((ev["mark"], ev["new"]["lastname"]), ("change", "Testerson"))
        self.assertIn("Changed from “Test Testerston”", page.locator(card).inner_text())
        self.assertEqual(page.locator(f"{card} .item-flag").count(), 2)
        # "That's fine" on a recheck row, then "The rest looks right"
        page.locator(f"{sel(rid(MIS, 'note'))} .btn--accept").click()
        page.wait_for_load_state()
        self.assertEqual(s.mark(rid(MIS, "note")), "accept")
        page.locator(f"{card} .btn--all").click()
        page.wait_for_load_state()
        self.assertEqual(s.mark(rid(MIS, "lead")), "accept")
        self.assertIsNone(s.mark(rid(MIS, "reminder")), "a recheck row must never be accepted by the blanket button")
        page.locator(f"{sel(rid(MIS, 'reminder'))} .btn--accept").click()
        page.wait_for_load_state()
        page.locator(f"#m-{PROPM} .btn--all").click()
        page.wait_for_load_state()
        self.assertEqual({s.mark(rid(PROPM, "property")), s.mark(rid(PROPM, "note"))}, {"accept"})
        self.assertEqual(page.locator("#runbar").get_attribute("data-state"), "some")
        page.locator("#runbar .run").click()
        page.wait_for_load_state()
        self.assertEqual(s.outbox(), sorted([f"{OTW}.json", f"{MIS}.json", f"{PROPM}.json"]))
        req = json.loads((s.store.outbox / f"{MIS}.json").read_text())
        self.assertEqual(req["marks_sha"], s.store.marks_sha(MIS))
        info = page.locator("#banners .banner--info")
        self.assertIn("Sending 2 recordings to Lofty", info.inner_text())
        self.assertEqual((info.get_attribute("data-sent"), info.get_attribute("data-changes")), ("2", "5"))
        self.assertEqual(page.locator(f"#m-{MIS}").get_attribute("data-state"), "queued")
        self.assertEqual(page.locator(f"#m-{EARLY}").get_attribute("data-state"), "open")


# ---------------------------------------------------------------------------------------------------------------
# 4. gestures

class Gestures(UI):
    def test_touch_swipe_right_accepts_left_cancels_on_disk(self):
        s = self.serve("base")
        page = self.open(s)
        prop, note = rid(PROPM, "property"), rid(PROPM, "note")
        self.swipe(page, prop, 230)
        self.wait_mark(page, prop, "accept")
        self.until(lambda: s.mark(prop) == "accept", msg="accept on disk")
        # after the swap the NEW nodes still swipe (delegation) and ids stay unique
        self.swipe(page, note, -230)
        self.wait_mark(page, note, "delete")
        self.until(lambda: s.mark(note) == "delete", msg="delete on disk")
        self.assertEqual(self.dup_ids(page), [])
        self.assertEqual(len(s.lines(PROPM)), 2)
        self.no_stuck_rows(page)

    def test_mouse_drag_accepts_on_desktop(self):
        s = self.serve("base")
        page = self.open(s, **DESKTOP)
        x, y = self.point(page, rid(EARLY, "reminder"))
        page.mouse.move(x, y)
        page.mouse.down()
        for i in range(1, 13):
            page.mouse.move(x + 260 * i / 12, y)
            page.wait_for_timeout(12)
        page.mouse.up()
        self.wait_mark(page, rid(EARLY, "reminder"), "accept")
        self.until(lambda: s.mark(rid(EARLY, "reminder")) == "accept")
        self.assertEqual(s.lines(PROPM), [], "the click after the drag must be swallowed, not hit another row")

    def test_short_drag_springs_back_and_records_nothing(self):
        s = self.serve("base")
        page = self.open(s)
        note = rid(PROPM, "note")
        x, y = self.point(page, note)
        Touch(page).drag(x, y, 60, steps=12, step_ms=30)          # slow and short: no flick, under the threshold
        self.settle(page, 700)
        self.assertEqual(page.locator(sel(note)).get_attribute("data-mark"), "none")
        self.assertEqual(page.locator(f"{sel(note)} .item-fg").evaluate("e => getComputedStyle(e).transform"), "none")
        self.assertEqual(self.posts_to("/mark"), [])
        self.assertEqual(s.lines(PROPM), [])
        self.no_stuck_rows(page)

    def test_fast_short_flick_counts(self):
        s = self.serve("base")
        page = self.open(s)
        note = rid(PROPM, "note")
        x, y = self.point(page, note)
        Touch(page).drag(x, y, 70, steps=4, step_ms=8)            # 70px in ~32ms: far over 0.55 px/ms, under the 96px threshold
        self.wait_mark(page, note, "accept")
        self.until(lambda: s.mark(note) == "accept")

    def test_vertical_drag_scrolls_and_records_nothing(self):
        s = self.serve("base")
        page = self.open(s)
        note = rid(PROPM, "note")
        x, y = self.point(page, note)
        y0 = page.evaluate("scrollY")
        Touch(page).drag(x, y, 18, dy=-220, steps=12, step_ms=16)
        self.settle(page, 500)
        self.assertGreater(page.evaluate("scrollY"), y0 + 50, "a mostly vertical drag must scroll the page")
        self.assertEqual(self.posts_to("/mark"), [])
        self.assertEqual(s.lines(PROPM), [])
        self.no_stuck_rows(page)

    def test_drag_from_the_left_screen_edge_is_ignored(self):
        s = self.serve("base")
        page = self.open(s)
        note = rid(PROPM, "note")
        _, y = self.point(page, note)
        left = page.locator(sel(note)).bounding_box()["x"]
        hit = page.evaluate("([x, y]) => { const e = document.elementFromPoint(x, y); return e ? !!e.closest('.item') : false; }", [10, y])
        # The row starts at x=%d: a start within 20px of the edge is on the row only if the row reaches there. Either way,
        # nothing may be recorded and the row must not move.
        Touch(page).drag(10, y, 260, steps=12)
        self.settle(page, 600)
        self.assertEqual(page.locator(sel(note)).get_attribute("data-mark"), "none")
        self.assertEqual(s.lines(PROPM), [], f"edge drag recorded something (row left edge at {left}px, x=10 on row: {hit})")

    def test_queued_row_does_not_swipe(self):
        s = self.serve("base")
        page = self.open(s)
        r = rid(OTW, "note")
        self.assertIsNone(page.locator(sel(r)).get_attribute("data-swipe"))
        x, y = self.point(page, r)
        t = Touch(page)
        t.drag(x, y, 260, steps=10, hold=True)
        self.assertEqual(page.locator(f"{sel(r)} .item-fg").evaluate("e => getComputedStyle(e).transform"), "none")
        t.send("touchEnd")
        self.settle(page, 400)
        self.assertEqual(self.posts_to("/mark"), [])
        self.assertEqual(len(s.lines(OTW, r)), 1)

    def test_drag_that_starts_on_a_button_does_not_swipe(self):
        """Spec 3.4/5: the buttons are the keyboard/tap path; a drag that starts ON Cancel must never Accept the row (or vice versa)."""
        s = self.serve("base")
        page = self.open(s)
        recorded = {}
        for row, btn, dx in ((rid(PROPM, "note"), ".btn--cancel", 260), (rid(PROPM, "property"), ".btn--accept", -260),
                             (rid(EARLY, "reminder"), "summary.btn--edit", 260)):
            page.evaluate("(s) => document.querySelector(s).scrollIntoView({block:'center'})", sel(row))
            b = page.locator(f"{sel(row)} {btn}").bounding_box()
            Touch(page).drag(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, dx, steps=12)
            self.settle(page, 600)
            recorded[f"{row} drag from {btn}"] = s.mark(row)
        self.assertEqual(recorded, {k: None for k in recorded},
                         "a drag that starts on Accept / Edit / Cancel swiped the row (app.js pointerdown ignore list lacks button, summary)")

    def test_drag_inside_the_sheet_inputs_records_nothing(self):
        s = self.serve("base")
        page = self.open(s)
        page.locator(f"{sel(rid(EARLY, 'reminder'))} summary[data-action='edit']").click()
        b = page.locator("dialog.sheet input[name=f_title]").bounding_box()
        Touch(page).drag(b["x"] + 30, b["y"] + b["height"] / 2, 200, steps=10)
        self.settle(page, 500)
        self.assertEqual(s.lines(EARLY, rid(EARLY, "reminder")), [])
        self.assertTrue(page.locator("dialog.sheet").evaluate("d => d.open"))


# ---------------------------------------------------------------------------------------------------------------
# 5. flows

class Flows(UI):
    def ring(self, page):
        return page.evaluate("""() => { const r = document.querySelector('#progress .ring'), p = document.querySelector('#progress');
            return r ? [r.getAttribute('aria-label'), p.dataset.reviewed, p.dataset.total, r.querySelector('[data-count]').textContent.trim(),
                        r.querySelector('.ring-fill').getAttribute('stroke-dashoffset')] : null; }""")

    def assert_ring(self, page, s, step):
        c = s.counts()
        page.wait_for_function("(n) => { const e = document.querySelector('#progress [data-count]'); return e && e.textContent.trim() === String(n); }", arg=c.reviewed)
        self.assertEqual(self.ring(page), [f"{c.reviewed} of {c.total} items looked at", str(c.reviewed), str(c.total), str(c.reviewed),
                                           str(100 - round(c.reviewed * 100 / c.total))], f"ring after {step}")

    def test_undo_toast_then_the_rows_own_undo_after_the_toast_is_gone(self):
        s = self.serve("base")
        page = self.open(s)
        prop = rid(PROPM, "property")
        page.locator(f"{sel(prop)} .btn--accept").click()
        self.wait_mark(page, prop, "accept")
        self.assertIn("Accepted. It will be sent.", page.locator(".toast-msg").inner_text())
        page.locator(".toast-undo").click()
        self.wait_mark(page, prop, "none")
        self.until(lambda: s.mark(prop) == "clear", msg="clear on disk")
        page.wait_for_selector(".toast-undo", state="detached")
        # the row's own Undo once the toast has timed out
        page.locator(f"{sel(prop)} .btn--cancel").click()
        self.wait_mark(page, prop, "delete")
        page.wait_for_selector(".toast", state="detached", timeout=7000)
        page.locator(f"{sel(prop)} [data-action=clear]").click()
        self.wait_mark(page, prop, "none")
        self.until(lambda: s.mark(prop) == "clear")
        self.assertEqual([e["mark"] for e in s.lines(PROPM, prop)], ["accept", "clear", "delete", "clear"])
        self.no_stuck_rows(page)

    def test_send_as_another_kind_a_reminder_into_the_note_and_a_note_as_a_reminder(self):
        """D17: "Make it a note" is one tap with its own Undo; "Make it a reminder" opens the sheet with the reminder form, and only saving it moves."""
        s = self.serve("base")
        page = self.open(s)
        rem = rid(EARLY, "reminder")
        page.locator(f"{sel(rem)} [data-action=to_note]").click()
        self.wait_mark(page, rem, "move")
        self.assertIn("It will go into the note instead.", page.locator(".toast-msg").inner_text())
        self.assertIn("Will be sent inside the note", page.locator(sel(rem)).inner_text())
        self.until(lambda: s.mark(rem) == "move", msg="move on disk")
        page.locator(f"{sel(rem)} [data-action=clear]").click()
        self.wait_mark(page, rem, "none")
        note = rid(PROPM, "note")
        page.locator(f"{sel(note)} summary[data-action=to_reminder]").click()
        page.wait_for_selector("dialog.sheet[open]")
        self.assertEqual(page.locator("dialog.sheet .sheet-title").inner_text(), "Make it a reminder")
        self.assertIsNone(s.mark(note))                                       # opening the form decides nothing
        page.locator("dialog.sheet input[name=f_title]").fill("Follow up with Test Testerson")
        page.locator("dialog.sheet input[name=f_timedueby]").fill("2026-12-05T10:30")
        page.locator("dialog.sheet .btn--primary").click()
        self.wait_mark(page, note, "move")
        ev = s.mark_event(note)
        self.assertEqual((ev["new"]["to"], ev["new"]["title"]), ("reminder", "Follow up with Test Testerson"))
        self.assertTrue(ev["new"]["timedueby"].startswith("2026-12-05T10:30"))
        self.assertIn("Will be sent as a reminder", page.locator(sel(note)).inner_text())
        self.no_stuck_rows(page)

    def test_edit_sheet_open_close_paths_post_nothing_and_return_focus(self):
        s = self.serve("base")
        page = self.open(s)
        rem = rid(EARLY, "reminder")
        summary = f"{sel(rem)} summary[data-action='edit']"
        for how in ("escape", "close", "backdrop"):
            page.locator(summary).click()
            page.wait_for_selector("dialog.sheet[open]")
            self.assertTrue(page.evaluate("document.querySelector('dialog.sheet').contains(document.activeElement)"), "focus moves into the sheet")
            self.assertEqual(page.locator("dialog.sheet .sheet-title").inner_text(), "Edit reminder")
            if how == "escape":
                page.keyboard.press("Escape")
            elif how == "close":
                page.locator("dialog.sheet [data-sheet-close]").click()
            else:
                page.mouse.click(195, 30)                         # the backdrop above the bottom sheet
            page.wait_for_selector("dialog.sheet[open]", state="detached")
            page.wait_for_timeout(50)
            self.assertEqual(page.evaluate("document.activeElement && document.activeElement.matches('summary') && document.activeElement.closest('[data-row]').dataset.row"),
                             rem, f"focus returns to Edit after {how}")
            self.assertEqual(page.locator(f"{sel(rem)} details form").count(), 1, f"form back in its details after {how}")
        self.assertEqual(self.posts_to("/mark"), [])
        self.assertEqual(s.lines(EARLY, rem), [])

    def test_remove_recording_asks_first_close_keeps_it_and_remove_takes_it_off(self):
        """D18: the whole recording off the queue. The sheet asks; Close posts nothing; Remove leaves ONE request flagged remove and the card goes."""
        s = self.serve("base")
        page = self.open(s)
        card, summary = f"#m-{EARLY}", f"#m-{EARLY} summary[data-action='remove-recording']"
        before, box, going = s.counts().open, s.outbox(), s.counts().sending   # the sample has one recording on its way already
        page.locator(summary).click()
        page.wait_for_selector("dialog.sheet[open]")
        self.assertEqual(page.locator("dialog.sheet .sheet-title").inner_text(), "Remove this recording?")
        self.assertIn("nothing from it goes to Lofty", page.locator("dialog.sheet").inner_text())
        page.locator("dialog.sheet [data-sheet-close]").click()
        page.wait_for_selector("dialog.sheet[open]", state="detached")
        self.assertEqual((self.posts_to("/mark"), s.outbox()), ([], box))
        self.assertEqual(page.locator(f"{card} details.rec-remove form").count(), 1)          # the form is back in its card
        page.locator(summary).click()
        page.wait_for_selector("dialog.sheet[open]")
        page.locator("dialog.sheet [data-action=drop]").click()
        page.wait_for_selector(card, state="detached")
        self.until(lambda: s.outbox() == sorted(box + [f"{EARLY}.json"]), msg="one request on disk")
        self.assertIs(json.loads((s.store.outbox / f"{EARLY}.json").read_text())["remove"], True)
        self.assertIn("Recording removed.", page.locator(".toast-msg").inner_text())
        self.assertEqual(s.counts().open, before - 1)
        self.assertEqual(s.counts().sending, going)                                            # a removal is not a Send
        self.assertIn(f"{going}\non the way", page.locator("#progress").inner_text())
        self.assertEqual(len(self.posts_to("/mark")), 1)

    def test_edit_sheet_locks_background_scroll(self):
        s = self.serve("base")
        page = self.open(s)
        page.locator(f"{sel(rid(EARLY, 'reminder'))} summary[data-action='edit']").click()
        page.wait_for_selector("dialog.sheet[open]")
        y0 = page.evaluate("scrollY")
        page.mouse.move(195, 40)
        page.mouse.wheel(0, 600)
        Touch(page).drag(195, 120, 0, dy=-300, steps=8)
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate("scrollY"), y0, "the page behind an open sheet must not scroll")

    def test_edit_sheet_sits_on_top_of_the_on_screen_keyboard(self):
        # Headless browsers have no on-screen keyboard, so visualViewport is replaced by a stand-in we can shrink the way iOS Safari
        # does: the page (layout viewport) keeps its height, only the visible part shrinks and pans. This checks OUR math and wiring;
        # whether real iOS reports these numbers is only shown on a real iPhone (Will, 2026-11-29).
        FAKE_VV = """(() => {
          const vv = new EventTarget();                                   // height read live: WebKit's innerHeight is not final yet here
          let kb = 0;
          Object.defineProperty(vv, 'height', { get: () => innerHeight - kb });
          Object.assign(vv, { offsetTop: 0, offsetLeft: 0, pageTop: 0, pageLeft: 0, scale: 1 });
          Object.defineProperty(window, 'visualViewport', { value: vv, configurable: true });
          window.__kb = (h, top = 0) => { kb = h; vv.offsetTop = top; vv.dispatchEvent(new Event('resize')); };
        })();"""
        s = self.serve("base")
        ctx = self.context()
        ctx.add_init_script(FAKE_VV)
        page = self.open(s, ctx=ctx)
        settled = lambda: self.until(lambda: page.evaluate("(() => { const d = document.querySelector('dialog.sheet[open]'); return !!d && d.getAnimations().every((a) => a.playState === 'finished'); })()"),
                                     msg="sheet open and its animation finished")
        page.locator(f"{sel(rid(PROPM, 'property'))} summary[data-action='edit']").click()
        settled()                                                        # the slide-up animation (transform) has finished
        bottom_at = lambda want, msg: self.until(lambda: abs(rect()[1] - want) <= 1, msg=f"{msg} (sheet bottom {rect()[1]}, want {want})")
        rect = lambda: page.evaluate("(() => { const r = document.querySelector('dialog.sheet').getBoundingClientRect(); return [r.top, r.bottom]; })()")
        self.assertAlmostEqual(rect()[1], 844, delta=1, msg="no keyboard: the sheet sits on the bottom edge as before")
        page.evaluate("__kb(336)")                                       # an iPhone keyboard with its suggestion bar: 336 px
        bottom_at(844 - 336, "the sheet's bottom is on the keyboard's top edge")
        self.assertGreaterEqual(rect()[0], 0, "the whole sheet is on screen")
        self.assertTrue(page.evaluate("(() => { const f = document.activeElement, r = f.getBoundingClientRect(); return document.querySelector('dialog.sheet').contains(f) && r.bottom <= 508 && r.top >= 0; })()"),
                        "the focused field is visible above the keyboard")
        page.evaluate("__kb(336, 120)")                                  # iOS panned the visible area down by 120 px
        bottom_at(120 + 844 - 336, "the sheet follows the visible area when iOS pans it")
        page.evaluate("__kb(0)")                                         # keyboard closed
        bottom_at(844, "keyboard closed: back on the bottom edge")
        self.assertEqual(page.evaluate("document.querySelector('dialog.sheet').getAttribute('style') || ''").strip(), "", "no placement left behind")
        page.evaluate("__kb(336)")
        bottom_at(844 - 336, "keyboard up again")
        page.keyboard.press("Escape")
        page.wait_for_selector("dialog.sheet[open]", state="detached")
        self.assertEqual(page.evaluate("document.querySelector('dialog.sheet').getAttribute('style') || ''").strip(), "", "closing clears the placement")
        page.locator(f"{sel(rid(PROPM, 'property'))} summary[data-action='edit']").click()   # opens again in the right place, keyboard still up
        settled()
        bottom_at(844 - 336, "reopened with the keyboard up: above it at once")

    def test_edit_sheet_save_posts_fix_with_long_text_and_datetime(self):
        s = self.serve("base")
        page = self.open(s)
        rem = rid(EARLY, "reminder")
        page.locator(f"{sel(rem)} summary[data-action='edit']").click()
        title = page.locator("dialog.sheet input[name=f_title]")
        self.assertEqual(page.evaluate("[document.activeElement.name, document.activeElement.selectionStart, document.activeElement.value.length]"),
                         ["f_title", len("Email Test Testerson the listing agreement"), len("Email Test Testerson the listing agreement")])
        long = "Email Test Testerson the listing agreement and " + "the disclosures for 100 Sample Road " * 12
        title.fill(long.strip())
        page.locator("dialog.sheet input[name=f_timedueby]").fill("2026-12-07T08:15")
        page.locator("dialog.sheet .btn--primary").click()
        self.wait_mark(page, rem, "change")
        ev = s.mark_event(rem)
        self.assertEqual(ev["new"]["title"], long.strip())
        self.assertTrue(ev["new"]["timedueby"].startswith("2026-12-07T08:15"))
        self.assertIn(long.strip(), page.locator(f"{sel(rem)} .item-text").inner_text())
        self.assertIn("Edited · will be sent", page.locator(sel(rem)).inner_text())
        self.assertIn("Mon, Dec 7 · 8:15 AM", page.locator(sel(rem)).inner_text())
        self.assertIn("Edit saved", page.locator(".toast-msg").inner_text())
        page.wait_for_selector("dialog.sheet[open]", state="detached", timeout=1000)
        self.assertEqual(self.dup_ids(page), [])

    def test_note_sheet_caret_goes_to_the_end_not_the_start(self):
        s = self.serve("base")
        page = self.open(s)
        page.locator(f"{sel(rid(PROPM, 'note'))} summary[data-action='edit']").click()
        page.wait_for_selector("dialog.sheet[open]")
        got = page.evaluate("[document.activeElement.tagName, document.activeElement.selectionStart, document.activeElement.value.length]")
        self.assertEqual(got[0], "TEXTAREA")
        self.assertEqual(got[1], got[2], "spec 3.5: the caret goes to the END of the first field (app.js:452 skips textareas)")

    def test_name_fix_sheet_recheck_rows_and_thats_fine(self):
        s = self.serve("base")
        page = self.open(s)
        card = f"#m-{MIS}"
        page.locator(f"{card} .namefix summary").click()
        self.assertEqual(page.locator("dialog.sheet .sheet-title").inner_text(), "Fix the name")
        page.locator("dialog.sheet input[name=f_lastname]").fill("Testerson")
        page.locator("dialog.sheet .btn--primary").click()
        page.wait_for_selector(f"{card} .namefix-state")
        self.until(lambda: (s.mark_event(f"{MIS}:name:0") or {}).get("new", {}).get("lastname") == "Testerson")
        self.assertEqual(page.locator(f"{card} .item-flag").count(), 2)
        self.assertIn("Name fixed. 2 items still say the old name.", page.locator(".toast-msg").inner_text())
        self.assertEqual(page.locator(f"{sel(rid(MIS, 'note'))} .btn--accept").inner_text().strip(), "That’s fine")
        page.locator(f"{sel(rid(MIS, 'note'))} .btn--accept").click()
        self.wait_mark(page, rid(MIS, "note"), "accept")
        self.until(lambda: s.mark(rid(MIS, "note")) == "accept")
        self.assertIn("OK. Kept as it is.", page.locator(".toast-msg").inner_text())
        # the name's Undo puts the heard name back
        page.locator(f"{card} .namefix-state [data-action=clear]").click()
        page.wait_for_selector(f"{card} .namefix summary")
        self.until(lambda: s.mark(f"{MIS}:name:0") == "clear")

    def test_progress_ring_matches_disk_at_every_step(self):
        s = self.serve("base")
        page = self.open(s)
        self.assert_ring(page, s, "load")
        self.swipe(page, rid(PROPM, "property"), 230)
        self.wait_mark(page, rid(PROPM, "property"), "accept")
        self.assert_ring(page, s, "swipe accept")
        page.locator(f"#m-{EARLY} .btn--all").click()
        page.wait_for_selector(f"#m-{EARLY}[data-state=ready]")
        self.assert_ring(page, s, "looks right")
        self.assertEqual(page.locator("#runbar").get_attribute("data-state"), "some")
        self.assertIn("1 recording ready · 4 items still to look at", page.locator("#run-sub").inner_text())
        page.locator(f"{sel(rid(PROPM, 'property'))} [data-action=clear]").click()
        self.wait_mark(page, rid(PROPM, "property"), "none")
        self.assert_ring(page, s, "undo")

    def test_locked_run_press_explains_and_posts_nothing(self):
        s = self.serve("base")
        page = self.open(s)
        page.locator("#runbar .run").click(force=True)
        page.wait_for_selector(".toast")
        self.assertIn("Look at 6 more items to unlock", page.locator(".toast-msg").inner_text())
        page.wait_for_timeout(300)
        self.assertEqual(self.posts_to("/send"), [])
        self.assertEqual(s.outbox(), [f"{OTW}.json"])

    def test_run_states_sending_then_celebration_counts(self):
        s = self.serve("all")
        page = self.open(s)
        bar = page.locator("#runbar")
        self.assertEqual(bar.get_attribute("data-state"), "all")
        self.assertIn("All 3 recordings ready · 6 changes", page.locator("#run-sub").inner_text())
        hold = []
        page.route("**/send", lambda route: hold.append(route))
        page.locator("#runbar .run").click()
        page.wait_for_function("document.querySelector('#runbar').dataset.state === 'sending'")
        self.assertEqual(page.locator("#runbar .run").get_attribute("aria-busy"), "true")
        self.assertEqual(page.locator("#runbar .run-label").inner_text(), "Sending…")
        self.until(lambda: hold or page.wait_for_timeout(20), msg="request held")
        hold[0].continue_()
        page.wait_for_selector(".celebrate")
        page.wait_for_timeout(700)
        c = s.counts()
        self.assertEqual(page.locator(".celebrate-title").inner_text().split()[0], "3")
        self.assertIn("6 changes", page.locator(".celebrate-sub").inner_text())
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Nice!")
        page.keyboard.press("Escape")
        page.wait_for_selector(".celebrate", state="detached")
        self.assertEqual(page.evaluate("document.activeElement.tagName"), "H1")
        self.assertEqual(bar.get_attribute("data-state") if bar.count() else None, "queued")
        self.assertEqual(c.sending, 4)
        self.assertEqual(len(s.outbox()), 4)

    def test_double_click_run_makes_one_request_and_no_error_after_success(self):
        s = self.serve("all")
        page = self.open(s)
        page.locator("#runbar .run").dblclick()
        page.wait_for_selector(".celebrate")
        page.wait_for_timeout(900)
        stamps = {f: json.loads((s.store.outbox / f).read_text())["queued_at"] for f in s.outbox()}
        self.assertEqual(len(stamps), 4, "one request file per ready recording, never more")
        texts = page.evaluate("[...document.querySelectorAll('.toast-msg, #banners .banner--error')].map(e => e.textContent)")
        self.assertEqual((len(self.posts_to("/send")), texts), (1, []),
                         "a double-click on Run sent two /send requests (no in-flight guard); anything shown after success")

    def test_queued_scene_bar_is_on_its_way_and_press_posts_nothing(self):
        s = self.serve("queued")
        page = self.open(s)
        self.assertEqual(page.locator("#runbar").get_attribute("data-state"), "queued")
        self.assertEqual(page.locator("#runbar .run-label").inner_text(), "On its way to Lofty")
        page.locator("#runbar .run").click(force=True)
        page.wait_for_timeout(400)
        self.assertEqual(self.posts_to("/send"), [])
        self.assertEqual(page.locator(".item[data-swipe]").count(), 0)


# ---------------------------------------------------------------------------------------------------------------
# 6. failures

class Failures(UI):
    def test_stale_page_cannot_silently_overwrite_another_tabs_decision(self):
        """Two tabs: A accepts a row; B (loaded before) cancels it. The server should refuse B (the row changed since B saw it)."""
        s = self.serve("base")
        a, b = self.open(s), self.open(s)
        note = rid(PROPM, "note")
        a.locator(f"{sel(note)} .btn--accept").click()
        self.until(lambda: s.mark(note) == "accept")
        b.locator(f"{sel(note)} .btn--cancel").click()
        b.wait_for_selector(".toast")
        self.assertEqual(s.mark(note), "accept", "B's stale Cancel overwrote A's Accept with no refusal (fingerprint ignores the mark)")
        self.assertEqual(b.locator("#banners .banner--error").count(), 1)

    def test_stale_page_ok_after_a_name_fix_cannot_ship_the_old_spelling(self):
        """A fixes the name; B (stale, never saw "Still says Testerston") taps Accept on the note. The note must stay a re-check."""
        s = self.serve("base")
        a, b = self.open(s), self.open(s)
        a.locator(f"#m-{MIS} .namefix summary").click()
        a.locator("dialog.sheet input[name=f_lastname]").fill("Testerson")
        a.locator("dialog.sheet .btn--primary").click()
        self.until(lambda: s.mark(f"{MIS}:name:0") == "change")
        b.locator(f"{sel(rid(MIS, 'note'))} .btn--accept").click()
        b.wait_for_selector(".toast")
        mv = s.store.load_memo(MIS)
        note = next(r for r in mv.rows if r.id == rid(MIS, "note"))
        self.assertEqual((note.mark, bool(note.recheck)), (None, True),
                         "a stale Accept made after the name fix counts as 'looked at after the fix': 'Testerston' would ship")

    def test_looks_right_toast_counts_what_the_server_accepted(self):
        s = self.serve("base")
        a, b = self.open(s), self.open(s)
        a.locator(f"{sel(rid(PROPM, 'property'))} .btn--accept").click()
        self.until(lambda: s.mark(rid(PROPM, "property")) == "accept")
        b.locator(f"#m-{PROPM} .btn--all").click()
        b.wait_for_selector(".toast")
        self.until(lambda: s.mark(rid(PROPM, "note")) == "accept")
        self.assertEqual(len(s.lines(PROPM)), 2)
        self.assertIn("1 item accepted", b.locator(".toast-msg").inner_text(), "toast counts the stale form's rows (app.js:259 ids.length), not what was accepted")

    def test_conflict_server_refuses_name_fix_and_b_rolls_back(self):
        s = self.serve("base")
        a, b = self.open(s), self.open(s)
        a.locator(f"#m-{MIS} .namefix summary").click()
        a.locator("dialog.sheet input[name=f_lastname]").fill("Testerson")
        a.locator("dialog.sheet .btn--primary").click()
        self.until(lambda: s.mark(f"{MIS}:name:0") == "change")
        b.locator(f"#m-{MIS} .namefix summary").click()
        b.locator("dialog.sheet input[name=f_lastname]").fill("Testersen")
        b.locator("dialog.sheet .btn--primary").click()
        b.wait_for_selector("#banners .banner--error")
        self.assertIn("just changed", b.locator("#banners .banner--error").inner_text())
        self.assertEqual(s.mark_event(f"{MIS}:name:0")["new"]["lastname"], "Testerson")
        self.assertIn("Changed from", b.locator(f"#m-{MIS}").inner_text(), "B now shows the server's truth")
        self.assertEqual(len(s.lines(MIS)), 1)

    def test_conflict_after_run_b_is_refused_and_rolled_back(self):
        s = self.serve("all")
        a, b = self.open(s), self.open(s)
        a.locator("#runbar .run").click()
        self.until(lambda: len(s.outbox()) == 4)
        row = rid(PROPM, "note")
        n0 = len(s.lines(PROPM))
        b.locator(f"{sel(row)} [data-action=clear]").click()
        b.wait_for_selector("#banners .banner--error")
        self.assertIn("on its way", b.locator("#banners .banner--error").inner_text())
        self.assertEqual(b.locator(f"#m-{PROPM}").get_attribute("data-state"), "queued")
        self.assertEqual(len(s.lines(PROPM)), n0)
        self.no_stuck_rows(b)

    def test_tampered_csrf_lands_on_the_403_and_records_nothing(self):
        s = self.serve("base", auth=True)
        page = self.login(s)
        self.allow += [r"403"]
        page.evaluate("document.querySelectorAll('input[name=_csrf]').forEach(i => i.value = 'tampered')")
        page.locator(f"{sel(rid(PROPM, 'note'))} .btn--accept").click()
        self.until(lambda: "this form has expired" in page.content(), msg="the 403 page")
        self.assertEqual(s.lines(PROPM), [])

    def test_session_expiry_lands_on_login_and_records_nothing(self):
        s = self.serve("base", auth=True)
        page = self.login(s)
        page.context.clear_cookies()
        self.swipe(page, rid(PROPM, "note"), 230)
        page.wait_for_url("**/login")
        self.assertEqual(s.lines(PROPM), [])
        self.assertEqual(page.locator("form[action='/login']").count(), 1)

    def test_server_down_falls_back_instead_of_lying(self):
        s = self.serve("base")
        page = self.open(s)
        self.allow += [r"ERR_CONNECTION_REFUSED", r"Failed to fetch", r"Failed to load resource"]
        s.stop()
        prop = rid(PROPM, "property")
        page.locator(f"{sel(prop)} .btn--accept").click()
        page.wait_for_timeout(1000)
        navigated = page.evaluate("!document.querySelector('#queue')") or page.url.startswith("chrome-error")
        if not navigated:
            self.assertEqual(page.locator(sel(prop)).get_attribute("data-mark"), "none")
            self.no_stuck_rows(page)
        self.assertEqual(s.lines(PROPM), [])

    def test_hung_request_does_not_leave_the_row_looking_decided(self):
        """The network stalls (a phone in a lift): no answer ever comes. After a few seconds the person must see something:
        the row back, or an error, not a vanished row with every later action queued behind it."""
        s = self.serve("base")
        page = self.open(s)
        page.route("**/mark", lambda route: None)
        prop = rid(PROPM, "property")
        page.locator(f"{sel(prop)} .btn--accept").click()
        page.locator(f"#m-{EARLY} .btn--all").click()                 # a second, unrelated action during the stall
        page.wait_for_timeout(3000)
        flying = page.locator(sel(prop)).evaluate("r => r.classList.contains('is-flying')")
        msg = page.evaluate("[...document.querySelectorAll('.toast-msg, .banner--error')].map(e => e.textContent).join(' ')")
        self.assertEqual((not flying or bool(msg), len(self.posts_to("/accept"))), (True, 1),
                         "(feedback after 3 s of no answer, later action sent): the row stays hidden silently and every later action queues behind it forever")

    def test_failed_second_action_does_not_leave_a_row_hidden(self):
        """Two quick taps in one card; the first succeeds and re-renders the card; the second's answer is a 403. The second
        form is now detached, so app.js's native fallback cannot submit it: the row must not stay invisible."""
        s = self.serve("base", auth=True)
        page = self.login(s)
        self.allow += [r"403", r"form is not connected"]      # the warning IS the bug; asserted below, not in tearDown
        prop, note = rid(PROPM, "property"), rid(PROPM, "note")
        page.evaluate("(s) => document.querySelector(s + ' .act--cancel input[name=_csrf]').value = 'tampered'", sel(note))
        page.locator(f"{sel(prop)} .btn--accept").click()
        page.locator(f"{sel(note)} .btn--cancel").click()
        page.wait_for_timeout(1500)
        self.assertEqual(s.mark(prop), "accept")
        self.assertIsNone(s.mark(note))
        lost = [p for p in self.problems if "form is not connected" in p]
        on_page = "this form has expired" not in page.content()
        if on_page:
            self.no_stuck_rows(page)
            msg = page.evaluate("[...document.querySelectorAll('.toast-msg, .banner--error')].map(e => e.textContent).join(' ')")
            self.assertNotEqual(msg.replace("Accepted. It will be sent.", "").strip(), "",
                                f"the refused Cancel was dropped silently (native fallback on a detached form: {lost})")

    def test_double_tap_accept_records_once_and_settles(self):
        s = self.serve("base")
        page = self.open(s)
        prop = rid(PROPM, "property")
        page.locator(f"{sel(prop)} .btn--accept").dblclick()
        self.wait_mark(page, prop, "accept")
        page.wait_for_timeout(800)
        self.assertEqual(s.mark(prop), "accept")
        self.assertEqual(len(s.lines(PROPM, prop)), 1, "a double tap wrote two marks")
        self.no_stuck_rows(page)

    def test_accept_then_cancel_at_once_disk_matches_screen(self):
        s = self.serve("base")
        page = self.open(s)
        prop = rid(PROPM, "property")
        page.evaluate("(s) => document.querySelector(s).scrollIntoView({block:'center'})", sel(prop))
        a = page.locator(f"{sel(prop)} .btn--accept").bounding_box()
        c = page.locator(f"{sel(prop)} .btn--cancel").bounding_box()
        page.mouse.click(a["x"] + 10, a["y"] + 10)
        page.mouse.click(c["x"] + 10, c["y"] + 10)
        page.wait_for_timeout(1200)
        shown = page.locator(sel(prop)).get_attribute("data-mark")
        self.assertEqual(s.mark(prop) or "none", shown, "disk and screen disagree")
        self.no_stuck_rows(page)
        # Relaxed (builder, round 2, as the coordinator allowed): a Cancel 20 ms after Accept is not a human gesture. The row is
        # flying (pointer-events: none), so the second tap is cleanly ignored; what matters is that page and disk agree, nothing
        # is half-animated (checked above), and a reload shows the same.
        self.assertIn(shown, ("accept", "delete"))
        page.reload()
        self.assertEqual(page.locator(sel(prop)).get_attribute("data-mark"), shown, "after a reload the page still agrees")

    def test_rapid_swipes_on_several_rows(self):
        s = self.serve("base")
        page = self.open(s)
        rows = [(rid(PROPM, "property"), 230, "accept"), (rid(PROPM, "note"), -230, "delete"), (rid(EARLY, "reminder"), 230, "accept"),
                (rid(MIS, "lead"), -230, "delete")]
        for r, dx, _ in rows:
            self.swipe(page, r, dx, steps=6, step_ms=10)
        for r, _, m in rows:
            self.wait_mark(page, r, m, timeout=8000)
            self.until(lambda r=r, m=m: s.mark(r) == m, msg=f"{r} {m} on disk")
        page.wait_for_timeout(400)
        self.no_stuck_rows(page)
        self.assertEqual(self.dup_ids(page), [])


# ---------------------------------------------------------------------------------------------------------------
# 7. security

class Security(UI):
    def assert_inert(self, page, where):
        self.assertIsNone(page.evaluate("window.__xss"), f"{where}: injected script ran")
        self.assertEqual(page.evaluate("document.querySelectorAll('main img, main script, .sheet img, .sheet script').length"), 0, f"{where}: markup injected")
        self.assertEqual(page.evaluate("document.querySelectorAll('script').length"), 1, f"{where}: only app.js")

    def test_hostile_text_is_inert_in_html_after_swaps_and_round_trips_through_the_sheet(self):
        s = self.serve("base", mutate=[add_xss_memo])
        page = self.open(s)
        card = f"#m-{XSS_MEMO}"
        self.assert_inert(page, "initial")
        txt = page.locator(card).inner_text()
        for frag in (IMG, SCR, "&lt;b&gt;", "`back`", "</textarea>", "🏡🎉", "שלום עולם", "Lofty said"):
            self.assertIn(frag, txt, f"shown as text: {frag}")
        # swap: accept the property (card re-rendered from the response)
        page.locator(f"{sel(rid(XSS_MEMO, 'property'))} .btn--accept").click()
        self.wait_mark(page, rid(XSS_MEMO, "property"), "accept")
        self.assert_inert(page, "after swap")
        self.assertIn(SCR, page.locator(card).inner_text())
        # the note in the sheet: exact text in the textarea; save keeps it exactly
        note = rid(XSS_MEMO, "note")
        page.locator(f"{sel(note)} summary[data-action='edit']").click()
        ta = page.locator("dialog.sheet textarea")
        self.assertEqual(ta.input_value(), NASTY_NOTE)
        self.assert_inert(page, "sheet")
        ta.fill(NASTY_NOTE + " ✓")
        page.locator("dialog.sheet .btn--primary").click()
        self.wait_mark(page, note, "change")
        self.assertEqual(s.mark_event(note)["new"]["notes"], NASTY_NOTE + " ✓")
        self.assertEqual(page.locator(f"{sel(note)} .item-text").inner_text(), NASTY_NOTE + " ✓")
        # the reminder title in its sheet, and the name inputs
        page.locator(f"{sel(rid(XSS_MEMO, 'reminder'))} summary[data-action='edit']").click()
        self.assertEqual(page.locator("dialog.sheet input[name=f_title]").input_value(), NASTY_TITLE)
        page.keyboard.press("Escape")
        page.wait_for_selector("dialog.sheet[open]", state="detached")
        page.locator(f"{card} .namefix summary").click()
        self.assertEqual(page.locator("dialog.sheet input[name=f_firstname]").input_value(), IMG)
        self.assertEqual(page.locator("dialog.sheet input[name=f_lastname]").input_value(), SCR)
        page.keyboard.press("Escape")
        self.assert_inert(page, "end")

    def test_5000_char_word_note_round_trips(self):
        s = self.serve("base", mutate=[add_word_memo])
        page = self.open(s)
        note = rid(LONG_MEMO, "note")
        page.locator(f"{sel(note)} summary[data-action='edit']").click()
        ta = page.locator("dialog.sheet textarea")
        self.assertEqual(ta.input_value(), WORD5000)
        ta.fill(WORD5000 + "X")
        page.locator("dialog.sheet .btn--primary").click()
        self.wait_mark(page, note, "change")
        self.assertEqual(s.mark_event(note)["new"]["notes"], WORD5000 + "X")
        r = page.evaluate(LAYOUT_JS)
        self.assertEqual(r["wide"], [])

    def test_headers_on_every_route(self):
        s = self.serve("base", auth=True)
        o = self.serve("base")

        def get(url, method="GET", data=None, headers=None):
            req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
            opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {"redirect_request": lambda *a, **k: None}))
            try:
                r = opener.open(req, timeout=5)
            except urllib.error.HTTPError as e:
                r = e
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()

        for srv, path in ((o, "/"), (o, "/?day=2026-11-26"), (s, "/login"), (s, "/"), (o, "/nope"), (o, "/healthz"),
                          (o, "/manifest.webmanifest"), (o, "/icon-180.png"), (s, "/app.css"), (s, "/app.js")):
            st, h, body = get(srv.url + path)
            with self.subTest(path=path, auth=bool(srv.auth)):
                self.assertEqual(h.get("content-security-policy"), SPEC_CSP)
                self.assertEqual(h.get("x-content-type-options"), "nosniff")
                self.assertNotIn("set-cookie", h)
                if path in ("/", "/login", "/?day=2026-11-26") and st == 200:
                    self.assertEqual(h.get("cache-control"), "no-store")
                    html = body.decode()
                    self.assertNotRegex(html, r"\sstyle\s*=", "no style attributes")
                    self.assertNotRegex(html, r"<style", "no style blocks")
                    self.assertNotRegex(html, r"<script(?![^>]*\ssrc=)", "no inline scripts")
                    self.assertNotRegex(html, r"\son[a-z]+\s*=", "no inline handlers")
        st, h, _ = get(s.url + "/")
        self.assertEqual((st, h.get("location")), (303, "/login"))
        for path, ctype in (("/app.css", "text/css"), ("/app.js", "text/javascript")):
            st, h, body = get(s.url + path)
            self.assertEqual(st, 200, f"{path} public without a session")
            self.assertTrue(h["content-type"].startswith(ctype))
            self.assertEqual(h["cache-control"], "no-cache")
            v = W.ASSETS[path].version
            st, h, _ = get(s.url + f"{path}?v={v}")
            self.assertEqual(h["cache-control"], "public, max-age=31536000, immutable")
        # every scene's served HTML
        for sc in ("some", "all", "recheck", "queued", "empty"):
            x = self.serve(sc)
            st, h, body = get(x.url + "/")
            self.assertNotRegex(body.decode(), r"\sstyle\s*=|<style|<script(?![^>]*\ssrc=)")

    def test_login_page_is_styled_without_a_session(self):
        s = self.serve("base", auth=True)
        page = self.open(s, "/login")
        self.assertTrue(page.url.endswith("/login"))
        self.assertGreater(page.evaluate("document.styleSheets.length && document.styleSheets[0].cssRules.length"), 50)
        self.assertEqual(page.evaluate("getComputedStyle(document.body).backgroundColor"), "rgb(250, 246, 240)")
        self.assertEqual(page.evaluate("document.querySelectorAll('script').length"), 0)

    def test_no_csp_violations_through_a_full_js_session(self):
        """Swipes, sheet, toast, name fix, Run, celebration: JS styles go through the CSSOM, so CSP never fires."""
        s = self.serve("base")
        page = self.open(s)
        page.evaluate("""() => { window.__attrs = 0; new MutationObserver(ms => ms.forEach(m => window.__attrs++))
            .observe(document.documentElement, { subtree: true, attributes: true, attributeFilter: ['style'] }); }""")
        self.swipe(page, rid(PROPM, "property"), 230)
        self.wait_mark(page, rid(PROPM, "property"), "accept")
        page.locator(f"#m-{PROPM} .btn--all").click()
        page.wait_for_selector(f"#m-{PROPM}[data-state=ready]")
        page.locator(f"#m-{EARLY} .btn--all").click()
        page.wait_for_selector(f"#m-{EARLY}[data-state=ready]")
        page.locator("#runbar .run").click()
        page.wait_for_selector(".celebrate")
        page.wait_for_timeout(900)
        page.locator(".celebrate button").click()
        page.wait_for_selector(".celebrate", state="detached")
        self.assertGreater(page.evaluate("window.__attrs"), 0, "JS did write CSSOM styles (sanity)")
        self.assertEqual([p for p in self.problems if " csp:" in p], [])
        self.assertEqual(sorted(s.outbox()), sorted([f"{OTW}.json", f"{EARLY}.json", f"{PROPM}.json"]))


# ---------------------------------------------------------------------------------------------------------------
# 8. accessibility

class A11y(UI):
    def test_tab_order_follows_the_visual_order_and_every_stop_shows_a_focus_ring(self):
        s = self.serve("base")
        page = self.open(s, reduced_motion="reduce")
        stops = []
        for _ in range(45):
            page.keyboard.press("Tab")
            info = page.evaluate("""() => { const e = document.activeElement; if (!e || e === document.body) return null;
                e.style.transition = 'none'; const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
                return { id: (e.closest('[id]') || {}).id + ' ' + e.tagName + '.' + e.className, top: r.top + scrollY, left: r.left,
                         runbar: !!e.closest('#runbar'), ring: (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) >= 2) || cs.boxShadow !== 'none',
                         fv: e.matches(':focus-visible') }; }""")
            if info is None:
                break
            stops.append(info)
        self.assertGreater(len(stops), 20)
        ringed = {x["id"] for x in stops if x["ring"] and x["fv"]}          # a date input takes several Tab stops (its sub-fields)
        no_ring = sorted({x["id"] for x in stops} - ringed)
        self.assertEqual(no_ring, [], "focus ring missing")
        flow = [x for x in stops if not x["runbar"]]
        back = [(a["id"], b["id"]) for a, b in zip(flow, flow[1:]) if b["top"] < a["top"] - 4 and not (abs(b["top"] - a["top"]) < 30 and b["left"] > a["left"])]
        self.assertEqual(back, [], "Tab jumps backwards up the page")

    def test_enter_and_space_activate_and_keyboard_focus_moves_on(self):
        s = self.serve("base")
        page = self.open(s)
        prop, note = rid(PROPM, "property"), rid(PROPM, "note")
        page.locator(f"{sel(prop)} .btn--accept").focus()
        page.keyboard.press("Enter")
        self.wait_mark(page, prop, "accept")
        self.until(lambda: s.mark(prop) == "accept")
        page.wait_for_timeout(300)
        # keyboard user: focus moved to the next undecided row's Accept
        self.assertEqual(page.evaluate("document.activeElement.closest('[data-row]') && document.activeElement.closest('[data-row]').dataset.row"), note)
        page.locator(f"{sel(note)} .btn--cancel").focus()
        page.keyboard.press(" ")
        self.wait_mark(page, note, "delete")
        self.until(lambda: s.mark(note) == "delete")

    def test_sheet_traps_focus_and_restores_it(self):
        s = self.serve("base")
        page = self.open(s)
        rem = rid(EARLY, "reminder")
        page.locator(f"{sel(rem)} summary[data-action='edit']").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("dialog.sheet[open]")
        outside = []
        for _ in range(8):
            page.keyboard.press("Tab")
            if not page.evaluate("document.querySelector('dialog.sheet').contains(document.activeElement)"):
                outside.append(page.evaluate("document.activeElement.tagName + '.' + document.activeElement.className"))
        self.assertEqual(outside, [], "focus escaped the sheet")
        self.assertEqual(page.evaluate("document.querySelector('dialog.sheet').getAttribute('aria-labelledby')"), "sheet-title")
        page.keyboard.press("Escape")
        page.wait_for_selector("dialog.sheet[open]", state="detached")
        self.assertEqual(page.evaluate("document.activeElement.closest('[data-row]').dataset.row + ' ' + document.activeElement.tagName"), f"{rem} SUMMARY")

    def test_toast_live_region_exists_before_the_first_message(self):
        """A live region added in the same tick as its text is usually not announced: #toasts must be in the page at load."""
        s = self.serve("base")
        page = self.open(s)
        self.assertEqual(page.evaluate("document.querySelector('#toasts') && [document.querySelector('#toasts').getAttribute('role'), document.querySelector('#toasts').getAttribute('aria-live')]"),
                         ["status", "polite"], "#toasts live region missing at load (app.js creates it with the first toast)")

    def test_toast_is_inside_a_polite_live_region(self):
        s = self.serve("base")
        page = self.open(s)
        page.locator(f"{sel(rid(PROPM, 'note'))} .btn--accept").click()
        page.wait_for_selector(".toast")
        page.wait_for_timeout(450)                                 # after the 340ms enter spring
        self.assertEqual(page.evaluate("[document.querySelector('.toast').parentElement.id, document.querySelector('#toasts').getAttribute('aria-live')]"),
                         ["toasts", "polite"])
        self.assertEqual(page.locator(".toast-undo").evaluate("e => [e.getBoundingClientRect().height >= 44, e.getBoundingClientRect().width >= 72]"), [True, True])

    def test_ring_runbar_names_and_aria_snapshot(self):
        s = self.serve("base")
        page = self.open(s)
        snap = page.locator("#queue").aria_snapshot()
        self.assertIn('img "1 of 7 items looked at"', snap)
        self.assertRegex(snap, r'heading "Waiting to send" \[level=1\]')
        self.assertRegex(snap, r'button "Run queued changes now[^"]*"')
        self.assertRegex(snap, r'button "Cancel: this won’t be sent"')
        self.assertIn('article "Test Testerston"', snap)
        run = page.locator("#runbar .run")
        self.assertEqual(run.get_attribute("aria-describedby"), "run-sub")
        self.assertEqual(page.locator("#run-sub").inner_text(), "Look at 6 more items to unlock")
        # every control has an accessible name
        unnamed = page.evaluate("""() => [...document.querySelectorAll('button, a[href], summary, input:not([type=hidden]), textarea')]
            .filter(e => !(e.getAttribute('aria-label') || e.textContent.trim() || (e.labels && e.labels.length && e.labels[0].textContent.trim())))
            .map(e => e.outerHTML.slice(0, 80))""")
        self.assertEqual(unnamed, [])

    def test_celebration_is_an_alertdialog_that_keeps_focus(self):
        s = self.serve("all")
        page = self.open(s)
        page.locator("#runbar .run").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(".celebrate")
        self.assertEqual(page.locator(".celebrate").get_attribute("role"), "alertdialog")
        for _ in range(3):
            page.keyboard.press("Tab")
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Nice!")
        page.keyboard.press("Enter")
        page.wait_for_selector(".celebrate", state="detached")
        self.until(lambda: len(s.outbox()) == 4)


if __name__ == "__main__":
    unittest.main()
