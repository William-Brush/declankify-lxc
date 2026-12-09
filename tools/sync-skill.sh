#!/usr/bin/env bash
# Copy the memo skill from its home (projects/DeClankify/memo-to-json-flow/) into this bundle, so the
# installer carries it to the LXC. The vault folder is the source; edit it there, never the copy.
# It only works inside the author's vault (the source folder lives there). Anyone else edits the copy in
# pi/client-template/skills/memo-to-lead/ directly and skips this script.
#   tools/sync-skill.sh            copy, then print what changed
#   tools/sync-skill.sh --check    exit 1 if the copy is stale (use before tools/make-installer.sh)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"              # the repo root (this script is in tools/)
SRC="$ROOT/../../projects/DeClankify/memo-to-json-flow"
DST="$ROOT/pi/client-template/skills/memo-to-lead"
FILES=(SKILL.md 2-map.md 3-step.md lofty-mapping.md)
[ -d "$SRC" ] || { echo "skill source not found: $SRC" >&2; exit 1; }
stale=0
for f in "${FILES[@]}"; do
  [ -f "$SRC/$f" ] || { echo "missing in source: $f" >&2; exit 1; }
  if ! cmp -s "$SRC/$f" "$DST/$f" 2>/dev/null; then stale=1; echo "differs: $f"; fi
done
if [ "${1:-}" = "--check" ]; then [ "$stale" = 0 ] && echo "skill copy is current" && exit 0; echo "skill copy is STALE: run tools/sync-skill.sh" >&2; exit 1; fi
mkdir -p "$DST"
for f in "${FILES[@]}"; do cp -f "$SRC/$f" "$DST/$f"; done
echo "synced ${#FILES[@]} files to $DST"
