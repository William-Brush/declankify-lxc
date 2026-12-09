#!/usr/bin/env python3
"""Login for the review page: users, passwords, signed session cookies, CSRF tokens, a lockout. Standard library only.

Why it exists: the page's Send button writes to production Lofty, and the page has to be reachable without an SSH tunnel, so
"anyone who can reach it" is no longer a safe rule (decision D10, 2026-11-28).

With Cloudflare Access in front (access.py), people sign in there and never see this login: a request carrying Cloudflare's signed
token is signed in as the token's email. This password login is then only what a request WITHOUT a valid token gets (someone on the
home network going round Cloudflare): keep an account here only for whoever should be able to do that.

  A login is an EMAIL ADDRESS (Will, 2026-11-28: the same address the client uses for Cloudflare Access, if that is in front).

  python3 -I auth.py --auth-dir /opt/declankify/review-auth --client example-realty add alex@example.com            (asks for a password)
  python3 -I auth.py --auth-dir ... --client example-realty add alex@example.com --generate --out /root/alex.txt    (random password into a 0600 file; prints none)
  python3 -I auth.py ... passwd EMAIL | remove EMAIL | list | logout-all EMAIL | rename OLD NEW   (rename keeps the password, ends old sessions)

What it does and does not do (read before trusting it):
  - Passwords are stored as scrypt hashes with a per-user salt (n=2**14, r=8, p=1), compared in constant time; an unknown user costs
    the same work as a wrong password. Minimum 12 characters. A password is never written to a log, an argument list or a response.
  - A session is a signed cookie (HMAC-SHA256 with a random key in `session.key`): user, issued-at, expiry, a per-user epoch and a CSRF
    token. It is HttpOnly, SameSite=Lax, and Secure (named `__Host-...`) when the page is served over HTTPS. 30 days idle, 90 days
    from the login at most. `logout-all` / a password change bump the user's epoch and end every session of that user.
    Log out clears the cookie on that device only (the token is stateless); it does not revoke a stolen copy: use `logout-all`.
  - Every POST carries the session's CSRF token (and the page's Origin / Fetch-Metadata checks stay on).
  - Lockout: 5 wrong passwords for a name within 15 minutes locks that name for 15 minutes, and more than 30 wrong passwords a
    minute in total pauses all logins for the rest of that minute. NOT per IP: what a Tailscale Funnel hop puts in X-Forwarded-For is
    not known (spike S1b). The lockout lets someone who knows the name stop the client signing in for 15 minutes at a time; it cannot let
    them in. State is in memory: restarting the service clears it.
  - NOT done: a second factor (TOTP or a passkey), per-device sessions, password reset by email. Passwords are changed on the server.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# A login is an email address, lower-cased. Always used with fullmatch: "$" would let a trailing newline through.
EMAIL_RE = re.compile(r"[a-z0-9._%+'-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}")
MAX_NAME = 254
MIN_PASSWORD = 12
MAX_PASSWORD = 256
SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}
SESSION_IDLE = 30 * 86400          # a session lasts this long after its last use
SESSION_MAX = 90 * 86400           # and never longer than this after the login
RENEW_AFTER = 86400                # the cookie is re-issued (sliding expiry) at most once a day
LOCK_AFTER = 5                     # wrong passwords for one name ...
LOCK_WINDOW = 15 * 60              # ... within this many seconds lock that name for this long
GLOBAL_LIMIT = 30                  # wrong passwords per minute, all names together
COOKIE = "dc_session"
COOKIE_SECURE = "__Host-dc_session"
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # no 0 O 1 l i: a generated password can be read out and typed on a phone


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ---------------------------------------------------------------------------------------------------------------
# passwords

def normalize_user(name) -> str:
    """The form a login is stored and compared in: trimmed and lower-cased (email addresses are not case sensitive in practice)."""
    return str(name or "").strip().lower()[:MAX_NAME]


def is_email(name: str) -> bool:
    return len(name) <= MAX_NAME and bool(EMAIL_RE.fullmatch(name))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${b64(salt)}${b64(dk)}"


def verify_password(stored: str, password: str) -> bool:
    try:
        kind, n, r, p, salt, want = stored.split("$")
        if kind != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode("utf-8"), salt=unb64(salt), n=int(n), r=int(r), p=int(p), dklen=len(unb64(want)))
        return hmac.compare_digest(dk, unb64(want))
    except (ValueError, TypeError):
        return False


_DUMMY = hash_password("not-a-real-password")      # an unknown user still pays for one scrypt, so timing does not name the users


def generate_password() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(16))
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))      # 16 characters from 31 symbols: about 79 bits


def check_password_rules(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"a password needs at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise ValueError(f"a password can be at most {MAX_PASSWORD} characters")


# ---------------------------------------------------------------------------------------------------------------
# users and the signing key (files in the auth directory; the page only reads them)

class UserStore:
    def __init__(self, auth_dir: Path, client: str):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", client):
            raise ValueError("bad client name")
        self.dir, self.client = Path(auth_dir), client
        self.path = self.dir / f"{client}.users.json"

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("users"), dict) else {"users": {}}
        except (OSError, ValueError):
            return {"users": {}}

    def _write(self, data: dict, owner_uid: int | None = None) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        if owner_uid is not None and os.getuid() == 0:
            os.chown(tmp, owner_uid, -1)
        os.replace(tmp, self.path)

    def names(self) -> list[str]:
        return sorted(self._read()["users"])

    def add(self, name: str, password: str, owner_uid: int | None = None, replace: bool = False) -> None:
        name = normalize_user(name)
        if not is_email(name):
            raise ValueError("a login is an email address, like alex@example.com")
        check_password_rules(password)
        data = self._read()
        existing = data["users"].get(name)
        if existing and not replace:
            raise ValueError(f"{name} already exists (use passwd to change the password)")
        data["users"][name] = {"hash": hash_password(password), "epoch": int((existing or {}).get("epoch", 0)) + 1,   # a new password ends old sessions
                               "changed": int(time.time())}
        self._write(data, owner_uid)

    def rename(self, old: str, new: str, owner_uid: int | None = None) -> None:
        """Move a login to another name (an email address), keeping its password. Ends the old name's sessions."""
        old, new = normalize_user(old), normalize_user(new)
        if not is_email(new):
            raise ValueError("a login is an email address, like alex@example.com")
        data = self._read()
        if old not in data["users"]:
            raise ValueError(f"no such user: {old}")
        if new in data["users"] and new != old:
            raise ValueError(f"{new} already exists")
        rec = data["users"].pop(old)
        rec["epoch"] = int(rec.get("epoch", 0)) + 1
        data["users"][new] = rec
        self._write(data, owner_uid)

    def remove(self, name: str, owner_uid: int | None = None) -> None:
        name = normalize_user(name)
        data = self._read()
        if name not in data["users"]:
            raise ValueError(f"no such user: {name}")
        del data["users"][name]
        self._write(data, owner_uid)

    def bump_epoch(self, name: str, owner_uid: int | None = None) -> None:
        name = normalize_user(name)
        data = self._read()
        if name not in data["users"]:
            raise ValueError(f"no such user: {name}")
        data["users"][name]["epoch"] = int(data["users"][name].get("epoch", 0)) + 1
        self._write(data, owner_uid)

    def verify(self, name: str, password: str) -> bool:
        """True only for a known user with the right password. Always does one scrypt, known user or not."""
        rec = self._read()["users"].get(normalize_user(name))
        ok = verify_password(rec["hash"] if rec else _DUMMY, password if isinstance(password, str) else "")
        return bool(rec) and ok

    def epoch(self, name: str) -> int | None:
        rec = self._read()["users"].get(normalize_user(name))
        return int(rec.get("epoch", 0)) if rec else None


def load_key(auth_dir: Path, create: bool = False, owner_uid: int | None = None) -> bytes | None:
    """The cookie-signing key. The page only reads it (None: login is not set up, so the page refuses to serve anything private).
    `add` creates it the first time."""
    path = Path(auth_dir) / "session.key"
    try:
        key = path.read_bytes()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    if not create:
        return None
    Path(auth_dir).mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    if owner_uid is not None and os.getuid() == 0:
        os.chown(path, owner_uid, -1)
    return key


# ---------------------------------------------------------------------------------------------------------------
# sessions

@dataclass
class Session:
    user: str
    issued: int
    expires: int
    epoch: int
    csrf: str
    via: str = "password"          # "access": signed in through Cloudflare Access (access.py), not by a password and cookie of ours


def _sign(key: bytes, body: str) -> str:
    return b64(hmac.new(key, body.encode(), hashlib.sha256).digest())


def make_token(key: bytes, user: str, epoch: int, now: float | None = None, issued: int | None = None, csrf: str | None = None) -> str:
    now = int(now if now is not None else time.time())
    iat = int(issued if issued is not None else now)
    payload = {"u": user, "iat": iat, "exp": min(now + SESSION_IDLE, iat + SESSION_MAX), "e": int(epoch), "c": csrf or secrets.token_urlsafe(24)}
    body = b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"v1.{body}.{_sign(key, 'v1.' + body)}"


def read_token(key: bytes, token: str, users: UserStore, now: float | None = None) -> Session | None:
    """The session a cookie proves, or None: bad shape, bad signature, expired, too old, user gone, or the user's epoch moved on."""
    now = int(now if now is not None else time.time())
    try:
        version, body, sig = str(token).split(".")
        if version != "v1" or not hmac.compare_digest(sig, _sign(key, f"v1.{body}")):
            return None
        p = json.loads(unb64(body))
        s = Session(str(p["u"]), int(p["iat"]), int(p["exp"]), int(p["e"]), str(p["c"]))
    except (ValueError, KeyError, TypeError):
        return None
    if now >= s.expires or now >= s.issued + SESSION_MAX or s.issued > now + 300:
        return None
    if users.epoch(s.user) != s.epoch:
        return None
    return s


def cookie_header(name: str, value: str, secure: bool, max_age: int) -> str:
    return f"{name}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}" + ("; Secure" if secure else "")


def cookie_name(secure: bool) -> str:
    return COOKIE_SECURE if secure else COOKIE


def csrf_ok(session: Session | None, supplied: str | None) -> bool:
    return bool(session and supplied and hmac.compare_digest(session.csrf, supplied))


# ---------------------------------------------------------------------------------------------------------------
# lockout

class Throttle:
    """Wrong passwords per name and in total. In memory, thread-safe. A known name and an unknown name behave the same."""

    def __init__(self, clock=time.time):
        self.clock, self.lock = clock, threading.Lock()
        self.by_name: dict[str, list[float]] = {}
        self.recent: list[float] = []

    def _prune(self, now: float) -> None:
        self.recent = [t for t in self.recent if now - t < 60]
        for k in list(self.by_name):
            self.by_name[k] = [t for t in self.by_name[k] if now - t < LOCK_WINDOW]
            if not self.by_name[k]:
                del self.by_name[k]

    def blocked(self, name: str) -> str | None:
        """None if a try may go ahead, else why not: 'name' (this name is locked) or 'busy' (too many wrong passwords just now)."""
        name = normalize_user(name)
        with self.lock:
            now = self.clock()
            self._prune(now)
            if len(self.by_name.get(name, [])) >= LOCK_AFTER:
                return "name"
            if len(self.recent) >= GLOBAL_LIMIT:
                return "busy"
            return None

    def failed(self, name: str) -> None:
        with self.lock:
            now = self.clock()
            self.by_name.setdefault(normalize_user(name), []).append(now)
            self.recent.append(now)

    def succeeded(self, name: str) -> None:
        with self.lock:
            self.by_name.pop(normalize_user(name), None)


def audit(path: Path | None, event: str, user: str | None = None, **extra) -> None:
    """One JSON line per sign-in event: never a password, never a cookie. The name is what was typed (an email address), cut to 254 characters."""
    if not path:
        return
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event,
                                "user": (user or "")[:MAX_NAME], **extra}) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------------------------
# the command line (run on the server, as root: it writes the users file)

def read_password(a) -> str:
    if a.generate:
        return generate_password()
    if a.password_file:
        return Path(a.password_file).read_text(encoding="utf-8").strip("\r\n")
    if not sys.stdin.isatty():
        raise SystemExit("no terminal: use --generate --out FILE, or --password-file FILE (a password is never taken from the command line)")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Again: "):
        raise SystemExit("the two passwords differ")
    return first


def main(argv=None) -> int:
    # allow_abbrev=False: otherwise `--password hunter2` would be read as `--password-file hunter2` and echo the secret in an error.
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    ap.add_argument("--auth-dir", default=os.environ.get("REVIEW_AUTH_DIR", "/opt/declankify/review-auth"))
    ap.add_argument("--client", required=True)
    ap.add_argument("--owner-uid", type=int, default=int(os.environ.get("REVIEW_UID", "10003")),
                    help="the uid the review container runs as (it only reads these files)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for cmd in ("add", "passwd"):
        s = sub.add_parser(cmd, allow_abbrev=False)
        s.add_argument("name")
        s.add_argument("--generate", action="store_true", help="make a random password instead of asking")
        s.add_argument("--out", help="with --generate: write the password to this file (mode 0600) and print nothing secret")
        s.add_argument("--password-file", help="read the password from this file")
    for cmd in ("remove", "logout-all"):
        sub.add_parser(cmd).add_argument("name")
    rn = sub.add_parser("rename", help="move a login to another email address, keeping its password")
    rn.add_argument("old")
    rn.add_argument("new")
    sub.add_parser("list")
    a = ap.parse_args(argv)
    try:
        users = UserStore(Path(a.auth_dir), a.client)
        if a.cmd == "list":
            print("\n".join(users.names()) or "(no users)")
            return 0
        if a.cmd == "rename":
            users.rename(a.old, a.new, a.owner_uid)
            print(f"renamed {normalize_user(a.old)} to {normalize_user(a.new)}: same password, old sessions ended")
            return 0
        if a.cmd == "remove":
            users.remove(a.name, a.owner_uid)
            print(f"removed {a.name}: their sessions stop working at once")
            return 0
        if a.cmd == "logout-all":
            users.bump_epoch(a.name, a.owner_uid)
            print(f"every session of {a.name} is ended")
            return 0
        if a.generate and not a.out:
            raise SystemExit("--generate needs --out FILE: a password is not printed (it would land in a terminal log)")
        if a.cmd == "passwd" and normalize_user(a.name) not in users.names():
            raise ValueError(f"no such user: {a.name} (use add)")
        if a.cmd == "add" and not is_email(normalize_user(a.name)):
            raise ValueError("a login is an email address, like alex@example.com")
        password = read_password(a)
        load_key(Path(a.auth_dir), create=True, owner_uid=a.owner_uid)
        users.add(a.name, password, a.owner_uid, replace=(a.cmd == "passwd"))
        if a.generate:
            fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(f"user: {normalize_user(a.name)}\npassword: {password}\n")
            print(f"{'changed' if a.cmd == 'passwd' else 'added'} {normalize_user(a.name)}; the password is in {a.out} (mode 0600). Read it there, then delete the file.")
        else:
            print(f"{'changed' if a.cmd == 'passwd' else 'added'} {normalize_user(a.name)}")
        return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
