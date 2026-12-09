"""D17: the Send without a model, on the runner's side. The writer is a stand-in that checks the plan's sha256 like lofty-apply.mjs and answers
with the one JSON line the real script prints. Made-up data only (the test lead).

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_send_script.py" -v
"""
import hashlib
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "review"))
sys.path.insert(0, str(HERE.parents[1] / "review" / "tests"))
import compose as C  # noqa: E402
import demo_data as D  # noqa: E402
import payload as P  # noqa: E402
import run_memos as RM  # noqa: E402
from test_push import FULL, TL, Base, pi_events, good_writes  # noqa: E402


def written(plan, lead_id=TL, confirmed=True):
    """The calls the real writer reports for a plan that all went through."""
    calls = [{"tool": "search_leads", "args": {"filters": {"key": "Test Testerston"}}, "isError": False, "text": "{}"},
             {"tool": "search_leads", "args": {"ids": [lead_id]}, "isError": False, "text": "{}", "read_contact": {"phones": [], "emails": []}}]
    for p in plan["properties"]:
        calls.append({"tool": "manage_leads", "args": {"action": "update_property", "ids": [lead_id], "fields": p["fields"]}, "isError": False,
                      "text": "{}", "confirmed": confirmed})
    for n in plan["notes"]:
        calls.append({"tool": "manage_leads", "args": {"action": "add_note", "lead_id": lead_id, "fields": {"content": n["content"], "isPin": False}},
                      "isError": False, "text": '{"noteId": 1}', "confirmed": confirmed})
    for t in plan["tasks"]:
        calls.append({"tool": "manage_tasks", "args": {"action": "create", "fields": {"type": "Other", "content": t["content"], "leadId": lead_id,
                                                                                    "endAt": t["endAt"], "assignedRole": "Agent"}},
                      "isError": False, "text": '{"data": {"id": "1-task"}}', "confirmed": confirmed})
    return calls


class FakeWriter:
    def __init__(self, root, answer):
        self.root, self.answer, self.runs = root, answer, []

    def __call__(self, memo_id, sha, prior, dry_run=False):
        raw = (self.root / "derived" / D.CLIENT / memo_id / "apply-plan.json").read_bytes()
        assert hashlib.sha256(raw).hexdigest() == sha, "the runner must pass the sha256 of the plan it wrote"
        plan = json.loads(raw)
        self.runs.append({"memo": memo_id, "prior": prior, "dry_run": dry_run, "plan": plan})
        out = self.answer(plan, prior, dry_run) if callable(self.answer) else self.answer
        if isinstance(out, tuple):
            return out
        return 0, json.dumps(out) + "\n", ""


def applied_line(plan, prior=False, dry=False, confirmed=True):
    calls = written(plan, confirmed=confirmed)
    return {"result": "applied", "lead_id": TL, "calls": calls, "unconfirmed": 0 if confirmed else 1,
            "report": {"memo_id": plan["memo_id"], "lead_id": TL, "result": "applied", "applied": ["add_note"], "skipped": [], "blocked_or_failed": [],
                       "notes_for_review": []}, "lookup": {"status": "matched", "n": 1}}


class ScriptSend(Base):
    SCRIPT = {"apply_engine": "script"}

    def runner_w(self, answer, cfg=None, agent_answer=""):
        r, agent = self.runner(agent_answer, {**self.SCRIPT, **(cfg or {})})
        w = FakeWriter(self.root, answer)
        r.writer = w
        return r, agent, w

    def test_no_model_run_the_plan_is_the_composed_reviewed_payload_and_the_files_are_the_usual_ones(self):
        self.accept()
        self.send()
        r, agent, w = self.runner_w(applied_line)
        self.assertEqual(r.push(), {FULL: "applied"})
        self.assertEqual(agent.runs, [])                                    # no Pi run at all
        (run,) = w.runs
        self.assertFalse(run["prior"])                                      # a first Send: no earlier attempt
        final = json.loads((self.root / "derived" / D.CLIENT / FULL / "payload.apply.json").read_text())
        self.assertEqual(run["plan"], json.loads(json.dumps(C.compose(final, FULL, False))))
        st = self.state()
        self.assertEqual((st["phase"], st["writes_ok"], st["writes_failed"], st["apply_engine"]), ("applied", 4, 0, "script"))
        calls = json.loads((self.root / "derived" / D.CLIENT / FULL / "applied.json").read_text())
        self.assertEqual([c["tool"] for c in calls][:2], ["search_leads", "search_leads"])
        self.assertTrue((self.root / "reviews" / D.CLIENT / "sent" / f"{FULL}.json").exists())
        digest = (self.root / "derived" / D.CLIENT / FULL / "digest.md").read_text()
        self.assertIn("4 change(s) sent to Lofty", digest)
        rows = self.store.load_memo(FULL).rows
        self.assertTrue(all(x.lofty in ("sent", "already") or x.kind == "lead" for x in rows), [(x.kind, x.lofty) for x in rows])

    def test_an_edit_on_the_card_is_what_the_plan_writes(self):
        mv = self.store.load_memo(FULL)
        note_row = next(x for x in mv.rows if x.kind == "note")
        self.store.add_mark(note_row.id, "change", {"notes": "Met him at the open house."})
        for x in mv.rows:
            if x.id != note_row.id:
                self.store.add_mark(x.id, "accept")
        self.send()
        r, _, w = self.runner_w(applied_line)
        r.push()
        self.assertTrue(w.runs[0]["plan"]["notes"][0]["content"].startswith(f"Met him at the open house. [memo {FULL} n-"))

    def test_no_single_lead_back_to_the_queue_with_the_writers_own_name_check(self):
        cands = [{"id": "1", "firstname": "Test", "lastname": "Testerston", "address": "1 A St, Springfield, OR 97321"},
                 {"id": "2", "firstname": "Test", "lastname": "Testerston", "address": None}]
        line = {"result": "no_lead", "lead_id": None, "calls": [{"tool": "search_leads", "args": {"filters": {"key": "Test Testerston"}}, "isError": False, "text": "{}"}],
                "report": {"blocked_or_failed": ["no unique lead match"]}, "lookup": {"status": "several", "n": 2, "named": 2, "candidates": cands}}
        self.accept()
        self.send()
        looked = []
        r, _, _ = self.runner_w(line, {"allowed_lead_ids": [], "lead_lookup": True})
        r.lookup = lambda *a: looked.append(a) or (0, "{}", "")
        self.assertEqual(r.push(), {FULL: "returned"})
        self.assertEqual(looked, [])                                        # no separate pre-Send lookup: the writer's search answered it
        st = self.state()
        self.assertEqual(st["phase"], "held")
        self.assertIn("more than one lead", st["push_error"].lower())
        lc = json.loads((self.root / "derived" / D.CLIENT / FULL / "lead-check.json").read_text())
        self.assertEqual((lc["status"], [c["id"] for c in lc["candidates"]]), ("several", ["1", "2"]))
        self.assertEqual(self.log_lines()[-1]["detail"], RM.MSG_SEVERAL)

    def test_no_lead_at_all_says_so_and_writes_nothing(self):
        line = {"result": "no_lead", "lead_id": None, "calls": [], "report": {}, "lookup": {"status": "not_found", "n": 0}}
        self.accept()
        self.send()
        r, _, _ = self.runner_w(line, {"allowed_lead_ids": [], "lead_lookup": True})
        self.assertEqual(r.push(), {FULL: "returned"})
        self.assertIn("no single lead", self.state()["push_error"])

    def test_a_writer_that_fails_or_answers_garbage_is_apply_failed_with_its_reason(self):
        for answer in [(1, "", "boom"), (0, "not json\n", ""), {"result": "error", "calls": [], "report": {"blocked_or_failed": ["could not read the lead by id"]}}]:
            self.setUp()
            self.accept()
            self.send()
            r, _, _ = self.runner_w(answer)
            self.assertEqual(r.push(), {FULL: "apply_failed"})
            self.assertTrue(self.state()["error"])
        self.assertIn("could not read the lead by id", self.state()["error"])

    def test_a_second_attempt_tells_the_writer_to_check_lofty_first(self):
        self.accept()
        self.send()
        r, _, w = self.runner_w({"result": "error", "calls": [], "report": {}})
        r.push()
        RM.write_json(self.root / "derived" / D.CLIENT / FULL / "state.json", {**self.state(), "phase": "held"})
        self.send()
        r.push()
        self.assertEqual([x["prior"] for x in w.runs], [False, True])

    def test_sent_but_not_seen_on_read_back_is_counted_and_worded(self):
        self.accept()
        self.send()
        r, _, _ = self.runner_w(lambda plan, prior, dry: applied_line(plan, confirmed=False))
        r.push()
        st = self.state()
        self.assertEqual((st["phase"], st["unconfirmed"]), ("applied", 4))
        self.assertIn("not yet seen in Lofty", (self.root / "derived" / D.CLIENT / FULL / "digest.md").read_text())
        rows = self.store.load_memo(FULL).rows
        self.assertIn("unconfirmed", {x.lofty for x in rows})

    def test_the_model_path_is_untouched_when_the_engine_is_not_script(self):
        self.accept()
        self.send()
        r, agent = self.runner(pi_events(good_writes(), {"result": "applied", "lead_id": TL}))
        w = FakeWriter(self.root, applied_line)
        r.writer = w
        self.assertEqual(r.push(), {FULL: "applied"})
        self.assertEqual((len(agent.runs), w.runs), (1, []))

    def test_a_dry_send_writes_nothing_and_changes_no_state(self):
        self.accept()
        before = self.state()
        r, _, w = self.runner_w(lambda plan, prior, dry: {**applied_line(plan), "calls": [{**c, "dry_run": True} if c["tool"].startswith("manage_") else c
                                                                                        for c in written(plan)]})
        text = r.dry_send(FULL)
        self.assertTrue(w.runs[0]["dry_run"])
        self.assertIn("dry run, nothing written", text)
        self.assertIn("manage_tasks.create (would write)", text)
        self.assertEqual(self.state(), before)
        self.assertEqual(json.loads((self.root / "derived" / D.CLIENT / FULL / "applied.json").read_text()), [])   # the demo's empty file, untouched

    def test_prior_attempt_sees_the_files_and_the_send_log(self):
        r, _, _ = self.runner_w(applied_line)
        out = self.root / "derived" / D.CLIENT / FULL
        self.assertFalse(r.prior_attempt(FULL, out))
        (self.root / "reviews" / D.CLIENT).mkdir(parents=True, exist_ok=True)
        (self.root / "reviews" / D.CLIENT / "push.log.jsonl").write_text(json.dumps({"memo_id": FULL, "result": "apply_failed"}) + "\n")
        self.assertTrue(r.prior_attempt(FULL, out))

    def test_the_admin_report_says_script_and_ignores_an_earlier_model_attempts_usage(self):
        import runs_report as RR
        out = self.root / "derived" / D.CLIENT / FULL
        (out / "usage.apply.json").write_text(json.dumps({"runs": [{"wall_s": 140.0, "totals": {"turns": 6, "output": 2400}, "calls": []}]}))
        self.accept()
        self.send()
        r, _, _ = self.runner_w(lambda plan, prior, dry: applied_line(plan, confirmed=False))
        r.push()
        d = RR.Data(self.root, D.CLIENT)
        line = next(x for x in RR.runs(d, 20).splitlines() if x.startswith(FULL))
        self.assertNotIn("140s", line)
        self.assertIn("s*", line)
        text = RR.memo(d, FULL)
        self.assertIn("SEND by the script, no model", text)
        self.assertIn("not yet seen on read-back", text)
        self.assertNotIn("APPLY run", text)

    def test_the_sent_history_shows_an_unconfirmed_item_in_words(self):
        import web as W
        self.accept()
        self.send()
        r, _, _ = self.runner_w(lambda plan, prior, dry: applied_line(plan, confirmed=False))
        r.push()
        from zoneinfo import ZoneInfo
        day = self.store.load_memo(FULL).done_at.astimezone(ZoneInfo(self.store.tz)).date()
        page = W.render_page(self.store, day=day, today=day)
        self.assertIn("not yet seen there when read back", page)

    def test_clean_calls_keeps_only_the_known_shape(self):
        got = RM.Runner.clean_calls([{"tool": "manage_leads", "args": {"action": "add_note"}, "isError": 0, "text": "x" * 900, "confirmed": False, "evil": 1},
                                     {"tool": 5, "args": {}}, "junk", {"tool": "search_leads", "args": {}, "read_contact": {"phones": [1], "emails": []}}])
        self.assertEqual(got[0], {"tool": "manage_leads", "args": {"action": "add_note"}, "isError": False, "text": "x" * 600, "confirmed": False})
        self.assertEqual(len(got), 2)
        self.assertNotIn("read_contact", got[1])


if __name__ == "__main__":
    unittest.main()
