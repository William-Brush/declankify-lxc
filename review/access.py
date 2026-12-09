"""Cloudflare Access sign-in for the review page: who the browser signed in as, read from the signed token Cloudflare adds. Standard library only.

Why it exists (decision D10, 2026-11-28): Cloudflare Access already asks each allowed person to sign in before a request reaches the
page, so asking again with a password is a second sign-in for nothing. But the page also listens on the local network (the reverse
proxy reaches it there), and anything on that network can talk to it without going through Cloudflare. So the page does not take Cloudflare's word
by a header anyone could type: it checks the SIGNED token Cloudflare puts in `Cf-Access-Jwt-Assertion` on every request it forwards.

What a request must show to be signed in this way (every one of these, else it falls back to the page's own login):
  - a token with three parts, signed RS256 by a key listed at https://<team>.cloudflareaccess.com/cdn-cgi/access/certs (looked up by
    the token's `kid`; any other algorithm, including "none" and HS256, is refused);
  - `iss` equal to https://<team>.cloudflareaccess.com, and this application's AUD tag among `aud` (so a token Cloudflare issued for
    some other application of the same account is no good here);
  - not expired (`exp`), not from the future (`nbf`, `iat`), a minute of clock slack either way;
  - an `email` claim that is one of the addresses this page was configured to let in (a second lock behind the Access policy).
The person is then that email: marks and Sends are recorded under it, and there is no second password.

NOT done: the Cf-Access-Authenticated-User-Email header is never read (it is a plain header, anyone on the LAN can send it); a token
is not checked against Cloudflare's revocation (a signed-out or removed person's token still works until it expires, 24 hours by default
unless the Access session length was changed: shorten that in Cloudflare, or remove the person from the allow-list here and restart).

The RSA check is written out here because the image has no packages to install: PKCS#1 v1.5 with SHA-256, done by building the whole
expected block and comparing it in constant time (no parsing of the signature's padding, which is where such checks go wrong).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auth as A  # noqa: E402

HEADER = "Cf-Access-Jwt-Assertion"
LOGOUT_PATH = "/cdn-cgi/access/logout"        # Cloudflare answers this itself, on the same host name: ends the Access session
MAX_TOKEN = 8192
SKEW = 60                                    # seconds of clock difference tolerated
KEYS_TTL = 3600                              # keys are fetched again after an hour ...
REFETCH_GAP = 60                             # ... or when a token names a key we do not have, but never more than once a minute
MIN_MODULUS_BITS = 2048
# DER prefix of a SHA-256 DigestInfo (RFC 8017 section 9.2 note 1)
DIGEST_INFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
TEAM_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\.cloudflareaccess\.com")
AUD_RE = re.compile(r"[A-Za-z0-9]{16,128}")
PART_RE = re.compile(r"[A-Za-z0-9_-]+")


def normalize_team(team: str) -> str:
    """'myteam' or 'myteam.cloudflareaccess.com' (or the https:// form) -> 'myteam.cloudflareaccess.com'. Anything else is refused."""
    t = str(team or "").strip().lower()
    t = t.removeprefix("https://").rstrip("/")
    if t and "." not in t:
        t += ".cloudflareaccess.com"
    if not TEAM_RE.fullmatch(t):
        raise ValueError(f"not a Cloudflare Access team domain: {team!r} (expected something like 'myteam' or 'myteam.cloudflareaccess.com')")
    return t


def b64d(part: str) -> bytes:
    """Strict base64url without padding, as a token uses it (A.unb64 is lenient about stray characters; a signature must not be)."""
    if not PART_RE.fullmatch(part):
        raise ValueError("bad base64url")
    return base64.b64decode(part + "=" * (-len(part) % 4), altchars=b"-_", validate=True)


# ---------------------------------------------------------------------------------------------------------------
# RS256

def rs256_ok(n: int, e: int, signed: bytes, sig: bytes) -> bool:
    """True only if `sig` is a PKCS#1 v1.5 signature over SHA-256(`signed`) made with the private key that matches (n, e)."""
    k = (n.bit_length() + 7) // 8
    t = DIGEST_INFO_SHA256 + hashlib.sha256(signed).digest()
    if len(sig) != k or k < len(t) + 11:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def parse_keys(raw: bytes) -> dict[str, tuple[int, int]]:
    """{kid: (n, e)} from the certs document. Keys that are not RSA signing keys of at least 2048 bits are skipped; none left is an error."""
    doc = json.loads(raw)
    out: dict[str, tuple[int, int]] = {}
    for k in doc.get("keys", []):
        try:
            if k.get("kty") != "RSA" or k.get("alg", "RS256") != "RS256" or k.get("use", "sig") != "sig":
                continue
            kid, n, e = str(k["kid"]), int.from_bytes(b64d(k["n"]), "big"), int.from_bytes(b64d(k["e"]), "big")
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        if n.bit_length() >= MIN_MODULUS_BITS and n % 2 == 1 and e % 2 == 1 and 3 <= e < 2**32:
            out[kid] = (n, e)
    if not out:
        raise ValueError("no usable RSA signing key in the certs document")
    return out


class KeySet:
    """Cloudflare's signing keys, fetched on first use, kept in memory, and fetched again when old or when a token names a key we lack.
    A failed fetch keeps what we have (the keys last weeks); with nothing in hand every token is simply refused."""

    def __init__(self, team: str, fetch=None, clock=time.time):
        self.url = f"https://{team}/cdn-cgi/access/certs"
        self.fetch = fetch or self._http
        self.clock = clock
        self.lock = threading.Lock()
        self.keys: dict[str, tuple[int, int]] = {}
        self.loaded = 0.0
        self.tried = -REFETCH_GAP

    def _http(self) -> bytes:
        req = urllib.request.Request(self.url, headers={"User-Agent": "declankify-review"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.read(262144)

    def get(self, kid: str) -> tuple[int, int] | None:
        with self.lock:
            now = self.clock()
            if (kid not in self.keys or now - self.loaded > KEYS_TTL) and now - self.tried >= REFETCH_GAP:
                self.tried = now
                try:
                    self.keys = parse_keys(self.fetch())
                    self.loaded = now
                except Exception:               # no network, bad document: keep the old keys
                    pass
            return self.keys.get(kid)


# ---------------------------------------------------------------------------------------------------------------
# the token

@dataclass(frozen=True)
class Identity:
    email: str
    issued: int
    expires: int


class Verifier:
    def __init__(self, team: str, aud: str, emails, keys: KeySet | None = None, clock=time.time):
        self.team = normalize_team(team)
        self.aud = str(aud or "").strip()
        if not AUD_RE.fullmatch(self.aud):
            raise ValueError("the Access application's AUD tag is missing or malformed (Zero Trust > Access > Applications > the app > Overview)")
        self.emails = frozenset(A.normalize_user(e) for e in emails if A.normalize_user(e))
        bad = [e for e in self.emails if not A.is_email(e)]
        if bad or not self.emails:
            raise ValueError("the allowed Access emails must be one or more email addresses" + (f" (not: {', '.join(bad)})" if bad else ""))
        self.issuer = f"https://{self.team}"
        self.clock = clock
        self.keys = keys or KeySet(self.team, clock=clock)
        self.lock = threading.Lock()
        self.seen: set[tuple[str, int]] = set()          # (email, exp) already written to the audit log
        self.refused_at: dict[str, float] = {}

    def check(self, token: str | None) -> tuple[Identity | None, str | None]:
        """(who, None) for a good token, else (None, a short reason: never any part of the token)."""
        token = (token or "").strip()
        if not token:
            return None, "missing"
        if len(token) > MAX_TOKEN:
            return None, "malformed"
        parts = token.split(".")
        if len(parts) != 3:
            return None, "malformed"
        try:
            header, claims = json.loads(b64d(parts[0])), json.loads(b64d(parts[1]))
        except (ValueError, TypeError):
            return None, "malformed"
        if not isinstance(header, dict) or not isinstance(claims, dict):
            return None, "malformed"
        if header.get("alg") != "RS256":                  # "none", HS256 and the rest: decided before anything else is looked at
            return None, "algorithm"
        try:
            sig = b64d(parts[2])
        except ValueError:
            return None, "malformed"
        kid = header.get("kid")
        key = self.keys.get(kid) if isinstance(kid, str) and kid else None
        if key is None:
            return None, "unknown-key"
        if not rs256_ok(key[0], key[1], f"{parts[0]}.{parts[1]}".encode("ascii"), sig):
            return None, "signature"
        if claims.get("iss") != self.issuer:
            return None, "issuer"
        aud = claims.get("aud")
        if self.aud not in (aud if isinstance(aud, list) else [aud]):
            return None, "audience"
        now = self.clock()
        exp, nbf, iat = claims.get("exp"), claims.get("nbf"), claims.get("iat")
        numbers = [x for x in (exp, nbf, iat) if x is not None]
        if exp is None or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in numbers):
            return None, "malformed"
        if now > exp + SKEW:
            return None, "expired"
        if (nbf is not None and now + SKEW < nbf) or (iat is not None and now + SKEW < iat):
            return None, "not-yet-valid"
        email = A.normalize_user(claims.get("email")) if isinstance(claims.get("email"), str) else ""
        if not email:
            return None, "no-email"                       # a service token, not a person
        if email not in self.emails:
            return None, "email-not-allowed"
        return Identity(email, int(iat if iat is not None else now), int(exp)), None

    def note(self, audit_path, identity: Identity | None, why: str | None) -> None:
        """Audit log: a person's first request with each token, and (at most one a minute per reason) a refused token. No token text."""
        now = self.clock()
        with self.lock:
            if identity:
                key = (identity.email, identity.expires)
                if key in self.seen:
                    return
                if len(self.seen) > 512:
                    self.seen.clear()
                self.seen.add(key)
                event = "access_login"
            else:
                if why == "missing" or now - self.refused_at.get(why or "", -60) < 60:
                    return
                self.refused_at[why or ""] = now
                event = "access_refused"
        A.audit(audit_path, event, identity.email if identity else None, **({} if identity else {"why": why}))


def csrf_token(key: bytes, email: str, expires: int) -> str:
    """The form token of an Access sign-in: derived from the page's secret key, so it can be recomputed on every request (nothing is stored)
    and nobody without that key can make one. It changes with each new Access session."""
    return A.b64(hmac.new(key, f"access-csrf\0{email}\0{expires}".encode(), hashlib.sha256).digest())[:32]


def session_for(verifier: Verifier, header_value: str | None, key: bytes, audit_path=None) -> A.Session | None:
    """The page session a request's Access token proves, or None (then the page's own login applies)."""
    ident, why = verifier.check(header_value)
    verifier.note(audit_path, ident, why)
    if ident is None:
        return None
    return A.Session(ident.email, ident.issued, ident.expires, 0, csrf_token(key, ident.email, ident.expires), via="access")
