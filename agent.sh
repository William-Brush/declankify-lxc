#!/usr/bin/env bash
# Run the Pi agent for ONE client, once, in a locked-down container.
#   ./agent.sh <client-slug> [pi arguments...]
#   ./agent.sh example-realty --no-approve -p "Summarise the newest memo"
# The container sees only that client's memos (read-only at /in), its own derived/ folder (/out)
# and its own agent home (pi/agent-<slug>, which holds that client's models.json).
# Build the image first (bootstrap.sh does it): docker compose --profile agents build agent
set -euo pipefail
SLUG="${1:-}"
case "$SLUG" in
  ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug> [pi arguments...]   (slug like example-realty)" >&2; exit 2 ;;
esac
shift
DATA="${DATA_DIR:-/srv/declankify}"
HERE="$(cd "$(dirname "$0")" && pwd)"
for d in "$DATA/buckets/$SLUG" "$DATA/derived/$SLUG" "$HERE/pi/agent-$SLUG"; do
  [ -d "$d" ] || { echo "missing $d: is '$SLUG' a client? Add it with: bash $HERE/bootstrap.sh --client $SLUG" >&2; exit 1; }
done
cd "$HERE"
AGENT_CLIENT="$SLUG" exec docker compose --profile agents run --rm agent "$@"
