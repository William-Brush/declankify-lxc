"""Login for the review page: passwords, sessions, CSRF, lockout, and the page behind it. Offline, made-up data, standard library only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_auth.py" -v
"""
import contextlib
import http.client
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote, urlencode

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import auth as A  # noqa: E402
import demo_data as D  # noqa: E402
import review as R  # noqa: E402
import web as W  # noqa: E402

PROD_SCRYPT_N = A.SCRYPT["n"]
A.SCRYPT["n"] = 2**10                       # the tests make dozens of hashes: a cheap cost here, the real one is pinned by a test below
PASSWORD = "correct horse battery"
ALEX = "alex@example.test"          # a login is an email address (made up: the real ones never appear in the repo)
WILL = "will@example.test"
FULL = "DEMO-20261127-1800-100010"
PUBLIC = "declankify.example.ts.net"


class Passwords(unittest.TestCase):
    def test_a_right_password_verifies_and_a_wrong_one_does_not(self):
        h = A.hash_password(PASSWORD)
        self.assertTrue(A.verify_password(h, PASSWORD))
        for bad in ("", PASSWORD + " ", PASSWORD.upper(), "x" * 300):
            self.assertFalse(A.verify_password(h, bad))

    def test_the_real_cost_setting_is_not_the_cheap_one_the_tests_use(self):
        self.assertEqual((PROD_SCRYPT_N, A.SCRYPT["r"], A.SCRYPT["p"]), (2**14, 8, 1))

    def test_the_hash_is_salted_and_never_holds_the_password(self):
        a, b = A.hash_password(PASSWORD), A.hash_password(PASSWORD)
        self.assertNotEqual(a, b)
        self.assertNotIn(PASSWORD, a)
        self.assertTrue(a.startswith("scrypt$"))

    def test_a_damaged_stored_hash_fails_closed(self):
        for stored in ("", "plain", "scrypt$1$2$3", "md5$a$b$c$d$e", "scrypt$16384$8$1$!!$!!"):
            self.assertFalse(A.verify_password(stored, PASSWORD))

    def test_unicode_passwords_work(self):
        self.assertTrue(A.verify_password(A.hash_password("pässwörd-mit-ümläuten"), "pässwörd-mit-ümläuten"))

    def test_generated_passwords_are_long_and_readable(self):
        pw = A.generate_password()
        self.assertRegex(pw, r"^[a-z2-9]{4}(-[a-z2-9]{4}){3}$")
        self.assertFalse(set("01oOlI") & set(pw))
        self.assertNotEqual(pw, A.generate_password())


class Users(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.users = A.UserStore(Path(self.tmp.name), "demo")

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_verify_and_the_file_holds_no_password(self):
        self.users.add(ALEX, PASSWORD)
        self.assertTrue(self.users.verify(ALEX, PASSWORD))
        self.assertFalse(self.users.verify(ALEX, "wrong password here"))
        self.assertFalse(self.users.verify("nobody", PASSWORD))
        self.assertNotIn(PASSWORD, self.users.path.read_text())
        self.assertEqual(stat.S_IMODE(self.users.path.stat().st_mode), 0o600)

    def test_names_and_passwords_are_checked(self):
        for bad in ("alex", "A", "alex@", "@example.test", "alex@example", "an dy@example.test", "", "../x@example.test", "alex@example.test\n@evil.test",
                    "a" * 70 + "@example.test", "alex@exa mple.test", "alex@@example.test"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self.users.add(bad, PASSWORD)
        with self.assertRaises(ValueError):
            self.users.add(ALEX, "short")
        with self.assertRaises(ValueError):
            self.users.add(ALEX, "x" * 300)
        self.assertEqual(self.users.names(), [])

    def test_a_login_is_an_email_and_is_not_case_sensitive(self):
        self.users.add("  Alex@Example.TEST ", PASSWORD)
        self.assertEqual(self.users.names(), [ALEX])                                  # stored trimmed and lower-cased
        for typed in (ALEX, "ALEX@EXAMPLE.TEST", " alex@example.test "):
            self.assertTrue(self.users.verify(typed, PASSWORD), typed)
        with self.assertRaises(ValueError):
            self.users.add("ALEX@example.test", PASSWORD)                             # the same login, typed another way

    def test_rename_keeps_the_password_ends_old_sessions_and_refuses_a_clash(self):
        self.users.add(ALEX, PASSWORD)
        self.users.add(WILL, "another long password")
        e = self.users.epoch(ALEX)
        with self.assertRaises(ValueError):
            self.users.rename(ALEX, WILL)                                              # already taken
        with self.assertRaises(ValueError):
            self.users.rename("nobody@example.test", "x@example.test")
        with self.assertRaises(ValueError):
            self.users.rename(ALEX, "not-an-email")
        self.users.rename(ALEX, "Alex.New@Example.test")
        self.assertIsNone(self.users.epoch(ALEX))
        self.assertTrue(self.users.verify("alex.new@example.test", PASSWORD))         # same password, new name
        self.assertGreater(self.users.epoch("alex.new@example.test"), e)
        self.assertEqual(self.users.names(), ["alex.new@example.test", WILL])

    def test_an_old_style_login_still_works_until_it_is_renamed(self):
        self.users.add(ALEX, PASSWORD)
        self.users.rename(ALEX, ALEX)                                                  # (a rename onto itself is allowed and just ends sessions)
        data = json.loads(self.users.path.read_text())
        data["users"]["alex"] = data["users"].pop(ALEX)                                # how the first production accounts were made
        self.users.path.write_text(json.dumps(data))
        self.assertTrue(self.users.verify("alex", PASSWORD))
        self.users.rename("alex", ALEX)
        self.assertTrue(self.users.verify(ALEX, PASSWORD))
        self.assertFalse(self.users.verify("alex", PASSWORD))

    def test_adding_twice_is_refused_and_a_new_password_ends_old_sessions(self):
        self.users.add(ALEX, PASSWORD)
        with self.assertRaises(ValueError):
            self.users.add(ALEX, "another password!")
        before = self.users.epoch(ALEX)
        self.users.add(ALEX, "another password!", replace=True)
        self.assertGreater(self.users.epoch(ALEX), before)
        self.assertFalse(self.users.verify(ALEX, PASSWORD))
        self.assertTrue(self.users.verify(ALEX, "another password!"))

    def test_remove_and_logout_all(self):
        self.users.add(ALEX, PASSWORD)
        e = self.users.epoch(ALEX)
        self.users.bump_epoch(ALEX)
        self.assertEqual(self.users.epoch(ALEX), e + 1)
        self.users.remove(ALEX)
        self.assertIsNone(self.users.epoch(ALEX))
        with self.assertRaises(ValueError):
            self.users.remove(ALEX)

    def test_a_missing_or_garbled_file_means_no_users(self):
        self.assertEqual(self.users.names(), [])
        self.users.path.write_text("{not json")
        self.assertEqual(self.users.names(), [])
        self.assertFalse(self.users.verify(ALEX, PASSWORD))

    def test_a_bad_client_name_is_refused(self):
        with self.assertRaises(ValueError):
            A.UserStore(Path(self.tmp.name), "../x")

    def test_the_key_is_made_once_and_kept(self):
        d = Path(self.tmp.name) / "k"
        self.assertIsNone(A.load_key(d))
        key = A.load_key(d, create=True)
        self.assertEqual(len(key), 32)
        self.assertEqual(A.load_key(d), key)
        self.assertEqual(A.load_key(d, create=True), key)
        self.assertEqual(stat.S_IMODE((d / "session.key").stat().st_mode), 0o600)


class Tokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.users = A.UserStore(Path(self.tmp.name), "demo")
        self.users.add(ALEX, PASSWORD)
        self.key = b"k" * 32
        self.now = 1_800_000_000

    def tearDown(self):
        self.tmp.cleanup()

    def token(self, **kw):
        return A.make_token(self.key, ALEX, self.users.epoch(ALEX), now=self.now, **kw)

    def test_a_fresh_token_reads_back(self):
        s = A.read_token(self.key, self.token(), self.users, now=self.now + 10)
        self.assertEqual((s.user, s.epoch), (ALEX, self.users.epoch(ALEX)))
        self.assertTrue(s.csrf)

    def test_a_tampered_or_foreign_token_is_refused(self):
        t = self.token()
        v, body, sig = t.split(".")
        forged_body = A.b64(json.dumps({"u": ALEX, "iat": self.now, "exp": self.now + 10**9, "e": 1, "c": "x"}).encode())
        for bad in (t[:-2] + "xx", f"{v}.{forged_body}.{sig}", "v1.a.b", "garbage", "", "v2." + body + "." + sig, t + "." + sig, None):
            self.assertIsNone(A.read_token(self.key, bad, self.users, now=self.now + 10), str(bad)[:30])
        self.assertIsNone(A.read_token(b"z" * 32, t, self.users, now=self.now + 10))        # signed with another key

    def test_expiry_idle_and_absolute(self):
        t = self.token()
        self.assertIsNotNone(A.read_token(self.key, t, self.users, now=self.now + A.SESSION_IDLE - 5))
        self.assertIsNone(A.read_token(self.key, t, self.users, now=self.now + A.SESSION_IDLE + 5))
        old = A.make_token(self.key, ALEX, self.users.epoch(ALEX), now=self.now + 80 * 86400, issued=self.now)     # renewed, but the login is 80 days old
        self.assertIsNotNone(A.read_token(self.key, old, self.users, now=self.now + 81 * 86400))
        self.assertIsNone(A.read_token(self.key, old, self.users, now=self.now + A.SESSION_MAX + 5))                    # never past 90 days from the login

    def test_a_removed_user_or_a_moved_epoch_ends_the_session(self):
        t = self.token()
        self.users.bump_epoch(ALEX)
        self.assertIsNone(A.read_token(self.key, t, self.users, now=self.now + 5))
        t2 = A.make_token(self.key, ALEX, self.users.epoch(ALEX), now=self.now)
        self.users.remove(ALEX)
        self.assertIsNone(A.read_token(self.key, t2, self.users, now=self.now + 5))

    def test_a_token_from_the_future_is_refused(self):
        self.assertIsNone(A.read_token(self.key, A.make_token(self.key, ALEX, 1, now=self.now + 10_000), self.users, now=self.now))

    def test_csrf_compares_the_session_token(self):
        s = A.read_token(self.key, self.token(), self.users, now=self.now + 1)
        self.assertTrue(A.csrf_ok(s, s.csrf))
        for bad in (None, "", "nope", s.csrf + "x"):
            self.assertFalse(A.csrf_ok(s, bad))
        self.assertFalse(A.csrf_ok(None, s.csrf))

    def test_the_cookie_flags(self):
        plain = A.cookie_header("dc_session", "v", False, 100)
        self.assertIn("HttpOnly", plain)
        self.assertIn("SameSite=Lax", plain)
        self.assertNotIn("Secure", plain)
        secure = A.cookie_header(A.cookie_name(True), "v", True, 100)
        self.assertTrue(secure.startswith("__Host-dc_session=v;"))
        self.assertIn("; Secure", secure)
        self.assertNotIn("Domain", secure)


class Lockout(unittest.TestCase):
    def setUp(self):
        self.t = [1000.0]
        self.th = A.Throttle(clock=lambda: self.t[0])

    def test_five_wrong_passwords_lock_that_name_and_it_unlocks_after_the_window(self):
        for _ in range(5):
            self.assertIsNone(self.th.blocked(ALEX))
            self.th.failed(ALEX)
        self.assertEqual(self.th.blocked(ALEX), "name")
        self.assertIsNone(self.th.blocked(WILL))                              # another name is not affected
        self.t[0] += A.LOCK_WINDOW + 1
        self.assertIsNone(self.th.blocked(ALEX))

    def test_the_same_email_typed_another_way_is_the_same_name(self):
        for variant in ("alex@example.test", "ALEX@example.test", " Alex@Example.test ", "alex@example.test", "ALEX@EXAMPLE.TEST"):
            self.th.failed(variant)
        self.assertEqual(self.th.blocked("alex@EXAMPLE.test"), "name")

    def test_an_unknown_name_is_locked_exactly_like_a_known_one(self):
        for _ in range(5):
            self.th.failed("nobody-here")
        self.assertEqual(self.th.blocked("nobody-here"), "name")                # the lockout does not reveal which names exist

    def test_a_success_clears_the_names_count(self):
        for _ in range(4):
            self.th.failed(ALEX)
        self.th.succeeded(ALEX)
        for _ in range(4):
            self.th.failed(ALEX)
        self.assertIsNone(self.th.blocked(ALEX))

    def test_too_many_wrong_passwords_a_minute_pause_everyone(self):
        for i in range(A.GLOBAL_LIMIT):
            self.th.failed(f"guess{i}")
        self.assertEqual(self.th.blocked(ALEX), "busy")
        self.t[0] += 61
        self.assertIsNone(self.th.blocked(ALEX))


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "auth"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = A.main(["--auth-dir", str(self.dir), "--client", "demo", "--owner-uid", str(os.getuid()), *args])
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
                err.write(str(e.code))
        return code, out.getvalue(), err.getvalue()

    def test_a_generated_password_goes_into_a_private_file_and_is_never_printed(self):
        out_file = Path(self.tmp.name) / "alex.txt"
        code, out, err = self.run_cli("add", ALEX, "--generate", "--out", str(out_file))
        self.assertEqual(code, 0, err)
        password = re.search(r"password: (\S+)", out_file.read_text()).group(1)
        self.assertNotIn(password, out + err)
        self.assertEqual(stat.S_IMODE(out_file.stat().st_mode), 0o600)
        self.assertTrue(A.UserStore(self.dir, "demo").verify(ALEX, password))
        self.assertTrue((self.dir / "session.key").exists())

    def test_generate_without_a_file_is_refused_so_a_password_never_reaches_a_terminal_log(self):
        code, out, err = self.run_cli("add", ALEX, "--generate")
        self.assertNotEqual(code, 0)
        self.assertEqual(A.UserStore(self.dir, "demo").names(), [])

    def test_a_password_from_a_file_and_no_password_from_the_command_line(self):
        f = Path(self.tmp.name) / "pw"
        f.write_text(PASSWORD + "\n")
        self.assertEqual(self.run_cli("add", ALEX, "--password-file", str(f))[0], 0)
        self.assertTrue(A.UserStore(self.dir, "demo").verify(ALEX, PASSWORD))
        self.assertNotIn("--password ", " ".join(sys.argv))                        # there is no such option
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            A.main(["--auth-dir", str(self.dir), "--client", "demo", "add", WILL, "--password", "hunter2hunter2"])     # no such option, and no abbreviation of one
        self.assertEqual(A.UserStore(self.dir, "demo").names(), [ALEX])

    def test_add_refuses_a_name_that_is_not_an_email(self):
        f = Path(self.tmp.name) / "pw"
        f.write_text(PASSWORD)
        code, out, err = self.run_cli("add", "alex", "--password-file", str(f))
        self.assertNotEqual(code, 0)
        self.assertIn("email address", err)
        self.assertEqual(A.UserStore(self.dir, "demo").names(), [])

    def test_rename_from_the_command_line_keeps_the_password(self):
        f = Path(self.tmp.name) / "pw"
        f.write_text(PASSWORD)
        self.run_cli("add", ALEX, "--password-file", str(f))
        code, out, err = self.run_cli("rename", ALEX, WILL)
        self.assertEqual(code, 0, err)
        self.assertTrue(A.UserStore(self.dir, "demo").verify(WILL, PASSWORD))
        self.assertNotEqual(self.run_cli("rename", ALEX, "x@example.test")[0], 0)      # the old name is gone

    def test_passwd_needs_an_existing_user_and_list_and_remove_work(self):
        f = Path(self.tmp.name) / "pw"
        f.write_text(PASSWORD)
        self.assertNotEqual(self.run_cli("passwd", ALEX, "--password-file", str(f))[0], 0)
        self.run_cli("add", ALEX, "--password-file", str(f))
        self.assertIn(ALEX, self.run_cli("list")[1])
        self.assertEqual(self.run_cli("logout-all", ALEX)[0], 0)
        self.assertEqual(self.run_cli("remove", ALEX)[0], 0)
        self.assertIn("(no users)", self.run_cli("list")[1])


class Page(unittest.TestCase):
    """The page behind the login, over real HTTP."""
    SECURE = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D.build(Path(self.tmp.name) / "data")
        D.write_memo(self.root, FULL, "2026-11-28T02:00:00+00:00", {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T02:01:00+00:00"},
                     D.payload(D.lead("Test", "Testerston"), [], "Met Test Testerston today.",
                               [D.reminder("2026-12-02T09:00:00-08:00", "Call Test Testerston", "call him on Wednesday")]), [])
        self.store = R.Store(D.CLIENT, self.root, self.root)
        self.auth_dir = Path(self.tmp.name) / "auth"
        self.users = A.UserStore(self.auth_dir, D.CLIENT)
        self.users.add(ALEX, PASSWORD)
        self.key = A.load_key(self.auth_dir, create=True)
        self.auth = W.AuthConfig(self.users, self.key, secure=self.SECURE, audit_path=self.store.reviews / "auth.log.jsonl")
        self.srv = W.make_server(self.store, "127.0.0.1", 0, self.auth, (PUBLIC,))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def req(self, method, path, body=None, headers=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if cookie:
            h["Cookie"] = cookie
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read().decode("utf-8", "replace")
        c.close()
        return r, data

    def post(self, path, fields, cookie=None, origin=True, **headers):
        h = {"Content-Type": "application/x-www-form-urlencoded", **headers}
        if origin:
            h.setdefault("Origin", f"http://127.0.0.1:{self.port}")
        return self.req("POST", path, urlencode(fields), h, cookie)

    def cookie_name(self):
        return A.cookie_name(self.SECURE)

    def login(self, user=ALEX, password=PASSWORD):
        r, _ = self.post("/login", {"username": user, "password": password})
        return r

    def session_cookie(self):
        r = self.login()
        self.assertEqual(r.status, 303)
        set_cookie = r.getheader("Set-Cookie")
        return set_cookie.split(";")[0]

    def csrf_of(self, cookie):
        _, page = self.req("GET", "/", cookie=cookie)
        return re.search(r'name="_csrf" value="([^"]+)"', page).group(1), page


class Login(Page):
    def test_everything_private_sends_a_visitor_to_the_login_page(self):
        for path in ("/", "/?day=2026-11-27", "/anything"):
            r, body = self.req("GET", path)
            self.assertEqual((r.status, r.getheader("Location")), (303, "/login"), path)
            self.assertNotIn("Lead One", body)
        r, body = self.req("GET", "/login")
        self.assertEqual(r.status, 200)
        self.assertIn('autocomplete="username"', body)
        self.assertIn('autocomplete="current-password"', body)
        self.assertNotIn("Lead One", body)
        self.assertNotIn(ALEX, body)                                            # the login page never names a user

    def test_posts_without_a_session_do_nothing(self):
        for path in ("/mark", "/accept", "/send", "/logout"):
            r, _ = self.post(path, {"day": "2026-11-27", "row_id": f"{FULL}:note:0"})
            self.assertEqual((r.status, r.getheader("Location")), (303, "/login"), path)
        self.assertFalse(self.store.outbox.exists())
        self.assertFalse(self.store.mark_path(FULL).exists())

    def test_the_right_password_gives_a_cookie_with_the_right_flags_and_opens_the_page(self):
        r = self.login()
        self.assertEqual((r.status, r.getheader("Location")), (303, "/"))
        c = r.getheader("Set-Cookie")
        self.assertTrue(c.startswith(self.cookie_name() + "="))
        self.assertIn("HttpOnly", c)
        self.assertIn("SameSite=Lax", c)
        self.assertEqual("Secure" in c, self.SECURE)
        self.assertNotIn(PASSWORD, c)
        r, body = self.req("GET", "/", cookie=c.split(";")[0])
        self.assertEqual(r.status, 200)
        self.assertIn("Test Testerston", body)
        self.assertIn(f"Signed in as {ALEX}", body)
        self.assertIn("Log out", body)

    def test_a_wrong_password_and_an_unknown_user_look_the_same_and_set_no_cookie(self):
        a = self.post("/login", {"username": ALEX, "password": "not the password"})
        b = self.post("/login", {"username": "nobody", "password": "not the password"})
        for r, body in (a, b):
            self.assertEqual(r.status, 401)
            self.assertIsNone(r.getheader("Set-Cookie"))
            self.assertIn("do not match", body)
        self.assertEqual(a[1], b[1])

    def test_five_wrong_tries_lock_the_name_even_against_the_right_password(self):
        for _ in range(5):
            self.assertEqual(self.post("/login", {"username": ALEX, "password": "wrong password!!"})[0].status, 401)
        r, body = self.post("/login", {"username": ALEX, "password": PASSWORD})
        self.assertEqual(r.status, 429)
        self.assertIsNone(r.getheader("Set-Cookie"))
        self.assertIn("Too many wrong tries", body)

    def test_the_sign_in_log_has_names_and_results_but_no_password(self):
        self.post("/login", {"username": ALEX, "password": "wrong password!!"})
        self.login()
        text = (self.store.reviews / "auth.log.jsonl").read_text()
        self.assertEqual([json.loads(x)["event"] for x in text.splitlines()], ["login_fail", "login_ok"])
        self.assertNotIn("wrong password", text)
        self.assertNotIn(PASSWORD, text)

    def test_a_tampered_or_expired_cookie_is_a_visitor(self):
        cookie = self.session_cookie()
        for bad in (cookie[:-3] + "xxx", self.cookie_name() + "=garbage", ""):
            r, _ = self.req("GET", "/", cookie=bad or None)
            self.assertEqual((r.status, r.getheader("Location")), (303, "/login"), bad[:30])
        old = A.make_token(self.key, ALEX, self.users.epoch(ALEX), now=time.time() - A.SESSION_IDLE - 100)
        r, _ = self.req("GET", "/", cookie=f"{self.cookie_name()}={old}")
        self.assertEqual(r.status, 303)

    def test_logout_all_ends_the_session_everywhere(self):
        cookie = self.session_cookie()
        self.assertEqual(self.req("GET", "/", cookie=cookie)[0].status, 200)
        self.users.bump_epoch(ALEX)
        self.assertEqual(self.req("GET", "/", cookie=cookie)[0].status, 303)

    def test_logging_out_clears_the_cookie(self):
        cookie = self.session_cookie()
        token, _ = self.csrf_of(cookie)
        r, _ = self.post("/logout", {"_csrf": token}, cookie=cookie)
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))

    def test_an_old_cookie_is_renewed_but_a_new_one_is_not_re_sent_every_time(self):
        cookie = self.session_cookie()
        r, _ = self.req("GET", "/", cookie=cookie)
        self.assertIsNone(r.getheader("Set-Cookie"))                              # fresh: nothing to renew
        old = A.make_token(self.key, ALEX, self.users.epoch(ALEX), now=time.time() - 5 * 86400)
        r, _ = self.req("GET", "/", cookie=f"{self.cookie_name()}={old}")
        self.assertEqual(r.status, 200)
        self.assertIn(self.cookie_name() + "=", r.getheader("Set-Cookie"))          # in use for days: slid forward

    def test_the_form_asks_for_an_email_and_a_mixed_case_email_signs_in(self):
        r, body = self.req("GET", "/login")
        self.assertIn('<label class="field">Email<input', body)
        self.assertIn('inputmode="email"', body)
        r, _ = self.post("/login", {"username": "  ALEX@Example.TEST ", "password": PASSWORD})
        self.assertEqual((r.status, r.getheader("Location")), (303, "/"))
        r, body = self.post("/login", {"username": "nobody@example.test", "password": "not the password"})
        self.assertIn("That email and password do not match.", body)

    def test_renaming_a_login_ends_its_sessions_and_the_new_name_signs_in_with_the_same_password(self):
        cookie = self.session_cookie()
        self.assertEqual(self.req("GET", "/", cookie=cookie)[0].status, 200)
        self.users.rename(ALEX, "alex.new@example.test")
        self.assertEqual(self.req("GET", "/", cookie=cookie)[0].status, 303)
        r, _ = self.post("/login", {"username": "alex.new@example.test", "password": PASSWORD})
        self.assertEqual(r.status, 303)

    def test_there_is_no_open_redirect(self):
        r, _ = self.post("/login", {"username": ALEX, "password": PASSWORD, "next": "https://evil.example/"})
        self.assertEqual(r.getheader("Location"), "/")


class Csrf(Page):
    def test_every_post_form_carries_the_token_and_the_get_form_does_not(self):
        cookie = self.session_cookie()
        token, page = self.csrf_of(cookie)
        posts = re.findall(r'<form\b[^>]*method="post"[^>]*>', page)
        self.assertGreater(len(posts), 5)
        for form_tag in posts:
            tail = page.split(form_tag, 1)[1]
            self.assertTrue(tail.startswith(f'<input type="hidden" name="_csrf" value="{token}">'), form_tag)
        self.assertNotIn("_csrf", re.search(r'<form class="datef"[^>]*>.*?</form>', page, re.S).group(0))

    def test_a_post_without_or_with_a_wrong_token_is_refused_and_does_nothing(self):
        cookie = self.session_cookie()
        rid = f"{FULL}:note:0"
        fp = W.fingerprint(self.store.find_row(rid)[1])
        for fields in ({"action": "remove", "row_id": rid, "fp": fp}, {"action": "remove", "row_id": rid, "fp": fp, "_csrf": "nope"}):
            r, _ = self.post("/mark", fields, cookie=cookie)
            self.assertEqual(r.status, 403)
        self.assertFalse(self.store.mark_path(FULL).exists())

    def test_send_needs_the_token_too(self):
        cookie = self.session_cookie()
        for r in self.store.load_memo(FULL).rows:
            self.store.add_mark(r.id, "accept")
        self.assertEqual(self.post("/send", {"day": "2026-11-27"}, cookie=cookie)[0].status, 403)
        self.assertFalse(self.store.outbox.exists())
        token, _ = self.csrf_of(cookie)
        r, _ = self.post("/send", {"day": "2026-11-27", "_csrf": token}, cookie=cookie)
        self.assertEqual(r.status, 303)
        self.assertTrue((self.store.outbox / f"{FULL}.json").exists())

    def test_a_token_from_another_session_does_not_work(self):
        cookie = self.session_cookie()
        other = A.make_token(self.key, ALEX, self.users.epoch(ALEX))
        other_token = A.read_token(self.key, other, self.users).csrf
        rid = f"{FULL}:note:0"
        r, _ = self.post("/mark", {"action": "remove", "row_id": rid, "fp": W.fingerprint(self.store.find_row(rid)[1]), "_csrf": other_token}, cookie=cookie)
        self.assertEqual(r.status, 403)

    def test_marks_record_who_made_them(self):
        cookie = self.session_cookie()
        token, _ = self.csrf_of(cookie)
        rid = f"{FULL}:note:0"
        r, _ = self.post("/mark", {"action": "remove", "row_id": rid, "fp": W.fingerprint(self.store.find_row(rid)[1]), "_csrf": token}, cookie=cookie)
        self.assertEqual(r.status, 303)
        self.assertEqual(self.store.read_marks(FULL)[rid]["by"], ALEX)

    def test_cross_site_requests_are_still_refused_with_a_valid_session(self):
        cookie = self.session_cookie()
        token, _ = self.csrf_of(cookie)
        for hdr in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            r, _ = self.post("/send", {"_csrf": token}, cookie=cookie, **hdr)
            self.assertEqual(r.status, 403, hdr)
        self.assertFalse(self.store.outbox.exists())


class HostsAndAssets(Page):
    def test_the_public_name_is_accepted_and_any_other_is_refused(self):
        self.assertEqual(self.req("GET", "/login", headers={"Host": PUBLIC})[0].status, 200)
        self.assertEqual(self.req("GET", "/login", headers={"Host": f"{PUBLIC}:8443"})[0].status, 200)
        for bad in ("evil.example", f"{PUBLIC}.evil.example", "other.ts.net", "0.0.0.0"):
            self.assertEqual(self.req("GET", "/login", headers={"Host": bad})[0].status, 421, bad)

    def test_a_post_from_the_public_name_is_accepted_and_one_from_a_stranger_is_not(self):
        r, _ = self.post("/login", {"username": ALEX, "password": PASSWORD}, Origin=f"https://{PUBLIC}", Host=PUBLIC)
        self.assertEqual(r.status, 303)
        r, _ = self.post("/login", {"username": ALEX, "password": PASSWORD}, Origin="https://evil.example", Host=PUBLIC)
        self.assertEqual(r.status, 403)

    def test_health_manifest_and_icons_are_public_and_hold_nothing_private(self):
        self.assertEqual(self.req("GET", "/healthz")[1], "ok")
        r, body = self.req("GET", "/manifest.webmanifest")
        self.assertEqual(r.status, 200)
        manifest = json.loads(body)
        self.assertEqual((manifest["name"], manifest["display"]), ("DeClankify", "standalone"))
        for icon in ("/icon-180.png", "/icon-192.png", "/icon-512.png"):
            c = http.client.HTTPConnection("127.0.0.1", self.port)
            c.request("GET", icon)
            r = c.getresponse()
            self.assertEqual((r.status, r.read()[:4]), (200, b"\x89PNG"), icon)

    def test_the_login_and_the_page_have_the_home_screen_tags_and_a_csp_that_allows_them(self):
        r, body = self.req("GET", "/login")
        for tag in ('rel="manifest"', 'rel="apple-touch-icon"', 'name="apple-mobile-web-app-title" content="DeClankify"', 'name="robots" content="noindex,nofollow"'):
            self.assertIn(tag, body)
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("manifest-src 'self'", csp)
        self.assertIn("img-src 'self'", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("<script", body)

    def test_the_page_content_is_fenced_off_from_cloudflares_email_obfuscation(self):
        """Behind Cloudflare, every email on a page is rewritten to "[email protected]" (needing a script our CSP blocks) unless wrapped like this.
        That would hide a lead's email from the client reviewing it, and the signed-in address from everyone."""
        cookie = self.session_cookie()
        for body in (self.req("GET", "/login")[1], self.req("GET", "/", cookie=cookie)[1]):
            self.assertEqual(body.count("<!--email_off-->"), 1)
            self.assertEqual(body.count("<!--/email_off-->"), 1)
            self.assertLess(body.index("<!--email_off-->"), body.index("<h1>"))
            self.assertLess(body.rindex("<!--/email_off-->"), body.index("</main>"))
        page = self.req("GET", "/", cookie=cookie)[1]
        self.assertIn(f"Signed in as {ALEX}", page)                                  # the address itself, literally, inside the fence

    def test_static_paths_cannot_be_walked(self):
        for path in ("/static/../auth.py", "/icon-180.png/../../auth.py", "/..%2fauth.py", "/auth.py", "/session.key"):
            r, body = self.req("GET", path)
            self.assertIn(r.status, (303, 404), path)
            self.assertNotIn("scrypt", body)


class SecureCookies(Login):
    """The whole login again with Secure cookies: the __Host- name, the Secure flag, and HSTS."""
    SECURE = True

    def test_hsts_is_sent_and_the_cookie_cannot_travel_over_plain_http(self):
        r, _ = self.req("GET", "/login")
        self.assertIn("max-age=", r.getheader("Strict-Transport-Security"))
        c = self.login().getheader("Set-Cookie")
        self.assertTrue(c.startswith("__Host-dc_session="))
        self.assertIn("Secure", c)
        self.assertIn("Path=/", c)


class Binding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D.build(Path(self.tmp.name) / "data")
        self.store = R.Store(D.CLIENT, self.root, self.root)
        users = A.UserStore(Path(self.tmp.name) / "auth", D.CLIENT)
        users.add(ALEX, PASSWORD)
        self.auth = W.AuthConfig(users, A.load_key(Path(self.tmp.name) / "auth", create=True))

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_wider_address_needs_both_the_opt_in_and_a_login(self):
        with self.assertRaises(SystemExit):
            W.make_server(self.store, "0.0.0.0", 0)                                       # no login, no opt-in
        with self.assertRaises(SystemExit):
            W.make_server(self.store, "0.0.0.0", 0, None, (), True)                       # opt-in but no login
        with self.assertRaises(SystemExit):
            W.make_server(self.store, "0.0.0.0", 0, self.auth, (), False)                 # a login but no opt-in
        srv = W.make_server(self.store, "0.0.0.0", 0, self.auth, (), True)
        srv.server_close()

    def test_main_refuses_to_start_a_login_that_has_no_key(self):
        with self.assertRaises(SystemExit) as cm:
            W.main(["--client", D.CLIENT, "--data-dir", str(self.root), "--home-dir", str(self.root), "--auth-dir", str(Path(self.tmp.name) / "empty"), "--port", "0"])
        self.assertIn("login is not set up", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
