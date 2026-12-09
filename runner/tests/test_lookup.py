"""The runner's Lofty name check (decision D13): what it writes, what it never touches, how it fails. Made-up data only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_lookup.py" -v

No Pi, no Lofty, no Docker: the lookup is a function that returns what lead-lookup.mjs would have printed.
"""
import contextlib
import fcntl
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(BUNDLE / "review"))
sys.path.insert(0, str(BUNDLE / "review" / "tests"))
import demo_data as D  # noqa: E402
import run_memos as RM  # noqa: E402

MEMO = "DEMO-20261128-1529-100020"


def line(status, first="Tess", last="Testerson", n=0):
    return json.dumps({"status": status, "searched": {"firstname": first, "lastname": last}, "n": n})


class Fake:
    """A stand-in for lookup-batch.sh: records the memo ids it was asked about."""

    def __init__(self, answer):
        self.answer, self.asked, self.finals = answer, [], []

    def __call__(self, memo_id, final=False):
        self.asked.append(memo_id)
        self.finals.append(final)
        out = self.answer(memo_id) if callable(self.answer) else self.answer
        if isinstance(out, Exception):
            raise out
        return out


class LookupBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D._fresh(Path(self.tmp.name))
        self.out = self.root / "derived" / D.CLIENT / MEMO
        D.write_memo(self.root, MEMO, "2026-11-28T23:29:40+00:00", {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T23:31:07+00:00"},
                     D.payload(D.lead("Tess", "Testerson"), [], None, [D.reminder("2026-12-04T09:00:00-08:00", "Call Tess", "call him")]), [])

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, answer, **cfg):
        fake = Fake(answer)
        r = RM.Runner(D.CLIENT, {"apply_mode": "hold", **cfg}, self.root, self.root, agent=lambda a: (0, "", ""), log=lambda *_: None, lookup=fake)
        return r, fake

    def written(self):
        return json.loads((self.out / "lead-check.json").read_text())


class WhatItWrites(LookupBase):
    def test_a_good_answer_is_written_with_only_the_known_fields(self):
        r, fake = self.runner(lambda m: (0, line("not_found") + "\n", ""))
        res = r.lookup_lead(MEMO, self.out)
        self.assertEqual(fake.asked, [MEMO])
        self.assertEqual({k: v for k, v in self.written().items() if k != "checked_at"},
                         {"status": "not_found", "searched": {"firstname": "Tess", "lastname": "Testerson"}, "n": 0})
        self.assertIn("checked_at", self.written())
        self.assertEqual(res["status"], "not_found")

    def test_it_never_touches_the_payload_or_the_phase(self):
        before = (self.out / "payload.json").read_bytes()
        state = (self.out / "state.json").read_bytes()
        r, _ = self.runner(lambda m: (0, line("matched", n=1), ""))
        r.lookup_lead(MEMO, self.out)
        self.assertEqual((self.out / "payload.json").read_bytes(), before)       # Send refuses a payload that changed
        self.assertEqual((self.out / "state.json").read_bytes(), state)

    def test_extra_fields_and_wrong_types_are_dropped_or_refused(self):
        extra = json.dumps({"status": "matched", "searched": {"firstname": "A", "lastname": "B", "leadId": "9"}, "n": 1, "phones": ["555"], "email": "x@y.z"})
        r, _ = self.runner(lambda m: (0, extra, ""))
        r.lookup_lead(MEMO, self.out)
        self.assertEqual(sorted(self.written()), ["candidates", "checked_at", "n", "named", "searched", "status"])
        self.assertEqual(self.written()["searched"], {"firstname": "A", "lastname": "B"})
        for bad in ({"status": "found"}, {"status": "matched", "searched": "Test Testerson"}, {"status": "matched", "searched": {"firstname": 5, "lastname": "x"}},
                    {"status": "matched", "searched": {"firstname": "x" * 61, "lastname": ""}}, [], "matched", None):
            r, _ = self.runner(lambda m, b=bad: (0, json.dumps(b), ""))
            r.lookup_lead(MEMO, self.out)
            self.assertEqual(self.written()["status"], "unavailable", bad)


class HowItFails(LookupBase):
    def test_every_failure_is_unavailable_and_never_raises(self):
        for answer in ((1, line("matched"), ""), (124, "", "slow"), (0, "", ""), (0, "not json", ""), (0, "{broken", ""), RuntimeError("boom"), OSError("no docker")):
            r, _ = self.runner(lambda m, a=answer: a)
            res = r.lookup_lead(MEMO, self.out)
            self.assertEqual((res["status"], self.written()["status"]), ("unavailable", "unavailable"), answer)

    def test_the_last_line_counts_when_the_script_prints_more_than_one(self):
        r, _ = self.runner(lambda m: (0, "warning: something\n" + line("several", n=2) + "\n", ""))
        self.assertEqual(r.lookup_lead(MEMO, self.out)["status"], "several")

    def test_switched_off_it_does_nothing_and_writes_nothing(self):
        r, fake = self.runner(lambda m: (0, line("matched"), ""), lead_lookup=False)
        self.assertIsNone(r.lookup_lead(MEMO, self.out))
        self.assertEqual(fake.asked, [])
        self.assertFalse((self.out / "lead-check.json").exists())


class InTheProcess(LookupBase):
    """Through Runner.process: the transcript becomes a payload (the extraction is a fake), and the memo is held."""

    def process(self, answer, **cfg):
        bucket = self.root / "buckets" / D.CLIENT / "memos" / MEMO
        bucket.mkdir(parents=True, exist_ok=True)
        (bucket / "transcript.txt").write_text("I talked to Tess Testerson today, remind me to call him next Friday.", encoding="utf-8")
        (bucket / "meta.json").write_text(json.dumps({"memo_id": MEMO, "received_at": "2026-11-28T23:29:40+00:00"}), encoding="utf-8")
        reply = {"lead": {"firstname": "Tess", "lastname": "Testerson", "address": None, "phonenumber": None, "email": None},
                 "properties": [], "notes": None,
                 "reminders": [{"timedueby": "2026-12-04T09:00:00-08:00", "title": "Call Tess", "message": "remind me to call him next Friday."}], "review_notes": []}
        events = "\n".join(json.dumps(e) for e in [{"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": json.dumps(reply)}], "stopReason": "stop"}}])
        fake = Fake(answer)
        r = RM.Runner(D.CLIENT, {"apply_mode": "hold", **cfg}, self.root, self.root, agent=lambda a: (0, events, ""), log=lambda *_: None, lookup=fake)
        (self.out / "lead-check.json").write_text(line("matched", "Old", "Name", 1), encoding="utf-8")        # an answer for an older extraction
        return r, fake, r.process(bucket)

    def test_a_held_memo_gets_a_check_and_a_stale_answer_is_replaced(self):
        r, fake, result = self.process(lambda m: (0, line("not_found"), ""))
        self.assertEqual(result, "held")
        self.assertEqual(fake.asked, [MEMO])
        self.assertEqual(self.written()["searched"], {"firstname": "Tess", "lastname": "Testerson"})
        self.assertEqual((self.out / "state.json").exists() and json.loads((self.out / "state.json").read_text())["phase"], "held")

    def test_a_failed_check_still_holds_the_memo(self):
        r, fake, result = self.process(lambda m: RuntimeError("down"))
        self.assertEqual(result, "held")
        self.assertEqual(self.written()["status"], "unavailable")

    def test_off_means_no_file_even_after_an_old_one(self):
        r, fake, result = self.process(lambda m: (0, line("matched"), ""), lead_lookup=False)
        self.assertEqual(result, "held")
        self.assertFalse((self.out / "lead-check.json").exists())      # the old answer was deleted at the start, none written


class Ordering(InTheProcess):
    def test_the_memo_is_already_held_when_the_lookup_runs(self):
        """A runner killed during the lookup must not leave the memo 'extracting' (it would be extracted again, 85 s of model time)."""
        seen = []
        self.process(lambda m: (seen.append(json.loads((self.out / "state.json").read_text())["phase"]) or (0, line("matched"), "")))
        self.assertEqual(seen, ["held"])

    def test_a_disk_error_while_writing_the_check_never_marks_the_memo_failed(self):
        real = RM.write_json

        def flaky(path, obj):
            if Path(path).name == "lead-check.json":
                raise OSError("disk full")
            return real(path, obj)

        with mock.patch.object(RM, "write_json", side_effect=flaky):
            r, fake, result = self.process(lambda m: (0, line("matched"), ""))
        self.assertEqual(result, "held")
        self.assertEqual(json.loads((self.out / "state.json").read_text())["phase"], "held")

    def test_a_fixed_list_of_lead_ids_means_no_name_check(self):
        """With allowed_lead_ids the guard allows those ids and never pins by name: a card saying 'no such lead' would contradict Send."""
        r, fake, result = self.process(lambda m: (0, line("not_found"), ""), allowed_lead_ids=["100001"])
        self.assertEqual((result, fake.asked), ("held", []))
        self.assertFalse((self.out / "lead-check.json").exists())
        self.assertIn("never pins by name", r.relookup(MEMO))

    def test_auto_mode_is_not_given_a_check(self):
        """apply_mode auto with no fixed list is held for a different reason ('blocking'): that is the held branch, so it IS checked; with
        a list it applies at once and nothing is checked."""
        r, fake, result = self.process(lambda m: (0, line("matched"), ""), apply_mode="off")
        self.assertEqual((result, fake.asked), ("extracted", []))


class TheTimeLimit(unittest.TestCase):
    def runner(self):
        return RM.Runner(D.CLIENT, {"lookup_command": "/nonexistent/lookup-batch.sh", "lookup_timeout_s": 3}, Path("/tmp"), Path("/tmp"), log=lambda *_: None)

    def test_a_lookup_that_runs_too_long_is_stopped_and_its_container_removed_by_name(self):
        calls = []

        def fake_run(args, **kw):
            calls.append(args)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(args, kw["timeout"])
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            rc, out, err = self.runner().run_lookup(MEMO)
        self.assertEqual(rc, 124)
        self.assertEqual(calls[0], ["/nonexistent/lookup-batch.sh", D.CLIENT, MEMO])
        self.assertEqual(calls[1], ["docker", "rm", "-f", f"declankify-lookup-{D.CLIENT}_{MEMO}"])

    def test_a_missing_script_is_a_failure_not_a_crash(self):
        rc, out, err = self.runner().run_lookup(MEMO)
        self.assertEqual(rc, 127)

    def test_a_failing_docker_rm_does_not_raise(self):
        def fake_run(args, **kw):
            raise subprocess.TimeoutExpired(args, 1)
        with mock.patch.object(RM.subprocess, "run", side_effect=fake_run):
            self.assertEqual(self.runner().run_lookup(MEMO)[0], 124)


class ByHand(LookupBase):
    def test_lookup_needs_a_held_memo_with_a_payload(self):
        r, fake = self.runner(lambda m: (0, line("matched", n=1), ""))
        self.assertTrue(r.relookup(MEMO).startswith(f"{MEMO}: matched"))
        st = json.loads((self.out / "state.json").read_text())
        (self.out / "state.json").write_text(json.dumps({**st, "phase": "applied"}), encoding="utf-8")
        self.assertIn("not held", r.relookup(MEMO))
        self.assertIn("not a memo id", r.relookup("../etc"))
        self.assertEqual(fake.asked, [MEMO])


class TheCommandLine(LookupBase):
    def test_lookup_waits_for_the_runner_lock(self):
        lock = self.root / "derived" / D.CLIENT / ".runner.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        err = io.StringIO()
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = RM.main(["--client", D.CLIENT, "--data-dir", str(self.root), "--home-dir", str(self.root), "--lookup", MEMO])
        self.assertEqual(rc, 0)
        self.assertIn("another runner is already working", err.getvalue())
        self.assertFalse((self.out / "lead-check.json").exists())


class TheBounceMessageNamesTheName(unittest.TestCase):
    def test_name_in_message(self):
        m = RM.nothing_message({"lead": {"firstname": "Tess", "lastname": "Testerson"}})
        self.assertIn("no single lead named Tess Testerson", m)
        self.assertIn("add them in Lofty first", m)

    def test_first_name_only_and_no_name(self):
        self.assertIn("named Tess was found", RM.nothing_message({"lead": {"firstname": "Tess", "lastname": None}}))
        self.assertEqual(RM.nothing_message({"lead": {}}), RM.MSG_NOTHING)
        self.assertEqual(RM.nothing_message(None), RM.MSG_NOTHING)


if __name__ == "__main__":
    unittest.main()
