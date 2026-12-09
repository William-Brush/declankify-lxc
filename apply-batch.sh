#!/usr/bin/env bash
# Write a reviewed memo to Lofty WITHOUT a model (decision D17). Used by runner/run_memos.py when the client config says "apply_engine": "script".
#   ./apply-batch.sh <client-slug> <memo-id> <plan-sha256> [--prior] [--dry-run]
# Runs lofty-apply.mjs (installed into the agent home by install-agent-home.sh) in the same container, mounts and limits as agent-batch.sh,
# with node as the entrypoint instead of pi. It reads /out/<memo-id>/apply-plan.json (written by the runner; refused unless its sha256 is the
# one given here) and prints ONE JSON line. The container has a fixed name so the runner can remove it if it has to give up waiting.
set -euo pipefail
SLUG="${1:-}"
MEMO="${2:-}"
SHA="${3:-}"
shift 3 2>/dev/null || { echo "usage: $0 <client-slug> <memo-id> <plan-sha256> [--prior] [--dry-run]" >&2; exit 2; }
case "$SLUG" in
  ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug> <memo-id> <plan-sha256>   (slug like example-realty)" >&2; exit 2 ;;
esac
case "$MEMO" in
  ''|-*|_*|*[!A-Za-z0-9_-]*) echo "usage: $0 <client-slug> <memo-id> <plan-sha256>" >&2; exit 2 ;;
esac
[ "${#MEMO}" -ge 8 ] && [ "${#MEMO}" -le 64 ] || { echo "memo id must be 8 to 64 characters" >&2; exit 2; }
[[ "$SHA" =~ ^[0-9a-f]{64}$ ]] || { echo "plan sha256 must be 64 hex digits" >&2; exit 2; }
FLAGS=()
for f in "$@"; do
  case "$f" in --prior|--dry-run) FLAGS+=("$f") ;; *) echo "unknown flag $f" >&2; exit 2 ;; esac
done
DATA="${DATA_DIR:-/srv/declankify}"
HERE="$(cd "$(dirname "$0")" && pwd)"
for d in "$DATA/buckets/$SLUG" "$DATA/derived/$SLUG" "$HERE/pi/agent-$SLUG"; do
  [ -d "$d" ] || { echo "missing $d: is '$SLUG' a client?" >&2; exit 1; }
done
[ -f "$HERE/pi/agent-$SLUG/apply/lofty-apply.mjs" ] || { echo "lofty-apply.mjs is not in the agent home: run install-agent-home.sh $SLUG" >&2; exit 1; }
cd "$HERE"
docker rm -f "declankify-apply-${SLUG}_${MEMO}" >/dev/null 2>&1 || true     # a container left by a killed runner would make this name fail forever
AGENT_CLIENT="$SLUG" exec docker compose --profile agents run --rm -T --name "declankify-apply-${SLUG}_${MEMO}" \
  --entrypoint node agent /home/pi/.pi/agent/apply/lofty-apply.mjs "$MEMO" "$SHA" ${FLAGS[@]+"${FLAGS[@]}"} < /dev/null
