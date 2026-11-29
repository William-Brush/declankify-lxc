"""Token and timing tracking (apply speed-up, A0). Made-up data only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_usage.py" -v

What must hold: the figures are read from the event log, a missing field is null (never guessed), no client word ever reaches a usage file,
a run that times out keeps its partial output, a failure in the bookkeeping never touches a memo, and the model can be chosen per phase.
"""
import json
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "review"))
sys.path.insert(0, str(HERE.parents[1] / "review" / "tests"))
import demo_data as D  # noqa: E402
import run_memos as RM  # noqa: E402
import usage as U  # noqa: E402
from test_push import FULL, Base, good_writes  # noqa: E402

SENTINEL = "SENTINEL-Zebra-Quartz-77"


def assistant(text="ok", calls=(), usage=None, dur=4000, stop="stop", ts=1795908583044, model="Qwen3.8-27B-INT8", provider="local-vllm"):
    content = [{"type": "thinking", "thinking": f"thinking about {SENTINEL}"}, {"type": "text", "text": text}]
    content += [{"type": "toolCall", "id": f"c{i}", "name": name, "arguments": {"note": SENTINEL}} for i, name in enumerate(calls)]
    m = {"role": "assistant", "content": content, "model": model, "provider": provider, "stopReason": stop, "durationMs": dur, "timestamp": ts}
    if usage is not False:
        m["usage"] = usage or {"input": 5000, "output": 400, "reasoning": 300, "cacheRead": 10, "cacheWrite": 0, "totalTokens": 5400, "cost": {"total": 0}}
    return {"type": "message_end", "message": m}


def lines(*events):
    return "\n".join(json.dumps(e) for e in events)


class Parsing(unittest.TestCase):
    def test_figures_come_from_the_events(self):
        ev = [assistant(calls=["mcp__lofty__search_leads"], dur=2000, usage={"input": 100, "output": 50, "reasoning": 20, "cacheRead": 5, "cacheWrite": 1, "totalTokens": 150}),
              {"type": "tool_execution_end", "toolCallId": "c0", "toolName": "mcp__lofty__search_leads", "durationMs": 350, "isError": False, "result": {"content": [{"type": "text", "text": SENTINEL}]}},
              assistant(text="done", dur=5000, usage={"input": 300, "output": 250, "reasoning": 100, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 550})]
        cs = U.calls(ev)
        self.assertEqual([c["turn"] for c in cs], [1, 2])
        self.assertEqual((cs[0]["input"], cs[0]["output"], cs[0]["reasoning"], cs[0]["cache_read"], cs[0]["cache_write"], cs[0]["total"]), (100, 50, 20, 5, 1, 150))
        self.assertEqual((cs[0]["model_s"], cs[0]["tokens_per_s"]), (2.0, 25.0))
        self.assertEqual(cs[0]["tools"], ["search_leads"])                               # the prefix is stripped, only the NAME is kept
        self.assertEqual((cs[0]["provider"], cs[0]["model"]), ("local-vllm", "Qwen3.8-27B-INT8"))
        t = U.totals(cs)
        self.assertEqual((t["turns"], t["input"], t["output"], t["reasoning"], t["total"], t["model_s"]), (2, 400, 300, 120, 700, 7.0))
        self.assertEqual(t["tokens_per_s"], round(300 / 7.0, 1))
        self.assertEqual(U.tool_seconds(ev), 0.35)

    def test_a_missing_field_is_null_not_a_guess(self):
        cs = U.calls([assistant(usage=False, dur=None, stop="aborted"), assistant(usage={"input": 1}, dur=0)])
        self.assertEqual((cs[0]["total"], cs[0]["output"], cs[0]["model_s"], cs[0]["tokens_per_s"]), (None, None, None, None))
        self.assertEqual(cs[1]["tokens_per_s"], None)                                  # 0 s: no division
        t = U.totals(cs)
        self.assertEqual((t["bad_stops"], t["calls_without_usage"]), (1, 2))

    def test_odd_values_are_ignored(self):
        cs = U.calls([assistant(usage={"input": -5, "output": "many", "reasoning": True, "totalTokens": None}, dur="slow", ts="soon"),
                      {"type": "message_end", "message": "not a dict"}, {"type": "message_end", "message": {"role": "user"}}, {"type": "other"}])
        self.assertEqual(len(cs), 1)
        self.assertEqual((cs[0]["input"], cs[0]["output"], cs[0]["reasoning"], cs[0]["model_s"], cs[0]["at"]), (None, None, None, None, None))

    def test_no_text_or_argument_is_ever_copied(self):
        rec = U.record("apply", "RR-X", [assistant(text=SENTINEL, calls=["mcp__lofty__manage_tasks"]),
                                         {"type": "tool_execution_end", "durationMs": 10, "result": {"content": [{"type": "text", "text": SENTINEL}]}}], 3.2, "local-vllm/x")
        self.assertNotIn(SENTINEL, json.dumps(rec))
        self.assertNotIn(SENTINEL, json.dumps(U.log_line(rec)))
        self.assertNotIn("calls", U.log_line(rec))                                      # the run log has no per-call list

    def test_log_appends_safely_from_several_threads(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "usage" / "c" / "usage.log.jsonl"
            ts = [threading.Thread(target=lambda i=i: [U.append_log(p, {"n": i, "k": k}) for k in range(40)]) for i in range(6)]
            [x.start() for x in ts]; [x.join() for x in ts]
            rows = [json.loads(x) for x in p.read_text().splitlines()]
            self.assertEqual(len(rows), 240)


class InTheRunner(Base):
    def usage_rows(self):
        p = self.root / "usage" / D.CLIENT / "usage.log.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def applied_events(self, report_text=None):
        calls = good_writes()
        starts = [{"type": "tool_execution_start", "toolCallId": f"t{i}", "toolName": f"mcp__lofty__{c['tool']}", "args": c["args"]} for i, c in enumerate(calls)]
        ends = [{"type": "tool_execution_end", "toolCallId": f"t{i}", "toolName": f"mcp__lofty__{c['tool']}", "isError": False, "durationMs": 200,
                 "result": {"content": [{"type": "text", "text": "ok"}]}} for i, c in enumerate(calls)]
        report = {"memo_id": FULL, "lead_id": "100001", "result": "applied", "applied": [SENTINEL]}
        return lines(assistant(calls=[f"mcp__lofty__{c['tool']}" for c in calls], dur=6000), *starts, *ends, assistant(text=report_text or json.dumps(report), dur=9000))

    def test_a_send_records_each_model_call_without_client_words(self):
        self.accept()
        self.send()
        runner, agent = self.runner(self.applied_events())
        self.assertEqual(runner.push(), {FULL: "applied"})
        f = self.root / "derived" / D.CLIENT / FULL / "usage.apply.json"
        data = json.loads(f.read_text())
        self.assertEqual(len(data["runs"]), 1)
        run = data["runs"][0]
        self.assertEqual((run["phase"], run["totals"]["turns"], run["totals"]["model_s"], run["tool_s"]), ("apply", 2, 15.0, 0.4))
        self.assertEqual(run["configured_model"], runner.cfg["model"])
        rows = self.usage_rows()
        self.assertEqual([(r["memo_id"], r["phase"]) for r in rows], [(FULL, "apply")])
        for path in (f, self.root / "usage" / D.CLIENT / "usage.log.jsonl"):
            self.assertNotIn(SENTINEL, path.read_text())
            self.assertNotIn("Testerston", path.read_text())

    def test_a_broken_usage_write_never_touches_the_memo(self):
        self.accept()
        self.send()
        runner, agent = self.runner(self.applied_events())
        (self.root / "usage").write_text("a file where the folder should be")          # the log cannot be created
        self.assertEqual(runner.push(), {FULL: "applied"})                              # the same outcome as with a working log
        self.assertEqual(self.state()["phase"], "applied")
        self.assertEqual(self.state()["writes_ok"], 2)

    def test_the_model_can_differ_per_phase(self):
        runner, _ = self.runner("", cfg={"model": "local-vllm/base", "apply_model": "fast/apply-model"})
        self.assertEqual(runner.model_for("extract"), "local-vllm/base")
        self.assertEqual(runner.model_for("apply"), "fast/apply-model")
        self.assertEqual(runner.model_for(None), "local-vllm/base")
        args = runner.base_args("medium", "apply")
        self.assertEqual(args[args.index("--model") + 1], "fast/apply-model")
        args = runner.base_args("medium", "extract")
        self.assertEqual(args[args.index("--model") + 1], "local-vllm/base")
        args = runner.base_args("medium")
        self.assertEqual(args[args.index("--model") + 1], "local-vllm/base")


class Timeout(unittest.TestCase):
    def test_partial_output_of_a_run_that_times_out_is_kept(self):
        with tempfile.TemporaryDirectory() as t:
            script = Path(t) / "slow.sh"
            script.write_text("#!/bin/sh\necho '{\"type\":\"agent_start\"}'\necho '{\"type\":\"message_end\"}'\nsleep 20\n")
            script.chmod(script.stat().st_mode | stat.S_IEXEC)
            r = RM.Runner(D.CLIENT, {"agent_command": str(script), "agent_timeout_s": 1}, Path(t), Path(t), log=lambda *_: None)
            rc, out, err = r.run_agent(["x"])
        self.assertEqual(rc, 124)
        self.assertIn('"agent_start"', out)
        self.assertIn("exceeded 1 s", err)


if __name__ == "__main__":
    unittest.main()
