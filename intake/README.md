# intake: where the phone's uploads land

A small FastAPI service. The phone `PUT`s a memo (the audio and its transcript) into the client's bucket; intake checks the token, stores the files untouched, and does nothing else. The runner picks the memo up from disk. The full rules are in the docstring at the top of `app/main.py`.

## How it runs
- A container from `Dockerfile`, started by `compose.yml` as uid 10002 with a read-only root, on the internal Docker network only. The outside world reaches it only through Tailscale Funnel (`compose.yml --profile ingress`, routed by `serve.json`).
- One worker process (the rate limits live in memory).
- Data: `/srv/declankify/buckets` on the host, mounted at `/data`. Files are the only state:
  ```
  <bucket>/<memos|meetings>/<memo id>/audio.m4a        byte-identical to the upload
  <bucket>/<memos|meetings>/<memo id>/transcript.txt   stored untouched
  <bucket>/<memos|meetings>/<memo id>/meta.json        status, hashes, sizes, times
  .staging/                                            work in progress, outside every bucket
  ```
  A bucket is one client; its name is the client slug.

## The API
| Call | Token | What it does |
|---|---|---|
| `PUT /v1/buckets/<bucket>/<memos\|meetings>/<id>` | upload | multipart: `audio` (file) and `transcript` (file or text), optional `title`. Same audio and transcript again: 200, nothing rewritten. Different content under the same id: 409. |
| `GET /v1/buckets/<bucket>/<kind>[?status=]` | admin | list memos |
| `GET /v1/buckets/<bucket>/<kind>/<id>` | admin | one memo's `meta.json` |
| `GET /v1/buckets/<bucket>/<kind>/<id>/audio` | admin | the audio |
| `PATCH /v1/buckets/<bucket>/<kind>/<id>` | admin | move the status forward: received, transcribed, cleaned, dispatched |
| `GET /healthz` | none | health check |

The token goes in the `X-API-Key` header. A memo id is a UUID, a ULID, or 8 to 64 letters, digits, `-` or `_`.

## Tokens
Two kinds per bucket, stored in `.env` only as sha256 hashes (`bucket:hex,bucket2:hex`), never as plaintext:
- `UPLOAD_TOKEN_HASHES`: the phone's token. It can `PUT` and nothing else. `bootstrap.sh` mints one per client and shows it once on the terminal.
- `ADMIN_TOKEN_HASHES`: list, read, download and `PATCH`; it cannot upload. Minted only on request (`bootstrap.sh --admin-token <slug>`); nothing in DeClankify needs one today, because the runner reads the files directly.

A wrong token, an unknown bucket and a token used in the wrong scope all get the same 401, so nothing leaks about which buckets exist. The same hash in both lists, or a value in the old `BUCKET_TOKEN_HASHES`, stops intake from starting. Rotate a token with `bootstrap.sh --client <slug> --rotate-token`.

Limits (`.env`): `MAX_UPLOAD_BYTES`, `MAX_TRANSCRIPT_BYTES`, `RATE_LIMIT_PER_MINUTE`, `AUTH_FAIL_LIMIT_PER_MINUTE`. Intake never logs tokens, transcripts or audio.

## Tests
```bash
cd intake
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
python -m pytest -q
```
`requirements.txt` pins exactly what the image installs; to update, change it, re-pin from `pip freeze`, run the tests, bump `INTAKE_VERSION` in `.env`, then `docker compose up -d --build`.
