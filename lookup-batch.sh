#!/usr/bin/env bash
# Ask Lofty, read-only and without a model, whether a memo's lead name matches ONE lead (decision D13). Used by runner/run_memos.py.
#   ./lookup-batch.sh <client-slug> <memo-id> [final]       (`final`: the name in payload.apply.json, the reviewed payload a Send is about to apply)
# Runs lead-lookup.mjs (installed into the agent home by install-agent-home.sh) in the same container, mounts and limits as agent-batch.sh,
# with node as the entrypoint instead of pi. It prints ONE JSON line (status, the name searched, how many leads came back) and nothing else.
# The container has a fixed name so the runner can remove it if it has to give up waiting.
set -euo pipefail
SLUG="${1:-}"
MEMO="${2:-}"
WHICH="${3:-}"
[ -z "$WHICH" ] || [ "$WHICH" = "final" ] || { echo "usage: $0 <client-slug> <memo-id> [final]" >&2; exit 2; }   # `final` = search the reviewed payload's name
case "$SLUG" in
  ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug> <memo-id>   (slug like example-realty)" >&2; exit 2 ;;
esac
case "$MEMO" in
  ''|-*|_*|*[!A-Za-z0-9_-]*) echo "usage: $0 <client-slug> <memo-id>" >&2; exit 2 ;;
esac
[ "${#MEMO}" -ge 8 ] && [ "${#MEMO}" -le 64 ] || { echo "memo id must be 8 to 64 characters" >&2; exit 2; }
DATA="${DATA_DIR:-/srv/declankify}"
HERE="$(cd "$(dirname "$0")" && pwd)"
for d in "$DATA/buckets/$SLUG" "$DATA/derived/$SLUG" "$HERE/pi/agent-$SLUG"; do
  [ -d "$d" ] || { echo "missing $d: is '$SLUG' a client?" >&2; exit 1; }
done
[ -f "$HERE/pi/agent-$SLUG/lookup/lead-lookup.mjs" ] || { echo "lead-lookup.mjs is not in the agent home: run install-agent-home.sh $SLUG" >&2; exit 1; }
cd "$HERE"
docker rm -f "declankify-lookup-${SLUG}_${MEMO}" >/dev/null 2>&1 || true     # a container left by a killed runner would make this name fail forever
AGENT_CLIENT="$SLUG" exec docker compose --profile agents run --rm -T --name "declankify-lookup-${SLUG}_${MEMO}" \
  --entrypoint node agent /home/pi/.pi/agent/lookup/lead-lookup.mjs "$MEMO" ${WHICH:+"$WHICH"} < /dev/null
