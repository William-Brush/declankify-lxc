#!/usr/bin/env bash
# Run the Pi agent for ONE client, once, with no terminal. Used by runner/run_memos.py.
#   ./agent-batch.sh <client-slug> [pi arguments...]
# Same container, mounts and limits as agent.sh (that file is unchanged). Two differences, both needed
# when no person is typing: -T (no pseudo-terminal) and stdin closed, because Pi waits for piped stdin
# to end before it starts (found 2026-11-27: a run with stdin left open hangs with no output).
set -euo pipefail
SLUG="${1:-}"
case "$SLUG" in
  ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug> [pi arguments...]   (slug like rosse-realty)" >&2; exit 2 ;;
esac
shift
DATA="${DATA_DIR:-/srv/declankify}"
HERE="$(cd "$(dirname "$0")" && pwd)"
for d in "$DATA/buckets/$SLUG" "$DATA/derived/$SLUG" "$HERE/pi/agent-$SLUG"; do
  [ -d "$d" ] || { echo "missing $d: is '$SLUG' a client? Add it with: bash $HERE/bootstrap.sh --client $SLUG" >&2; exit 1; }
done
cd "$HERE"
AGENT_CLIENT="$SLUG" exec docker compose --profile agents run --rm -T agent "$@" < /dev/null
