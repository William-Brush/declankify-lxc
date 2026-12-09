#!/usr/bin/env bash
# Put the memo skill and the Lofty guard into one client's Pi agent home. Run on the LXC, as root.
#   bash /opt/declankify/install-agent-home.sh example-realty
# Safe to re-run: it replaces the skill and guard, and never touches models.json or mcp.json (the secrets).
set -euo pipefail
SLUG="${1:-}"
case "$SLUG" in ''|-*|*-|*[!a-z0-9-]*) echo "usage: $0 <client-slug>" >&2; exit 2 ;; esac
HERE="$(cd "$(dirname "$0")" && pwd)"
AH="$HERE/pi/agent-$SLUG"
T="$HERE/pi/client-template"
[ -d "$AH" ] || { echo "missing $AH: add the client first with bootstrap.sh --client $SLUG" >&2; exit 1; }
[ -f "$T/skills/memo-to-lead/SKILL.md" ] || { echo "skill not in the bundle: run tools/sync-skill.sh and rebuild the installer" >&2; exit 1; }
mkdir -p "$AH/skills/memo-to-lead" "$AH/extensions" "$AH/lookup" "$AH/apply"
cp -f "$T"/skills/memo-to-lead/*.md "$AH/skills/memo-to-lead/"
cp -f "$T/extensions/lofty-guard.js" "$AH/extensions/"
# NOT under extensions/: Pi would load it as an extension. lead-lookup.mjs imports ../extensions/lofty-guard.js (decision D13).
cp -f "$T/lookup/lead-lookup.mjs" "$AH/lookup/"
# The Send without a model (D17): NOT under extensions/ either. lofty-apply.mjs imports ../extensions/lofty-guard.js and ../lookup/lead-lookup.mjs.
cp -f "$T/apply/lofty-apply.mjs" "$AH/apply/"
cp -f "$T/models.json.example" "$T/mcp.json.example" "$AH/"
# Pin Pi's own default thinking level to medium (the runner also passes --thinking on every run). Keeps any other
# keys Pi has written to settings.json.
python3 -I - "$AH/settings.json" <<'PY'
import json, os, sys
p = sys.argv[1]
s = json.load(open(p)) if os.path.exists(p) else {}
s["defaultThinkingLevel"] = "medium"
# D16: an interactive `pi --<client>` starts on the portal model too, so its tokens are logged by the API portal.
s["defaultProvider"], s["defaultModel"] = "portal", "Inkling-2-Mini"
s.setdefault("modelThinkingLevels", {})["local-vllm/Qwen3.8-27B-INT8"] = "medium"
s["modelThinkingLevels"]["portal/Inkling-2-Mini"] = "medium"  # not sent: that provider has supportsReasoningEffort false (D16)
with open(p, "w") as f:
    json.dump(s, f, indent=2)
    f.write("\n")
PY
if [ "$(id -u)" = 0 ]; then
  chown -R 10001:10001 "$AH"
  for f in models.json mcp.json; do [ -f "$AH/$f" ] && chmod 600 "$AH/$f"; done
fi
echo "agent home ready: $AH"
for f in models.json mcp.json; do
  if [ -f "$AH/$f" ]; then echo "  $f present (left as is)"; else echo "  $f MISSING: copy $f.example to $f, put the key in, chmod 600, chown 10001:10001"; fi
done
[ -f "$HERE/clients/$SLUG.json" ] || echo "  no client config yet: mkdir -p $HERE/clients && cp $HERE/runner/client-config.example.json $HERE/clients/$SLUG.json"
