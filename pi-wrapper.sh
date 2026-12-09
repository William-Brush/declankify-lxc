#!/usr/bin/env bash
# pi: run Pi for ONE DeClankify client, inside that client's locked-down container.
#
#   pi --example-realty                         interactive Pi for that client
#   pi --example-realty mcp list                one-off Pi command
#   pi --example-realty -p "Reply with ready."  one-shot prompt
#
# The client flag must come first; everything after it goes to Pi unchanged. Pi is not installed on this
# host: it lives only in the declankify/pi image, and this script starts it through agent.sh (which mounts
# only that client's folders). Install: ln -s /opt/declankify/pi-wrapper.sh /usr/local/bin/pi
#
# With a terminal it uses agent.sh. Without one (a pipe, cron, an agent) it uses agent-batch.sh, which
# closes stdin, because Pi waits for piped stdin to end before it starts.
set -euo pipefail
HOME_DIR="${DECLANKIFY_HOME:-/opt/declankify}"

clients() {
  local d
  for d in "$HOME_DIR"/pi/agent-*/; do
    [ -d "$d" ] || continue
    d="${d%/}"; printf '%s\n' "${d##*/agent-}"
  done
}

usage() {
  {
    echo "usage: pi --<client> [pi arguments...]"
    echo "  pi --<client>                 interactive Pi for that client"
    echo "  pi --<client> mcp list        run any Pi command; arguments after the client go to Pi"
    echo "  pi --<client> --help          Pi's own help"
    echo "clients on this machine:"
    local c any=0
    while IFS= read -r c; do [ -n "$c" ] && { echo "  --$c"; any=1; }; done < <(clients)
    [ "$any" = 1 ] || echo "  (none: add one with: bash $HOME_DIR/bootstrap.sh --client <slug>)"
  } >&2
}

first="${1:-}"
case "$first" in
  "") usage; exit 2 ;;
  -h|--help) usage; exit 0 ;;
esac

# First argument must be --<slug> naming an existing client (lowercase letters, digits, hyphens).
if [[ "$first" =~ ^--([a-z0-9]+(-[a-z0-9]+)*)$ ]]; then
  slug="${BASH_REMATCH[1]}"
  if [ -d "$HOME_DIR/pi/agent-$slug" ]; then
    shift
    if [ -t 0 ] && [ -t 1 ]; then runner="$HOME_DIR/agent.sh"; else runner="$HOME_DIR/agent-batch.sh"; fi
    [ -x "$runner" ] || { echo "pi: $runner is missing or not executable" >&2; exit 1; }
    exec "$runner" "$slug" "$@"
  fi
  echo "pi: no client named '$slug'." >&2
else
  echo "pi: the first argument must be a client flag, like --example-realty (got '$first')." >&2
fi
usage
exit 2
