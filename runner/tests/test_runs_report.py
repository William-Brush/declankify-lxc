"""The admin report (runs, memo, errors, usage). Made-up data only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_runs_report.py" -v
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import runs_report as RR  # noqa: E402

CLIENT = "demo-client"
M1, M2 = "DEMO-20261128-1000-000001", "DEMO-20261128-1100-000002"


def w(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj) if not isinstance(obj, str) else obj)


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        d = self.root / "derived" / CLIENT
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        w(self.root / "buckets" / CLIENT / "memos" / M1 / "meta.json", {"received_at": "2026-11-28T10:00:00+00:00", "source": "quick-memo", "audio_bytes": 1000})
        w(self.root / "buckets" / CLIENT / "memos" / M2 / "meta.json", {"received_at": "2026-11-28T11:00:00+00:00", "source": "quick-memo", "audio_bytes": 2000})
        w(d / M1 / "state.json", {"phase": "applied", "writes_ok": 1, "writes_failed": 1, "updated_at": "2026-11-28T10:05:00+00:00"})
        w(d / M1 / "applied.json", [{"tool": "search_leads", "args": {}, "isError": False, "text": "ok"},
                                     {"tool": "manage_tasks", "args": {"action": "create"}, "isError": True, "text": "lofty-guard: manage_tasks.create may not use: kind"},
                                     {"tool": "manage_tasks", "args": {"action": "create"}, "isError": False, "text": "created"}])
        w(d / M1 / "lead-check.json", {"status": "matched", "n": 1, "checked_at": now})
        w(d / M1 / "usage.apply.json", {"memo_id": M1, "phase": "apply", "runs": [{"attempt": 1, "wall_s": 70.5, "tool_s": 1.2, "configured_model": "m/x",
              "totals": {"turns": 2, "input": 9000, "output": 800, "reasoning": 600, "model_s": 20.0, "tokens_per_s": 40.0},
              "calls": [{"turn": 1, "model_s": 8.0, "input": 4000, "output": 300, "reasoning": 200, "tokens_per_s": 37.5, "stop": "toolUse", "tools": ["search_leads"]},
                        {"turn": 2, "model_s": 12.0, "input": 5000, "output": 500, "reasoning": 400, "tokens_per_s": 41.7, "stop": "stop", "tools": []}]}]})
        w(d / M2 / "state.json", {"phase": "held", "push_error": "Nothing was sent to Lofty: no single lead named X was found there.", "updated_at": "2026-11-28T11:05:00+00:00"})
        w(d / M2 / "applied.json", [{"tool": "manage_leads", "args": {"action": "add_note"}, "isError": True, "text": "The Lofty API returned HTTP 403: not granted"}])
        w(d / ".rerun-backup-X" / "state.json", {"phase": "applied"})
        w(self.root / "reviews" / CLIENT / "push.log.jsonl", json.dumps({"at": "2026-11-28T10:05:00+00:00", "memo_id": M1, "result": "applied", "detail": ""}) + "\n"
                                                              + json.dumps({"at": "2026-11-28T11:05:00+00:00", "memo_id": M2, "result": "returned", "detail": "no lead"}) + "\n")
        w(self.root / "usage" / CLIENT / "usage.log.jsonl", json.dumps({"at": now, "memo_id": M1, "phase": "apply", "wall_s": 70.5, "tool_s": 1.2, "models": ["Qwen"], "configured_model": "m/x",
              "totals": {"turns": 2, "input": 9000, "output": 800, "reasoning": 600, "cache_read": 0, "model_s": 20.0}}) + "\n")
        self.d = RR.Data(self.root, CLIENT)

    def tearDown(self):
        self.tmp.cleanup()

    def test_runs_lists_newest_first_without_backup_folders(self):
        out = RR.runs(self.d, 10)
        self.assertLess(out.index(M2), out.index(M1))
        self.assertNotIn("rerun-backup", out)
        self.assertIn("1/1", out)
        self.assertIn("matched", out)
        self.assertIn("70s", out)                                                       # 70.5 s rounded

    def test_memo_shows_every_model_call_and_every_lofty_call_with_its_answer(self):
        out = RR.memo(self.d, M1)
        for part in ("APPLY run", "search_leads", "tokens in 9000 / out 800 / reasoning 600", "manage_tasks.create: ERROR [guard] lofty-guard", "SEND LOG", "name check: matched"):
            self.assertIn(part, out)
        self.assertIn("no such memo", RR.memo(self.d, "NOPE"))

    def test_errors_separates_guard_lofty_and_runner_and_counts_them(self):
        out = RR.errors(self.d)
        self.assertIn("[guard] manage_tasks.create", out)
        self.assertIn("lofty  manage_leads.add_note", out)
        self.assertIn(f"{M2}  runner held", out)                                       # a bounced Send shows its reason
        self.assertIn(f"{M2}  send   returned", out)
        self.assertIn("1 x [guard]", out)

    def test_usage_aggregates_the_run_log_and_says_so_when_there_is_none(self):
        out = RR.usage(self.d, None)
        self.assertIn("apply", out)
        self.assertIn("40.0", out)                                                      # 800 tokens / 20 s
        empty = RR.Data(self.root, "other")
        self.assertIn("no usage recorded yet", RR.usage(empty, None))
        self.assertEqual(RR.runs(empty, 5), "(no memos found)")

    def test_the_command_line(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(RR.main(["--client", CLIENT, "--data-dir", str(self.root), "errors"]), 0)
        self.assertIn("ERROR RETURNS", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
