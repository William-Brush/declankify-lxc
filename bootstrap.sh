#!/usr/bin/env bash
# DeClankify LXC installer. Run INSIDE the DeClankify LXC, as root, from anywhere.
# Expects this folder's files already at /opt/declankify (declankify-install.sh puts them there).
#
# Idempotent: safe to re-run. Installs Docker CE from Docker's apt repo, creates the data
# layout, creates .env, mints an UPLOAD token per client (only its sha256 is stored), builds the
# images and starts the default stack (intake only; no Tailscale needed). Re-run with --client NEW
# to add a client later: existing clients and their tokens are not touched.
#
# Usage: bootstrap.sh [--dry-run] [--no-start] [--skip-token] [--rotate-token]
#                     [--client SLUG]... [--admin-token SLUG]...
#   --client SLUG     add/keep a client (repeatable; default: every client that already has a bucket). Lowercase slug.
#   --admin-token S   ALSO mint a server-side ADMIN token (list/read/download/PATCH) for client S.
#                     Not minted by default: nothing needs one yet. Phone tokens can only upload.
#   --rotate-token    replace the listed clients' upload tokens (and the admin tokens named with
#                     --admin-token) even if a hash exists; the old ones stop working when intake
#                     is recreated, which this script does unless --no-start
#   --skip-token      create/rotate no tokens at all (use this when there is no interactive terminal)
#   --no-start        install and prepare, but do not build images or start containers
#   --dry-run         print every action, change nothing (still needs hostname DeClankify or FORCE=1)
# Tokens are shown ONLY on the terminal (/dev/tty), once, then cleared on Enter. With no terminal the
# script refuses to mint (it never prints a token to a log). Env: FORCE=1 skips the hostname check.
# APP_DIR / DATA_DIR override /opt/declankify, /srv/declankify.
#
# STATUS / HONESTY: first version run on Ubuntu 26.04 (the production LXC) 2026-11-25 with --skip-token. The
# multi-client and two-token changes of 2026-11-25 have only been checked with `bash -n` so far.
#
# Portability notes (Ubuntu 26.04 "resolute"):
#   VERIFIED from Ubuntu's resolute/main package index (2026-11-24): `coreutils` is a transitional
#   package that Pre-Depends on `coreutils-from-uutils | coreutils-from-gnu`, and
#   coreutils-from-uutils (rust-coreutils 0.8.0) is Priority: required, so uutils is the default.
#   NOT determined: whether sudo-rs replaces sudo by default (both are Priority: important).
#   It does not matter here: this script runs as root and never calls sudo.
#   So the script only uses plain POSIX-style flags of coreutils (mkdir -p, chmod MODE, chown U:G,
#   cp, mv, cut -d -f, mktemp TEMPLATE, cat) and hashes with openssl, not sha256sum.
#   VERIFIED from Docker's repo indexes (2026-11-24): docker-ce 5:29.9.3 is published for
#   ubuntu/resolute and debian/trixie. The script still checks `apt-cache policy` at run time.
set -euo pipefail

APP="${APP_DIR:-/opt/declankify}"
DATA="${DATA_DIR:-/srv/declankify}"
PI_UID=10001        # Pi agent containers (read buckets, write derived)
INTAKE_UID=10002    # intake container (owns buckets)
REVIEW_UID=10003    # review page container (owns reviews/<client>: the client's marks and Send requests)
DRY_RUN=0
NO_START=0
SKIP_TOKEN=0
ROTATE=0
STEP="start"
CLIENTS=""          # space-separated slugs
ADMIN_FOR=""        # space-separated slugs that also get an admin token
TOKEN_LINES=""      # "label|token" lines minted this run; shown once on the terminal, never logged

usage() { sed -n '2,26p' "$0" | cut -c3-; }
valid_slug() { case "$1" in ''|-*|*-|*[!a-z0-9-]*) return 1 ;; esac; return 0; }
in_list() { case " $2 " in *" $1 "*) return 0 ;; esac; return 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --no-start) NO_START=1 ;;
    --skip-token) SKIP_TOKEN=1 ;;
    --rotate-token) ROTATE=1 ;;
    --client)
      shift; valid_slug "${1:-}" || { echo "--client needs a lowercase slug like example-realty" >&2; exit 2; }
      in_list "$1" "$CLIENTS" || CLIENTS="${CLIENTS:+$CLIENTS }$1" ;;
    --admin-token)
      shift; valid_slug "${1:-}" || { echo "--admin-token needs a lowercase client slug" >&2; exit 2; }
      in_list "$1" "$ADMIN_FOR" || ADMIN_FOR="${ADMIN_FOR:+$ADMIN_FOR }$1"
      in_list "$1" "$CLIENTS" || CLIENTS="${CLIENTS:+$CLIENTS }$1" ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
# No --client: keep every client that already has a bucket (a re-install changes nothing), and refuse on a
# fresh machine rather than invent a client name.
if [ -z "$CLIENTS" ]; then
  for d in "$DATA"/buckets/*/; do
    [ -d "$d" ] || continue
    s="$(basename "$d")"
    valid_slug "$s" && CLIENTS="${CLIENTS:+$CLIENTS }$s"
  done
  [ -n "$CLIENTS" ] || { echo "no clients yet: give --client SLUG (a lowercase slug like example-realty)" >&2; exit 2; }
fi
if [ "$SKIP_TOKEN" = 1 ] && { [ "$ROTATE" = 1 ] || [ -n "$ADMIN_FOR" ]; }; then
  echo "--skip-token contradicts --rotate-token / --admin-token" >&2; exit 2
fi

say()  { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '    WARNING: %s\n' "$*" >&2; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
# run: print a command, and execute it unless --dry-run.
run() {
  printf '    + %s\n' "$*"
  if [ "$DRY_RUN" = 1 ]; then return 0; fi
  "$@"
}
have_tty() { { : > /dev/tty; } 2>/dev/null; }

# Hash list currently stored for a variable (UPLOAD_TOKEN_HASHES / ADMIN_TOKEN_HASHES).
env_hashes() {
  if [ -f "$APP/.env" ]; then grep "^$1=" "$APP/.env" | tail -n 1 | cut -d= -f2- || true; fi
}
has_hash() { case ",$(env_hashes "$1")," in *",$2:"*) return 0 ;; esac; return 1; }

next_steps() {
  cat <<NEXT

Done. Still to do by hand, once per client ($CLIENTS); README.md, Install, has each step in full:
  1. Agent home:  bash $APP/install-agent-home.sh <slug>
     then in $APP/pi/agent-<slug>/ write models.json and mcp.json from the .example files (model endpoint
     and key; Lofty API key), chmod 600, chown $PI_UID:$PI_UID. Smoke test (no client data is read):
       $APP/agent.sh <slug> --no-approve -p "Reply with the word ready."
  2. Client settings:  mkdir -p $APP/clients && cp $APP/runner/client-config.example.json $APP/clients/<slug>.json
     (edit "timezone" and "model"), then
       python3 -I $APP/runner/run_memos.py --client <slug> --init
  3. Review page and runner units:  bash $APP/install-review.sh <slug> --public-host <name> ...
     add a login (python3 -I $APP/review/auth.py --client <slug> add EMAIL --generate --out /root/login.txt),
     then run install-review.sh again to start the page.
  4. Uploads from the phone: set TS_AUTHKEY in .env, then  docker compose --profile ingress up -d
     The public node name stays 'declankify' (never a client name).
  5. Another client later: bash $APP/bootstrap.sh --client <slug>   (existing clients keep their tokens)
NEXT
}

# Show tokens minted this run: terminal only, once, then wait for Enter and clear screen+scrollback.
show_tokens() {
  [ -n "$TOKEN_LINES" ] || return 0
  if ! have_tty; then
    warn "tokens were minted but there is no terminal to show them; rotate with --rotate-token in a terminal"
    TOKEN_LINES=""; return 0
  fi
  {
    printf '\n  ===================================================================================\n'
    printf '  TOKENS (shown ONCE, never saved in plain text; only sha256 hashes are stored)\n\n'
    printf '%s' "$TOKEN_LINES" | while IFS='|' read -r label tok; do
      printf '    %-34s %s\n' "$label" "$tok"
    done
    printf '\n  upload tokens go in the iPhone Shortcut (X-API-Key). Admin tokens stay on the server.\n'
    printf '  Copy them now. Press Enter to CLEAR THE SCREEN and its scrollback...\n'
    printf '  ===================================================================================\n'
  } > /dev/tty
  read -r _ < /dev/tty || true
  printf '\033[3J\033[2J\033[H' > /dev/tty
  TOKEN_LINES=""
}
on_exit() {
  rc=$?
  if [ -n "$TOKEN_LINES" ]; then
    show_tokens
    printf '\nInstall stopped during step: %s (exit %s). The tokens you just saw are already stored (hashed) and\nwork; re-run the installer to continue, it will not mint them again.\n' "$STEP" "$rc"
  fi
}
trap 'printf "\nFAILED during step: %s\n" "$STEP" >&2' ERR
trap on_exit EXIT

[ "$DRY_RUN" = 1 ] && say "DRY RUN: nothing will be changed"

# ---------------------------------------------------------------------------- 0. safety checks
STEP="safety checks"
HN="$(hostname 2>/dev/null || cat /proc/sys/kernel/hostname)"
if [ "$HN" != "DeClankify" ] && [ "${FORCE:-0}" != "1" ]; then
  echo "Refusing: hostname is '$HN', not DeClankify. Run this inside the new LXC only (FORCE=1 overrides)." >&2
  exit 1
fi
[ "$(id -u)" = "0" ] || die "run as root"
[ -r /etc/os-release ] || die "/etc/os-release missing; cannot detect the distribution"

DIST="$(. /etc/os-release && printf '%s' "${ID:-}")"
DIST_VER="$(. /etc/os-release && printf '%s' "${VERSION_ID:-}")"
SUITE="$(. /etc/os-release && printf '%s' "${UBUNTU_CODENAME:-${VERSION_CODENAME:-}}")"
case "$DIST" in
  ubuntu) [ "$DIST_VER" = "26.04" ] || warn "tested target is Ubuntu 26.04; this is $DIST_VER" ;;
  debian) [ "$DIST_VER" = "13" ]    || warn "tested target is Debian 13; this is $DIST_VER" ;;
  *) die "unsupported distribution '$DIST' (only ubuntu and debian are supported)" ;;
esac
[ -n "$SUITE" ] || die "could not read the release codename from /etc/os-release"
command -v apt-get >/dev/null || die "apt-get not found"
ARCH="$(dpkg --print-architecture)"
say "Detected $DIST $DIST_VER ($SUITE, $ARCH); clients: $CLIENTS; app $APP; data $DATA"

# Refuse early (before installing anything) if tokens must be minted but there is no terminal to show them on.
if [ "$SKIP_TOKEN" = 0 ] && [ "$DRY_RUN" = 0 ]; then
  PENDING=0
  for C in $CLIENTS; do
    if [ "$ROTATE" = 1 ] || ! has_hash UPLOAD_TOKEN_HASHES "$C"; then PENDING=1; fi
  done
  for C in $ADMIN_FOR; do
    if [ "$ROTATE" = 1 ] || ! has_hash ADMIN_TOKEN_HASHES "$C"; then PENDING=1; fi
  done
  if [ "$PENDING" = 1 ] && ! have_tty; then
    die "tokens need to be minted but there is no terminal (/dev/tty) to show them on, and they are never printed to a log.
  Run this from an interactive shell (e.g. 'pct enter <id>' or SSH), or pass --skip-token and mint later."
  fi
fi

export DEBIAN_FRONTEND=noninteractive
is_installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'; }

# ---------------------------------------------------------------------------- 1. base tools
STEP="base packages"
say "Installing base tools"
run apt-get update
run apt-get install -y --no-install-recommends ca-certificates curl gnupg jq git openssl iproute2 python3 tzdata   # python3 + tzdata: the runner, install-agent-home.sh and review/auth.py run on the host

# ---------------------------------------------------------------------------- 2. conflicts
STEP="remove conflicting packages"
say "Removing unofficial Docker packages, if present"
CONFLICTS=""
for p in docker.io docker-doc docker-compose docker-compose-v2 podman-docker containerd runc; do
  if is_installed "$p"; then CONFLICTS="$CONFLICTS $p"; fi
done
if [ -n "$CONFLICTS" ]; then
  # shellcheck disable=SC2086 # word splitting intended
  run apt-get remove -y $CONFLICTS
else
  info "none installed"
fi

# ---------------------------------------------------------------------------- 3. docker repo
STEP="docker apt repository"
say "Adding Docker's official apt repository ($DIST/$SUITE, deb822)"
KEYRING=/etc/apt/keyrings/docker.asc
SOURCES=/etc/apt/sources.list.d/docker.sources
run mkdir -p /etc/apt/keyrings
run chmod 0755 /etc/apt/keyrings
run curl -fsSL "https://download.docker.com/linux/$DIST/gpg" -o "$KEYRING"
run chmod 0644 "$KEYRING"
# An older one-line docker.list (e.g. from the previous draft of this script) with a different
# Signed-By would make apt-get update fail, so remove it.
OLD_LIST=/etc/apt/sources.list.d/docker.list
if [ -f "$OLD_LIST" ] && grep -q 'download.docker.com' "$OLD_LIST"; then
  run rm -f "$OLD_LIST"
fi
WANT_SOURCES="Types: deb
URIs: https://download.docker.com/linux/$DIST
Suites: $SUITE
Components: stable
Architectures: $ARCH
Signed-By: $KEYRING"
if [ -f "$SOURCES" ] && [ "$(cat "$SOURCES")" = "$WANT_SOURCES" ]; then
  info "$SOURCES already correct"
else
  info "writing $SOURCES:"
  printf '%s\n' "$WANT_SOURCES" | while IFS= read -r l; do info "  $l"; done
  if [ "$DRY_RUN" = 0 ]; then printf '%s\n' "$WANT_SOURCES" > "$SOURCES"; chmod 0644 "$SOURCES"; fi
fi
run apt-get update

# ---------------------------------------------------------------------------- 4. verify candidate
STEP="verify docker-ce candidate"
say "Checking that docker-ce is available for $DIST/$SUITE"
if [ "$DRY_RUN" = 1 ]; then
  info "+ apt-cache policy docker-ce   (dry run: not checked)"
else
  CANDIDATE="$(apt-cache policy docker-ce | awk '/Candidate:/ {print $2; exit}')"
  if [ -z "$CANDIDATE" ] || [ "$CANDIDATE" = "(none)" ]; then
    apt-cache policy docker-ce >&2 || true
    die "Docker's repository has no docker-ce candidate for '$DIST $SUITE'.
  Check https://download.docker.com/linux/$DIST/dists/ for '$SUITE'.
  Fallback (NOT done automatically; different packaging and update cadence):
    rm $SOURCES && apt-get update && apt-get install -y docker.io docker-compose-v2
  then re-run this script; the docker-ce install step will need editing."
  fi
  info "docker-ce candidate: $CANDIDATE"
fi

# ---------------------------------------------------------------------------- 5. install docker
STEP="install docker"
say "Installing Docker Engine and plugins"
run apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# ---------------------------------------------------------------------------- 6. daemon.json
STEP="docker daemon.json"
say "Docker log rotation (/etc/docker/daemon.json)"
DAEMON=/etc/docker/daemon.json
DEFAULTS='{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}'
DAEMON_CHANGED=0
if [ ! -f "$DAEMON" ]; then
  info "writing $DAEMON: $DEFAULTS"
  if [ "$DRY_RUN" = 0 ]; then
    mkdir -p /etc/docker
    printf '%s\n' "$DEFAULTS" | jq . > "$DAEMON"
    chmod 0644 "$DAEMON"
  fi
  DAEMON_CHANGED=1
elif ! jq -e . "$DAEMON" >/dev/null 2>&1; then
  warn "$DAEMON exists but is not valid JSON; leaving it alone. Fix it by hand."
elif jq -e 'has("log-driver") or has("log-opts")' "$DAEMON" >/dev/null; then
  info "$DAEMON already sets logging; leaving it alone"
else
  info "merging log rotation into existing $DAEMON (existing keys win; backup at $DAEMON.bak)"
  if [ "$DRY_RUN" = 0 ]; then
    cp -p "$DAEMON" "$DAEMON.bak"
    TMP_D="$(mktemp "$DAEMON.XXXXXX")"
    jq -s '.[0] * .[1]' <(printf '%s' "$DEFAULTS") "$DAEMON" > "$TMP_D"
    chmod 0644 "$TMP_D"
    mv "$TMP_D" "$DAEMON"
  fi
  DAEMON_CHANGED=1
fi

# ---------------------------------------------------------------------------- 7. start docker
STEP="enable docker"
say "Enabling and starting Docker"
run systemctl enable docker.service containerd.service
if [ "$DAEMON_CHANGED" = 1 ]; then run systemctl restart docker.service; else run systemctl start docker.service; fi
run docker --version
run docker compose version

# ---------------------------------------------------------------------------- 8. smoke test
STEP="docker smoke test"
say "Smoke test: docker run --rm hello-world"
if [ "$DRY_RUN" = 1 ]; then
  info "+ docker run --rm hello-world   (dry run: skipped)"
elif SMOKE_OUT="$(docker run --rm hello-world 2>&1)"; then
  info "Docker can run containers here."
else
  printf '%s\n' "$SMOKE_OUT" >&2
  cat >&2 <<'DIAG'

Docker is installed but cannot run a container in this LXC. The error is printed above.
Do NOT edit the Proxmox host from inside the guest. Compare with the LXC that already runs
Docker (call its id <ref>), on the Proxmox HOST:
  1. pct config <ref> | grep -E 'features|unprivileged'      and the same for this CT's id.
     This CT needs at least  features: nesting=1  (and keyctl=1 because it is unprivileged).
     Change with  pct set <id> --features nesting=1,keyctl=1  then  pct reboot <id>.
  2. "join session keyring ... permission denied"          -> keyctl=1 is missing.
  3. "apparmor failed to apply profile" / AppArmor errors   -> nesting missing, or the host's
     pve-container/lxc-pve is older than the <ref> CT expects; compare 'pveversion -v' with what <ref> runs.
  4. "open sysctl net.ipv4.ip_unprivileged_port_start ... permission denied" (runc) -> a known clash
     between newer runc/containerd.io and unprivileged LXC. Compare 'docker version' and
     'dpkg -l containerd.io' inside the <ref> CT with this CT; pinning containerd.io to its version, or
     updating the Proxmox host packages, are the usual fixes. Verify before applying either.
  5. Storage driver errors: 'docker info | grep -i "storage driver"' here and in the <ref> CT.
  6. Daemon log here: journalctl -u docker -n 80 --no-pager
DIAG
  exit 1
fi

# ---------------------------------------------------------------------------- 9. data layout
STEP="data layout"
say "Creating the data layout"
if ! grep -qs " $DATA " /proc/mounts; then
  warn "$DATA is not a mount point. Client audio belongs on the Proxmox mp0 volume, not the rootfs."
fi
run mkdir -p "$DATA/buckets" "$DATA/derived"
run chown "$INTAKE_UID:$INTAKE_UID" "$DATA/buckets"
run chmod 0755 "$DATA" "$DATA/buckets" "$DATA/derived"
for C in $CLIENTS; do
  info "client '$C'"
  run mkdir -p "$DATA/buckets/$C" "$DATA/derived/$C" "$APP/pi/agent-$C"
  # buckets/<c>: written only by intake (uid $INTAKE_UID); agents read them (0755 dirs, 0644 files).
  run chown "$INTAKE_UID:$INTAKE_UID" "$DATA/buckets/$C"
  run chmod 0755 "$DATA/buckets/$C"
  # derived/<c>: the agent's only writable client path.
  run chown "$PI_UID:$PI_UID" "$DATA/derived/$C"
  run chmod 0755 "$DATA/derived/$C"
  # reviews/<c>: the client's marks and Send requests (review page). Owned by the review container's uid (10003), never the agent's
  # (10001): an agent container must not be able to write here, or it could approve its own work. The runner is root and can
  # always write. outbox/ is where a Send leaves one request per memo for the runner.
  run mkdir -p "$DATA/reviews/$C/outbox"
  run chown -R "$REVIEW_UID:$REVIEW_UID" "$DATA/reviews/$C"
  run find "$DATA/reviews/$C" -type d -exec chmod 0755 {} +
  run find "$DATA/reviews/$C" -type f -exec chmod 0644 {} +
  # agent home (will hold models.json with a model key): agent uid only.
  run chown "$PI_UID:$PI_UID" "$APP/pi/agent-$C"
  run chmod 0700 "$APP/pi/agent-$C"
done

# ---------------------------------------------------------------------------- 10. .env + tokens
STEP=".env"
say "Configuration file $APP/.env"
if [ "$DRY_RUN" = 0 ]; then
  [ -f "$APP/env.example" ] || die "$APP/env.example missing. Unpack the files first: bash declankify-install.sh does it (README.md, Install)."
fi
if [ -f "$APP/.env" ]; then
  info ".env exists; not overwriting"
  if [ "$DRY_RUN" = 0 ]; then chmod 0600 "$APP/.env"; fi
else
  info "creating .env from env.example (mode 600)"
  if [ "$DRY_RUN" = 0 ]; then (umask 077 && cp "$APP/env.example" "$APP/.env"); chmod 0600 "$APP/.env"; fi
fi
if [ "$DRY_RUN" = 0 ] && [ -f "$APP/.env" ]; then
  # Old single-token name: harmless while empty, but a value there makes intake refuse to start.
  OLDV="$(grep '^BUCKET_TOKEN_HASHES=' "$APP/.env" | tail -n 1 | cut -d= -f2- || true)"
  [ -z "$OLDV" ] || warn "BUCKET_TOKEN_HASHES in .env has a value; intake will refuse to start. Move its entries to UPLOAD_TOKEN_HASHES."
fi

# mint VAR SLUG LABEL: new random token; store ONLY its sha256 under VAR for SLUG; queue the plaintext
# for show_tokens. The plaintext lives only in a shell variable (printf is a builtin: never in argv).
mint() {
  VAR="$1"; SLUG="$2"; LABEL="$3"
  CUR="$(env_hashes "$VAR")"
  M_TOKEN="$(openssl rand -hex 32)"
  M_HASH="$(printf '%s' "$M_TOKEN" | openssl dgst -sha256 -r | cut -d' ' -f1)"
  case "$M_HASH" in *[!0-9a-f]*|'') die "hashing failed" ;; esac
  [ "${#M_HASH}" -eq 64 ] || die "hashing failed"
  NEW=""
  OLD_IFS="$IFS"; IFS=','
  for e in $CUR; do
    case "$e" in ''|"$SLUG:"*) ;; *) NEW="${NEW:+$NEW,}$e" ;; esac
  done
  IFS="$OLD_IFS"
  NEW="${NEW:+$NEW,}$SLUG:$M_HASH"
  TMP_ENV="$(umask 077 && mktemp "$APP/.env.XXXXXX")"
  awk -v k="$VAR" -v v="$NEW" '
    index($0, k "=") == 1 { if (!done) { print k "=" v; done = 1 }; next }
    { print }
    END { if (!done) print k "=" v }' "$APP/.env" > "$TMP_ENV"
  chmod 0600 "$TMP_ENV"
  mv "$TMP_ENV" "$APP/.env"
  TOKEN_LINES="${TOKEN_LINES}${LABEL}|${M_TOKEN}
"
  M_TOKEN=""
  TOKEN_CHANGED=1
}

STEP="tokens"
TOKEN_CHANGED=0
if [ "$SKIP_TOKEN" = 1 ]; then
  say "Tokens: skipped (--skip-token)"
else
  say "Tokens"
  for C in $CLIENTS; do
    if has_hash UPLOAD_TOKEN_HASHES "$C" && [ "$ROTATE" = 0 ]; then
      info "'$C': upload token exists; keeping it (--rotate-token replaces it)"
    elif [ "$DRY_RUN" = 1 ]; then
      info "'$C': would mint an UPLOAD token (openssl rand -hex 32), store only its sha256, show it once"
    else
      mint UPLOAD_TOKEN_HASHES "$C" "$C upload (phone Shortcut)"
      info "'$C': upload token minted"
    fi
  done
  for C in $ADMIN_FOR; do
    if has_hash ADMIN_TOKEN_HASHES "$C" && [ "$ROTATE" = 0 ]; then
      info "'$C': admin token exists; keeping it (--rotate-token replaces it)"
    elif [ "$DRY_RUN" = 1 ]; then
      info "'$C': would mint an ADMIN token (server side only), store only its sha256, show it once"
    else
      mint ADMIN_TOKEN_HASHES "$C" "$C ADMIN (server only, never the phone)"
      info "'$C': admin token minted"
    fi
  done
  if [ "$TOKEN_CHANGED" = 1 ]; then info "tokens will be shown at the very end, on the terminal only"; fi
fi

# ---------------------------------------------------------------------------- 11. build + start
STEP="build and start"
if [ "$NO_START" = 1 ]; then
  say "Not building or starting containers (--no-start)"
  [ "$TOKEN_CHANGED" = 1 ] && info "tokens changed: run 'cd $APP && docker compose up -d' so intake loads the new hashes"
else
  say "Building images and starting the default stack (intake)"
  if [ "$DRY_RUN" = 0 ]; then
    for f in compose.yml intake/Dockerfile intake/requirements.txt intake/app/main.py Dockerfile.pi serve.json agent.sh; do
      [ -f "$APP/$f" ] || die "$APP/$f missing. Unpack the files first: bash declankify-install.sh does it (README.md, Install)."
    done
    cd "$APP"
  fi
  if ! run docker compose up -d --build --wait --wait-timeout 180; then
    docker compose ps -a >&2 || true
    docker compose logs --tail 50 intake >&2 || true
    die "the default stack did not become healthy (output above)"
  fi
  say "Building the Pi agent image (shared by all clients; one-shot, not started)"
  run docker compose --profile agents build agent \
    || warn "Pi image build failed; intake is unaffected. Retry: docker compose --profile agents build agent"
fi

# ---------------------------------------------------------------------------- 12. summary
STEP="summary"
say "Summary"
if [ "$DRY_RUN" = 0 ] && [ "$NO_START" = 0 ]; then
  docker compose ps
fi
if [ -n "$TOKEN_LINES" ]; then
  show_tokens        # last thing on screen; clears on Enter, then the next steps are printed again
fi
next_steps
