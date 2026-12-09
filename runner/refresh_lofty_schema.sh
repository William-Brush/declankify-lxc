#!/usr/bin/env bash
# Re-read the input schemas of the Lofty MCP tools this pipeline uses and show what changed since the saved snapshot
# (runner/tests/fixtures/lofty-tools.json). Run on the LXC; it asks the real Lofty MCP server for `tools/list` (public tool metadata,
# no lead data) from inside the agent container, which is where the Lofty token lives. Nothing is written to Lofty.
#   bash /opt/declankify/runner/refresh_lofty_schema.sh example-realty            # show the diff
#   bash /opt/declankify/runner/refresh_lofty_schema.sh example-realty --write    # also replace the snapshot
set -euo pipefail
SLUG="${1:-}"; MODE="${2:-}"
case "$SLUG" in ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug> [--write]" >&2; exit 2 ;; esac
HERE="$(cd "$(dirname "$0")/.." && pwd)"
FIX="$HERE/runner/tests/fixtures/lofty-tools.json"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/lookup" "$TMP/extensions"
cp "$HERE/pi/client-template/lookup/lead-lookup.mjs" "$TMP/lookup/"; cp "$HERE/pi/client-template/extensions/lofty-guard.js" "$TMP/extensions/"
cat > "$TMP/dump.mjs" <<'JS'
import { readServer, McpClient } from "./lookup/lead-lookup.mjs";
const c = new McpClient(readServer(process.env.HOME + "/.pi/agent/mcp.json"), { deadlineMs: 20000 });
try {
  await c.initialize();
  const t = await c.listTools();
  const want = ["manage_leads", "manage_tasks", "search_leads", "search_lead_activities", "search_tasks"];
  const out = { protocol: c.protocol, toolCount: (t.tools || []).length, tools: {} };
  for (const tool of t.tools || []) if (want.includes(tool.name)) out.tools[tool.name] = { description: tool.description, inputSchema: tool.inputSchema, annotations: tool.annotations };
  console.log(JSON.stringify(out));
} finally { c.close(); }
JS
chmod -R a+rX "$TMP"
cd "$HERE"
AGENT_CLIENT="$SLUG" docker compose --profile agents run --rm -T -v "$TMP:/spike:ro" --entrypoint node agent /spike/dump.mjs < /dev/null 2>/dev/null | grep '^{' > "$TMP/new.json"
python3 - "$FIX" "$TMP/new.json" "$MODE" <<'PY'
import json, sys
old, new = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
def flat(o, p=""):
    if isinstance(o, dict):
        for k, v in o.items(): yield from flat(v, f"{p}.{k}" if p else k)
    elif isinstance(o, list):
        for i, v in enumerate(o): yield from flat(v, f"{p}[{i}]")
    else: yield p, o
a, b = dict(flat({"tools": old["tools"], "toolCount": old["toolCount"]})), dict(flat({"tools": new["tools"], "toolCount": new["toolCount"]}))
changes = [(k, a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
print(f"{len(changes)} difference(s) between the saved snapshot ({old.get('_read_on')}) and Lofty now ({new['toolCount']} tools on the server)")
for k, x, y in changes[:60]: print(f"  {k}\n    was: {str(x)[:140]}\n    now: {str(y)[:140]}")
if sys.argv[3] == "--write":
    from datetime import date
    new["_about"], new["_read_on"] = old.get("_about"), date.today().isoformat()
    json.dump(new, open(sys.argv[1], "w"), indent=1, sort_keys=True); print("snapshot replaced; commit it and run the schema tests")
PY
