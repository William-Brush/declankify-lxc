"""The redesigned page (static/app.css + static/app.js): headers, static files, the markup contract app.js relies on.
Offline, made-up data (the Test Testerson sample from ui_sample.py), standard library only. Real HTTP on an ephemeral port.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_page.py" -v

What a browser does with the markup (swipe, the sheet, the swaps) is checked with Playwright: see README "The page".
"""
import http.client
import re
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import auth as A  # noqa: E402
import demo_data as D  # noqa: E402
import review as R  # noqa: E402
import ui_sample as U  # noqa: E402
import web as W  # noqa: E402

TODAY = date(2026, 11, 28)
CSP = ("default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; manifest-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
EMAIL = "alex@example.test"
PASSWORD = "correct horse battery staple"


def rows_of(page: str) -> list[str]:
    return re.findall(r'<li class="item item--.*?</div></li>', page, re.S)


def card(page: str, memo_id: str) -> str:
    return re.search(rf'<article class="rec" id="m-{memo_id}".*?</article>', page, re.S).group(0)


def runbar(page: str) -> str:
    m = re.search(r'<div class="runbar".*?</form></div>', page, re.S)
    return m.group(0) if m else ""


class Sample(unittest.TestCase):
    SCENE = "base"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = U.build_ui_sample(Path(self.tmp.name), self.SCENE)
        self.store = R.Store(D.CLIENT, self.root, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def page(self, **kw):
        return W.render_page(self.store, today=TODAY, **kw)


def scene_page(scene: str, **kw) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        root = U.build_ui_sample(Path(tmp), scene)
        return W.render_page(R.Store(D.CLIENT, root, root), today=TODAY, **kw)


class NoInlineAnything(unittest.TestCase):
    """The CSP has no 'unsafe-inline': a style attribute, a <style> block, an inline script or an on* handler would be refused."""

    def pages(self):
        out = {f"queue/{s}": scene_page(s, error="That item just changed.", info="Sending 1 recording to Lofty.", sent=1, changes=2,
                                       user=EMAIL, via=v)
               for s, v in (("base", "password"), ("recheck", "access"), ("all", "password"), ("queued", "access"), ("empty", "password"))}
        out["history-empty-day"] = scene_page("base", day=date(2026, 12, 3))
        out["login"] = W.render_login("That email and password do not match.", sample=True)
        return out

    def test_no_style_attribute_no_style_block_no_inline_script_no_handlers(self):
        for name, page in self.pages().items():
            with self.subTest(name):
                tags = re.findall(r"<[a-zA-Z][^>]*>", page)
                self.assertFalse([t for t in tags if re.search(r"\sstyle\s*=", t)], name)
                self.assertNotIn("<style", page)
                self.assertFalse([t for t in tags if re.search(r"\son[a-z]+\s*=", t)], name)
                self.assertNotIn("javascript:", page)
                for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", page, re.S):
                    self.assertRegex(m.group(1), r'src="/app\.js\?v=[0-9a-f]{10}"')
                    self.assertEqual(m.group(2), "")
                self.assertEqual(page.count("<script"), 0 if name == "login" else 1)

    def test_the_head_has_the_new_viewport_theme_colours_and_static_files(self):
        page = scene_page("base")
        self.assertIn('content="width=device-width,initial-scale=1,viewport-fit=cover"', page)
        self.assertIn('<meta name="theme-color" content="#FAF6F0" media="(prefers-color-scheme: light)">', page)
        self.assertIn('<meta name="theme-color" content="#141211" media="(prefers-color-scheme: dark)">', page)
        self.assertIn(f'<link rel="stylesheet" href="/app.css?v={W.ASSETS["/app.css"].version}">', page)
        self.assertIn(f'<script data-cfasync="false" src="/app.js?v={W.ASSETS["/app.js"].version}" defer></script>', page)
        login = W.render_login()
        self.assertIn('<link rel="stylesheet" href="/app.css?v=', login)        # the login page is styled too, before any sign-in

    def test_every_post_form_gets_the_form_token_in_every_state(self):
        for scene in ("base", "recheck", "all", "some"):
            page = W.inject_csrf(scene_page(scene, user=EMAIL), "tok123")
            posts = re.findall(r"<form\b[^>]*>", page)
            post_forms = [f for f in posts if 'method="post"' in f]
            self.assertGreater(len(post_forms), 3, scene)
            self.assertEqual(len(post_forms), page.count('<input type="hidden" name="_csrf" value="tok123">'), scene)
            self.assertFalse([f for f in posts if re.search(r'method="(?!post"|get")', f, re.I)], scene)    # the regex sees every POST form
            for tag in set(post_forms):
                for piece in page.split(tag)[1:]:
                    self.assertTrue(piece.startswith('<input type="hidden" name="_csrf" value="tok123">'), tag)

    def test_emails_stay_inside_the_email_off_fence(self):
        page = scene_page("base", user=EMAIL)
        start, end = page.index("<!--email_off-->"), page.index("<!--/email_off-->")
        for addr in ("test@example.test", EMAIL):
            for m in re.finditer(re.escape(addr), page):
                self.assertTrue(start < m.start() < end, addr)


class Rows(Sample):
    def test_each_open_item_has_accept_edit_and_cancel_as_siblings_and_can_be_swiped(self):
        page = self.page()
        open_rows = [r for r in rows_of(page) if 'data-mark="none"' in r and U.ON_ITS_WAY.replace(":", "-") not in r]
        self.assertEqual(len(open_rows), 6)
        for r in open_rows:
            self.assertIn(" data-swipe>", r)
            self.assertIn('<div class="item-bg" aria-hidden="true">', r)
            acts = re.search(r'<div class="item-actions">(.*?)</div>(<div class="item-moves">.*?</div>)?</div></li>$', r, re.S).group(1)
            self.assertRegex(acts, r'^<form class="act act--accept" method="post" action="/mark">.*?name="action" value="accept">'
                                   r'<button class="btn btn--accept" data-action="accept">.*?(Accept|That’s fine)</button></form>'
                                   r'<details class="act act--edit" data-sheet data-sheet-title="Edit [a-z]+" data-sheet-kind="[a-z]+">'
                                   r'<summary class="btn btn--edit" data-action="edit">.*?Edit</summary>.*?</details>'
                                   r'<form class="act act--cancel" method="post" action="/mark">.*?name="action" value="remove">'
                                   r'<button class="btn btn--cancel" data-action="remove" aria-label="Cancel: this won’t be sent">.*?Cancel</button></form>$')

    def test_the_edit_form_says_save_changes_and_nothing_inside_it_is_called_cancel(self):
        page = self.page()
        sheets = re.findall(r"<details [^>]*data-sheet[ >].*?</details>", page, re.S)
        moves = [d for d in sheets if 'data-sheet-title="Make it a reminder"' in d]       # D17: one per open note
        removes = [d for d in sheets if 'data-sheet-title="Remove this recording?"' in d]  # D18: one per open card
        self.assertEqual(len(sheets) - len(moves) - len(removes), 9)         # 6 open items + "Wrong name?" on each of the 3 open cards
        self.assertEqual(len(moves), len(re.findall(r'data-kind="note" data-mark="none" data-swipe', page)))
        self.assertEqual(len(removes), 3)
        for d in sheets:
            self.assertNotIn("Cancel", d)
            if d in removes:
                self.assertRegex(d, r'data-action="drop">.*Remove recording</button></form></details>$')
                continue
            self.assertRegex(d, r'<button class="btn btn--primary">(Save changes|Save name|Send it as a reminder)</button></form></details>$')
        js = (W.STATIC / "app.js").read_text()
        self.assertIn('data-sheet-close>Close</button>', js)                # the sheet's own button is "Close"
        self.assertNotIn(">Cancel<", js)

    def test_queued_and_sent_items_have_no_actions_and_no_swipe_hooks(self):
        page = self.page()
        queued = card(page, U.ON_ITS_WAY)
        self.assertIn('data-state="queued"', queued)
        self.assertIn("On its way to Lofty…", queued)
        for hook in ("data-swipe", "item-bg", "data-action", "<form", "<details", "data-sheet"):
            self.assertNotIn(hook, queued, hook)
        for part in (page.split('id="sent"', 1)[1], re.search(r'<section class="attn".*?</section>', page, re.S).group(0)):
            for hook in ("data-swipe", "item-bg", "data-action", "<details", 'method="post"'):
                self.assertNotIn(hook, part, hook)

    def test_marked_rows_say_what_happens_with_their_own_undo(self):
        self.store.add_mark(f"{U.PROPERTY}:note:0", "delete")
        self.store.add_mark(f"{U.PROPERTY}:property:0", "change", {"address": "102 Sample Road"})
        page = self.page()
        want = {f"{U.EARLY}:lead:0": ("accept", "Will be sent"), f"{U.PROPERTY}:note:0": ("delete", "Won’t be sent"),
                f"{U.PROPERTY}:property:0": ("change", "Edited · will be sent")}
        for rid, (mark, words) in want.items():
            r = re.search(rf'<li [^>]*data-row="{re.escape(rid)}".*?</div></li>', page, re.S).group(0)
            self.assertIn(f'data-mark="{mark}"', r)
            self.assertIn(f'<div class="item-state item-state--{mark}"><span class="state-pill">', r)
            self.assertIn(f"{words}</span>", r)
            self.assertIn('name="action" value="clear"><button class="btn-link" data-action="clear">', r)
            self.assertNotIn("data-swipe", r)
            self.assertNotIn("btn--accept", r)
        self.assertIn("102 Sample Road", page)

    def test_the_wrong_name_link_then_changed_from_with_undo_then_recheck_rows_say_thats_fine(self):
        c = card(self.page(), U.MISSPELLED)
        self.assertIn('<p class="rec-flag">', c)                                     # the runner's doubt, in plain words
        self.assertIn("Check the name: it may have been heard wrong.", c)
        self.assertIn('data-sheet-title="Fix the name"', c)
        self.assertIn("Wrong name?</summary>", c)
        self.store.add_mark(f"{U.MISSPELLED}:name:0", "change", {"firstname": "Test", "lastname": "Testerson"})
        c = card(self.page(), U.MISSPELLED)
        self.assertIn("Changed from “Test Testerston”</span>", c)
        self.assertIn('<div class="item-state item-state--name namefix-state">', c)
        self.assertNotIn("Wrong name?", c)
        self.assertEqual(c.count("Still says “Testerston”. Is that right?"), 2)
        self.assertEqual(c.count('data-action="accept">'), 3)
        self.assertEqual(c.count("That’s fine</button>"), 2)                          # the recheck rows' Accept says "That’s fine"
        self.assertEqual(c.count('<span class="item-bg-label">That’s fine</span>'), 2)
        form = re.search(r'<form class="rec-foot" method="post" action="/accept">(.*?)</form>', c, re.S).group(1)
        self.assertEqual(re.findall(r'name="row_id" value="([^"]+)"', form), [f"{U.MISSPELLED}:lead:0"])   # recheck rows are left out
        self.assertIn("The rest looks right", form)

    def test_a_stale_row_says_so(self):
        D_ = self.root / "derived" / D.CLIENT / U.EARLY / "payload.json"
        D_.write_text(D_.read_text().replace("test@example.test", "test2@example.test"))
        r = re.search(rf'<li [^>]*data-row="{U.EARLY}:lead:0".*?</div></li>', self.page(), re.S).group(0)
        self.assertIn('<p class="item-stale">', r)
        self.assertIn("This changed since you last looked at it.", r)
        self.assertIn(" data-swipe>", r)


class Header(Sample):
    def test_the_progress_ring_counts_open_items_and_the_chips_count_recordings(self):
        page = self.page()
        head = re.search(r'<header class="qhead" id="progress".*?</header>', page, re.S).group(0)
        self.assertIn('data-reviewed="1" data-total="7"', head)
        self.assertIn('aria-label="1 of 7 items looked at"', head)
        self.assertIn('stroke-dashoffset="86"', head)                                # 100 - round(100/7)
        self.assertNotIn("data-done", head)
        self.assertIn("<h1>Waiting to send</h1>", head)
        self.assertIn("Nothing goes to Lofty until you run it.", head)
        self.assertIn("3 recordings", head)
        self.assertIn('<span class="num">1</span> on the way', head)


class RunBar(unittest.TestCase):
    def test_nothing_ready_is_a_real_but_aria_disabled_button_that_says_why(self):
        bar = runbar(scene_page("base"))
        self.assertIn('<div class="runbar" id="runbar" data-state="none" data-ready="0" data-changes="0">', bar)
        self.assertIn('<form method="post" action="/send">', bar)
        self.assertIn('<button class="run" data-action="send" aria-disabled="true" aria-describedby="run-sub">', bar)
        self.assertIn('<span class="run-label">Run queued changes now</span><span class="run-sub" id="run-sub">Look at 6 more items to unlock</span>', bar)
        self.assertNotIn("run-count", bar)

    def test_some_ready(self):
        bar = runbar(scene_page("some"))
        self.assertIn('data-state="some" data-ready="1" data-changes="2"', bar)
        self.assertNotIn("aria-disabled", bar)
        self.assertIn('<span class="run-count num">1</span>', bar)
        self.assertIn(">1 recording ready · 5 items still to look at<", bar)

    def test_all_ready_glows_and_waits(self):
        page = scene_page("all")
        bar = runbar(page)
        self.assertIn('data-state="all" data-ready="3" data-changes="6"', bar)       # 7 items, one cancelled: 6 changes
        self.assertIn(">All 3 recordings ready · 6 changes<", bar)
        self.assertIn("All looked at. Run it whenever you like.", page)
        self.assertIn("data-done", page)

    def test_only_sending_left(self):
        bar = runbar(scene_page("queued"))
        self.assertIn('data-state="queued" data-ready="0"', bar)
        self.assertIn('aria-disabled="true"', bar)
        self.assertIn(">On its way to Lofty</span><span class=\"run-sub\" id=\"run-sub\">4 recordings sending · shows under Sent soon<", bar)

    def test_empty_queue_has_no_bar_but_still_a_queue_section(self):
        page = scene_page("empty")
        self.assertEqual(runbar(page), "")
        self.assertNotIn('action="/send"', page)
        self.assertIn('<section id="queue"><header class="qhead" id="progress"', page)
        self.assertIn("<h1>Nothing waiting</h1>", page)
        self.assertIn("All caught up", page)
        self.assertIn('<div id="banners"></div>', page)

    def test_a_missing_name_locks_the_bar_with_the_reason_not_zero_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = U.build_ui_sample(Path(tmp), "all")
            p = root / "derived" / D.CLIENT / U.PROPERTY / "payload.json"
            p.write_text(p.read_text().replace('"firstname": "Test"', '"firstname": null'))
            page = W.render_page(R.Store(D.CLIENT, root, root), today=TODAY)
        bar = runbar(page)
        self.assertIn('data-state="some" data-ready="2"', bar)
        self.assertIn(">2 recordings ready · 1 recording still needs a name<", bar)
        self.assertIn("Needs a name</span>", card(page, U.PROPERTY))
        self.assertIn("Add a name above before this can be sent.", card(page, U.PROPERTY))
        self.assertIn("All looked at. Add the missing name, then run it.", page)


class Footer(Sample):
    def test_access_signs_out_with_a_link_password_with_a_post_form_and_no_user_no_footer(self):
        access = self.page(user=EMAIL, via="access")
        self.assertIn(f'<footer class="who"><span>Signed in as {EMAIL}</span><a class="btn-link" href="/cdn-cgi/access/logout">Log out</a></footer>', access)
        self.assertNotIn('action="/logout"', access)
        pw = self.page(user=EMAIL, via="password")
        self.assertIn(f'<footer class="who"><span>Signed in as {EMAIL}</span><form method="post" action="/logout"><button class="btn-link">Log out</button></form></footer>', pw)
        self.assertNotIn('<footer', self.page())

    def test_the_sample_banner_comes_first_and_only_for_the_sample_client(self):
        page = self.page()
        self.assertTrue(page.split("<!--email_off-->", 1)[1].startswith('<p class="banner banner--sample">'))
        self.assertIn(R.SAMPLE_LINE, page)
        other = W.render_page(R.Store("acme-realty", self.root, self.root), today=TODAY)
        self.assertNotIn("banner--sample", other)
        self.assertIn("banner--sample", W.render_login(sample=True))
        self.assertNotIn("banner--sample", W.render_login())


class Banners(Sample):
    def test_error_and_info_banners_sit_in_the_banners_region(self):
        page = self.page(error="That item just changed. Please look at it again.", info="Sending 1 recording to Lofty.")
        region = re.search(r'<div id="banners">(.*?)</div>', page, re.S).group(1)
        self.assertRegex(region, r'^<p class="banner banner--error" role="alert"><svg[^>]*>.*?</svg>That item just changed\. Please look at it again\.</p>'
                                 r'<p class="banner banner--info" role="status"><svg[^>]*>.*?</svg>Sending 1 recording to Lofty\.</p>$')

    def test_the_send_counts_ride_on_the_info_banner_only_when_given(self):
        page = self.page(info="Sending 1 recording to Lofty.", sent=1, changes=2)
        self.assertIn('<p class="banner banner--info" role="status" data-sent="1" data-changes="2">', page)
        self.assertNotIn("data-sent", self.page(info="x", sent=1))                   # both or neither
        self.assertNotIn("data-sent", self.page(sent=1, changes=2))                  # never without the banner

    def test_small_count_accepts_only_small_non_negative_integers(self):
        for good, n in (("0", 0), ("3", 3), ("9999", 9999)):
            self.assertEqual(W.small_count({"sent": [good]}, "sent"), n)
        for bad in ("", "-1", "3x", "1.5", " 3", "99999", "<b>", "３", "0x1"):
            self.assertIsNone(W.small_count({"sent": [bad]}, "sent"), bad)
        self.assertIsNone(W.small_count({}, "sent"))


class Assets(unittest.TestCase):
    def tearDown(self):
        W.load_assets()                                                              # back to the real files

    def test_the_versioned_url_changes_when_the_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name in ("app.css", "app.js"):
                shutil.copy(W.STATIC / name, d / name)
            W.load_assets(d)
            before = (W.asset_url("/app.css"), W.asset_url("/app.js"))
            self.assertEqual(before, (f"/app.css?v={W.ASSETS['/app.css'].version}", f"/app.js?v={W.ASSETS['/app.js'].version}"))
            (d / "app.css").write_text((d / "app.css").read_text() + "\n/* changed */\n")
            W.load_assets(d)
            self.assertNotEqual(W.asset_url("/app.css"), before[0])
            self.assertEqual(W.asset_url("/app.js"), before[1])
            self.assertIn(f'href="{W.asset_url("/app.css")}"', W.render_login())
            self.assertTrue(W.ASSETS["/app.css"].body.endswith(b"/* changed */\n"))


class Http(unittest.TestCase):
    """Real HTTP, with a password login configured: the static files are public, everything else needs a sign-in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = U.build_ui_sample(Path(self.tmp.name) / "data", "some")
        self.store = R.Store(D.CLIENT, self.root, self.root)
        users = A.UserStore(Path(self.tmp.name) / "auth", D.CLIENT)
        users.add(EMAIL, PASSWORD)
        self.auth = W.AuthConfig(users, A.load_key(Path(self.tmp.name) / "auth", create=True), audit_path=Path(self.tmp.name) / "audit.jsonl")
        self.srv = W.make_server(self.store, "127.0.0.1", 0, self.auth)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.origin = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def post(self, path, fields, cookie=None, **extra):
        body = "&".join(f"{k}={v}" for k, v in fields.items())
        h = {"Content-Type": "application/x-www-form-urlencoded", "Origin": self.origin, **({"Cookie": cookie} if cookie else {}), **extra}
        return self.req("POST", path, body, h)

    def cookie(self):
        r, _ = self.post("/login", {"username": EMAIL, "password": PASSWORD.replace(" ", "+")})
        self.assertEqual(r.status, 303)
        return r.getheader("Set-Cookie").split(";")[0]

    def csrf(self, cookie):
        page = self.req("GET", "/", headers={"Cookie": cookie})[1].decode()
        return re.search(r'name="_csrf" value="([^"]+)"', page).group(1), page

    def test_the_exact_csp_on_every_kind_of_response(self):
        cookie = self.cookie()
        token, _ = self.csrf(cookie)
        responses = {
            "page": self.req("GET", "/", headers={"Cookie": cookie})[0],
            "login": self.req("GET", "/login")[0],
            "redirect to login": self.req("GET", "/")[0],
            "404": self.req("GET", "/nope", headers={"Cookie": cookie})[0],
            "healthz": self.req("GET", "/healthz")[0],
            "manifest": self.req("GET", "/manifest.webmanifest")[0],
            "icon": self.req("GET", "/icon-192.png")[0],
            "css": self.req("GET", "/app.css")[0],
            "js": self.req("GET", W.asset_url("/app.js"))[0],
            "post 303": self.post("/mark", {"action": "accept", "row_id": "x", "fp": "y", "_csrf": token}, cookie)[0],
            "post 403": self.post("/mark", {"action": "accept"}, cookie, Origin="http://evil.example")[0],
            "421": self.req("GET", "/", headers={"Host": "evil.example"})[0],
        }
        for name, r in responses.items():
            with self.subTest(name):
                self.assertEqual(r.getheader("Content-Security-Policy"), CSP)
                self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(r.getheader("Referrer-Policy"), "same-origin")

    def test_the_static_files_are_public_typed_and_cached_by_version(self):
        for path, ctype in (("/app.css", "text/css; charset=utf-8"), ("/app.js", "text/javascript; charset=utf-8")):
            a = W.ASSETS[path]
            r, body = self.req("GET", f"{path}?v={a.version}")                       # no cookie: public
            self.assertEqual((r.status, r.getheader("Content-Type")), (200, ctype))
            self.assertEqual(r.getheader("Cache-Control"), "public, max-age=31536000, immutable")
            self.assertEqual(body, (W.STATIC / path[1:]).read_bytes())
            for other in (path, f"{path}?v=0000000000", f"{path}?v="):               # unversioned or an old version: revalidate
                r, body2 = self.req("GET", other)
                self.assertEqual((r.status, r.getheader("Cache-Control"), body2), (200, "no-cache", body), other)
        r, _ = self.req("GET", "/")
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))       # the page itself is not public
        r, _ = self.req("GET", "/login")
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        r, _ = self.req("GET", "/", headers={"Cookie": self.cookie()})
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        for path in ("/static/app.css", "/app.css/../auth.py", "/app.jsx", "/APP.CSS"):
            r, body = self.req("GET", path)
            self.assertIn(r.status, (303, 404), path)

    def test_hsts_when_secure(self):
        self.auth.secure = True
        r, _ = self.req("GET", "/app.css")
        self.assertIn("max-age=", r.getheader("Strict-Transport-Security") or "")

    def test_run_redirects_with_the_counts_and_the_banner_carries_them(self):
        cookie = self.cookie()
        token, page = self.csrf(cookie)
        self.assertIn('data-state="some"', page)
        r, _ = self.post("/send", {"day": "2026-11-26", "_csrf": token}, cookie)
        self.assertEqual(r.status, 303)
        loc = r.getheader("Location")
        self.assertRegex(loc, r"^/\?day=2026-11-26&m=Sending%201%20recording%20to%20Lofty\..*&sent=1&changes=2$")
        page = self.req("GET", loc, headers={"Cookie": cookie})[1].decode()
        self.assertIn('<p class="banner banner--info" role="status" data-sent="1" data-changes="2">', page)
        self.assertIn("Sending 1 recording to Lofty.", page)

    def test_counts_in_the_url_are_echoed_only_when_they_are_small_integers(self):
        cookie = self.cookie()
        page = self.req("GET", "/?m=Sent&sent=3&changes=7", headers={"Cookie": cookie})[1].decode()
        self.assertIn('data-sent="3" data-changes="7"', page)
        for q in ("sent=-1&changes=7", "sent=3x&changes=7", "sent=%3Cb%3E&changes=7", "sent=3&changes=123456", "sent=3"):
            page = self.req("GET", f"/?m=Sent&{q}", headers={"Cookie": cookie})[1].decode()
            self.assertNotIn("data-sent", page, q)
            self.assertNotIn("<b>", page, q)
        page = self.req("GET", "/?sent=3&changes=7", headers={"Cookie": cookie})[1].decode()
        self.assertNotIn("data-sent", page)                                          # no banner, no counts

    def test_looks_right_redirect_says_how_many_the_server_accepted(self):
        cookie = self.cookie()
        token, page = self.csrf(cookie)
        form = re.search(rf'<article class="rec" id="m-{U.PROPERTY}".*?<form class="rec-foot" method="post" action="/accept">(.*?)</form>', page, re.S).group(1)
        fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form))
        rows = re.findall(r'name="row_id" value="([^"]+)"', form)
        self.store.add_mark(rows[0], "accept")                                        # another tab decides one of them first
        from urllib.parse import urlencode
        body = urlencode([(k, v) for k, v in re.findall(r'name="([^"]+)" value="([^"]*)"', form)])
        r, _ = self.req("POST", "/accept", body, {"Content-Type": "application/x-www-form-urlencoded", "Origin": self.origin, "Cookie": cookie})
        self.assertEqual(r.status, 303)
        self.assertTrue(r.getheader("Location").endswith("&accepted=1"), r.getheader("Location"))
        page = self.req("GET", r.getheader("Location"), headers={"Cookie": cookie})[1].decode()
        self.assertIn('<div id="banners" data-accepted="1">', page)
        self.assertTrue(fields["_csrf"])

    def test_a_refused_run_has_no_counts(self):
        cookie = self.cookie()
        token, _ = self.csrf(cookie)
        self.post("/send", {"day": "2026-11-26", "_csrf": token}, cookie)            # sends the one ready recording
        r, _ = self.post("/send", {"day": "2026-11-26", "_csrf": token}, cookie)     # nothing ready any more
        self.assertIn("e=Nothing%20is%20ready", r.getheader("Location"))
        self.assertNotIn("sent=", r.getheader("Location"))


if __name__ == "__main__":
    unittest.main()
