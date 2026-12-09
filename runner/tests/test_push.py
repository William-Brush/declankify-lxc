"""The client's Send, on the runner's side: requests in the outbox become reviewed payloads, applied once per memo. Made-up data only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_push.py" -v

No Pi, no model, no Lofty: the agent is a function that returns the JSON events Pi would have printed.
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(BUNDLE / "review"))
sys.path.insert(0, str(BUNDLE / "review" / "tests"))
import demo_data as D  # noqa: E402
import payload as P  # noqa: E402
import review as RV  # noqa: E402
import run_memos as RM  # noqa: E402

TL = "100001"
FULL = "DEMO-20261127-1800-100010"        # the test lead's name heard wrong; six items
OTHER = "DEMO-20261127-1900-100011"       # a second queued memo: one reminder
DUE = "2026-12-02T09:00:00-08:00"
# the bounce message names the name that was looked for (FULL's lead is the test lead heard wrong)
NOTHING = RM.nothing_message({"lead": {"firstname": "Test", "lastname": "Testerston"}})


def pi_events(calls, report=None, stop="stop"):
    """What `pi --mode json` prints: a start and an end per tool call, then the assistant's last message."""
    ev = []
    for i, c in enumerate(calls):
        name = f"mcp__lofty__{c['tool']}"
        ev.append({"type": "tool_execution_start", "toolCallId": f"t{i}", "toolName": name, "args": c["args"]})
        ev.append({"type": "tool_execution_end", "toolCallId": f"t{i}", "toolName": name, "isError": c.get("error", False),
                   "result": {"content": [{"type": "text", "text": c.get("text", "ok")}]}})
    if report is not None:
        ev.append({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": json.dumps(report)}], "stopReason": stop}})
    return "\n".join(json.dumps(e) for e in ev)


def good_writes(memo_id=FULL, lead_id=TL):
    return [{"tool": "manage_leads", "args": {"action": "add_note", "lead_id": lead_id, "fields": {"content": f"x [memo {memo_id}]"}}},
            {"tool": "manage_tasks", "args": {"action": "create", "fields": {"leadId": lead_id, "endAt": DUE}}}]


class FakeAgent:
    """Records what the apply run was given, and answers with canned events."""

    def __init__(self, answer):
        self.answer, self.runs, self.seen_payloads = answer, [], []

    def __call__(self, args):
        self.runs.append(args)
        pa = next((a for a in args if isinstance(a, str) and a.startswith("@/out/")), None)
        if pa:
            memo = pa.split("/")[2]
            self.seen_payloads.append(json.loads((self.root / "derived" / D.CLIENT / memo / "payload.apply.json").read_text()))
        out = self.answer(len(self.runs)) if callable(self.answer) else self.answer
        if isinstance(out, Exception):
            raise out
        return 0, out, ""


class Base(unittest.TestCase):
    CFG = {"apply_mode": "hold", "allowed_lead_ids": [TL], "timezone": "America/Los_Angeles"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D._fresh(Path(self.tmp.name))
        (self.root / "pi" / f"agent-{D.CLIENT}").mkdir(parents=True)
        D.write_memo(self.root, FULL, "2026-11-28T02:00:00+00:00",
                     {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T02:01:00+00:00"},
                     D.payload(D.lead("Test", "Testerston", phonenumber="555-0142"),
                               [D.prop("sell", "100 Sample Road", "wants to list", bd=3, value=700000)],
                               "Met Test Testerston today.",
                               [D.reminder(DUE, "Call Test Testerston about the listing", "call him about the listing on Wednesday"),
                                D.reminder("2026-12-05T09:00:00-08:00", "Send the agreement", "send the agreement on Saturday")],
                               ["Heard the name only once."]), [])
        D.write_memo(self.root, OTHER, "2026-11-28T03:00:00+00:00",
                     {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T03:01:00+00:00"},
                     D.payload(D.lead("Test", "Testerson"), [], None, [D.reminder(DUE, "Call Test Testerson", "call him on Wednesday")]), [])
        self.store = RV.Store(D.CLIENT, self.root, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, answer, cfg=None):
        agent = FakeAgent(answer)
        agent.root = self.root
        return RM.Runner(D.CLIENT, {**self.CFG, **(cfg or {})}, self.root, self.root, agent=agent, log=lambda *_: None), agent

    def state(self, memo=FULL):
        return json.loads((self.root / "derived" / D.CLIENT / memo / "state.json").read_text())

    def accept(self, memo=FULL):
        for r in self.store.load_memo(memo).rows:
            self.store.add_mark(r.id, "accept")

    def send(self):
        return self.store.send(by="client")

    def outbox(self):
        return sorted(p.name for p in self.store.outbox.glob("*.json")) if self.store.outbox.exists() else []

    def log_lines(self):
        f = self.root / "reviews" / D.CLIENT / "push.log.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


class ReviewedMemoGoesToLofty(Base):
    def test_the_reviewed_payload_is_what_the_agent_is_given_and_payload_json_is_untouched(self):
        heard = (self.root / "derived" / D.CLIENT / FULL / "payload.json").read_bytes()
        self.accept()
        self.store.add_mark(f"{FULL}:name:0", "change", {"firstname": "Test", "lastname": "Testerson"}, now=__import__("datetime").datetime(2029, 1, 1, tzinfo=__import__("datetime").timezone.utc))
        rows = {r.id.split(":", 1)[1]: r for r in self.store.load_memo(FULL).rows}
        self.store.add_mark(rows["note:0"].id, "change", {"notes": "Met Test Testerson today."})
        self.store.add_mark(rows["reminder:0"].id, "change", {"title": "Call Test Testerson about the listing"})
        self.store.add_mark(rows["reminder:1"].id, "delete")
        self.accept_after_fix = [self.store.add_mark(r.id, "accept") for r in self.store.load_memo(FULL).rows if r.mark is None]
        self.assertEqual(self.send()["queued"], [FULL])
        runner, agent = self.runner(pi_events(good_writes(), {"memo_id": FULL, "lead_id": TL, "result": "applied"}))
        self.assertEqual(runner.push(), {FULL: "applied"})
        seen = agent.seen_payloads[0]
        self.assertEqual((seen["lead"]["firstname"], seen["lead"]["lastname"]), ("Test", "Testerson"))     # the fixed name
        self.assertEqual(seen["notes"], "Met Test Testerson today.")
        self.assertEqual([r["title"] for r in seen["reminders"]], ["Call Test Testerson about the listing"])   # the deleted one is gone
        self.assertNotIn("review_notes", seen)                                                              # they never go to Lofty
        self.assertEqual((self.root / "derived" / D.CLIENT / FULL / "payload.json").read_bytes(), heard)    # what was heard is kept as heard
        self.assertEqual(self.state()["phase"], "applied")
        self.assertEqual(self.outbox(), [])
        self.assertTrue((self.root / "reviews" / D.CLIENT / "sent" / f"{FULL}.json").exists())
        self.assertEqual([x["result"] for x in self.log_lines()], ["applied"])
        self.assertEqual(len(agent.runs), 1)

    def test_what_was_sent_is_what_the_history_shows(self):
        self.accept()
        self.send()
        runner, _ = self.runner(pi_events(good_writes(), {"memo_id": FULL, "lead_id": TL, "result": "applied"}))
        runner.push()
        mv = RV.Store(D.CLIENT, self.root, self.root).load_memo(FULL)
        self.assertEqual(mv.phase, "applied")
        self.assertTrue(all(r.mark is None for r in mv.rows))          # the marks are spent
        self.assertEqual(mv.lead_id, TL)
        self.assertEqual(len(mv.rows), 5)

    def test_only_the_memos_in_the_outbox_are_touched_oldest_first(self):
        self.accept(FULL)
        self.accept(OTHER)
        self.send()
        order = []
        runner, agent = self.runner(lambda n: pi_events(good_writes(), {"result": "applied"}))
        results = runner.push()
        self.assertEqual(list(results), [FULL, OTHER])
        self.assertEqual(len(agent.runs), 2)                           # one apply run per memo, never one run over several


class NothingToWrite(Base):
    def test_everything_deleted_is_dismissed_with_no_agent_run(self):
        for r in self.store.load_memo(FULL).rows:
            self.store.add_mark(r.id, "delete")
        self.send()
        runner, agent = self.runner(pi_events([]))
        self.assertEqual(runner.push(), {FULL: "dismissed"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(self.state()["phase"], "dismissed")
        self.assertIn("removed by the client", (self.root / "derived" / D.CLIENT / FULL / "digest.md").read_text())
        self.assertNotIn(FULL, [i.memo.memo_id for i in self.store.queue()])
        self.assertNotIn(FULL, [m.memo_id for m in self.store.open_memos()])        # gone from the queue and from "needs a look"

    def test_a_push_that_wrote_nothing_goes_back_to_the_queue_with_a_reason(self):
        """Will's scenario: the name was heard wrong and matches no lead. That must not read as 'sent'."""
        self.accept()
        self.send()
        no_match = {"memo_id": FULL, "lead_id": None, "result": "nothing_applied", "blocked_or_failed": ["no unique lead match: 'Test Testerston', 0 leads"]}
        runner, agent = self.runner(pi_events([{"tool": "search_leads", "args": {"filters": {"key": "Test Testerston"}}}], no_match))
        self.assertEqual(runner.push(), {FULL: "returned"})
        st = self.state()
        self.assertEqual(st["phase"], "held")
        self.assertEqual(st["push_error"], NOTHING)
        log = [json.loads(x) for x in (self.root / "reviews" / D.CLIENT / "push.log.jsonl").read_text().splitlines()][-1]
        self.assertEqual((log["result"], log["detail"]), ("returned", RM.MSG_NOTHING))             # push.log keeps no client words: no name in it
        self.assertNotIn("Testerston", json.dumps(log))
        self.assertFalse((self.root / "reviews" / D.CLIENT / "sent" / f"{FULL}.json").exists())    # not consumed: the marks still stand
        item = next(i for i in RV.Store(D.CLIENT, self.root, self.root).queue() if i.memo.memo_id == FULL)
        self.assertEqual((item.ready, item.memo.push_error), (True, NOTHING))               # ready to send again once the name is fixed
        self.assertNotIn(FULL, [m.memo_id for g in self.store.day_list(date(2026, 11, 27)).leads for m in g.memos])   # not in "Sent"
        self.assertEqual(self.outbox(), [])

    def test_after_fixing_the_name_the_returned_memo_can_be_sent_and_goes_through(self):
        self.accept()
        self.send()
        runner, _ = self.runner(pi_events([], {"memo_id": FULL, "result": "nothing_applied", "blocked_or_failed": ["no unique lead match"]}))
        runner.push()
        store = RV.Store(D.CLIENT, self.root, self.root)
        store.add_mark(f"{FULL}:name:0", "change", {"firstname": "Test", "lastname": "Testerson"})
        for r in store.load_memo(FULL).rows:
            if r.mark is None:
                store.add_mark(r.id, "accept")
        store.add_mark(f"{FULL}:reminder:0", "change", {"title": "Call Test Testerson about the listing"})
        store.add_mark(f"{FULL}:note:0", "change", {"notes": "Met Test Testerson today."})
        self.assertTrue(next(i for i in store.queue() if i.memo.memo_id == FULL).ready)
        store.send(by="client")
        runner2, agent2 = self.runner(pi_events(good_writes(), {"memo_id": FULL, "lead_id": TL, "result": "applied"}))
        self.assertEqual(runner2.push(), {FULL: "applied"})
        self.assertEqual(agent2.seen_payloads[0]["lead"]["lastname"], "Testerson")
        self.assertIsNone(self.state()["push_error"])

    def test_a_rerun_that_finds_it_already_in_lofty_counts_as_sent(self):
        self.accept()
        self.send()
        report = {"memo_id": FULL, "lead_id": TL, "result": "nothing_applied", "skipped": ["already applied: found the [memo tag]"]}
        runner, _ = self.runner(pi_events([], report))
        self.assertEqual(runner.push(), {FULL: "applied"})
        self.assertTrue(self.state()["already_applied"])

    def test_every_write_refused_needs_a_person_and_is_not_sent(self):
        self.accept()
        self.send()
        refused = [{"tool": "manage_leads", "args": {"action": "add_note", "lead_id": "999", "fields": {"content": "x"}}, "error": True, "text": "lead not allowed"}]
        runner, _ = self.runner(pi_events(refused, {"memo_id": FULL, "result": "nothing_applied", "blocked_or_failed": ["blocked"]}))
        self.assertEqual(runner.push(), {FULL: "apply_failed"})
        self.assertEqual(self.state()["phase"], "apply_failed")
        self.assertEqual(self.state()["error"], RM.MSG_REFUSED)
        self.assertIn(FULL, [m.memo_id for m in self.store.open_memos()])             # under "Needs a look"
        self.assertEqual(self.store.days_with_changes(), [])                          # never under "Sent"

    def test_when_the_guard_says_no_lead_was_confirmed_the_memo_goes_back_to_the_queue_not_to_needs_a_look(self):
        """Pin mode: the name search found no single lead, so every write was refused by the guard. The name is the likely cause."""
        self.accept()
        self.send()
        calls = [{"tool": "manage_leads", "args": {"action": "add_note", "lead_id": "100001", "fields": {"content": "x"}}, "error": True,
                  "text": "lofty-guard: no lead has been confirmed for this memo yet: search for the lead by name"}]
        runner, _ = self.runner(pi_events(calls, {"memo_id": FULL, "result": "nothing_applied"}), cfg={"allowed_lead_ids": []})
        self.assertEqual(runner.push(), {FULL: "returned"})
        self.assertEqual((self.state()["phase"], self.state()["push_error"]), ("held", NOTHING))

    def test_a_write_to_a_different_lead_than_the_confirmed_one_still_needs_a_person(self):
        self.accept()
        self.send()
        calls = [{"tool": "manage_leads", "args": {"action": "add_note", "lead_id": "999", "fields": {"content": "x"}}, "error": True,
                  "text": "lofty-guard: lead 999 is not the lead this memo was confirmed for"}]
        runner, _ = self.runner(pi_events(calls, {"memo_id": FULL, "result": "nothing_applied"}), cfg={"allowed_lead_ids": []})
        self.assertEqual(runner.push(), {FULL: "apply_failed"})

    def test_a_partly_refused_memo_is_sent_with_the_refusal_flagged(self):
        self.accept()
        self.send()
        calls = good_writes()
        calls[0]["error"], calls[0]["text"] = True, "The Lofty API returned HTTP 403"
        runner, _ = self.runner(pi_events(calls, {"memo_id": FULL, "lead_id": TL, "result": "partial"}))
        self.assertEqual(runner.push(), {FULL: "applied"})
        self.assertEqual((self.state()["writes_ok"], self.state()["writes_failed"]), (1, 1))


class RefusedBeforeTheAgentRuns(Base):
    def assert_refused(self, expect, **kw):
        runner, agent = self.runner(pi_events(good_writes(), {"result": "applied"}), **kw)
        self.assertEqual(runner.push(), {FULL: "rejected"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(self.state()["phase"], "held")                              # back in the queue
        self.assertEqual(self.state()["push_error"], expect)
        self.assertEqual(self.outbox(), [])                                          # the request does not loop
        self.assertEqual(self.log_lines()[-1]["result"], "rejected")

    def test_the_payload_was_rewritten_after_the_client_looked(self):
        self.accept()
        self.send()
        pl = self.root / "derived" / D.CLIENT / FULL / "payload.json"
        pl.write_text(pl.read_text() + " ")                                          # `--retry` re-extracted in between
        self.assert_refused(RM.MSG_PAYLOAD_CHANGED)

    def test_the_marks_changed_after_send(self):
        self.accept()
        self.send()
        self.store.add_mark(f"{FULL}:note:0", "delete")                              # e.g. from the command line
        self.assert_refused(RM.MSG_MARKS_CHANGED)

    def test_a_request_for_a_memo_that_was_not_fully_looked_at_is_refused(self):
        self.accept()
        self.store.add_mark(f"{FULL}:note:0", "clear")
        forged = {"memo_id": FULL, "payload_sha": self.store.payload_sha(FULL), "marks_sha": self.store.marks_sha(FULL), "queued_at": "2026-11-28T10:00:00+00:00"}
        self.store.outbox.mkdir(parents=True)
        (self.store.outbox / f"{FULL}.json").write_text(json.dumps(forged))
        self.assert_refused("Not everything was looked at (1 still to look at). Please look again and send again.")

    def test_with_no_fixed_list_the_guard_is_told_the_reviewed_name_and_nothing_is_refused_for_it(self):
        """Pin mode: allowed_lead_ids is empty by default; the guard gets the name the client saw (a fix included) and pins by it."""
        self.accept()
        self.store.add_mark(f"{FULL}:name:0", "change", {"firstname": "Test", "lastname": "Testerson"})
        for r in self.store.load_memo(FULL).rows:
            if r.mark is None:
                self.store.add_mark(r.id, "accept")
        self.store.add_mark(f"{FULL}:note:0", "change", {"notes": "Met Test Testerson today."})
        self.store.add_mark(f"{FULL}:reminder:0", "change", {"title": "Call Test Testerson about the listing"})
        self.assertTrue(next(i for i in self.store.queue() if i.memo.memo_id == FULL).ready)
        self.send()
        runner, agent = self.runner(pi_events(good_writes(), {"memo_id": FULL, "lead_id": TL, "result": "applied"}), cfg={"allowed_lead_ids": []})
        self.assertEqual(runner.push(), {FULL: "applied"})
        guard = json.loads((self.root / "pi" / f"agent-{D.CLIENT}" / "lofty-guard.json").read_text())
        self.assertEqual((guard["allowedLeadIds"], guard["leadName"]), ([], {"firstname": "Test", "lastname": "Testerson"}))
        self.assertEqual(len(agent.runs), 1)

    def test_every_lead_a_memo_was_written_to_is_logged_with_whether_it_is_new(self):
        self.accept(FULL)
        self.accept(OTHER)
        self.send()
        runner, _ = self.runner(lambda n: pi_events(good_writes(lead_id=TL if n == 1 else "100002"), {"result": "applied"}), cfg={"allowed_lead_ids": []})
        runner.push()
        lines = [json.loads(x) for x in (self.root / "reviews" / D.CLIENT / "leads.log.jsonl").read_text().splitlines()]
        self.assertEqual([(x["memo_id"], x["lead_id"], x["new"]) for x in lines], [(FULL, TL, True), (OTHER, "100002", True)])
        self.assertFalse(any("name" in x or "note" in x for x in lines))                 # ids only: nothing the client said

    def test_a_second_memo_for_a_lead_already_seen_is_not_new(self):
        self.accept(FULL)
        self.send()
        runner, _ = self.runner(pi_events(good_writes(), {"result": "applied"}), cfg={"allowed_lead_ids": []})
        runner.push()
        self.accept(OTHER)
        self.send()
        runner2, _ = self.runner(pi_events(good_writes(OTHER), {"result": "applied"}), cfg={"allowed_lead_ids": []})
        runner2.push()
        lines = [json.loads(x) for x in (self.root / "reviews" / D.CLIENT / "leads.log.jsonl").read_text().splitlines()]
        self.assertEqual([x["new"] for x in lines], [True, False])

    def test_a_garbled_request_is_dropped_without_touching_the_memo(self):
        self.store.outbox.mkdir(parents=True)
        (self.store.outbox / f"{FULL}.json").write_text("{not json")
        runner, agent = self.runner(pi_events([]))
        self.assertEqual(runner.push(), {FULL: "rejected"})
        self.assertEqual((agent.runs, self.state()["phase"]), ([], "held"))
        self.assertEqual(self.outbox(), [])

    def test_a_request_for_a_memo_that_is_no_longer_held_is_skipped(self):
        self.accept()
        self.send()
        st = self.root / "derived" / D.CLIENT / FULL / "state.json"
        st.write_text(json.dumps({**self.state(), "phase": "applied"}))
        runner, agent = self.runner(pi_events([]))
        self.assertEqual(runner.push(), {FULL: "skipped"})
        self.assertEqual(agent.runs, [])

    def test_a_crash_in_one_memo_does_not_stop_the_next_and_does_not_loop(self):
        self.accept(FULL)
        self.accept(OTHER)
        self.send()
        runner, agent = self.runner(lambda n: RuntimeError("boom") if n == 1 else pi_events(good_writes(OTHER), {"result": "applied"}))
        results = runner.push()
        self.assertEqual(results, {FULL: "runner_error", OTHER: "applied"})
        self.assertEqual(self.outbox(), [])


class ThroughTheCommandLine(Base):
    def cli(self, *extra):
        argv = ["--client", D.CLIENT, "--data-dir", str(self.root), "--home-dir", str(self.root), *extra]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = RM.main(argv)
        return code, buf.getvalue()

    def test_push_with_nothing_waiting_says_so(self):
        self.assertEqual(self.cli("--push"), (0, "(nothing in the outbox)\n"))

    def test_without_the_review_folder_nothing_is_sent_and_the_request_waits(self):
        self.accept()
        self.send()
        runner, agent = self.runner(pi_events(good_writes(), {"result": "applied"}))
        with mock.patch.object(RM, "RV", None):
            self.assertEqual(runner.push(), {})
        self.assertEqual((agent.runs, self.outbox(), self.state()["phase"]), ([], [f"{FULL}.json"], "held"))    # waits; extraction is not affected
        self.assertEqual(runner.push(), {FULL: "applied"})                                                      # and goes once review/ is there

    def test_a_normal_run_sends_what_the_client_sent_before_it_looks_for_new_memos(self):
        self.accept()
        self.send()
        (self.root / "clients" / f"{D.CLIENT}.json").write_text(json.dumps(self.CFG))
        answer = pi_events(good_writes(), {"memo_id": FULL, "lead_id": TL, "result": "applied"})
        with mock.patch.object(RM.Runner, "run_agent", lambda self_, args: (0, answer, "")):
            code, _ = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.state()["phase"], "applied")

    def test_a_send_pressed_while_the_runner_is_extracting_goes_out_in_the_same_run(self):
        def extracting(runner_self, *a, **k):
            self.accept()                       # the client looks it over and presses Send while new memos are being extracted
            self.send()
            return {}
        (self.root / "clients" / f"{D.CLIENT}.json").write_text(json.dumps(self.CFG))
        answer = pi_events(good_writes(), {"memo_id": FULL, "lead_id": TL, "result": "applied"})
        with mock.patch.object(RM.Runner, "run_pending", extracting), \
             mock.patch.object(RM.Runner, "run_agent", lambda self_, args: (0, answer, "")):
            code, _ = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(self.state()["phase"], "applied")
        self.assertEqual(self.outbox(), [])

    def test_list_marks_a_memo_waiting_for_the_runner(self):
        self.accept()
        self.send()
        runner, _ = self.runner(pi_events([]))
        self.assertTrue(any(FULL in line and "waiting for the runner" in line for line in runner.listing()))


class Revalidate(unittest.TestCase):
    CTX = P.Context("DEMO-20261127-1800-100010", date(2026, 11, 27), "America/Los_Angeles", "09:00", "memo_id")

    def payload(self, **over):
        pl = D.payload(D.lead("Test", "Testerson"), [D.prop("sell", "100 Sample Road", "wants to list", bd=3)], "A note.",
                       [D.reminder(DUE, "Call Test Testerson", "call him on Wednesday")], ["a doubt"])
        pl.update(over)
        return pl

    def test_a_name_that_is_not_in_any_transcript_is_fine(self):
        pl = self.payload()
        pl["lead"]["lastname"] = "Corrected"                    # no transcript is passed at all
        self.assertEqual(P.revalidate(pl, self.CTX).payload["lead"]["lastname"], "Corrected")

    def test_a_payload_that_normalise_produced_comes_back_the_same(self):
        transcript = "Met Test Testerson. Call him on Wednesday. 100 Sample Road wants to list. A note."
        first = P.normalise(self.payload(), self.CTX, transcript).payload
        again = P.revalidate(first, self.CTX).payload
        self.assertEqual({k: v for k, v in again.items() if k != "review_notes"}, {k: v for k, v in first.items() if k != "review_notes"})

    def test_the_time_zone_rule_still_applies_to_an_edited_time(self):
        pl = self.payload(reminders=[D.reminder("2026-12-04T14:00:00-07:00", "Call Test Testerson", "call him")])
        checked = P.revalidate(pl, self.CTX)
        self.assertEqual(checked.payload["reminders"][0]["timedueby"], "2026-12-04T14:00:00-08:00")
        self.assertTrue(any("corrected" in n for n in checked.notes_added))

    def test_what_cannot_be_sent_is_refused(self):
        bad = [self.payload(lead=D.lead(None, "Testerson")), self.payload(lead=D.lead("A" * 31)), self.payload(lead=D.lead("Test", "B" * 31)),
               self.payload(properties=[D.prop("rent", "1 Sample Road")]), self.payload(reminders=[D.reminder(DUE, "", "call him")]),
               self.payload(reminders=[D.reminder(DUE, "Call", None)]), []]
        for pl in bad:
            with self.assertRaises(P.PayloadError, msg=str(pl)[:80]):
                P.revalidate(pl, self.CTX)

    def test_has_content_ignores_the_name(self):
        self.assertTrue(P.has_content(self.payload()))
        self.assertFalse(P.has_content(self.payload(properties=[], notes=None, reminders=[])))
        self.assertTrue(P.has_content(self.payload(properties=[], notes=None, reminders=[], lead=D.lead("Test", "T", email="t@example.test"))))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------------------------------
# D18 (Will, 2026-12-03): an empty recording leaves the queue on Run even with no name; Remove takes one recording off, nothing sent

EMPTY = "DEMO-20261128-0416-100020"     # a recording made by accident: no name heard, nothing to add


class RemoveAndEmpty(Base):
    def setUp(self):
        super().setUp()
        D.write_memo(self.root, EMPTY, "2026-11-28T04:16:00+00:00",
                     {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T04:17:00+00:00",
                      "blocking": ["no lead name was found in the memo"]},
                     D.payload(D.lead(None), [], None, [], ["Transcript reads only 'action button just talks.'"]), [])

    def no_lookup_or_write(self, runner):
        boom = mock.Mock(side_effect=AssertionError("reached a lookup or a write"))
        runner.lookup_lead = runner.apply = runner.writer = runner.preflight = boom
        return boom

    def test_wills_empty_recording_with_no_name_is_dismissed_on_run_not_refused_for_the_name(self):
        self.assertEqual(self.send()["queued"], [EMPTY])                 # nothing to look at, so it is ready with no name
        runner, agent = self.runner(pi_events(good_writes()))
        boom = self.no_lookup_or_write(runner)
        self.assertEqual(runner.push(), {EMPTY: "dismissed"})
        self.assertEqual((agent.runs, boom.call_count), ([], 0))
        st = self.state(EMPTY)
        self.assertEqual(st["phase"], "dismissed")
        self.assertIsNone(st.get("push_error"))
        self.assertNotIn(EMPTY, [i.memo.memo_id for i in self.store.queue()])
        self.assertEqual(self.log_lines()[-1]["result"], "dismissed")

    def test_a_removed_recording_with_real_content_is_dismissed_and_never_reaches_a_lookup_or_a_write(self):
        self.store.remove(FULL)
        self.assertEqual(self.outbox(), [f"{FULL}.json"])               # OTHER is not sent
        runner, agent = self.runner(pi_events(good_writes()), cfg={"allowed_lead_ids": [], "lead_lookup": True})
        boom = self.no_lookup_or_write(runner)
        self.assertEqual(runner.push(), {FULL: "dismissed"})
        self.assertEqual((agent.runs, boom.call_count), ([], 0))
        st = self.state()
        self.assertEqual((st["phase"], st["reason"]), ("dismissed", "removed from the queue by the client"))
        self.assertIn("removed from the queue", (self.root / "derived" / D.CLIENT / FULL / "digest.md").read_text())
        sent = json.loads((self.store.sent / f"{FULL}.json").read_text())
        self.assertEqual(sent["result"], "dismissed")
        self.assertFalse(P.has_content(sent["applied_payload"]))
        self.assertEqual(self.log_lines()[-1], {**self.log_lines()[-1], "memo_id": FULL, "result": "dismissed", "detail": "removed from the queue"})
        self.assertEqual(self.state(OTHER)["phase"], "held")
        self.assertEqual(self.outbox(), [])

    def test_with_the_script_engine_a_removed_recording_never_starts_the_writer(self):
        self.accept()                                                   # every item accepted, then the whole recording removed anyway
        self.store.remove(FULL)
        runner, agent = self.runner(pi_events(good_writes()), cfg={"apply_engine": "script"})
        boom = self.no_lookup_or_write(runner)
        self.assertEqual(runner.push(), {FULL: "dismissed"})
        self.assertEqual((agent.runs, boom.call_count), ([], 0))
        self.assertFalse((self.root / "derived" / D.CLIENT / FULL / "apply-plan.json").exists())

    def test_a_remove_flag_without_the_clients_mark_is_refused_and_nothing_runs(self):
        self.accept()
        self.send()
        f = self.store.outbox / f"{FULL}.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "remove": True}))     # forged: the flag alone
        runner, agent = self.runner(pi_events(good_writes()))
        boom = self.no_lookup_or_write(runner)
        self.assertEqual(runner.push()[FULL], "rejected")              # (the empty recording, also ready, is dismissed beside it)
        self.assertEqual((agent.runs, boom.call_count), ([], 0))
        self.assertEqual((self.state()["phase"], self.state()["push_error"]), ("held", RM.MSG_NOT_REMOVED))

    def test_a_remove_made_before_a_re_extraction_is_refused_and_the_recording_comes_back(self):
        self.store.remove(FULL)
        path = self.root / "derived" / D.CLIENT / FULL / "payload.json"
        pl = json.loads(path.read_text())
        pl["notes"] = "Heard again, differently."
        path.write_text(json.dumps(pl))
        runner, agent = self.runner(pi_events(good_writes()))
        self.assertEqual(runner.push(), {FULL: "rejected"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(self.state()["push_error"], RM.MSG_PAYLOAD_CHANGED)
        self.assertIn(FULL, [i.memo.memo_id for i in self.store.queue()])   # back on the list, to look at again

    def test_nothing_to_write_falls_through_to_revalidate_on_any_odd_shape(self):
        self.assertTrue(RM.nothing_to_write({"lead": {"firstname": None}, "properties": [], "notes": None, "reminders": []}))
        self.assertTrue(RM.nothing_to_write({}))
        for odd in (None, [], "x", {"lead": "Test"}, {"properties": "1 Sample Road"}, {"reminders": {"a": 1}}, {"notes": ["a"]}):
            self.assertFalse(RM.nothing_to_write(odd), odd)
        self.assertFalse(RM.nothing_to_write({"lead": {"firstname": None}, "reminders": [D.reminder(DUE, "Call", "call him")]}))
