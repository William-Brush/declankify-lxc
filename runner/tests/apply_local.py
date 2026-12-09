#!/usr/bin/env python3
"""Stands in for apply-batch.sh in the end-to-end tests: runs the real lofty-apply.mjs with a local Node, the container paths rewritten to the
test's temp folders (D17). Needs E2E_ROOT. Test tool, not production code."""
import os
import subprocess
import sys

root = os.environ["E2E_ROOT"]
slug, memo, sha, *flags = sys.argv[1:]
script = f"{root}/pihome/.pi/agent/apply/lofty-apply.mjs"
env = {**os.environ, "HOME": f"{root}/pihome", "APPLY_OUT_DIR": f"{root}/data/derived/{slug}", "LOFTY_APPLY_LOOPBACK_OK": "1"}
p = subprocess.run(["node", script, memo, sha, *flags], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
sys.stdout.write(p.stdout)
sys.stderr.write(p.stderr)
sys.exit(p.returncode)
