"""DeClankify intake: receives voice memos (audio + transcript) per client bucket.

Contract: projects/DeClankify/03_spec/client-storage-lxc.md section 5.

On disk (files are the truth; nothing else holds state):
    <DATA_DIR>/<bucket>/<kind>/<memo_id>/audio.m4a       byte-identical to the upload
    <DATA_DIR>/<bucket>/<kind>/<memo_id>/transcript.txt  stored untouched
    <DATA_DIR>/<bucket>/<kind>/<memo_id>/meta.json       status, hashes, sizes, timestamps
    <DATA_DIR>/.staging/                                 temp work; outside every bucket dir,
                                                         so per-client agent mounts never see it
  <kind> is "memos" (short actionable notes, Quick Memo) or "meetings" (long recordings that log a
  conversation, Upload Meeting). The URL picks the folder: /v1/buckets/<bucket>/<kind>/<memo_id>.

Decisions (documented here so they are not implicit):
- Only the kinds in KINDS exist. Any other kind => 404, checked after auth, so an unknown bucket or
  a wrong key still gets the uniform 401. Each kind has its own ids: the same memo_id under memos
  and meetings is two separate items. meta.json records the kind.
- memo_id is made by the client and names the memo folder. Accepted: UUID (lowercased), ULID
  (uppercased), or a plain id of 8-64 chars [A-Za-z0-9_-] starting with a letter or digit
  (e.g. RR-20261125-0930-482913; case kept). Anything else => 400.
- Optional multipart text field "title" (a human label such as the Voice Memos name) is stored in
  meta.json only: control characters dropped, 200 chars max, never used in a path, never logged.
  It is not part of the duplicate check.
- Idempotency key is the sha256 of the audio bytes. The transcript sha256 is stored too.
  Re-PUT of an existing memo_id: same audio AND transcript sha => 200, nothing rewritten;
  any difference => 409.
- X-Content-SHA256, if sent, is the hex sha256 of the AUDIO bytes. Mismatch => 400, nothing kept.
- Initial status: "transcribed" when a non-empty transcript arrives (spec section 5 allows this),
  otherwise "received".
- PATCH status: forward only along received -> transcribed -> cleaned -> dispatched. Skipping
  forward is allowed. PATCH to the current status is a no-op 200 (safe retries). Backward => 409.
- Unknown bucket and wrong key both give the same 401, so bucket names do not leak.
- Two token scopes per bucket, each configured as sha256 hashes only ("bucket:hex,bucket2:hex"):
    UPLOAD_TOKEN_HASHES  the phone's token: may PUT a memo and nothing else.
    ADMIN_TOKEN_HASHES   server-side token: may list, read, download audio and PATCH status; cannot PUT.
  A token used in the wrong scope gets the same 401 as a wrong key (the scope does not leak).
  The same hash in both scopes, or a non-empty legacy BUCKET_TOKEN_HASHES, stops startup.
  An empty value is allowed: the service starts, /healthz works, every authed call is 401.
- Rate limits are in-process: run exactly ONE worker process.
- Nothing here logs tokens, transcripts or audio.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("intake")

STATUSES = ("received", "transcribed", "cleaned", "dispatched")
KINDS = ("memos", "meetings")  # folder names under a bucket; also the URL segment
BUCKET_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{25}$")  # Crockford base32, 26 chars
# A plain client-made id such as RR-20261125-0930-482913. It names a folder, so the character set is
# deliberately small: no dot, slash, space or non-ASCII, and it cannot start with "-" or "_".
SIMPLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
TITLE_MAX = 200
CHUNK = 1024 * 1024
DIR_MODE = 0o755   # agent containers (another uid) need read + traverse
FILE_MODE = 0o644


# ----------------------------------------------------------------------------- settings
@dataclass
class Settings:
    data_dir: Path
    upload_hashes: dict[str, str] = field(default_factory=dict)   # PUT only (phone)
    admin_hashes: dict[str, str] = field(default_factory=dict)    # list/get/audio/PATCH (server side)
    max_upload_bytes: int = 100 * 1024 * 1024
    max_transcript_bytes: int = 2 * 1024 * 1024
    rate_per_minute: int = 60
    auth_fail_per_minute: int = 30

    def __post_init__(self) -> None:
        shared = set(self.upload_hashes.values()) & set(self.admin_hashes.values())
        if shared:
            raise ValueError("the same token hash is configured as both an upload and an admin token")

    @classmethod
    def from_env(cls) -> "Settings":
        if os.environ.get("BUCKET_TOKEN_HASHES", "").strip():
            # An old single-token config must not be silently ignored: that could drop auth unnoticed.
            raise ValueError("BUCKET_TOKEN_HASHES is no longer used: move its entries to "
                             "UPLOAD_TOKEN_HASHES (phone tokens) or ADMIN_TOKEN_HASHES")
        return cls(
            data_dir=Path(os.environ.get("DATA_DIR", "/data")),
            upload_hashes=parse_token_hashes(os.environ.get("UPLOAD_TOKEN_HASHES", ""), "UPLOAD_TOKEN_HASHES"),
            admin_hashes=parse_token_hashes(os.environ.get("ADMIN_TOKEN_HASHES", ""), "ADMIN_TOKEN_HASHES"),
            max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", str(100 * 1024 * 1024))),
            max_transcript_bytes=int(os.environ.get("MAX_TRANSCRIPT_BYTES", str(2 * 1024 * 1024))),
            rate_per_minute=int(os.environ.get("RATE_LIMIT_PER_MINUTE", "60")),
            auth_fail_per_minute=int(os.environ.get("AUTH_FAIL_LIMIT_PER_MINUTE", "30")),
        )


def parse_token_hashes(raw: str, var: str = "UPLOAD_TOKEN_HASHES") -> dict[str, str]:
    """Parse "bucket:hexhash,bucket2:hexhash2". Fails loudly on a malformed entry."""
    out: dict[str, str] = {}
    for entry in (e.strip() for e in raw.split(",")):
        if not entry:
            continue
        bucket, sep, digest = entry.partition(":")
        bucket, digest = bucket.strip(), digest.strip().lower()
        if not sep or not BUCKET_RE.match(bucket) or not HEX64_RE.match(digest):
            # Do not echo the entry: it should be a hash, but be careful anyway.
            raise ValueError(f"{var} has a malformed entry (want bucket:64-hex-sha256)")
        if bucket in out:
            raise ValueError(f"{var} lists bucket '{bucket}' twice")
        out[bucket] = digest
    return out


# ----------------------------------------------------------------------------- helpers
def canonical_memo_id(memo_id: str) -> str:
    if UUID_RE.match(memo_id):
        return memo_id.lower()
    if ULID_RE.match(memo_id):
        return memo_id.upper()
    if SIMPLE_ID_RE.match(memo_id):
        return memo_id  # case kept as sent
    raise HTTPException(400, "memo_id must be a UUID, a ULID, or 8-64 letters, digits, '-' or '_'")


def is_memo_id(name: str) -> bool:
    return bool(UUID_RE.match(name) or ULID_RE.match(name) or SIMPLE_ID_RE.match(name))


def clean_title(raw: object) -> str | None:
    """Optional human label (e.g. the Voice Memos name). Metadata only: never used in a path or a log."""
    if not isinstance(raw, str):
        return None
    t = "".join(ch for ch in raw if ch.isprintable()).strip()[:TITLE_MAX]
    return t or None


def check_bucket(bucket: str) -> str:
    if not BUCKET_RE.match(bucket):
        raise HTTPException(400, "invalid bucket name")
    return bucket


def check_kind(kind: str) -> str:
    """Called inside handlers, i.e. after auth, so kinds never change the 401 answer."""
    if kind not in KINDS:
        raise HTTPException(404, f"unknown kind (use {' or '.join(KINDS)})")
    return kind


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json_atomic(path: Path, obj: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".meta.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class RateLimiter:
    """Token bucket per key. In-process only (one worker)."""

    def __init__(self, per_minute: int):
        self.capacity = max(1, per_minute)
        self.rate = self.capacity / 60.0
        self._state: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            tokens, last = self._state.get(key, (float(self.capacity), now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens < 1:
                self._state[key] = (tokens, now)
                return False
            self._state[key] = (tokens - 1, now)
            if len(self._state) > 10_000:  # crude bound on memory
                self._state.clear()
            return True


class BodyTooLarge(HTTPException):
    def __init__(self) -> None:
        super().__init__(413, "upload exceeds size cap")


class BodySizeLimit:
    """Pure ASGI middleware: 413 on Content-Length over the cap, and counts streamed bytes
    (covers chunked uploads with no Content-Length) so the body is cut at the cap."""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("PUT", "POST", "PATCH"):
            return await self.app(scope, receive, send)
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    too_big = int(value) > self.max_bytes
                except ValueError:
                    too_big = False
                if too_big:
                    return await JSONResponse({"detail": "upload exceeds size cap"}, 413)(scope, receive, send)
        seen = 0
        started = False

        async def counted_receive():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    raise BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, tracking_send)
        except BodyTooLarge:
            if not started:
                await JSONResponse({"detail": "upload exceeds size cap"}, 413)(scope, receive, send)


class StatusPatch(BaseModel):
    status: str


# ----------------------------------------------------------------------------- app
def create_app(settings: Settings | None = None) -> FastAPI:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = settings or Settings.from_env()
    os.umask(0o022)
    data_dir = settings.data_dir
    staging = data_dir / ".staging"
    # Overhead allowance for multipart framing and the transcript part.
    body_cap = settings.max_upload_bytes + settings.max_transcript_bytes + 64 * 1024
    limiter = RateLimiter(settings.rate_per_minute)
    fail_limiter = RateLimiter(settings.auth_fail_per_minute)
    meta_lock = threading.Lock()

    if not settings.upload_hashes:
        log.warning("UPLOAD_TOKEN_HASHES is empty: every upload will be refused")

    app = FastAPI(title="DeClankify intake", version="0.1.0")
    app.add_middleware(BodySizeLimit, max_bytes=body_cap)

    def make_authorizer(hashes: dict[str, str]):
        def authorize(request: Request, bucket: str) -> str:
            """Dependency: validates the bucket name, the per-bucket key for THIS scope and the
            rate limits. Runs before any body is parsed."""
            check_bucket(bucket)
            key = request.headers.get("x-api-key", "")
            presented = hashlib.sha256(key.encode("utf-8")).hexdigest()
            if not limiter.allow("tok:" + presented):
                raise HTTPException(429, "rate limit", headers={"Retry-After": "60"})
            expected = hashes.get(bucket)
            # Always run a compare (against a dummy when the bucket is unknown) to keep timing flat.
            ok = hmac.compare_digest(presented, expected or "0" * 64) and expected is not None and key != ""
            if not ok:
                if not fail_limiter.allow("authfail"):
                    raise HTTPException(429, "rate limit", headers={"Retry-After": "60"})
                raise HTTPException(401, "missing or invalid API key")
            return bucket
        return authorize

    authorize_upload = make_authorizer(settings.upload_hashes)   # PUT only
    authorize_admin = make_authorizer(settings.admin_hashes)     # list / get / audio / PATCH

    def memo_dir(bucket: str, kind: str, memo_id: str) -> Path:
        return data_dir / bucket / check_kind(kind) / memo_id

    def read_meta(path: Path) -> dict:
        with open(path / "meta.json", encoding="utf-8") as f:
            return json.load(f)

    def existing_or_404(bucket: str, kind: str, memo_id: str) -> Path:
        check_kind(kind)
        d = memo_dir(bucket, kind, canonical_memo_id(memo_id))
        if not (d / "meta.json").is_file():
            raise HTTPException(404, "memo not found")
        return d

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        writable = data_dir.is_dir() and os.access(data_dir, os.W_OK | os.X_OK)
        if not writable:
            return JSONResponse({"status": "error", "detail": "DATA_DIR not writable"}, 503)
        return {"status": "ok"}

    @app.put("/v1/buckets/{bucket}/{kind}/{memo_id}")
    async def put_memo(request: Request, kind: str, memo_id: str, bucket: str = Depends(authorize_upload)):
        check_kind(kind)
        memo_id = canonical_memo_id(memo_id)
        claimed = request.headers.get("x-content-sha256")
        if claimed is not None:
            claimed = claimed.strip().lower()
            if not HEX64_RE.match(claimed):
                raise HTTPException(400, "X-Content-SHA256 must be 64 hex chars")

        try:
            form = await request.form(max_files=2, max_fields=8, max_part_size=settings.max_transcript_bytes)
        except StarletteHTTPException as exc:
            # Starlette reports an oversized text field (the transcript) as a 400; say 413.
            if exc.status_code == 400 and "maximum size" in str(exc.detail):
                raise HTTPException(413, "transcript exceeds size cap") from None
            raise
        try:
            audio = form.get("audio")
            if not isinstance(audio, UploadFile):
                raise HTTPException(422, "multipart field 'audio' (file) is required")
            transcript = form.get("transcript")
            if transcript is None:
                raise HTTPException(422, "multipart field 'transcript' (file or text) is required")
            if isinstance(transcript, UploadFile):
                t_bytes = await transcript.read(settings.max_transcript_bytes + 1)
            else:
                t_bytes = transcript.encode("utf-8")
            if len(t_bytes) > settings.max_transcript_bytes:
                raise HTTPException(413, "transcript exceeds size cap")
            source = form.get("source")
            source = source[:64] if isinstance(source, str) else None
            title = clean_title(form.get("title"))
            duration = form.get("duration_s")
            try:
                duration = float(duration) if isinstance(duration, str) and duration else None
            except ValueError:
                raise HTTPException(422, "duration_s must be a number")

            staging.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(dir=staging, prefix="put-"))
            try:
                # Stream the audio into the staging dir while hashing; cut at the cap.
                h = hashlib.sha256()
                size = 0
                with open(work / "audio.m4a", "wb") as out:
                    while chunk := await audio.read(CHUNK):
                        size += len(chunk)
                        if size > settings.max_upload_bytes:
                            raise HTTPException(413, "upload exceeds size cap")
                        h.update(chunk)
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                if size == 0:
                    raise HTTPException(422, "audio is empty")
                audio_sha = h.hexdigest()
                if claimed is not None and not hmac.compare_digest(claimed, audio_sha):
                    raise HTTPException(400, "X-Content-SHA256 does not match the audio")
                t_sha = hashlib.sha256(t_bytes).hexdigest()

                final = memo_dir(bucket, kind, memo_id)
                if (final / "meta.json").is_file():
                    return compare_existing(final, audio_sha, t_sha)

                with open(work / "transcript.txt", "wb") as out:
                    out.write(t_bytes)
                    out.flush()
                    os.fsync(out.fileno())
                ts = now_iso()
                status = "transcribed" if t_bytes.strip() else "received"
                meta = {
                    "memo_id": memo_id,
                    "bucket": bucket,
                    "kind": kind,
                    "status": status,
                    "status_history": [{"status": status, "at": ts}],
                    "audio_sha256": audio_sha,
                    "audio_bytes": size,
                    "transcript_sha256": t_sha,
                    "transcript_bytes": len(t_bytes),
                    "received_at": ts,
                    "updated_at": ts,
                    "source": source,
                    "title": title,
                    "client_duration_s": duration,
                }
                write_json_atomic(work / "meta.json", meta)
                for name in ("audio.m4a", "transcript.txt", "meta.json"):
                    os.chmod(work / name, FILE_MODE)
                os.chmod(work, DIR_MODE)

                final.parent.mkdir(parents=True, exist_ok=True)  # umask 022 => 0755
                try:
                    os.rename(work, final)  # atomic publish of the whole memo directory
                except OSError:
                    # Lost a race with a concurrent PUT of the same id, or a stray dir exists.
                    if (final / "meta.json").is_file():
                        return compare_existing(final, audio_sha, t_sha)
                    raise
                log.info("stored memo bucket=%s kind=%s memo_id=%s bytes=%d", bucket, kind, memo_id, size)
                return JSONResponse(meta, 201)
            finally:
                if work.exists():
                    shutil.rmtree(work, ignore_errors=True)
        finally:
            await form.close()

    def compare_existing(final: Path, audio_sha: str, t_sha: str) -> JSONResponse:
        meta = read_meta(final)
        if meta.get("audio_sha256") == audio_sha and meta.get("transcript_sha256") == t_sha:
            return JSONResponse(meta, 200)
        raise HTTPException(409, "memo_id already exists with different content")

    @app.get("/v1/buckets/{bucket}/{kind}")
    def list_memos(kind: str, bucket: str = Depends(authorize_admin), status: str | None = None):
        check_kind(kind)
        if status is not None and status not in STATUSES:
            raise HTTPException(400, "unknown status")
        root = data_dir / bucket / kind
        items = []
        if root.is_dir():
            for d in root.iterdir():
                if not is_memo_id(d.name):
                    continue
                try:
                    m = read_meta(d)
                except (OSError, ValueError):
                    continue
                if status is None or m.get("status") == status:
                    items.append(m)
        items.sort(key=lambda m: (m.get("received_at", ""), m.get("memo_id", "")))
        return {kind: items}  # {"memos": [...]} or {"meetings": [...]}

    @app.get("/v1/buckets/{bucket}/{kind}/{memo_id}")
    def get_memo(kind: str, memo_id: str, bucket: str = Depends(authorize_admin)):
        return read_meta(existing_or_404(bucket, kind, memo_id))

    @app.get("/v1/buckets/{bucket}/{kind}/{memo_id}/audio")
    def get_audio(kind: str, memo_id: str, bucket: str = Depends(authorize_admin)):
        d = existing_or_404(bucket, kind, memo_id)
        return FileResponse(d / "audio.m4a", media_type="audio/mp4", filename=f"{d.name}.m4a")

    @app.patch("/v1/buckets/{bucket}/{kind}/{memo_id}")
    def patch_memo(body: StatusPatch, kind: str, memo_id: str, bucket: str = Depends(authorize_admin)):
        check_kind(kind)
        if body.status not in STATUSES:
            raise HTTPException(422, f"status must be one of {', '.join(STATUSES)}")
        d = existing_or_404(bucket, kind, memo_id)
        with meta_lock:
            meta = read_meta(d)
            cur = STATUSES.index(meta["status"])
            new = STATUSES.index(body.status)
            if new == cur:
                return meta
            if new < cur:
                raise HTTPException(409, f"status can only move forward (is {meta['status']})")
            ts = now_iso()
            meta["status"] = body.status
            meta.setdefault("status_history", []).append({"status": body.status, "at": ts})
            meta["updated_at"] = ts
            write_json_atomic(d / "meta.json", meta)
            return meta

    return app


# No module-level app: uvicorn runs the factory (`uvicorn --factory app.main:create_app`),
# and tests call create_app() with their own Settings.
