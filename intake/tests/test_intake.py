"""Tests for the intake service. Run from intake/:  python -m pytest -q
Tokens below are throwaway test values generated per run, never real ones."""

import hashlib
import json
import os
import secrets
import stat
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import Settings, create_app, parse_token_hashes

EXAMPLE = secrets.token_hex(32)          # upload token (PUT only), the phone's
OTHER = secrets.token_hex(32)
EXAMPLE_ADMIN = secrets.token_hex(32)    # admin token (list/get/audio/PATCH), server side
OTHER_ADMIN = secrets.token_hex(32)
CAP = 64 * 1024  # tiny audio cap for tests


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "buckets"
    d.mkdir()
    return d


@pytest.fixture
def client(data_dir):
    s = Settings(
        data_dir=data_dir,
        upload_hashes={"example-realty": sha(EXAMPLE.encode()), "other-client": sha(OTHER.encode())},
        admin_hashes={"example-realty": sha(EXAMPLE_ADMIN.encode()), "other-client": sha(OTHER_ADMIN.encode())},
        max_upload_bytes=CAP,
        max_transcript_bytes=4096,
        rate_per_minute=1000,
        auth_fail_per_minute=1000,
    )
    return TestClient(create_app(s))


def put(client, memo_id, audio=b"m4a-bytes" * 10, transcript="hello there", key=EXAMPLE,
        bucket="example-realty", headers=None, kind="memos"):
    h = {"X-API-Key": key} if key is not None else {}
    h.update(headers or {})
    return client.put(
        f"/v1/buckets/{bucket}/{kind}/{memo_id}",
        files={"audio": ("memo.m4a", audio, "audio/mp4"), "transcript": (None, transcript)},
        headers=h,
    )


def all_files(root: Path):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ----------------------------------------------------------------------------- health
def test_healthz_no_auth(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_healthz_reports_unwritable_data_dir(tmp_path):
    c = TestClient(create_app(Settings(data_dir=tmp_path / "missing")))
    assert c.get("/healthz").status_code == 503


def test_starts_with_no_hashes_and_refuses_everything(data_dir):
    c = TestClient(create_app(Settings(data_dir=data_dir)))
    assert c.get("/healthz").status_code == 200
    assert put(c, str(uuid.uuid4())).status_code == 401


# ----------------------------------------------------------------------------- auth
def test_missing_key(client, data_dir):
    assert put(client, str(uuid.uuid4()), key=None).status_code == 401
    assert client.get("/v1/buckets/example-realty/memos").status_code == 401
    assert all_files(data_dir) == []


def test_wrong_key(client, data_dir):
    assert put(client, str(uuid.uuid4()), key="nope").status_code == 401
    assert put(client, str(uuid.uuid4()), key="").status_code == 401
    assert all_files(data_dir) == []


def test_unknown_bucket_same_401_as_wrong_key(client):
    a = put(client, str(uuid.uuid4()), bucket="no-such-client")
    b = put(client, str(uuid.uuid4()), key="nope")
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


# ----------------------------------------------------------------------------- token scopes
def test_upload_token_cannot_read_or_patch(client):
    mid = str(uuid.uuid4())
    assert put(client, mid).status_code == 201
    h = {"X-API-Key": EXAMPLE}
    wrong = client.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": "nope"})
    for r in (
        client.get("/v1/buckets/example-realty/memos", headers=h),
        client.get(f"/v1/buckets/example-realty/memos/{mid}", headers=h),
        client.get(f"/v1/buckets/example-realty/memos/{mid}/audio", headers=h),
        client.patch(f"/v1/buckets/example-realty/memos/{mid}", json={"status": "cleaned"}, headers=h),
    ):
        assert r.status_code == 401
        assert r.json() == wrong.json()          # same body as a wrong key: the scope does not leak


def test_admin_token_cannot_upload(client, data_dir):
    assert put(client, str(uuid.uuid4()), key=EXAMPLE_ADMIN).status_code == 401
    assert all_files(data_dir) == []


def test_admin_token_of_other_bucket_rejected(client):
    assert client.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": OTHER_ADMIN}).status_code == 401
    assert client.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": EXAMPLE_ADMIN}).status_code == 200


def test_same_hash_in_both_scopes_refused(data_dir):
    h = sha(EXAMPLE.encode())
    with pytest.raises(ValueError):
        Settings(data_dir=data_dir, upload_hashes={"example-realty": h}, admin_hashes={"other-client": h})


def test_legacy_variable_refused_when_set(monkeypatch):
    monkeypatch.setenv("BUCKET_TOKEN_HASHES", f"example-realty:{sha(b'x')}")
    with pytest.raises(ValueError, match="no longer used"):
        Settings.from_env()
    monkeypatch.setenv("BUCKET_TOKEN_HASHES", "")          # an empty leftover line is harmless
    monkeypatch.setenv("UPLOAD_TOKEN_HASHES", f"example-realty:{sha(b'y')}")
    monkeypatch.setenv("ADMIN_TOKEN_HASHES", "")
    assert Settings.from_env().upload_hashes == {"example-realty": sha(b"y")}


def test_malformed_error_names_the_right_variable():
    with pytest.raises(ValueError, match="ADMIN_TOKEN_HASHES"):
        parse_token_hashes("example-realty:short", "ADMIN_TOKEN_HASHES")


def test_cross_bucket_token_rejected(client, data_dir):
    mid = str(uuid.uuid4())
    assert put(client, mid, key=OTHER).status_code == 401
    assert put(client, mid).status_code == 201
    # other-client's token can neither read nor patch example-realty's memo
    h = {"X-API-Key": OTHER_ADMIN}
    assert client.get("/v1/buckets/example-realty/memos", headers=h).status_code == 401
    assert client.get(f"/v1/buckets/example-realty/memos/{mid}", headers=h).status_code == 401
    assert client.get(f"/v1/buckets/example-realty/memos/{mid}/audio", headers=h).status_code == 401
    assert client.patch(f"/v1/buckets/example-realty/memos/{mid}", json={"status": "cleaned"},
                        headers=h).status_code == 401
    # and its own bucket does not see the memo
    r = client.get("/v1/buckets/other-client/memos", headers=h)
    assert r.status_code == 200 and r.json() == {"memos": []}


# ----------------------------------------------------------------------------- upload
def test_upload_layout_bytes_and_modes(client, data_dir):
    mid = str(uuid.uuid4())
    audio = os.urandom(5000)
    transcript = "  Raw transcript, untouched.\r\nLine two  \n"
    r = put(client, mid, audio=audio, transcript=transcript, headers={"X-Content-SHA256": sha(audio)})
    assert r.status_code == 201, r.text
    meta = r.json()
    assert meta["status"] == "transcribed"
    assert meta["audio_sha256"] == sha(audio) and meta["audio_bytes"] == 5000
    d = data_dir / "example-realty" / "memos" / mid
    assert (d / "audio.m4a").read_bytes() == audio
    assert (d / "transcript.txt").read_bytes() == transcript.encode()
    assert json.loads((d / "meta.json").read_text())["memo_id"] == mid
    # another uid (the agent) must be able to read: dirs 0755, files 0644
    for p in (d.parent.parent, d.parent, d):
        assert stat.S_IMODE(p.stat().st_mode) == 0o755, p
    for name in ("audio.m4a", "transcript.txt", "meta.json"):
        assert stat.S_IMODE((d / name).stat().st_mode) == 0o644, name
    # staging is outside the bucket dir and left empty
    assert not any((data_dir / "example-realty").glob(".*"))
    assert [p for p in (data_dir / ".staging").iterdir() if p.name != "spool"] == []


def test_empty_transcript_enters_as_received(client):
    r = put(client, str(uuid.uuid4()), transcript="")
    assert r.status_code == 201 and r.json()["status"] == "received"


def test_transcript_as_file_part(client, data_dir):
    mid = str(uuid.uuid4())
    r = client.put(
        f"/v1/buckets/example-realty/memos/{mid}",
        files={"audio": ("a.m4a", b"abc", "audio/mp4"), "transcript": ("t.txt", b"from file", "text/plain")},
        headers={"X-API-Key": EXAMPLE},
    )
    assert r.status_code == 201
    assert (data_dir / "example-realty/memos" / mid / "transcript.txt").read_bytes() == b"from file"


def test_missing_parts(client):
    mid = str(uuid.uuid4())
    h = {"X-API-Key": EXAMPLE}
    r = client.put(f"/v1/buckets/example-realty/memos/{mid}", files={"transcript": (None, "x")}, headers=h)
    assert r.status_code == 422
    r = client.put(f"/v1/buckets/example-realty/memos/{mid}", files={"audio": ("a.m4a", b"x")}, headers=h)
    assert r.status_code == 422


def test_idempotent_reupload(client, data_dir):
    mid = str(uuid.uuid4())
    first = put(client, mid)
    assert first.status_code == 201
    before = (data_dir / "example-realty/memos" / mid / "meta.json").read_bytes()
    again = put(client, mid)
    assert again.status_code == 200
    assert again.json() == first.json()
    assert (data_dir / "example-realty/memos" / mid / "meta.json").read_bytes() == before
    assert len(list((data_dir / "example-realty/memos").iterdir())) == 1


def test_uuid_case_is_canonicalised(client, data_dir):
    mid = str(uuid.uuid4())
    assert put(client, mid.upper()).status_code == 201
    assert put(client, mid).status_code == 200
    assert [p.name for p in (data_dir / "example-realty/memos").iterdir()] == [mid]


def test_ulid_accepted(client, data_dir):
    ulid = "01JD7Z3K8Q9V5R2M4N6P8T0W1X"
    assert put(client, ulid.lower()).status_code == 201
    assert (data_dir / "example-realty/memos" / ulid).is_dir()


def test_simple_id_accepted_and_case_kept(client, data_dir):
    mid = "EX-20261125-0930-482913"
    r = put(client, mid)
    assert r.status_code == 201 and r.json()["memo_id"] == mid
    assert put(client, mid).status_code == 200          # retry is safe
    assert put(client, mid, audio=b"different").status_code == 409
    assert (data_dir / "example-realty/memos" / mid / "audio.m4a").is_file()
    assert put(client, "ex-20261125-0930-482913").status_code == 201   # different case = different memo
    h = {"X-API-Key": EXAMPLE_ADMIN}
    listed = client.get("/v1/buckets/example-realty/memos", headers=h).json()["memos"]
    assert sorted(m["memo_id"] for m in listed) == ["EX-20261125-0930-482913", "ex-20261125-0930-482913"]
    assert client.get(f"/v1/buckets/example-realty/memos/{mid}/audio", headers=h).status_code == 200


def test_simple_id_length_limits(client):
    assert put(client, "a" * 7).status_code == 400
    assert put(client, "a" * 8).status_code == 201
    assert put(client, "b" * 64).status_code == 201
    assert put(client, "c" * 65).status_code == 400


def test_title_stored_in_meta_only(client, data_dir):
    mid = "EX-20261125-0930-111111"
    files = {"audio": ("m.m4a", b"abc" * 10, "audio/mp4"), "transcript": (None, "hi"),
             "title": (None, "  Main St 12\x00\n ")}
    r = client.put(f"/v1/buckets/example-realty/memos/{mid}", files=files, headers={"X-API-Key": EXAMPLE})
    assert r.status_code == 201
    assert r.json()["title"] == "Main St 12"
    d = data_dir / "example-realty/memos"
    assert [p.name for p in d.iterdir()] == [mid]        # the title never names anything on disk
    assert json.loads((d / mid / "meta.json").read_text())["title"] == "Main St 12"
    # A retry with a different title is still the same memo.
    files["title"] = (None, "another label")
    r = client.put(f"/v1/buckets/example-realty/memos/{mid}", files=files, headers={"X-API-Key": EXAMPLE})
    assert r.status_code == 200 and r.json()["title"] == "Main St 12"


def test_title_optional_and_capped(client):
    r = put(client, "EX-20261125-0930-222222")
    assert r.json()["title"] is None
    files = {"audio": ("m.m4a", b"abc" * 10, "audio/mp4"), "transcript": (None, "hi"),
             "title": (None, "x" * 500)}
    r = client.put("/v1/buckets/example-realty/memos/EX-20261125-0930-333333", files=files,
                   headers={"X-API-Key": EXAMPLE})
    assert r.status_code == 201 and len(r.json()["title"]) == 200


def test_conflicting_reupload(client, data_dir):
    mid = str(uuid.uuid4())
    assert put(client, mid, audio=b"one").status_code == 201
    assert put(client, mid, audio=b"two").status_code == 409
    assert put(client, mid, audio=b"one", transcript="different").status_code == 409
    assert (data_dir / "example-realty/memos" / mid / "audio.m4a").read_bytes() == b"one"


def test_sha_mismatch(client, data_dir):
    mid = str(uuid.uuid4())
    r = put(client, mid, audio=b"real", headers={"X-Content-SHA256": sha(b"other")})
    assert r.status_code == 400
    assert not (data_dir / "example-realty/memos" / mid).exists()
    assert put(client, mid, audio=b"real", headers={"X-Content-SHA256": "zz"}).status_code == 400
    # upper-case hex is accepted
    assert put(client, mid, audio=b"real",
               headers={"X-Content-SHA256": sha(b"real").upper()}).status_code == 201


def test_size_cap_content_length(client, data_dir):
    mid = str(uuid.uuid4())
    r = put(client, mid, audio=b"x" * (CAP * 2))
    assert r.status_code == 413
    assert not (data_dir / "example-realty").exists() or all_files(data_dir / "example-realty") == []


def test_size_cap_audio_just_over(client, data_dir):
    # Under the raw body cap (which allows framing + transcript) but over the audio cap.
    mid = str(uuid.uuid4())
    assert put(client, mid, audio=b"x" * (CAP + 1)).status_code == 413
    assert not (data_dir / "example-realty/memos" / mid).exists()
    assert put(client, mid, audio=b"x" * CAP).status_code == 201


def test_size_cap_chunked_without_content_length(client, data_dir):
    boundary = "testboundary"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"transcript\"\r\n\r\nhi\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"a.m4a\"\r\n"
        f"Content-Type: audio/mp4\r\n\r\n"
    ).encode() + b"x" * (CAP * 3) + f"\r\n--{boundary}--\r\n".encode()

    def gen():
        for i in range(0, len(body), 8192):
            yield body[i:i + 8192]

    r = client.put(
        f"/v1/buckets/example-realty/memos/{uuid.uuid4()}",
        content=gen(),
        headers={"X-API-Key": EXAMPLE, "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert r.status_code == 413
    assert all_files(data_dir) == [] or all(f.startswith(".staging/spool") for f in all_files(data_dir))


def test_transcript_cap(client):
    assert put(client, str(uuid.uuid4()), transcript="t" * 5000).status_code == 413


# ----------------------------------------------------------------------------- traversal
@pytest.mark.parametrize("path", [
    "/v1/buckets/%2e%2e/memos/{mid}",
    "/v1/buckets/..%2Fetc/memos/{mid}",
    "/v1/buckets/example-realty/memos/..%2F..%2Fescape",
    "/v1/buckets/example-realty/memos/%2e%2e",
    "/v1/buckets/Example-Realty/memos/{mid}",
    "/v1/buckets/example_realty/memos/{mid}",
    "/v1/buckets/-example/memos/{mid}",
    "/v1/buckets/.staging/memos/{mid}",
    "/v1/buckets/example-realty/memos/short",
    "/v1/buckets/example-realty/memos/.hidden-memo-id",
    "/v1/buckets/example-realty/memos/-leading-dash-id",
    "/v1/buckets/example-realty/memos/EX-2026.11.25-0930",
    "/v1/buckets/example-realty/memos/EX%20space%20in%20id",
    "/v1/buckets/example-realty/memos/EX-20261125-%C3%A9-0930",
    "/v1/buckets/example-realty/memos/{mid}%00",
    "/v1/buckets/example-realty/%2e%2e/{mid}",
    "/v1/buckets/example-realty/..%2Fother-client/{mid}",
    "/v1/buckets/example-realty/.staging/{mid}",
    "/v1/buckets/example-realty/Meetings/{mid}",
    "/v1/buckets/example-realty/notes/{mid}",
    "/v1/buckets/example-realty/meetings/..%2F..%2Fescape",
])
def test_traversal_and_bad_names_rejected(client, data_dir, tmp_path, path):
    url = path.format(mid=uuid.uuid4())
    r = client.put(url, files={"audio": ("a.m4a", b"abc"), "transcript": (None, "t")},
                   headers={"X-API-Key": EXAMPLE})
    assert r.status_code in (400, 401, 404, 405, 422), (url, r.status_code)
    assert r.status_code not in (200, 201)
    assert all_files(tmp_path) == []
    r = client.get(url, headers={"X-API-Key": EXAMPLE_ADMIN})
    assert r.status_code in (400, 401, 404, 405, 422)


# ----------------------------------------------------------------------------- reads
def test_list_get_audio(client):
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for i in ids:
        assert put(client, i, audio=i.encode()).status_code == 201
    h = {"X-API-Key": EXAMPLE_ADMIN}
    listed = client.get("/v1/buckets/example-realty/memos", headers=h).json()["memos"]
    assert sorted(m["memo_id"] for m in listed) == sorted(ids)
    m = client.get(f"/v1/buckets/example-realty/memos/{ids[0]}", headers=h)
    assert m.status_code == 200 and m.json()["audio_sha256"] == sha(ids[0].encode())
    a = client.get(f"/v1/buckets/example-realty/memos/{ids[0]}/audio", headers=h)
    assert a.status_code == 200 and a.content == ids[0].encode()
    assert client.get(f"/v1/buckets/example-realty/memos/{uuid.uuid4()}", headers=h).status_code == 404
    only = client.get("/v1/buckets/example-realty/memos?status=cleaned", headers=h).json()["memos"]
    assert only == []


# ----------------------------------------------------------------------------- kinds (memos / meetings)
def test_meeting_upload_layout_and_modes(client, data_dir):
    mid = "EX-20261126-1730-123456"
    audio = os.urandom(3000)
    r = put(client, mid, audio=audio, kind="meetings")
    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "meetings" and r.json()["memo_id"] == mid
    d = data_dir / "example-realty" / "meetings" / mid
    assert (d / "audio.m4a").read_bytes() == audio
    assert json.loads((d / "meta.json").read_text())["kind"] == "meetings"
    for p in (d.parent, d):
        assert stat.S_IMODE(p.stat().st_mode) == 0o755, p
    for name in ("audio.m4a", "transcript.txt", "meta.json"):
        assert stat.S_IMODE((d / name).stat().st_mode) == 0o644, name
    assert not (data_dir / "example-realty" / "memos").exists()       # nothing leaked into memos/
    assert put(client, mid, audio=audio, kind="meetings").status_code == 200   # retry is safe


def test_memo_meta_records_kind(client, data_dir):
    mid = "EX-20261126-1730-654321"
    assert put(client, mid).json()["kind"] == "memos"
    assert json.loads((data_dir / "example-realty/memos" / mid / "meta.json").read_text())["kind"] == "memos"
    assert not (data_dir / "example-realty" / "meetings").exists()


def test_same_id_in_both_kinds_is_independent(client, data_dir):
    mid = "EX-20261126-1730-777777"
    assert put(client, mid, audio=b"memo audio").status_code == 201
    assert put(client, mid, audio=b"meeting audio", kind="meetings").status_code == 201   # not a 409
    assert (data_dir / "example-realty/memos" / mid / "audio.m4a").read_bytes() == b"memo audio"
    assert (data_dir / "example-realty/meetings" / mid / "audio.m4a").read_bytes() == b"meeting audio"
    h = {"X-API-Key": EXAMPLE_ADMIN}
    assert client.get(f"/v1/buckets/example-realty/meetings/{mid}/audio", headers=h).content == b"meeting audio"
    assert client.get(f"/v1/buckets/example-realty/memos/{mid}/audio", headers=h).content == b"memo audio"


def test_lists_are_separate_per_kind(client):
    memo_ids = ["EX-20261126-1730-000001", "EX-20261126-1730-000002"]
    meeting_ids = ["EX-20261126-1730-000003"]
    for i in memo_ids:
        assert put(client, i, audio=i.encode()).status_code == 201
    for i in meeting_ids:
        assert put(client, i, audio=i.encode(), kind="meetings").status_code == 201
    h = {"X-API-Key": EXAMPLE_ADMIN}
    memos = client.get("/v1/buckets/example-realty/memos", headers=h).json()
    meetings = client.get("/v1/buckets/example-realty/meetings", headers=h).json()
    assert sorted(m["memo_id"] for m in memos["memos"]) == memo_ids
    assert [m["memo_id"] for m in meetings["meetings"]] == meeting_ids
    assert client.get(f"/v1/buckets/example-realty/memos/{meeting_ids[0]}", headers=h).status_code == 404
    assert client.get(f"/v1/buckets/example-realty/meetings/{memo_ids[0]}", headers=h).status_code == 404


def test_meeting_status_and_scopes(client):
    mid = "EX-20261126-1730-888888"
    assert put(client, mid, kind="meetings").status_code == 201
    url = f"/v1/buckets/example-realty/meetings/{mid}"
    assert client.patch(url, json={"status": "cleaned"}, headers={"X-API-Key": EXAMPLE_ADMIN}).json()["status"] == "cleaned"
    # the phone's upload token still cannot read or patch, and the answer is the uniform 401
    for r in (client.get("/v1/buckets/example-realty/meetings", headers={"X-API-Key": EXAMPLE}),
              client.get(url, headers={"X-API-Key": EXAMPLE}),
              client.patch(url, json={"status": "dispatched"}, headers={"X-API-Key": EXAMPLE})):
        assert r.status_code == 401
    assert put(client, mid, key=EXAMPLE_ADMIN, kind="meetings").status_code == 401
    assert put(client, mid, key=OTHER, kind="meetings").status_code == 401


def test_unknown_kind_404_after_auth(client, data_dir):
    mid = "EX-20261126-1730-999999"
    assert put(client, mid, kind="notes").status_code == 404
    assert put(client, mid, kind="notes", key="nope").status_code == 401      # auth still answers first
    assert put(client, mid, kind="notes", bucket="no-such-client").status_code == 401
    h = {"X-API-Key": EXAMPLE_ADMIN}
    assert client.get("/v1/buckets/example-realty/notes", headers=h).status_code == 404
    assert client.get(f"/v1/buckets/example-realty/notes/{mid}", headers=h).status_code == 404
    assert client.patch(f"/v1/buckets/example-realty/notes/{mid}", json={"status": "cleaned"},
                        headers=h).status_code == 404
    assert all_files(data_dir) == []


# ----------------------------------------------------------------------------- status
def test_status_only_moves_forward(client, data_dir):
    mid = str(uuid.uuid4())
    assert put(client, mid, transcript="").json()["status"] == "received"
    url = f"/v1/buckets/example-realty/memos/{mid}"
    h = {"X-API-Key": EXAMPLE_ADMIN}
    assert client.patch(url, json={"status": "transcribed"}, headers=h).json()["status"] == "transcribed"
    assert client.patch(url, json={"status": "transcribed"}, headers=h).status_code == 200  # no-op retry
    assert client.patch(url, json={"status": "received"}, headers=h).status_code == 409
    assert client.patch(url, json={"status": "dispatched"}, headers=h).json()["status"] == "dispatched"
    assert client.patch(url, json={"status": "cleaned"}, headers=h).status_code == 409
    assert client.patch(url, json={"status": "bogus"}, headers=h).status_code == 422
    meta = json.loads((data_dir / "example-realty/memos" / mid / "meta.json").read_text())
    assert [s["status"] for s in meta["status_history"]] == ["received", "transcribed", "dispatched"]
    assert stat.S_IMODE((data_dir / "example-realty/memos" / mid / "meta.json").stat().st_mode) == 0o644


# ----------------------------------------------------------------------------- rate limit + config
def test_rate_limit_per_token(data_dir):
    s = Settings(data_dir=data_dir, admin_hashes={"example-realty": sha(EXAMPLE_ADMIN.encode())},
                 rate_per_minute=3, auth_fail_per_minute=100)
    c = TestClient(create_app(s))
    h = {"X-API-Key": EXAMPLE_ADMIN}
    codes = [c.get("/v1/buckets/example-realty/memos", headers=h).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    # a different token has its own budget
    assert c.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": "x"}).status_code == 401


def test_auth_failure_limit(data_dir):
    s = Settings(data_dir=data_dir, admin_hashes={"example-realty": sha(EXAMPLE_ADMIN.encode())},
                 rate_per_minute=100, auth_fail_per_minute=2)
    c = TestClient(create_app(s))
    codes = [c.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": f"guess{i}"}).status_code
             for i in range(4)]
    assert codes == [401, 401, 429, 429]


def test_parse_token_hashes():
    h1, h2 = sha(b"a"), sha(b"b")
    assert parse_token_hashes(f" example-realty:{h1.upper()} , other:{h2},") == {"example-realty": h1, "other": h2}
    assert parse_token_hashes("") == {}
    for bad in ["example-realty", f"example-realty:{h1[:-1]}", f"../x:{h1}", f"a:{h1},a:{h2}"]:
        with pytest.raises(ValueError):
            parse_token_hashes(bad)


def test_bootstrap_hash_format_matches(data_dir):
    """bootstrap.sh stores `printf '%s' "$tok" | openssl dgst -sha256 -r | cut -d' ' -f1`,
    i.e. sha256 of the token bytes with no newline. The service must accept that token."""
    tok = secrets.token_hex(32)  # same shape as `openssl rand -hex 32`
    s = Settings(data_dir=data_dir,
                 admin_hashes=parse_token_hashes(f"example-realty:{sha(tok.encode())}", "ADMIN_TOKEN_HASHES"))
    c = TestClient(create_app(s))
    assert c.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": tok}).status_code == 200
    assert c.get("/v1/buckets/example-realty/memos", headers={"X-API-Key": tok + " x"}).status_code == 401
