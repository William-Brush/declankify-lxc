#!/usr/bin/env bash
# Builds dist/declankify-install.sh: ONE self-extracting file containing the whole repo
# (compose, intake service, Dockerfiles, bootstrap.sh). Run on any machine with bash and GNU tar or
# macOS's bsdtar (macOS metadata and xattrs are kept out of the archive).
#
#   tools/make-installer.sh            (from the repo root, or anywhere: it finds the root itself)
#   scp dist/declankify-install.sh root@<lxc>:/root/        (or pct push <id> ... on the Proxmox host)
#   # inside the LXC, as root:
#   bash /root/declankify-install.sh
#
# The installer unpacks to /opt/declankify (never touching an existing .env or pi/agent-* folder),
# then runs bootstrap.sh with whatever arguments you gave it (--dry-run, --no-start, --skip-token ...).
# Excluded from the archive: docs/img/ (pictures for the README), tools/ (this script, create-lxc.sh, sync-skill.sh, publish-public.sh: never needed on the LXC), dist/, .git (the history stays in the vault, never on the LXC), caches, any .env.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"              # the repo root (this script is in tools/)
OUT_DIR="$SRC/dist"
FINAL="$OUT_DIR/declankify-install.sh"
mkdir -p "$OUT_DIR"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
OUT="$WORK/declankify-install.sh"   # built here, moved into dist/ only when complete

# macOS bsdtar would add AppleDouble "._*" files and xattr headers (GNU tar on the LXC warns about them).
TAR_EXTRA=()
if tar --version 2>/dev/null | grep -qi bsdtar; then
  export COPYFILE_DISABLE=1
  TAR_EXTRA=(--no-xattrs --no-mac-metadata)
fi
tar "${TAR_EXTRA[@]+"${TAR_EXTRA[@]}"}" -C "$SRC" -czf "$WORK/bundle.tgz" \
  --exclude='./dist' --exclude='./tools' --exclude='./docs/img' \
  --exclude='./.git' --exclude='__pycache__' --exclude='.pytest_cache' --exclude='.venv' \
  --exclude='.env' --exclude='*.env' --exclude='./pi/agent-*' \
  .

if command -v sha256sum >/dev/null 2>&1; then SHA="$(sha256sum "$WORK/bundle.tgz" | cut -d' ' -f1)"
else SHA="$(openssl dgst -sha256 -r "$WORK/bundle.tgz" | cut -d' ' -f1)"; fi

cat > "$OUT" <<'STUB'
#!/usr/bin/env bash
# DeClankify one-file installer. Run INSIDE the DeClankify LXC, as root:   bash declankify-install.sh [args]
# Unpacks the bundled stack to /opt/declankify (APP_DIR overrides), keeps any existing .env and
# pi/agent-* folders, then runs bootstrap.sh with your arguments:
#   --dry-run  --no-start  --skip-token  --rotate-token  --client SLUG      (see bootstrap.sh --help)
# Extra: --extract-only  unpack and stop. Env: FORCE=1 skips bootstrap's hostname check.
# --dry-run unpacks to a temporary folder and changes nothing on the system.
set -euo pipefail
APP="${APP_DIR:-/opt/declankify}"
EXPECT_SHA256="@@SHA256@@"

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = "0" ] || die "run as root"
for c in tar base64 tail awk gzip; do command -v "$c" >/dev/null 2>&1 || die "'$c' is required"; done

EXTRACT_ONLY=0; DRY=0
for a in "$@"; do
  case "$a" in
    --extract-only) EXTRACT_ONLY=1 ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,7p' "$0" | cut -c3-; exit 0 ;;
  esac
done

START="$(awk '/^__DECLANKIFY_ARCHIVE__$/ { print NR + 1; exit }' "$0")"
[ -n "$START" ] || die "archive marker not found; this file is damaged"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
tail -n +"$START" "$0" | base64 -d > "$TMP/bundle.tgz" || die "could not decode the archive; the file was probably truncated"

if command -v sha256sum >/dev/null 2>&1; then GOT="$(sha256sum "$TMP/bundle.tgz" | cut -d' ' -f1)"
elif command -v openssl >/dev/null 2>&1; then GOT="$(openssl dgst -sha256 -r "$TMP/bundle.tgz" | cut -d' ' -f1)"
else GOT=""; printf 'WARNING: no sha256sum/openssl; archive checksum not verified\n' >&2; fi
if [ -n "$GOT" ] && [ "$GOT" != "$EXPECT_SHA256" ]; then die "checksum mismatch (got $GOT); re-copy the file"; fi

if [ "$DRY" = 1 ]; then
  DEST="$TMP/app"
  printf '==> dry run: unpacking to %s (temporary), nothing is installed\n' "$DEST"
else
  DEST="$APP"
  printf '==> unpacking to %s (existing .env and pi/agent-* are kept; bundle files are overwritten)\n' "$DEST"
fi
mkdir -p "$DEST"
tar -xzf "$TMP/bundle.tgz" -C "$DEST"
chmod 0755 "$DEST/bootstrap.sh"

if [ "$EXTRACT_ONLY" = 1 ]; then
  printf 'Unpacked. Next: bash %s/bootstrap.sh --dry-run\n' "$DEST"
  exit 0
fi

# Remove --extract-only; pass everything else through. APP_DIR keeps pointing at the real location.
ARGS=()
for a in "$@"; do [ "$a" = "--extract-only" ] || ARGS+=("$a"); done
export APP_DIR="$APP"
bash "$DEST/bootstrap.sh" "${ARGS[@]+"${ARGS[@]}"}"
exit $?
__DECLANKIFY_ARCHIVE__
STUB

# Substitute the checksum into the stub (exact, asserted).
grep -q '@@SHA256@@' "$OUT" || { echo "stub placeholder missing" >&2; exit 1; }
TMP_OUT="$WORK/stub.sh"
awk -v sha="$SHA" '{ sub(/@@SHA256@@/, sha); print }' "$OUT" > "$TMP_OUT"
grep -q "$SHA" "$TMP_OUT" || { echo "checksum substitution failed" >&2; exit 1; }
cp "$TMP_OUT" "$OUT"

# stdin + fold works with GNU and BSD/macOS base64 (macOS base64 takes no file argument).
base64 < "$WORK/bundle.tgz" | fold -w 76 >> "$OUT"
chmod 0755 "$OUT"
mv -f "$OUT" "$FINAL"
printf 'built %s (%s bytes, archive sha256 %s)\n' "$FINAL" "$(wc -c < "$FINAL" | tr -d ' ')" "$SHA"
