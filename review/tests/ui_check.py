#!/usr/bin/env python3
"""Drive the REAL review page (ui_sample.py: the production handler, CSP and static files) in Chromium. A dev tool, not part of
the unit suite (it needs Playwright + Chromium, which the server never does).

  python3 -I -B review/tests/ui_check.py [shots|checks|all] [--out DIR]       (default DIR: a new temporary folder)

shots:  the design's states at 390x844 (light + dark), 360, 1024, no-JS and the login; on the way it asserts real behaviour: a
        short drag springs back, a swipe right accepts and left cancels (real touch events through CDP), toast Undo, the Edit
        sheet (Close puts the form back; Save records a change), the name fix and its re-check rows, a locked Run press posts
        nothing, Run shows the celebration and swaps the queue, no-JS Accept is a plain post, an expired session falls back to
        the login page.
checks: no sideways scroll and no tap target under 44px at 360 / 390 / 1024 in five scenes.
Also: a swipe the server refuses (fingerprint changed) brings the row back with the error; an expired form token (403) falls back
to a native post that shows the server's words and records nothing.
Throughout: any CSP violation (securitypolicyviolation), page error or console error is listed at the end ("problems"). Expected
there: one 401 (the deliberate wrong password) and two 403s (the deliberate expired form token: the fetch, then the native post).
"""
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SHOTS = HERE          # set in main()
MOBILE = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
SCENES = ("base", "some", "all", "recheck", "queued", "empty")
PORT0 = 8790
servers = {}

GUARD = r"""
window.__csp = []; window.__errs = [];
document.addEventListener('securitypolicyviolation', e => window.__csp.push(e.violatedDirective + ' ' + e.blockedURI));
window.addEventListener('error', e => window.__errs.push(String(e.message)));
"""


def start(scene):
    """A fresh server (fresh data) per call, so actions in one shot do not leak into the next."""
    port = PORT0 + len(servers)
    p = subprocess.Popen([sys.executable, "-I", "-B", str(REPO / "review/tests/ui_sample.py"), "--port", str(port), "--scene", scene],
                         stdout=subprocess.PIPE, text=True)
    p.stdout.readline()
    servers[port] = p
    return f"http://127.0.0.1:{port}/"


def stop_all():
    for p in servers.values():
        p.terminate()


problems = []


def watch(page, name):
    page.add_init_script(GUARD)
    page.on("console", lambda m: (m.type == "error" or "Refused" in m.text) and problems.append(f"{name}: console {m.type}: {m.text}"))
    page.on("pageerror", lambda e: problems.append(f"{name}: pageerror {e}"))


def finish(page, name):
    try:
        v = page.evaluate("[window.__csp || [], window.__errs || []]")
        for x in v[0]:
            problems.append(f"{name}: CSP violation {x}")
        for x in v[1]:
            problems.append(f"{name}: error {x}")
    except Exception as e:      # navigated away
        pass


def open_page(ctx, scene="base", name="", settle=900, path=""):
    page = ctx.new_page()
    watch(page, name or scene)
    page.goto(start(scene) + path)
    page.wait_for_timeout(settle)
    return page


class Touch:
    def __init__(self, page):
        self.page = page
        self.cdp = page.context.new_cdp_session(page)

    def _send(self, kind, x=None, y=None):
        pts = [] if kind == "touchEnd" else [{"x": x, "y": y, "id": 1}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})

    def drag(self, x0, y, dx, steps=14, hold=False, step_ms=16):
        self._send("touchStart", x0, y)
        for i in range(1, steps + 1):
            self._send("touchMove", x0 + dx * i / steps, y)
            self.page.wait_for_timeout(step_ms)
        if not hold:
            self._send("touchEnd")

    def release(self):
        self._send("touchEnd")


def row_point(page, selector):
    page.evaluate("(s) => document.querySelector(s).scrollIntoView({block:'center'})", selector)
    page.wait_for_timeout(250)
    b = page.locator(selector).first.locator(".item-text").bounding_box()
    return b["x"] + min(90, b["width"] / 2), b["y"] + b["height"] / 2


NOTE = "#r-DEMO-20261128-0930-100006-note-0"
PROP = "#r-DEMO-20261128-1115-100009-property-0"
REM = "#r-DEMO-20261127-0800-100004-reminder-0"


def shots():
    with sync_playwright() as p:
        b = p.chromium.launch()
        for scheme in ("light", "dark"):
            ctx = b.new_context(**MOBILE, color_scheme=scheme)
            page = open_page(ctx, name=f"queue-{scheme}")
            page.screenshot(path=SHOTS / f"01-queue-{scheme}.png")
            if scheme == "light":
                page.screenshot(path=SHOTS / "01b-queue-light-fullpage.png", full_page=True)
            finish(page, scheme)
            ctx.close()

        ctx = b.new_context(**MOBILE, color_scheme="light")
        for name, dx in (("02-mid-swipe-right", 150), ("03-mid-swipe-left", -150)):
            page = open_page(ctx, name=name)
            x, y = row_point(page, NOTE)
            t = Touch(page)
            t.drag(x, y, dx, hold=True)
            page.wait_for_timeout(120)
            page.screenshot(path=SHOTS / f"{name}.png")
            t._send("touchMove", x + dx * 0.1, y)
            t.release()
            page.wait_for_timeout(500)
            assert page.locator(NOTE).get_attribute("data-mark") == "none", "a short drag must spring back"
            finish(page, name)
            page.close()

        # a committed swipe right posts the row's own Accept form: the toast, and the server's re-rendered row
        page = open_page(ctx, name="05")
        x, y = row_point(page, PROP)
        Touch(page).drag(x, y, 230, steps=10)
        page.wait_for_timeout(1200)
        page.screenshot(path=SHOTS / "05-toast-after-swipe.png")
        mark = page.locator(PROP).get_attribute("data-mark")
        assert mark == "accept", f"swipe right should accept, got {mark}"
        # Undo from the toast: back to unmarked (the row's own clear form)
        page.locator(".toast-undo").click()
        page.wait_for_timeout(900)
        assert page.locator(PROP).get_attribute("data-mark") == "none"
        # swipe left = Cancel
        x, y = row_point(page, PROP)
        Touch(page).drag(x, y, -230, steps=10)
        page.wait_for_timeout(1200)
        assert page.locator(PROP).get_attribute("data-mark") == "delete"
        finish(page, "05")
        page.close()

        # the server says no (the item changed since the page loaded): the row comes back undecided and the error is shown
        page = open_page(ctx, name="05c")
        page.evaluate(f"document.querySelector('{PROP} .act--accept input[name=fp]').value = '000000000000'")
        x, y = row_point(page, PROP)
        Touch(page).drag(x, y, 230, steps=10)
        page.wait_for_timeout(1200)
        assert page.locator(PROP).get_attribute("data-mark") == "none"
        assert "is-flying" not in (page.locator(PROP).get_attribute("class") or ""), "the row must come back"
        assert page.locator(PROP).is_visible()
        assert "just changed" in page.locator(".toast-msg").inner_text(), page.locator(".toast-msg").inner_text()
        assert page.locator("#banners .banner--error").count() == 1
        page.screenshot(path=SHOTS / "05c-refused-swipe.png")
        finish(page, "05c")
        page.close()

        # edit sheet: open, Close returns the form, then save an edit through the sheet
        page = open_page(ctx, name="04")
        page.evaluate(f"document.querySelector('{REM}').scrollIntoView({{block:'center'}})")
        page.locator(f"{REM} summary").click()
        page.wait_for_timeout(600)
        page.screenshot(path=SHOTS / "04-edit-sheet.png")
        assert page.locator("dialog.sheet [data-sheet-close]").inner_text() == "Close"
        page.locator("dialog.sheet [data-sheet-close]").click()
        page.wait_for_timeout(400)
        assert page.locator(f"{REM} details form").count() == 1, "the form goes back into its details"
        page.locator(f"{REM} summary").click()
        page.wait_for_timeout(500)
        page.locator("dialog.sheet input[name=f_title]").fill("Email Test Testerson the signed agreement")
        page.locator("dialog.sheet .btn--primary").click()
        page.wait_for_timeout(1200)
        assert page.locator(REM).get_attribute("data-mark") == "change"
        page.screenshot(path=SHOTS / "04b-after-edit-save.png")
        finish(page, "04")
        page.close()

        # Wrong name? -> fix in the sheet -> recheck rows
        page = open_page(ctx, name="06")
        page.evaluate("document.querySelector('#m-DEMO-20261128-0930-100006').scrollIntoView({block:'start'})")
        page.locator("#m-DEMO-20261128-0930-100006 .namefix summary").click()
        page.wait_for_timeout(500)
        page.screenshot(path=SHOTS / "06a-name-sheet.png")
        page.locator("dialog.sheet input[name=f_lastname]").fill("Testerson")
        page.locator("dialog.sheet .btn--primary").click()
        page.wait_for_timeout(1200)
        page.evaluate("document.querySelector('#m-DEMO-20261128-0930-100006').scrollIntoView({block:'start'})")
        page.wait_for_timeout(300)
        page.screenshot(path=SHOTS / "06-recheck-after-name-fix.png")
        assert page.locator("#m-DEMO-20261128-0930-100006 .item-flag").count() == 2
        finish(page, "06")
        page.close()

        for i, sc in enumerate(("base", "some", "all", "queued")):
            page = open_page(ctx, sc, name=f"07-{sc}", settle=1500)
            page.screenshot(path=SHOTS / f"07{'abcd'[i]}-runbar-{sc}.png")
            finish(page, sc)
            page.close()

        # pressing Run while locked: shake + toast, nothing posted
        page = open_page(ctx, name="07-locked")
        posts = []
        page.on("request", lambda r: r.method == "POST" and posts.append(r.url))
        page.locator("#runbar .run").click(force=True)        # aria-disabled: Playwright calls it "not enabled"
        page.wait_for_timeout(500)
        page.screenshot(path=SHOTS / "07g-runbar-locked-press.png")
        assert not posts, posts
        finish(page, "locked")
        page.close()

        # sending: hold the POST so the state can be seen
        page = open_page(ctx, "all", name="07e")
        page.route("**/send", lambda route: None)          # never answered
        page.locator("#runbar .run").click()
        page.wait_for_timeout(400)
        page.screenshot(path=SHOTS / "07e-runbar-sending.png")
        page.unroute("**/send")
        page.close()

        # Run for real: celebration, then the queue swapped underneath
        page = open_page(ctx, "all", name="08")
        page.locator("#runbar .run").click()
        page.wait_for_timeout(1500)
        page.screenshot(path=SHOTS / "08-run-success.png")
        assert page.locator(".celebrate").count() == 1
        page.locator(".celebrate button").click()
        page.wait_for_timeout(700)
        page.screenshot(path=SHOTS / "08b-after-run.png")
        assert page.locator("#runbar").get_attribute("data-state") == "queued"
        finish(page, "08")
        page.close()

        page = open_page(ctx, "empty", name="09", settle=1200)
        page.screenshot(path=SHOTS / "09-empty.png")
        finish(page, "09")
        page.close()

        page = open_page(ctx, name="10")
        page.evaluate("document.querySelector('#sent').scrollIntoView({block:'start'})")
        page.wait_for_timeout(400)
        page.screenshot(path=SHOTS / "10-history.png")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(300)
        page.screenshot(path=SHOTS / "10b-history-bottom.png")
        finish(page, "10")
        page.close()
        ctx.close()

        ctx = b.new_context(**MOBILE, color_scheme="dark")
        page = open_page(ctx, "all", name="07f", settle=1500)
        page.screenshot(path=SHOTS / "07f-runbar-all-dark.png")
        page.close()
        page = open_page(ctx, name="03b")
        x, y = row_point(page, NOTE)
        t = Touch(page)
        t.drag(x, y, -170, hold=True)
        page.wait_for_timeout(120)
        page.screenshot(path=SHOTS / "03b-mid-swipe-left-dark.png")
        t.release()
        page.close()
        ctx.close()

        ctx = b.new_context(viewport={"width": 360, "height": 740}, device_scale_factor=2, is_mobile=True, has_touch=True)
        page = open_page(ctx, name="12")
        page.screenshot(path=SHOTS / "12-width-360.png")
        page.close()
        ctx.close()

        ctx = b.new_context(viewport={"width": 1024, "height": 768}, device_scale_factor=1)
        page = open_page(ctx, name="13")
        page.screenshot(path=SHOTS / "13-laptop-1024.png")
        page.locator(f"{REM} summary").click()
        page.wait_for_timeout(600)
        page.screenshot(path=SHOTS / "13b-laptop-1024-sheet.png")
        page.close()
        ctx.close()

        ctx = b.new_context(**MOBILE, color_scheme="light", java_script_enabled=False)
        page = open_page(ctx, name="14")
        page.locator(f"{REM} summary").click()
        page.locator(REM).scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        page.screenshot(path=SHOTS / "14-no-js-inline-edit.png")
        # no JS: a plain post of Accept works and comes back to the page
        page.locator(f"{PROP} .btn--accept").click()
        page.wait_for_load_state()
        assert page.locator(PROP).get_attribute("data-mark") == "accept", "no-JS accept"
        page.screenshot(path=SHOTS / "14b-no-js-after-accept.png")
        page.close()
        ctx.close()
        b.close()


def login_shots():
    """The login page needs a password login: a throwaway auth dir on a loopback server."""
    import tempfile
    sys.path[:0] = [str(REPO / "review"), str(REPO / "review/tests"), str(REPO / "runner")]
    import threading
    import auth as A
    import review as R
    import ui_sample as U
    import web as W
    tmp = tempfile.mkdtemp()
    root = U.build_ui_sample(Path(tmp) / "data")
    users = A.UserStore(Path(tmp) / "auth", "demo")
    users.add("test@example.test", "correct horse battery staple")
    auth = W.AuthConfig(users, A.load_key(Path(tmp) / "auth", create=True))
    srv = W.make_server(R.Store("demo", root, root), "127.0.0.1", 0, auth)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    with sync_playwright() as p:
        b = p.chromium.launch()
        for scheme in ("light", "dark"):
            ctx = b.new_context(**MOBILE, color_scheme=scheme)
            page = ctx.new_page()
            watch(page, f"login-{scheme}")
            page.goto(url + "/")
            page.wait_for_timeout(500)
            page.screenshot(path=SHOTS / f"11{'' if scheme == 'light' else 'b'}-login{'' if scheme == 'light' else '-dark'}.png")
            if scheme == "light":
                page.fill("input[name=username]", "test@example.test")
                page.fill("input[name=password]", "wrong password here")
                page.click("button")
                page.wait_for_timeout(400)
                page.screenshot(path=SHOTS / "11c-login-error.png")
                page.fill("input[name=username]", "test@example.test")
                page.fill("input[name=password]", "correct horse battery staple")
                page.click("button")
                page.wait_for_timeout(900)
                # signed in with a password: footer has a Log out form; an action through fetch keeps working with _csrf
                x, y = row_point(page, PROP)
                Touch(page).drag(x, y, 230, steps=10)
                page.wait_for_timeout(1200)
                assert page.locator(PROP).get_attribute("data-mark") == "accept", "accept through fetch with a password session"
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(300)
                page.screenshot(path=SHOTS / "11d-signed-in-footer.png")
                # an expired form token: fetch gets a 403, so the form is posted natively and the browser shows the server's words
                page.evaluate(f"document.querySelector('{NOTE} .act--accept input[name=_csrf]').value = 'expired'")
                x, y = row_point(page, NOTE)
                Touch(page).drag(x, y, 230, steps=10)
                page.wait_for_timeout(1500)
                assert "this form has expired" in page.content(), page.content()[:300]
                page.goto(url + "/")
                page.wait_for_timeout(600)
                assert page.locator(NOTE).get_attribute("data-mark") == "none", "nothing recorded by the refused post"
                # the session ends (cookie gone): the next action falls back to a native post, which lands on the login page
                ctx.clear_cookies()
                x, y = row_point(page, NOTE)
                Touch(page).drag(x, y, 230, steps=10)
                page.wait_for_timeout(1500)
                assert page.url.endswith("/login"), page.url
            finish(page, f"login-{scheme}")
            ctx.close()
        b.close()
    srv.shutdown()


CHECK_JS = r"""
() => {
  const de = document.documentElement;
  const out = { scrollWidth: de.scrollWidth, clientWidth: de.clientWidth, small: [] };
  for (const el of document.querySelectorAll('button, a[href], summary, input:not([type=hidden]), textarea')) {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    if (!r.width || cs.visibility === 'hidden' || cs.display === 'none' || el.closest('details:not([open]) > :not(summary)')) continue;
    if (r.height < 44 || r.width < 44) out.small.push(`${el.tagName.toLowerCase()}.${el.className || ''} "${(el.textContent || el.name || '').trim().slice(0, 30)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  out.wide = [...document.querySelectorAll('main *')].filter(e => !e.closest('details:not([open]) > :not(summary)') && e.getBoundingClientRect().right > de.clientWidth + 0.5).slice(0, 5).map(e => e.className || e.tagName);
  return out;
}
"""


def checks():
    res = {}
    with sync_playwright() as p:
        b = p.chromium.launch()
        for w, h, mob in ((360, 740, True), (390, 844, True), (1024, 768, False)):
            for sc in ("base", "all", "empty", "recheck", "queued"):
                ctx = b.new_context(viewport={"width": w, "height": h}, is_mobile=mob, has_touch=mob)
                page = open_page(ctx, sc, name=f"{w}/{sc}", settle=700)
                r = page.evaluate(CHECK_JS)
                res[f"{w}/{sc}"] = {"overflow": r["scrollWidth"] > r["clientWidth"], "small_targets": r["small"], "wide": r["wide"]}
                finish(page, f"{w}/{sc}")
                ctx.close()
        b.close()
    (SHOTS / "checks.json").write_text(json.dumps(res, indent=1))
    bad = {k: v for k, v in res.items() if v["overflow"] or v["small_targets"] or v["wide"]}
    print("layout:", "OK (no overflow, no target under 44px)" if not bad else json.dumps(bad, indent=1))


if __name__ == "__main__":
    import argparse
    import tempfile
    ap = argparse.ArgumentParser()
    ap.add_argument("what", nargs="?", default="all", choices=("all", "shots", "checks"))
    ap.add_argument("--out", help="folder for the screenshots and checks.json")
    a = ap.parse_args()
    what = a.what
    SHOTS = Path(a.out) if a.out else Path(tempfile.mkdtemp(prefix="declankify-ui-check-"))
    SHOTS.mkdir(parents=True, exist_ok=True)
    print("output:", SHOTS, flush=True)
    try:
        if what in ("all", "shots"):
            shots()
            login_shots()
        if what in ("all", "checks"):
            checks()
    finally:
        stop_all()
    print("problems:", json.dumps(problems, indent=1) if problems else "none")
