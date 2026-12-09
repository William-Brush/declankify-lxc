#!/usr/bin/env bash
# Tests pi-wrapper.sh with stand-in agent.sh / agent-batch.sh that only print what they were given.
#   bash runner/tests/test_pi_wrapper.sh        (from declankify-lxc/; needs bash and `script` for the terminal case)
set -u
HERE="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/pi/agent-example-realty" "$T/pi/agent-acme-co"
cp "$HERE/pi-wrapper.sh" "$T/pi-wrapper.sh"
for n in agent agent-batch; do
  printf '#!/usr/bin/env bash\necho "%s:$#"; for a in "$@"; do echo "arg=[$a]"; done\n' "$n" > "$T/$n.sh"
done
chmod +x "$T"/*.sh
export DECLANKIFY_HOME="$T"
fail=0
ok()  { echo "ok   - $1"; }
bad() { echo "FAIL - $1"; echo "$2" | sed 's/^/       /'; fail=1; }
run() { out="$("$T/pi-wrapper.sh" "$@" </dev/null 2>&1)"; rc=$?; }

run;                                       [ $rc = 2 ] && grep -q -- "--example-realty" <<<"$out" && grep -q -- "--acme-co" <<<"$out" && ok "no arguments: usage with clients, exit 2" || bad "no arguments" "$out"
run --help;                                [ $rc = 0 ] && grep -q "usage: pi --<client>" <<<"$out" && ok "--help: usage, exit 0" || bad "--help" "$out"
run --example-realty mcp list;               [ $rc = 0 ] && [ "$(sed -n 1p <<<"$out")" = "agent-batch:3" ] && grep -q "arg=\[example-realty\]" <<<"$out" && grep -q "arg=\[mcp\]" <<<"$out" && grep -q "arg=\[list\]" <<<"$out" && ok "client flag consumed, slug and Pi args passed on (no terminal: agent-batch.sh)" || bad "passthrough" "$out"
run --acme-co -p "Reply with ready.";     [ $rc = 0 ] && grep -q "arg=\[acme-co\]" <<<"$out" && grep -q "arg=\[Reply with ready.\]" <<<"$out" && ok "second client; argument with spaces kept as one" || bad "spaces" "$out"
run --example-realty --help;                 [ $rc = 0 ] && grep -q "arg=\[--help\]" <<<"$out" && ok "--help after the client goes to Pi" || bad "pi help" "$out"
run --nobody mcp list;                     [ $rc = 2 ] && grep -q "no client named 'nobody'" <<<"$out" && grep -q -- "--example-realty" <<<"$out" && ok "unknown client: error, lists clients, exit 2" || bad "unknown" "$out"
run mcp list;                              [ $rc = 2 ] && grep -q "must be a client flag" <<<"$out" && ok "no client flag first: error, exit 2" || bad "no flag" "$out"
run --Example_Realty;                        [ $rc = 2 ] && grep -q "must be a client flag" <<<"$out" && ok "badly shaped client name rejected" || bad "shape" "$out"
run -p "hello" --example-realty;             [ $rc = 2 ] && grep -q "must be a client flag" <<<"$out" && ok "client flag not first is refused" || bad "order" "$out"
run '--../../etc';                         [ $rc = 2 ] && ok "path-like client rejected" || bad "path" "$out"

# with a terminal on stdin and stdout the interactive agent.sh must be chosen
if command -v script >/dev/null 2>&1; then
  if script -qec "$T/pi-wrapper.sh --example-realty chat" /dev/null 2>&1 | tr -d '\r' | grep -q "^agent:"; then ok "terminal: agent.sh (interactive)"; else bad "terminal case" "$(script -qec "$T/pi-wrapper.sh --example-realty chat" /dev/null 2>&1 | tr -d '\r')"; fi
else
  echo "skip - terminal case: \`script\` not installed"
fi

rm "$T/agent-batch.sh"; run --example-realty x; [ $rc = 1 ] && grep -q "missing or not executable" <<<"$out" && ok "missing runner script: clear error" || bad "missing runner" "$out"
exit $fail
