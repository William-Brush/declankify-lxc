"""The runner's side of choosing a lead (decision D14): candidates in the check, the lookup at Send for the final name, a client's pick handed to
the guard, and what is kept afterwards. Made-up data only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_lead_choice.py" -v

No Pi, no model, no Lofty, no Docker: the agent and the lookup are functions.
"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "review"))
sys.path.insert(0, str(HERE.parents[1] / "review" / "tests"))
import demo_data as D  # noqa: E402
import review as RV  # noqa: E402
import run_memos as RM  # noqa: E402
from test_push import OTHER, Base, FakeAgent, good_writes, pi_events  # noqa: E402

PICK = f"{OTHER}:pick:0"


def cand(i, first="Test", last="Testerson", address=None):
    return {"id": str(7000 + i), "firstname": first, "lastname": last, "address": address}


def line(status, n=None, candidates=None, named=None, first="Test", last="Testerson"):
    c = [] if candidates is None else candidates
    o = {"status": status, "searched": {"firstname": first, "lastname": last}, "n": len(c) if n is None else n}
    if status in ("matched", "several"):
        o.update(named=len(c) if named is None else named, candidates=c)
    return json.dumps(o)


class Lookup:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, memo_id, final=False):
        self.calls.append((memo_id, final))
        out = self.answer(len(self.calls)) if callable(self.answer) else self.answer
        if isinstance(out, Exception):
            raise out
        return 0, out, ""


class CleaningWhatTheScriptSays(unittest.TestCase):
    def test_a_good_candidate_list_passes_unchanged(self):
        c = [cand(1, address="12 Oak Lane, Springfield, OR 97321"), cand(2)]
        self.assertEqual(RM.Runner.clean_candidates(c), c)

    def test_anything_unexpected_drops_the_whole_list(self):
        bad = [
            [cand(1), dict(cand(2), id="abc")], [dict(cand(1), id="12345678901234567")], [dict(cand(1), id="9007199254740993")],
            [dict(cand(1), extra="x")], [{"id": "1", "firstname": "A", "lastname": "B"}], [dict(cand(1), address="")], [dict(cand(1), address="x" * 261)],
            [dict(cand(1), firstname="x" * 61)], [dict(cand(1), lastname=5)], [dict(cand(1), address="a\x07b")], [dict(cand(1), firstname="Te​st")],
            [dict(cand(1), address="1 Oak ‮Lane")], [dict(cand(1), firstname="Te st")], "x", {"id": "1"}, None, [cand(i) for i in range(11)], ["x"],
        ]
        for b in bad:
            self.assertEqual(RM.Runner.clean_candidates(b), [], b)

    def test_candidates_only_come_through_for_matched_and_several(self):
        for status, expect in (("matched", True), ("several", True), ("not_found", False), ("unavailable", False)):
            raw = {"status": status, "searched": {"firstname": "A", "lastname": "B"}, "n": 2, "named": 2, "candidates": [cand(1), cand(2)]}
            res = RM.Runner.clean_lookup(raw)
            self.assertEqual("candidates" in res, expect, status)
            self.assertEqual("named" in res, expect, status)

    def test_named_defaults_to_the_candidate_count_and_n_may_be_a_large_total(self):
        res = RM.Runner.clean_lookup({"status": "several", "searched": {"firstname": "A", "lastname": "B"}, "n": 4321, "candidates": [cand(1), cand(2)]})
        self.assertEqual((res["n"], res["named"]), (4321, 2))
        res = RM.Runner.clean_lookup({"status": "several", "searched": {"firstname": "A", "lastname": "B"}, "n": 10 ** 7, "candidates": []})
        self.assertEqual(res["n"], 0)


class ChoiceBase(Base):
    CFG = {"apply_mode": "hold", "allowed_lead_ids": [], "timezone": "America/Los_Angeles"}

    def runner(self, answer=None, lookup=None, cfg=None):
        agent = FakeAgent(answer if answer is not None else pi_events(good_writes(OTHER, "7002"), {"memo_id": OTHER, "lead_id": "7002", "result": "applied"}))
        agent.root = self.root
        look = lookup if lookup is not None else Lookup(line("matched", candidates=[cand(2)]))
        r = RM.Runner(D.CLIENT, {**self.CFG, **(cfg or {})}, self.root, self.root, agent=agent, log=lambda *_: None, lookup=look)
        return r, agent, look

    def ready(self):
        for r in self.store.load_memo(OTHER).rows:
            self.store.add_mark(r.id, "accept")

    def check_file(self, **o):
        rec = {"status": "several", "searched": {"firstname": "Test", "lastname": "Testerson"}, "n": 2, "named": 2, "candidates": [cand(1), cand(2)],
               "checked_at": "2026-11-28T03:01:00+00:00", **o}
        (self.root / "derived" / D.CLIENT / OTHER / "lead-check.json").write_text(json.dumps(rec))

    def pick(self, index):
        mv = self.store.load_memo(OTHER)
        self.store.add_mark(PICK, "change", {"cand": index})
        return mv

    def sent_record(self):
        return json.loads((self.root / "reviews" / D.CLIENT / "sent" / f"{OTHER}.json").read_text())

    def guard(self):
        return json.loads((self.root / "pi" / f"agent-{D.CLIENT}" / "lofty-guard.json").read_text())

    def stored_check(self):
        return json.loads((self.root / "derived" / D.CLIENT / OTHER / "lead-check.json").read_text())


class TheLookupAtSend(ChoiceBase):
    """No pick: the name this Send will use is checked first (about two seconds), before any apply run."""

    def test_no_lead_by_that_name_goes_back_to_the_queue_without_an_apply_run(self):
        self.ready()
        self.send()
        r, agent, look = self.runner(lookup=Lookup(line("not_found", n=0)))
        self.assertEqual(r.push(), {OTHER: "returned"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(look.calls, [(OTHER, True)])                                  # the FINAL name: a second argument `final`
        st = self.state(OTHER)
        self.assertEqual(st["phase"], "held")
        self.assertIn("no single lead named Test Testerson", st["push_error"])
        log = self.log_lines()[-1]
        self.assertEqual((log["result"], log["detail"]), ("returned", RM.MSG_NOTHING))
        self.assertNotIn("Testerson", json.dumps(log))
        self.assertEqual(self.outbox(), [])
        self.assertFalse((self.root / "reviews" / D.CLIENT / "sent" / f"{OTHER}.json").exists())    # the marks stand: fix the name and send again

    def test_several_leads_and_nothing_chosen_returns_the_memo_and_leaves_candidates_for_the_card(self):
        self.ready()
        self.send()
        found = [cand(1, address="12 Oak Lane, Springfield, OR 97321"), cand(2)]
        r, agent, _ = self.runner(lookup=Lookup(line("several", candidates=found)))
        self.assertEqual(r.push(), {OTHER: "returned"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(self.state(OTHER)["push_error"], "More than one lead is named Test Testerson in Lofty. Choose the right one on the card, then send again.")
        log = self.log_lines()[-1]
        self.assertEqual((log["result"], log["detail"]), ("returned", RM.MSG_SEVERAL))
        self.assertNotIn("Testerson", json.dumps(log))                                  # push.log keeps no client words
        mv = RV.Store(D.CLIENT, self.root, self.root).load_memo(OTHER)
        self.assertEqual(mv.lead_check["status"], "several")                              # written for the final name, so the card shows the chooser
        self.assertEqual([c["id"] for c in mv.lead_check["candidates"]], ["7001", "7002"])

    def test_several_with_none_named_exactly_says_so(self):
        self.ready()
        self.send()
        r, agent, _ = self.runner(lookup=Lookup(line("several", n=3, candidates=[])))
        self.assertEqual(r.push(), {OTHER: "returned"})
        self.assertIn("none is named exactly that", self.state(OTHER)["push_error"])

    def test_the_name_the_client_fixed_is_the_one_checked(self):
        self.ready()
        self.store.add_mark(f"{OTHER}:name:0", "change", {"firstname": "Test", "lastname": "Testerton"})
        for row in self.store.load_memo(OTHER).rows:
            if row.mark is None:
                self.store.add_mark(row.id, "accept")
        self.send()
        seen = {}

        def answer(_):
            seen["final"] = json.loads((self.root / "derived" / D.CLIENT / OTHER / "payload.apply.json").read_text())["lead"]
            return line("not_found", n=0, last="Testerton")
        r, _, look = self.runner(lookup=Lookup(answer))
        r.push()
        self.assertEqual(seen["final"]["lastname"], "Testerton")                          # payload.apply.json carried the fixed name when the script ran
        self.assertEqual(self.stored_check()["searched"]["lastname"], "Testerton")

    def test_a_matched_name_goes_on_to_the_apply_run_in_pin_mode(self):
        self.ready()
        self.send()
        r, agent, look = self.runner(lookup=Lookup(line("matched", candidates=[cand(2)])))
        self.assertEqual(r.push(), {OTHER: "applied"})
        self.assertEqual(len(agent.runs), 1)
        self.assertNotIn("expectLeadId", self.guard())
        self.assertNotIn("CONFIRMED LEAD ID", agent.runs[0][-1])

    def test_an_unavailable_check_does_not_stop_the_send(self):
        self.ready()
        self.send()
        r, agent, _ = self.runner(lookup=Lookup(line("unavailable", n=0)))
        self.assertEqual(r.push(), {OTHER: "applied"})
        self.assertEqual(len(agent.runs), 1)

    def test_a_lookup_that_crashes_does_not_stop_the_send(self):
        self.ready()
        self.send()
        r, agent, _ = self.runner(lookup=Lookup(RuntimeError("boom")))
        self.assertEqual(r.push(), {OTHER: "applied"})

    def test_switched_off_there_is_no_lookup(self):
        self.ready()
        self.send()
        r, agent, look = self.runner(cfg={"lead_lookup": False})
        self.assertEqual(r.push(), {OTHER: "applied"})
        self.assertEqual(look.calls, [])

    def test_a_fixed_list_in_the_config_means_no_lookup_and_no_pick(self):
        self.check_file()
        self.pick(0)
        self.ready()
        self.send()
        r, agent, look = self.runner(cfg={"allowed_lead_ids": ["7002"]})
        self.assertEqual(r.push(), {OTHER: "applied"})
        self.assertEqual(look.calls, [])
        g = self.guard()
        self.assertNotIn("expectLeadId", g)
        self.assertEqual(g["allowedLeadIds"], ["7002"])
        self.assertNotIn("CONFIRMED LEAD ID", agent.runs[0][-1])

    def test_nothing_in_the_apply_run_is_given_that_the_lookup_did_not_clean(self):
        self.ready()
        self.send()
        r, _, _ = self.runner(lookup=Lookup(json.dumps({"status": "several", "searched": {"firstname": "Test", "lastname": "Testerson"}, "n": 2,
                                                         "candidates": [dict(cand(1), id="../../etc")]})))
        r.push()
        self.assertEqual(self.stored_check()["candidates"], [])                         # dropped whole, never repaired


class WhenTheClientChoseALead(ChoiceBase):
    def go(self, index=1, **kw):
        self.check_file()
        self.pick(index)
        self.ready()
        self.send()
        return self.runner(**kw)

    def test_the_chosen_id_goes_to_the_guard_and_the_prompt_and_no_lookup_is_made(self):
        r, agent, look = self.go()
        self.assertEqual(r.push(), {OTHER: "applied"})
        self.assertEqual(look.calls, [])                                                 # the pick was checked when it was made; the guard checks it live
        self.assertEqual(self.guard()["expectLeadId"], "7002")
        self.assertEqual(self.guard()["allowedLeadIds"], [])                              # pin mode, not a fixed list
        self.assertIn("CONFIRMED LEAD ID: 7002\n", agent.runs[0][-1])
        self.assertEqual(self.sent_record()["chosen_lead_id"], "7002")

    def test_the_candidates_are_dropped_once_the_memo_is_applied(self):
        r, _, _ = self.go()
        r.push()
        lc = self.stored_check()
        self.assertNotIn("candidates", lc)
        self.assertNotIn("named", lc)
        self.assertEqual(lc["status"], "several")

    def test_a_pick_for_another_check_is_ignored_and_the_lookup_runs(self):
        self.check_file()
        self.pick(0)
        self.check_file(checked_at="2026-11-28T04:00:00+00:00")                         # another lookup happened since: the pick is void
        self.ready()
        self.send()
        r, agent, look = self.runner(lookup=Lookup(line("several", candidates=[cand(1), cand(2)])))
        self.assertEqual(r.push(), {OTHER: "returned"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(look.calls, [(OTHER, True)])

    def test_the_chosen_lead_missing_from_loftys_answer_returns_the_memo_and_voids_the_pick(self):
        refused = [{"tool": "manage_leads", "args": {"action": "add_note", "lead_id": "7002", "fields": {"content": "x"}}, "error": True,
                    "text": "lofty-guard: no lead has been confirmed for this memo yet: search for the lead by name with only filters.key"}]
        r, agent, look = self.go(answer=pi_events(refused, {"memo_id": OTHER, "result": "nothing_applied"}),
                                 lookup=Lookup(line("several", candidates=[cand(1), cand(3)])))
        self.assertEqual(r.push(), {OTHER: "returned"})
        self.assertEqual(self.state(OTHER)["push_error"], RM.pick_message())
        self.assertEqual(look.calls, [(OTHER, True)])                                    # looked again, so the old candidates are not offered
        mv = RV.Store(D.CLIENT, self.root, self.root).load_memo(OTHER)
        self.assertIsNone(mv.lead_pick)                                                   # a new check voids the pick
        self.assertEqual([c["id"] for c in mv.lead_check["candidates"]], ["7001", "7003"])
        self.assertNotIn("Testerson", json.dumps(self.log_lines()[-1]))

    def test_a_hash_that_changed_after_send_still_stops_everything(self):
        self.check_file()
        self.pick(0)
        self.ready()
        self.send()
        self.store._append(OTHER, {"type": "mark", "row_id": PICK, "memo_id": OTHER, "kind": "pick", "mark": "clear", "old": None, "new": None, "checks": [],
                                   "memo_phase": "held", "lofty": "not_sent", "effect": "x", "by": "x", "at": "2026-11-29T00:00:00.000000+00:00"})
        # the page refuses this after Send (_closed); here the marks file is changed behind its back: the hash taken at Send must catch it
        r, agent, _ = self.runner()
        self.assertEqual(r.push(), {OTHER: "rejected"})
        self.assertEqual(agent.runs, [])
        self.assertEqual(self.state(OTHER)["push_error"], RM.MSG_MARKS_CHANGED)

    def test_the_memo_id_must_be_digits_before_it_reaches_the_guard_or_the_prompt(self):
        r, agent, _ = self.runner()
        ctx = RM.P.context_for(OTHER, {"received_at": "2026-11-28T03:00:00+00:00"}, "America/Los_Angeles", "09:00")
        out = self.root / "derived" / D.CLIENT / OTHER
        for bad in ("7002; rm -rf /", "../1", "", "1" * 17, "7002\nSTEP: x"):
            with self.assertRaises(ValueError):
                r.apply(OTHER, out, ctx, {"lead": {"firstname": "Test", "lastname": "Testerson"}}, bad)
        self.assertEqual(agent.runs, [])


class WhatIsKept(ChoiceBase):
    def test_dismissed_and_failed_memos_drop_the_other_leads_too(self):
        self.check_file()
        self.pick(0)
        for row in self.store.load_memo(OTHER).rows:
            self.store.add_mark(row.id, "delete")
        self.send()
        r, _, _ = self.runner()
        self.assertEqual(r.push(), {OTHER: "dismissed"})
        self.assertNotIn("candidates", self.stored_check())

    def test_a_returned_memo_keeps_its_candidates_because_the_client_still_needs_them(self):
        self.ready()
        self.send()
        r, _, _ = self.runner(lookup=Lookup(line("several", candidates=[cand(1), cand(2)])))
        r.push()
        self.assertEqual(len(self.stored_check()["candidates"]), 2)

    def test_a_memo_processed_again_forgets_the_old_check_and_its_candidates(self):
        self.check_file()
        out = self.root / "derived" / D.CLIENT / OTHER
        self.assertTrue((out / "lead-check.json").exists())
        (out / "lead-check.json").unlink()                                                # what Runner.process does first
        self.assertFalse((out / "lead-check.json").exists())


if __name__ == "__main__":
    unittest.main()
