#!/usr/bin/env bash
# Publish a ref's tree (default: main) to the PUBLIC GitHub repo as ONE new commit on top of the public history.
# The working history (feature branches, deploy tags, commit messages) stays in this local repo and is never pushed.
#
#   tools/publish-public.sh [REF] [MESSAGE]      e.g.  tools/publish-public.sh main "Release 2026-12-09"
#
# Author only: it needs the deny-list in the author's vault. A fork publishes however it likes.
#
# Before pushing it greps the tree for every pattern in a deny-list kept OUTSIDE this repo (one extended regex per
# line, case-insensitive; blank lines and lines starting with # are ignored) and refuses on any match.
# Env: DENYLIST (default <repo>/../../projects/DeClankify/public-denylist.txt), PUBLIC_REMOTE (default origin).
# The local pre-push hook refuses every push that does not come from this script.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"              # the repo root (this script is in tools/)
REF="${1:-main}"
MSG="${2:-Release $(date -u +%F)}"
DENY="${DENYLIST:-$ROOT/../../projects/DeClankify/public-denylist.txt}"
REMOTE="${PUBLIC_REMOTE:-origin}"
die() { printf 'publish-public: %s\n' "$*" >&2; exit 1; }
cd "$ROOT"

[ -f "$DENY" ] || die "deny-list not found: $DENY"
PATTERNS="$(mktemp)"; trap 'rm -f "$PATTERNS"' EXIT
grep -vE '^[[:space:]]*(#|$)' "$DENY" > "$PATTERNS" || true
[ -s "$PATTERNS" ] || die "deny-list has no patterns: $DENY"

TREE="$(git rev-parse --verify "$REF^{tree}")" || die "no such ref: $REF"
# git grep exits 1 for "no match", 0 for a match, 128 for any error (bad regex, bad ref): only 1 may continue.
rc=0; git grep -I -n -i -E -f "$PATTERNS" "$REF" -- . || rc=$?
[ "$rc" = 1 ] || die "deny-list matched (lines above) or the check failed (exit $rc): nothing published"
printf 'deny-list: no match in %s (%s patterns)\n' "$REF" "$(wc -l < "$PATTERNS" | tr -d ' ')"

git fetch -q "$REMOTE" main 2>/dev/null || true
if PARENT="$(git rev-parse -q --verify "refs/remotes/$REMOTE/main")"; then
  [ "$(git rev-parse "$PARENT^{tree}")" != "$TREE" ] || { echo "public main already has this tree: nothing to do"; exit 0; }
  COMMIT="$(git commit-tree "$TREE" -p "$PARENT" -m "$MSG")"
else
  COMMIT="$(git commit-tree "$TREE" -m "$MSG")"
fi
git --no-pager diff --stat "${PARENT:-$(git hash-object -t tree /dev/null)}" "$COMMIT" | tail -1
printf 'push %s ("%s") to %s main? [y/N] ' "$COMMIT" "$MSG" "$REMOTE"
read -r answer
[ "$answer" = "y" ] || die "not pushed"
PUBLISH_PUBLIC=1 git push "$REMOTE" "$COMMIT:refs/heads/main"
