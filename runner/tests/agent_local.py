#!/usr/bin/env python3
"""Stands in for agent-batch.sh in tests: runs a local Pi with the container paths rewritten to temp folders.
Needs E2E_ROOT (the test's temp tree) and PI_BIN (a Pi 1.6.x binary). Test tool, not production code."""
import os, subprocess, sys

root, pi = os.environ["E2E_ROOT"], os.environ["PI_BIN"]
slug, *args = sys.argv[1:]
data = f"{root}/data"


def rewrite(s: str) -> str:
    return (s.replace("/home/pi/.pi/agent", f"{root}/pihome/.pi/agent")
             .replace("@/in/", f"@{data}/buckets/{slug}/").replace("@/out/", f"@{data}/derived/{slug}/"))


p = subprocess.run([pi, *[rewrite(a) for a in args]], cwd=f"{root}/work", env={**os.environ, "HOME": f"{root}/pihome"},
                   stdin=subprocess.DEVNULL, capture_output=True, text=True)
sys.stdout.write(p.stdout)
sys.stderr.write(p.stderr)
sys.exit(p.returncode)
