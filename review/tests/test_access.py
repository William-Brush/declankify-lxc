"""Sign-in through Cloudflare Access (access.py) and the page behind it. Offline, made-up keys and addresses, standard library only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_access.py" -v

Every token here is signed by a throwaway key made for the tests (access_testkey.py), under a made-up team and AUD tag.
"""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import access as AC  # noqa: E402
import access_testkey as K  # noqa: E402
import auth as A  # noqa: E402
import review as R  # noqa: E402
import test_auth as TA  # noqa: E402
import web as W  # noqa: E402

TEAM = "testteam.cloudflareaccess.com"
AUD = "a" * 8 + "0123456789abcdef" * 3
KID = "test-kid-1"
NOW = 1_800_000_000
ANDY, WILL, STRANGER = TA.ANDY, TA.WILL, "stranger@example.test"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign_rs256(signed: bytes, n=K.N, d=K.D) -> bytes:
    k = (n.bit_length() + 7) // 8
    t = AC.DIGEST_INFO_SHA256 + hashlib.sha256(signed).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def token(claims=None, header=None, now=NOW, drop=(), sign=True, sig=None, raw_claims=None):
    h = {"alg": "RS256", "kid": KID, "typ": "JWT", **(header or {})}
    c = {"aud": [AUD], "email": ANDY, "exp": now + 3600, "iat": now - 10, "nbf": now - 10, "iss": f"https://{TEAM}", "type": "app", **(claims or {})}
    for k in drop:
        c.pop(k, None)
    hp = b64(json.dumps(h).encode())
    cp = b64(raw_claims if raw_claims is not None else json.dumps(c).encode())
    signed = f"{hp}.{cp}".encode()
    return f"{hp}.{cp}.{b64(sig if sig is not None else sign_rs256(signed)) if sign else ''}"


def jwks(extra=()):
    return json.dumps({"keys": [{"kid": KID, "kty": "RSA", "alg": "RS256", "use": "sig", "e": b64(K.E.to_bytes(3, "big")),
                                 "n": b64(K.N.to_bytes(256, "big"))}, *extra]}).encode()


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def verifier(clock=None, emails=(ANDY, WILL), fetch=None):
    clock = clock or Clock()
    keys = AC.KeySet(TEAM, fetch=fetch or (lambda: jwks()), clock=clock)
    return AC.Verifier(TEAM, AUD, emails, keys=keys, clock=clock)


class Rsa(unittest.TestCase):
    MSG = b"header.payload"

    def test_a_good_signature_checks_out(self):
        self.assertTrue(AC.rs256_ok(K.N, K.E, self.MSG, sign_rs256(self.MSG)))

    @unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
    def test_it_agrees_with_openssl_which_is_not_our_own_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            key, msg = Path(tmp, "k.pem"), Path(tmp, "m")
            key.write_text(K.PEM)
            msg.write_bytes(self.MSG)
            sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key), str(msg)], capture_output=True, check=True).stdout
        self.assertTrue(AC.rs256_ok(K.N, K.E, self.MSG, sig))
        self.assertEqual(sig, sign_rs256(self.MSG))             # and our signer in these tests makes the same bytes openssl does
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG + b"x", sig))

    def test_anything_else_is_refused(self):
        good = sign_rs256(self.MSG)
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG + b"!", good))                      # a different message
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, good[:-1] + bytes([good[-1] ^ 1])))   # one bit off
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, good[1:]))                         # short
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, b"\x00" + good))                   # long
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, b""))
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, K.N.to_bytes(256, "big")))                  # not below the modulus
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, (K.N + int.from_bytes(good, "big") % 1000).to_bytes(256, "big")))
        self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, b"\xff" * 256))

    def test_a_signature_by_another_key_is_refused(self):
        other_n = K.N + 2                                                  # a different (not even valid) modulus
        self.assertFalse(AC.rs256_ok(other_n, K.E, self.MSG, sign_rs256(self.MSG)))

    def test_padding_that_is_almost_right_is_refused(self):
        """Bleichenbacher-style forgeries rely on a checker that stops reading early; this one compares the whole block."""
        k = 256
        t = AC.DIGEST_INFO_SHA256 + hashlib.sha256(self.MSG).digest()
        for em in (b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t[:-1] + b"\x00",                         # wrong digest
                   b"\x00\x01" + b"\xff" * (k - len(t) - 4) + b"\x00\x00" + t,                                  # extra zero before the digest
                   b"\x00\x02" + b"\xff" * (k - len(t) - 3) + b"\x00" + t,                                      # block type 2
                   b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x01" + t,                                      # separator is not zero
                   b"\x00\x01" + b"\xff" * (k - len(t) - 8) + b"\x00" + t + b"\x00" * 5):                       # trailing garbage
            self.assertEqual(len(em), k)
            sig = pow(int.from_bytes(em, "big"), K.D, K.N).to_bytes(k, "big")
            self.assertFalse(AC.rs256_ok(K.N, K.E, self.MSG, sig))


class Keys(unittest.TestCase):
    def test_parse_keeps_rsa_signing_keys_and_skips_the_rest(self):
        extra = [{"kid": "ec", "kty": "EC", "crv": "P-256", "x": "AA", "y": "AA"},
                 {"kid": "small", "kty": "RSA", "alg": "RS256", "use": "sig", "e": "AQAB", "n": b64((2**1023 + 1).to_bytes(128, "big"))},
                 {"kid": "enc", "kty": "RSA", "alg": "RS256", "use": "enc", "e": "AQAB", "n": b64(K.N.to_bytes(256, "big"))},
                 {"kid": "hs", "kty": "RSA", "alg": "HS256", "use": "sig", "e": "AQAB", "n": b64(K.N.to_bytes(256, "big"))},
                 {"kid": "oddexp", "kty": "RSA", "alg": "RS256", "use": "sig", "e": "AQ", "n": b64(K.N.to_bytes(256, "big"))},
                 {"kty": "RSA", "n": "x"}]
        self.assertEqual(AC.parse_keys(jwks(extra)), {KID: (K.N, K.E)})

    def test_a_document_with_no_usable_key_is_an_error(self):
        for raw in (b'{"keys": []}', b"{}", b"not json", b'{"keys": [{"kid": "x", "kty": "EC"}]}'):
            with self.assertRaises(ValueError):
                AC.parse_keys(raw)

    def test_the_real_certs_document_shape_parses(self):
        """The shape Cloudflare serves (fetched 2026-11-28): keys[] of RSA/RS256/sig with kid, e and n, plus public_cert(s) we ignore."""
        raw = json.dumps({"keys": [{"kid": "343672be7790c7c1baf734cc8d455f2297cc608ab612a123c94a230a42a95a5d", "kty": "RSA", "alg": "RS256", "use": "sig",
                                    "e": "AQAB", "n": b64(K.N.to_bytes(256, "big"))}],
                          "public_cert": {"kid": "x", "cert": "-----BEGIN CERTIFICATE-----"}, "public_certs": []}).encode()
        self.assertEqual(list(AC.parse_keys(raw)), ["343672be7790c7c1baf734cc8d455f2297cc608ab612a123c94a230a42a95a5d"])

    def test_keys_are_fetched_once_and_kept(self):
        calls, clock = [], Clock()
        ks = AC.KeySet(TEAM, fetch=lambda: calls.append(1) or jwks(), clock=clock)
        for _ in range(5):
            self.assertEqual(ks.get(KID), (K.N, K.E))
        self.assertEqual(len(calls), 1)

    def test_an_unknown_key_id_refetches_but_not_more_than_once_a_minute(self):
        calls, clock = [], Clock()
        ks = AC.KeySet(TEAM, fetch=lambda: calls.append(1) or jwks(), clock=clock)
        ks.get(KID)
        self.assertIsNone(ks.get("rotated"))
        self.assertEqual(len(calls), 1)                         # inside the minute: no second fetch
        clock.t += AC.REFETCH_GAP + 1
        self.assertIsNone(ks.get("rotated"))
        self.assertEqual(len(calls), 2)
        for _ in range(50):
            ks.get("junk")
        self.assertEqual(len(calls), 2)                         # guessing key ids cannot make us hammer Cloudflare

    def test_old_keys_are_fetched_again_and_a_failed_fetch_keeps_the_ones_we_have(self):
        state, clock = {"fail": False, "n": 0}, Clock()

        def fetch():
            state["n"] += 1
            if state["fail"]:
                raise OSError("no network")
            return jwks()

        ks = AC.KeySet(TEAM, fetch=fetch, clock=clock)
        ks.get(KID)
        clock.t += AC.KEYS_TTL + 1
        ks.get(KID)
        self.assertEqual(state["n"], 2)
        state["fail"] = True
        clock.t += AC.KEYS_TTL + 1
        self.assertEqual(ks.get(KID), (K.N, K.E))               # network down: the old key still works
        self.assertEqual(state["n"], 3)

    def test_with_no_network_and_no_keys_every_token_is_refused(self):
        v = verifier(fetch=lambda: (_ for _ in ()).throw(OSError("down")))
        self.assertEqual(v.check(token()), (None, "unknown-key"))


class Names(unittest.TestCase):
    def test_team_forms(self):
        for given in ("willit", "WillIt", "willit.cloudflareaccess.com", "https://willit.cloudflareaccess.com/"):
            self.assertEqual(AC.normalize_team(given), "willit.cloudflareaccess.com")
        for bad in ("", "evil.example.com", "willit.cloudflareaccess.com.evil.com", "a b", "x/../y", "-bad", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                AC.normalize_team(bad)

    def test_the_verifier_refuses_a_half_set_up_configuration(self):
        for kwargs in ({"aud": ""}, {"aud": "short"}, {"aud": AUD + "!"}, {"emails": ()}, {"emails": ("not-an-email",)}, {"team": "evil.example.com"}):
            args = {"team": TEAM, "aud": AUD, "emails": (ANDY,), **kwargs}
            with self.assertRaises(ValueError, msg=str(kwargs)):
                AC.Verifier(args["team"], args["aud"], args["emails"])


class Tokens(unittest.TestCase):
    def setUp(self):
        self.v = verifier()

    def refused(self, tok, why):
        who, reason = self.v.check(tok)
        self.assertIsNone(who, str(tok)[:40])
        self.assertEqual(reason, why)

    def test_a_good_token_names_the_person(self):
        who, why = self.v.check(token())
        self.assertEqual((who.email, who.expires, why), (ANDY, NOW + 3600, None))

    def test_email_case_is_ignored_and_the_audience_may_be_a_list_or_a_string(self):
        self.assertEqual(self.v.check(token({"email": ANDY.upper()}))[0].email, ANDY)
        self.assertEqual(self.v.check(token({"aud": AUD}))[0].email, ANDY)
        self.assertEqual(self.v.check(token({"aud": ["other", AUD]}))[0].email, ANDY)

    def test_nothing_or_junk(self):
        self.refused(None, "missing")
        self.refused("", "missing")
        self.refused("   ", "missing")
        for junk in ("abc", "a.b", "a.b.c.d", "...", "###.###.###", "x" * (AC.MAX_TOKEN + 1)):
            self.refused(junk, "malformed")

    def test_an_unsigned_token_and_other_algorithms_are_refused(self):
        self.refused(token(header={"alg": "none"}, sign=False), "algorithm")
        self.refused(token(header={"alg": "none"}), "algorithm")
        self.refused(token(header={"alg": "HS256"}), "algorithm")
        self.refused(token(header={"alg": "rs256"}), "algorithm")
        self.refused(token(header={"alg": "RS512"}), "algorithm")
        self.refused(token(header={"alg": None}), "algorithm")
        self.refused(token(drop=()).rsplit(".", 1)[0] + ".", "malformed")                       # no signature at all

    def test_the_classic_key_confusion_attack_fails(self):
        """HS256 signed with the PUBLIC key as the secret: accepted by naive checkers that trust the header's alg."""
        hp = b64(json.dumps({"alg": "HS256", "kid": KID}).encode())
        cp = b64(json.dumps({"aud": [AUD], "email": ANDY, "exp": NOW + 3600, "iss": f"https://{TEAM}"}).encode())
        mac = hmac.new(K.N.to_bytes(256, "big"), f"{hp}.{cp}".encode(), hashlib.sha256).digest()
        self.refused(f"{hp}.{cp}.{b64(mac)}", "algorithm")

    def test_a_token_signed_by_someone_else_is_refused(self):
        self.refused(token(sig=b"\x01" * 256), "signature")
        self.refused(token(sig=b"\x00" * 256), "signature")
        self.refused(token(sig=b"short"), "signature")
        self.refused(token(sign=False), "malformed")

    def test_changing_anything_after_signing_breaks_it(self):
        hp, cp, sp = token().split(".")
        changed = json.loads(base64.urlsafe_b64decode(cp + "=" * (-len(cp) % 4)))
        changed["email"] = WILL
        self.refused(f"{hp}.{b64(json.dumps(changed).encode())}.{sp}", "signature")
        self.refused(f"{b64(json.dumps({'alg': 'RS256', 'kid': KID, 'x': 1}).encode())}.{cp}.{sp}", "signature")

    def test_the_signature_text_must_be_exact_base64url(self):
        hp, cp, sp = token().split(".")
        for bad in (sp + "=", sp + "!", sp[:10] + "*" + sp[10:], sp[:10] + " " + sp[10:], sp[:10] + "\n" + sp[10:]):
            who, _ = self.v.check(f"{hp}.{cp}.{bad}")
            self.assertIsNone(who, bad[-5:])
        self.assertIsNotNone(self.v.check(f"  {hp}.{cp}.{sp}\n")[0])        # white space around the whole header value is not part of the token

    def test_an_unknown_key_id(self):
        self.refused(token(header={"kid": "someone-elses"}), "unknown-key")
        self.refused(token(header={"kid": None}), "unknown-key")
        self.refused(token(header={"kid": ""}), "unknown-key")
        self.refused(token(header={"kid": ["a"]}), "unknown-key")
        hp = b64(json.dumps({"alg": "RS256"}).encode())
        self.refused(f"{hp}.{token().split('.')[1]}.AAAA", "unknown-key")

    def test_wrong_issuer_or_audience(self):
        self.refused(token({"iss": "https://evil.cloudflareaccess.com"}), "issuer")
        self.refused(token({"iss": f"https://{TEAM}/"}), "issuer")
        self.refused(token(drop=("iss",)), "issuer")
        self.refused(token({"aud": ["b" * 40]}), "audience")
        self.refused(token({"aud": "b" * 40}), "audience")
        self.refused(token({"aud": []}), "audience")
        self.refused(token({"aud": None}), "audience")
        self.refused(token(drop=("aud",)), "audience")

    def test_time_limits_with_a_minute_of_slack(self):
        self.refused(token({"exp": NOW - AC.SKEW - 1}), "expired")
        self.assertIsNotNone(self.v.check(token({"exp": NOW - AC.SKEW + 1}))[0])
        self.refused(token({"nbf": NOW + AC.SKEW + 5}), "not-yet-valid")
        self.refused(token({"iat": NOW + AC.SKEW + 5}), "not-yet-valid")
        self.assertIsNotNone(self.v.check(token({"nbf": NOW + AC.SKEW - 5, "iat": NOW + AC.SKEW - 5}))[0])
        self.refused(token(drop=("exp",)), "malformed")
        for bad in ("soon", True, [1], {"a": 1}):
            self.refused(token({"exp": bad}), "malformed")
        c = Clock(NOW + 7200)                                               # and it expires as time passes
        v2 = verifier(clock=c)
        self.assertEqual(v2.check(token())[1], "expired")

    def test_only_listed_people_in(self):
        self.refused(token({"email": STRANGER}), "email-not-allowed")
        self.refused(token({"email": ANDY + ".evil.example"}), "email-not-allowed")
        self.refused(token({"email": " " + STRANGER}), "email-not-allowed")
        self.assertIsNotNone(self.v.check(token({"email": WILL}))[0])

    def test_a_token_with_no_person_in_it_is_refused(self):
        self.refused(token(drop=("email",), claims={"common_name": "a-service"}), "no-email")        # an Access service token
        for bad in ("", None, 5, ["a@b.test"], {"x": 1}):
            self.refused(token({"email": bad}), "no-email")

    def test_a_token_that_is_not_json_or_not_an_object(self):
        self.refused(token(raw_claims=b"not json"), "malformed")
        self.refused(token(raw_claims=b"[1,2]"), "malformed")
        self.refused(token(raw_claims=b'"x"'), "malformed")


class Audit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "auth.log.jsonl"
        self.clock = Clock()
        self.v = verifier(self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def lines(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_a_sign_in_is_logged_once_per_token_not_once_per_request(self):
        tok = token()
        for _ in range(5):
            AC.session_for(self.v, tok, b"k" * 32, self.log)
        self.assertEqual([(x["event"], x["user"]) for x in self.lines()], [("access_login", ANDY)])
        AC.session_for(self.v, token({"exp": NOW + 7200}), b"k" * 32, self.log)           # a new Access session
        self.assertEqual(len(self.lines()), 2)

    def test_refusals_are_logged_with_the_reason_rate_limited_and_without_the_token(self):
        bad = token({"aud": ["b" * 40]})
        for _ in range(20):
            AC.session_for(self.v, bad, b"k" * 32, self.log)
        self.assertEqual([(x["event"], x.get("why")) for x in self.lines()], [("access_refused", "audience")])
        AC.session_for(self.v, token(sig=b"\x01" * 256), b"k" * 32, self.log)             # a different reason is its own line
        self.clock.t += 61
        AC.session_for(self.v, bad, b"k" * 32, self.log)                                  # and the same one again after a minute
        self.assertEqual([x["why"] for x in self.lines()], ["audience", "signature", "audience"])
        text = self.log.read_text()
        for secret in (bad.split(".")[1], bad.split(".")[2], "eyJ"):
            self.assertNotIn(secret, text)

    def test_a_request_with_no_token_is_not_news(self):
        AC.session_for(self.v, None, b"k" * 32, self.log)
        AC.session_for(self.v, "", b"k" * 32, self.log)
        self.assertEqual(self.lines(), [])

    def test_the_session_it_makes(self):
        s = AC.session_for(self.v, token(), b"k" * 32, self.log)
        self.assertEqual((s.user, s.via, s.epoch, s.expires), (ANDY, "access", 0, NOW + 3600))
        self.assertEqual(s.csrf, AC.csrf_token(b"k" * 32, ANDY, NOW + 3600))
        self.assertNotEqual(s.csrf, AC.csrf_token(b"k" * 32, WILL, NOW + 3600))
        self.assertNotEqual(s.csrf, AC.csrf_token(b"k" * 32, ANDY, NOW + 3601))
        self.assertNotEqual(s.csrf, AC.csrf_token(b"j" * 32, ANDY, NOW + 3600))


# ---------------------------------------------------------------------------------------------------------------
# the page, over real HTTP. The page's clock is the real one, so these tokens are made around the real time.

REAL = int(time.time())


class AccessPage(TA.Page):
    def setUp(self):
        super().setUp()
        clock = Clock(REAL)
        keys = AC.KeySet(TEAM, fetch=lambda: jwks(), clock=clock)
        self.auth.access = AC.Verifier(TEAM, AUD, (ANDY, WILL), keys=keys, clock=clock)

    def tok(self, **kw):
        return token(now=REAL, **kw)

    def hdr(self, **kw):
        return {AC.HEADER: self.tok(**kw)}

    def get(self, path="/", **kw):
        return self.req("GET", path, headers=self.hdr(**kw))

    def csrf_for(self, **kw):
        _, page = self.get(**kw)
        return re.search(r'name="_csrf" value="([^"]+)"', page).group(1)


class Signed(AccessPage):
    def test_a_good_token_goes_straight_to_the_queue_with_no_login_and_no_cookie(self):
        r, body = self.get()
        self.assertEqual(r.status, 200)
        self.assertIn("Waiting to send", body)
        self.assertIn(f"Signed in as {ANDY}", body)
        self.assertIsNone(r.getheader("Set-Cookie"))                          # nothing of ours to keep: Cloudflare holds the session
        self.assertEqual(self.req("GET", "/login", headers=self.hdr())[0].status, 303)

    def test_the_log_out_link_goes_to_cloudflare_and_there_is_no_password_form(self):
        _, body = self.get()
        self.assertIn(f'<a class="btn-link" href="{AC.LOGOUT_PATH}">Log out</a>', body)
        self.assertNotIn('action="/logout"', body)

    def test_no_token_means_the_login_page_as_before(self):
        r, _ = self.req("GET", "/")
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))

    def test_a_bare_email_header_proves_nothing(self):
        for h in ({"Cf-Access-Authenticated-User-Email": ANDY}, {"Cf-Access-Authenticated-User-Email": ANDY, "X-Forwarded-User": ANDY},
                  {"Cf-Access-Jwt-Assertion": ""}, {"Cookie": f"CF_Authorization={self.tok()}"}):
            r, body = self.req("GET", "/", headers=h)
            self.assertEqual((r.status, r.getheader("Location")), (303, "/login"), h)
            self.assertNotIn("Waiting to send", body)

    def test_bad_tokens_get_the_login_page_and_never_the_queue(self):
        cases = {"wrong audience": self.hdr(claims={"aud": ["c" * 40]}), "expired": self.hdr(claims={"exp": REAL - 600}),
                 "not on the list": self.hdr(claims={"email": STRANGER}), "wrong issuer": self.hdr(claims={"iss": "https://x.cloudflareaccess.com"}),
                 "unsigned": self.hdr(header={"alg": "none"}, sign=False), "forged signature": self.hdr(sig=b"\x07" * 256),
                 "garbage": {AC.HEADER: "not.a.token"}, "unknown key": self.hdr(header={"kid": "other"})}
        for label, h in cases.items():
            r, body = self.req("GET", "/", headers=h)
            self.assertEqual((r.status, r.getheader("Location")), (303, "/login"), label)
            self.assertNotIn("Test Testerston", body, label)

    def test_a_good_token_for_the_wrong_host_is_still_refused(self):
        self.assertEqual(self.req("GET", "/", headers={**self.hdr(), "Host": "evil.example"})[0].status, 421)

    def test_the_password_login_still_works_beside_it(self):
        cookie = self.session_cookie()
        r, body = self.req("GET", "/", cookie=cookie)
        self.assertEqual(r.status, 200)
        self.assertIn(f"Signed in as {ANDY}", body)
        self.assertIn('action="/logout"', body)

    def test_a_good_token_beats_a_stale_cookie_and_a_bad_token_does_not_hide_a_good_cookie(self):
        cookie = self.session_cookie()
        r, body = self.req("GET", "/", headers=self.hdr(claims={"email": WILL}), cookie=cookie)
        self.assertIn(f"Signed in as {WILL}", body)
        r, body = self.req("GET", "/", headers=self.hdr(claims={"email": STRANGER}), cookie=cookie)
        self.assertIn(f"Signed in as {ANDY}", body)                           # the cookie was good, the token was not: the cookie decides

    def test_the_manifest_link_sends_the_access_cookie(self):
        """Browsers fetch a manifest WITHOUT cookies unless told otherwise, and behind Access that fetch would be redirected to a sign-in."""
        _, body = self.get()
        self.assertIn('<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">', body)

    def test_the_public_files_stay_public(self):
        for path in ("/healthz", "/manifest.webmanifest", "/icon-180.png"):
            self.assertEqual(self.req("GET", path)[0].status, 200, path)


class Forms(AccessPage):
    def rid(self):
        return f"{TA.FULL}:note:0"

    def mark(self, csrf, extra=None, **kw):
        fp = W.fingerprint(self.store.find_row(self.rid())[1])
        return self.post("/mark", {"action": "remove", "row_id": self.rid(), "fp": fp, **({"_csrf": csrf} if csrf is not None else {}), **(extra or {})}, **self.hdr(**kw))

    def test_every_post_form_carries_the_token(self):
        _, page = self.get()
        token_ = self.csrf_for()
        posts = re.findall(r'<form\b[^>]*method="post"[^>]*>', page)
        self.assertGreater(len(posts), 5)
        for tag in posts:
            self.assertTrue(page.split(tag, 1)[1].startswith(f'<input type="hidden" name="_csrf" value="{token_}">'), tag)

    def test_a_mark_is_recorded_under_the_email(self):
        r, _ = self.mark(self.csrf_for())
        self.assertEqual(r.status, 303)
        self.assertEqual(self.store.read_marks(TA.FULL)[self.rid()]["by"], ANDY)

    def test_a_mark_made_by_the_other_person_is_recorded_under_theirs(self):
        csrf = self.csrf_for(claims={"email": WILL})
        r, _ = self.mark(csrf, claims={"email": WILL})
        self.assertEqual(r.status, 303)
        self.assertEqual(self.store.read_marks(TA.FULL)[self.rid()]["by"], WILL)

    def test_a_post_without_or_with_a_wrong_form_token_does_nothing(self):
        mine = self.csrf_for()
        for bad in (None, "", "nope", mine[:-1] + ("a" if mine[-1] != "a" else "b"), self.csrf_for(claims={"email": WILL})):
            self.assertEqual(self.mark(bad)[0].status, 403, bad)
        self.assertFalse(self.store.mark_path(TA.FULL).exists())

    def test_the_token_of_an_older_access_session_does_not_work_on_a_newer_one(self):
        old = self.csrf_for(claims={"exp": REAL + 1000})
        self.assertEqual(self.mark(old, claims={"exp": REAL + 2000})[0].status, 403)

    def test_a_token_made_for_a_password_session_does_not_work_here(self):
        cookie = self.session_cookie()
        theirs, _ = self.csrf_of(cookie)
        self.assertEqual(self.mark(theirs)[0].status, 403)

    def test_a_post_with_no_or_a_bad_access_token_is_not_accepted(self):
        csrf = self.csrf_for()
        fp = W.fingerprint(self.store.find_row(self.rid())[1])
        fields = {"action": "remove", "row_id": self.rid(), "fp": fp, "_csrf": csrf}
        r, _ = self.post("/mark", fields)
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))
        r, _ = self.post("/mark", fields, **{AC.HEADER: self.tok(claims={"email": STRANGER})})
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))
        self.assertFalse(self.store.mark_path(TA.FULL).exists())

    def test_cross_site_posts_are_refused_even_with_a_good_token_and_form_token(self):
        csrf = self.csrf_for()
        for extra in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            r, _ = self.post("/send", {"_csrf": csrf}, **self.hdr(), **extra)
            self.assertEqual(r.status, 403, extra)
        self.assertFalse(self.store.outbox.exists())

    def test_send_works_and_is_recorded_under_the_email(self):
        for row in self.store.load_memo(TA.FULL).rows:
            self.store.add_mark(row.id, "accept")
        r, _ = self.post("/send", {"day": "2026-11-27", "_csrf": self.csrf_for()}, **self.hdr())
        self.assertEqual(r.status, 303)
        self.assertEqual(json.loads((self.store.outbox / f"{TA.FULL}.json").read_text())["by"], ANDY)

    def test_logging_out_goes_to_cloudflare_and_leaves_no_cookie(self):
        r, _ = self.post("/logout", {"_csrf": self.csrf_for()}, **self.hdr())
        self.assertEqual((r.status, r.getheader("Location")), (303, AC.LOGOUT_PATH))
        self.assertIsNone(r.getheader("Set-Cookie"))
        self.assertEqual(self.post("/logout", {}, **self.hdr())[0].status, 403)         # and it needs the form token like any post

    def test_the_audit_log_names_the_person_once_and_the_refusals_by_reason(self):
        for _ in range(3):
            self.get()
        self.req("GET", "/", headers=self.hdr(claims={"aud": ["d" * 40]}))
        self.req("GET", "/", headers=self.hdr(claims={"email": STRANGER}))
        log = [json.loads(x) for x in (self.store.reviews / "auth.log.jsonl").read_text().splitlines()]
        self.assertEqual([(x["event"], x["user"], x.get("why")) for x in log],
                         [("access_login", ANDY, None), ("access_refused", "", "audience"), ("access_refused", "", "email-not-allowed")])


class StartUp(unittest.TestCase):
    def run_main(self, *args, env=None):
        with tempfile.TemporaryDirectory() as tmp:
            data = TA.D.build(Path(tmp) / "data")
            auth_dir = Path(tmp) / "auth"
            A.load_key(auth_dir, create=True)
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                try:
                    W.main(["--client", TA.D.CLIENT, "--data-dir", str(data), "--home-dir", str(data), "--auth-dir", str(auth_dir), "--port", "0", *args])
                except SystemExit as exc:
                    return str(exc.code)
            return None

    def test_a_half_set_up_access_stops_the_page_from_starting(self):
        for args in (["--access-team", "testteam"],
                     ["--access-team", "testteam", "--access-aud", AUD],
                     ["--access-team", "testteam", "--access-email", ANDY],
                     ["--access-team", "testteam", "--access-aud", "short", "--access-email", ANDY],
                     ["--access-team", "evil.example.com", "--access-aud", AUD, "--access-email", ANDY],
                     ["--access-team", "testteam", "--access-aud", AUD, "--access-email", "not-an-email"]):
            msg = self.run_main(*args)
            self.assertIn("Cloudflare Access is half set up", msg or "", args)


if __name__ == "__main__":
    unittest.main()
