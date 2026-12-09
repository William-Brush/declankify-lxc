"""Review core tests: offline, invented data, standard library only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -m unittest discover -s review/tests -p "test_review.py" -v
"""
import json
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import demo_data as D  # noqa: E402
import payload as P  # noqa: E402
import review as R  # noqa: E402
import run_memos as RUN  # noqa: E402

DAY = date(2026, 11, 27)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D.build(Path(self.tmp.name))
        self.store = R.Store(D.CLIENT, self.root, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def memo(self, memo_id):
        return self.store.load_memo(memo_id)


class DayList(Base):
    def test_dot_entries_in_derived_are_ignored(self):
        ids = self.store.memo_ids()
        self.assertTrue(ids)
        self.assertFalse([i for i in ids if i.startswith(".")])

    def test_same_lead_heard_two_ways_is_one_group_with_the_other_spelling_noted(self):
        dl = self.store.day_list(DAY)
        jameson = [g for g in dl.leads if g.lead_id == "4001"]
        self.assertEqual(len(jameson), 1)
        self.assertEqual([m.memo_id for m in jameson[0].memos], ["DEMO-20261127-0916-100001", "DEMO-20261127-1330-100002"])
        self.assertEqual(jameson[0].name, "Lead One")            # the first spelling, by time
        self.assertEqual(jameson[0].heard_as, ["lead one"])

    def test_groups_are_by_lead_name_then_memos_by_time_done(self):
        dl = self.store.day_list(DAY)
        self.assertEqual([g.name for g in dl.leads], ["Lead One", "Lead Two", "Test Testerson"])
        for g in dl.leads:
            times = [m.done_at for m in g.memos]
            self.assertEqual(times, sorted(times))

    def test_day_is_cut_in_the_client_time_zone_not_utc(self):
        lead_two27 = next(g for g in self.store.day_list(DAY).leads if g.lead_id == "4002")
        self.assertEqual([m.memo_id for m in lead_two27.memos], ["DEMO-20261127-1700-100003"])   # applied 01:30Z on the 28th = 17:30 on the 27th
        lead_two28 = next(g for g in self.store.day_list(date(2026, 11, 28)).leads if g.lead_id == "4002")
        self.assertEqual([m.memo_id for m in lead_two28.memos], ["DEMO-20261128-0004-100004"])   # 08:05Z = 00:05 on the 28th

    def test_held_and_failed_memos_have_no_time_done_and_sit_apart(self):
        dl = self.store.day_list(DAY)
        self.assertEqual([m.memo_id for m in dl.waiting], ["DEMO-20261127-1200-100005"])
        self.assertEqual([m.memo_id for m in dl.attention], ["DEMO-20261127-1500-100006"])
        in_groups = {m.memo_id for g in dl.leads for m in g.memos}
        self.assertFalse(in_groups & {"DEMO-20261127-1200-100005", "DEMO-20261127-1500-100006"})
        self.assertIsNone(self.memo("DEMO-20261127-1200-100005").done_at)

    def test_a_memo_without_a_lead_id_joins_the_group_of_the_same_name(self):
        (self.root / "derived" / D.CLIENT / "DEMO-20261127-1330-100002" / "apply-report.json").unlink()
        (self.root / "derived" / D.CLIENT / "DEMO-20261127-1330-100002" / "applied.json").write_text(json.dumps(D.read_calls()))
        g = next(g for g in self.store.day_list(DAY).leads if g.lead_id == "4001")
        self.assertIn("DEMO-20261127-1330-100002", [m.memo_id for m in g.memos])   # "lead one" matched "Lead One" by name

    def test_a_rerun_that_wrote_nothing_is_flagged(self):
        g = next(g for g in self.store.day_list(DAY).leads if g.name == "Test Testerson")
        m = g.memos[0]
        self.assertTrue(m.already_applied)
        self.assertEqual({r.lofty for r in m.rows}, {"already"})
        self.assertIn("run again, nothing new", R.render_markdown(self.store.day_list(DAY)))

    def test_markdown_has_the_sections_in_order(self):
        text = R.render_markdown(self.store.day_list(DAY))
        order = [text.index(h) for h in ("## Lead One", "## Lead Two", "## Test Testerson", "## Waiting to send", "## Needs attention")]
        self.assertEqual(order, sorted(order))
        self.assertIn("(also heard as: lead one)", text)

    def test_empty_day_says_so(self):
        self.assertIn("Nothing was changed on this day.", R.render_markdown(self.store.day_list(date(2026, 12, 25))))


class Rows(Base):
    def test_one_row_per_change_in_the_digest_order(self):
        rows = self.memo("DEMO-20261127-0916-100001").rows
        self.assertEqual([r.id.split(":", 1)[1] for r in rows],
                         ["lead:0", "property:0", "property:1", "note:0", "reminder:0", "reminder:1"])
        self.assertEqual(len({r.id for r in rows}), len(rows))

    def test_every_row_here_is_in_lofty(self):
        self.assertEqual({r.lofty for r in self.memo("DEMO-20261127-0916-100001").rows}, {"sent"})

    def test_buy_row_follows_the_note_and_says_so(self):
        buy = self.memo("DEMO-20261127-0916-100001").rows[2]
        self.assertEqual((buy.kind, buy.via, buy.lofty), ("property", "note", "sent"))
        self.assertEqual(buy.lofty_text, "in Lofty, inside the note")

    def test_a_refused_note_shows_lofty_words_and_the_reminder_still_reads_as_sent(self):
        m = self.memo("DEMO-20261127-1330-100002")
        note, task = m.rows
        self.assertEqual((note.kind, note.lofty), ("note", "failed"))
        self.assertIn("HTTP 403", note.error)
        self.assertEqual((task.kind, task.lofty), ("reminder", "sent"))
        self.assertTrue(any("manage_leads.add_note" in p for p in m.problems))

    def test_held_memo_rows_are_not_in_lofty_and_carry_the_phase(self):
        rows = self.memo("DEMO-20261127-1200-100005").rows
        self.assertEqual({r.lofty for r in rows}, {"not_sent"})
        self.assertEqual({r.phase for r in rows}, {"held"})

    def test_reminders_match_by_due_time_even_if_the_calls_came_in_another_order(self):
        d = self.root / "derived" / D.CLIENT / "DEMO-20261127-0916-100001" / "applied.json"
        calls = json.loads(d.read_text())
        tasks = [c for c in calls if c["tool"] == "manage_tasks"]
        tasks[0]["isError"], tasks[0]["text"] = True, "boom"       # the first call (due 11-30) fails ...
        d.write_text(json.dumps(list(reversed(calls))))             # ... and the order is reversed
        rows = {r.id.split(":", 1)[1]: r for r in self.memo("DEMO-20261127-0916-100001").rows}
        self.assertEqual(rows["reminder:0"].lofty, "failed")         # the 11-30 reminder is the one that failed
        self.assertEqual(rows["reminder:1"].lofty, "sent")

    def test_a_mailing_address_update_is_the_leads_row_not_a_property_row(self):
        d = self.root / "derived" / D.CLIENT / "DEMO-20261127-0916-100001"
        pl = json.loads((d / "payload.json").read_text())
        pl["lead"]["address"] = "400 Sample Road"
        (d / "payload.json").write_text(json.dumps(pl))
        calls = json.loads((d / "applied.json").read_text())
        calls.insert(2, D.call("manage_leads", "update_property", {"streetAddress": "400 Sample Road", "mailAddress": True}, ok=False, text="nope"))
        (d / "applied.json").write_text(json.dumps(calls))
        rows = {r.id.split(":", 1)[1]: r for r in self.memo("DEMO-20261127-0916-100001").rows}
        self.assertEqual(rows["lead:0"].lofty, "failed")             # the lead row sees the failed mailing address
        self.assertEqual(rows["property:0"].lofty, "sent")           # the sell property is not blamed for it

    def test_a_retry_that_worked_reads_as_sent(self):
        d = self.root / "derived" / D.CLIENT / "DEMO-20261127-0916-100001"
        calls = json.loads((d / "applied.json").read_text())
        i = next(n for n, c in enumerate(calls) if c["args"].get("action") == "update")
        calls.insert(i, D.call("manage_leads", "update", {"phones": ["555-0142"]}, ok=False, text="lead_id rejected"))
        (d / "applied.json").write_text(json.dumps(calls))
        self.assertEqual(self.memo("DEMO-20261127-0916-100001").rows[0].lofty, "sent")


class DigestAgreement(unittest.TestCase):
    """The digest the runner writes and these rows must say the same about each change."""

    CTX = P.Context("DEMO-20261126-2316-338844", date(2026, 11, 26), "America/Los_Angeles", "09:00", "memo_id")
    DUE = "2026-11-27T14:00:00-08:00"
    PAYLOAD = D.payload(D.lead("test", "testerson"), [D.prop("buy", None, "showed him the house")], "Just checked in.",
                        [D.reminder(DUE, "Contact test testerson to review plumbing", "contact him on Friday at 2 PM to review plumbing")])
    DENIED = "The Lofty API returned HTTP 403"

    def both(self, calls, already=False):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / self.CTX.memo_id
            out.mkdir()
            RUN.Runner("demo", {}, Path(t), Path(t)).write_digest(out, self.CTX, self.PAYLOAD, calls, "status", already=already)
            digest = [ln for ln in (out / "digest.md").read_text().split("\n") if ln.startswith("| ") and not ln.startswith("| Change") and "---" not in ln]
        rows = R.build_rows(self.CTX.memo_id, "applied", self.PAYLOAD, calls, already)
        return digest, rows

    @staticmethod
    def digest_word(line):
        cell = line.rstrip().rsplit("|", 3)[-3].strip()      # the row ends "| <Lofty> | |": Lofty cell, then the blank Mark cell
        return {"sent": "sent", "in note: sent": "sent", "BLOCKED/FAILED": "failed", "in note: BLOCKED/FAILED": "failed",
                "not sent": "not_sent", "in note (not sent)": "not_sent", "already in Lofty (earlier run)": "already",
                "in note: already in Lofty (earlier run)": "already"}[cell]

    def check(self, calls, already=False):
        digest, rows = self.both(calls, already)
        self.assertEqual(len(digest), len(rows))
        self.assertEqual([self.digest_word(ln) for ln in digest], [r.lofty for r in rows])

    def test_failed_note_and_sent_task(self):
        self.check([D.call("manage_leads", "add_note", {"content": "x"}, ok=False, text=self.DENIED),
                    D.call("manage_tasks", "create", {"endAt": self.DUE})])

    def test_everything_went_through(self):
        self.check([D.call("manage_leads", "add_note", {"content": "x"}), D.call("manage_tasks", "create", {"endAt": self.DUE})])

    def test_only_the_task_was_sent(self):
        self.check([D.call("manage_tasks", "create", {"endAt": self.DUE})])

    def test_rerun_says_already_in_lofty(self):
        self.check([], already=True)

    def test_held_has_nothing_sent(self):
        self.check([])


class Marks(Base):
    REM = "DEMO-20261127-0916-100001:reminder:0"

    def test_marks_live_outside_derived_and_survive_a_reload(self):
        ev = self.store.add_mark(self.REM, "accept", by="client")
        path = self.store.mark_path("DEMO-20261127-0916-100001")
        self.assertEqual(path.parent, self.root / "reviews" / D.CLIENT)
        self.assertNotIn("derived", path.parts)
        again = R.Store(D.CLIENT, self.root, self.root).load_memo("DEMO-20261127-0916-100001")
        self.assertEqual(again.rows[4].mark, "accept")
        self.assertEqual(again.rows[4].mark_text, "accepted")
        self.assertEqual(ev["effect"], "recorded only")

    def test_latest_mark_wins_and_earlier_ones_stay_in_the_file(self):
        self.store.add_mark(self.REM, "accept")
        self.store.add_mark(self.REM, "delete")
        self.assertEqual(self.memo("DEMO-20261127-0916-100001").rows[4].mark, "delete")
        self.assertEqual(len(self.store.mark_path("DEMO-20261127-0916-100001").read_text().strip().split("\n")), 2)

    def test_delete_on_a_row_in_lofty_says_lofty_still_has_it(self):
        self.store.add_mark(self.REM, "delete")
        self.assertEqual(self.memo("DEMO-20261127-0916-100001").rows[4].mark_text, "delete recorded; still in Lofty")

    def test_marks_on_a_held_row_say_what_send_will_do_and_never_mention_approve(self):
        """A held row's mark decides what Send pushes. The words must say that, and nothing else (no --approve, no 'recorded only')."""
        held = "DEMO-20261127-1200-100005"
        self.store.add_mark(f"{held}:property:0", "delete")
        self.store.add_mark(f"{held}:lead:0", "accept")
        self.store.add_mark(f"{held}:reminder:0", "change", {"title": "Call Lead Three about the listing"})
        rows = {r.id.split(":", 1)[1]: r for r in self.memo(held).rows}
        self.assertEqual(rows["property:0"].mark_text, "removed; will not be sent")
        self.assertEqual(rows["lead:0"].mark_text, "accepted; goes to Lofty when Send is pressed")
        self.assertIn("the changed version goes to Lofty when Send is pressed", rows["reminder:0"].mark_text)
        for r in rows.values():
            self.assertNotIn("approve", r.mark_text)
            self.assertNotIn("recorded only", r.mark_text)

    def test_the_event_says_whether_a_mark_decides_what_send_pushes(self):
        held = self.store.add_mark("DEMO-20261127-1200-100005:lead:0", "accept")
        applied = self.store.add_mark(self.REM, "accept")
        self.assertEqual(held["effect"], "decides what Send pushes")
        self.assertEqual(applied["effect"], "recorded only")

    def test_marks_on_a_failed_memo_say_recorded_only(self):
        held = "DEMO-20261127-1200-100005"
        st = self.root / "derived" / D.CLIENT / held / "state.json"
        st.write_text(json.dumps({**json.loads(st.read_text()), "phase": "apply_failed"}))
        self.store.add_mark(f"{held}:property:0", "delete")
        self.assertEqual(self.memo(held).rows[1].mark_text, "delete recorded only")

    def test_a_mark_does_not_stick_to_a_different_change_after_the_memo_is_re_extracted(self):
        memo = "DEMO-20261127-0916-100001"
        self.store.add_mark(f"{memo}:reminder:0", "delete")
        pl_path = self.root / "derived" / D.CLIENT / memo / "payload.json"
        pl = json.loads(pl_path.read_text())
        pl["reminders"].reverse()                                   # `--retry` re-extracted: the reminders came back in the other order
        pl_path.write_text(json.dumps(pl))
        rows = {r.id.split(":", 1)[1]: r for r in self.memo(memo).rows}
        self.assertIsNone(rows["reminder:0"].mark)                   # now a different reminder: it must not inherit the delete
        self.assertTrue(rows["reminder:0"].stale)
        self.assertTrue(rows["reminder:0"].mark_text.startswith("earlier mark ignored"))
        self.assertIsNone(rows["reminder:1"].mark)                   # and the reminder that WAS marked does not pick it up elsewhere
        text = R.render_markdown(self.store.day_list(DAY))
        self.assertNotIn("delete recorded", text)                    # the day list shows no live delete mark anywhere
        self.assertIn("earlier mark ignored", text)

    def test_change_stores_old_and_new_and_corrects_the_offset(self):
        ev = self.store.add_mark(self.REM, "change", {"timedueby": "2026-12-04T14:00:00-07:00", "title": "Call the plumber"})
        self.assertEqual(ev["old"]["title"], "Link Lead One with the plumber")
        self.assertEqual(ev["new"]["title"], "Call the plumber")
        self.assertEqual(ev["new"]["timedueby"], "2026-12-04T14:00:00-08:00")      # December is -08:00; the runner's own check fixed it
        self.assertTrue(any("corrected" in c for c in ev["checks"]))
        self.assertEqual(ev["new"]["message"], ev["old"]["message"])               # what was not changed is carried over
        row = self.memo("DEMO-20261127-0916-100001").rows[4]
        self.assertIn("Lofty still has the old text", row.mark_text)

    def test_change_rejects_what_cannot_be_changed_or_read(self):
        bad = [(self.REM, {"agent_representation": "sell"}), (self.REM, {"timedueby": "next friday"}),
               (self.REM, {"timedueby": "2026-02-30"}), (self.REM, {"title": ""}), (self.REM, {"title": "Link Lead One with the plumber"}),
               (self.REM, None), ("DEMO-20261127-0916-100001:note:0", {"notes": "  "}),
               ("DEMO-20261127-0916-100001:lead:0", {"firstname": "Bob"}), ("DEMO-20261127-0916-100001:property:0", {"bd": "many"})]
        for row_id, new in bad:
            with self.assertRaises(R.ReviewError, msg=f"{row_id} {new}"):
                self.store.add_mark(row_id, "change", new)
        self.assertFalse(self.store.mark_path("DEMO-20261127-0916-100001").exists())  # nothing was recorded

    def test_numbers_are_numbers(self):
        ev = self.store.add_mark("DEMO-20261127-0916-100001:property:0", "change", {"value": "$800,000", "bth": "2.5"})
        self.assertEqual((ev["new"]["value"], ev["new"]["bth"]), (800000, 2.5))

    def test_unknown_rows_and_bad_marks_are_refused(self):
        for row_id in ("nope", "DEMO-20261127-0916-100001:reminder:9", "../../etc/passwd:note:0", "DEMO-20261127-0916-100001:note:x"):
            with self.assertRaises(R.ReviewError):
                self.store.add_mark(row_id, "accept")
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.REM, "approve")
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.REM, "accept", {"title": "x"})

    def test_the_mark_shows_in_the_day_list(self):
        self.store.add_mark(self.REM, "accept")
        self.assertIn("| accepted |", R.render_markdown(self.store.day_list(DAY)))

    def test_a_torn_last_line_does_not_lose_earlier_marks(self):
        self.store.add_mark(self.REM, "accept")
        with open(self.store.mark_path("DEMO-20261127-0916-100001"), "a") as f:
            f.write('{"type": "mark", "row_id": ')                  # a half-written line
        self.assertEqual(self.memo("DEMO-20261127-0916-100001").rows[4].mark, "accept")

    def test_bad_client_name_is_refused(self):
        with self.assertRaises(R.ReviewError):
            R.Store("../x", self.root, self.root)


class UndoOpenOrphans(Base):
    REM = "DEMO-20261127-0916-100001:reminder:0"
    MEMO = "DEMO-20261127-0916-100001"

    def test_clear_leaves_the_row_unmarked(self):
        self.store.add_mark(self.REM, "delete")
        self.store.add_mark(self.REM, "clear")
        row = self.memo(self.MEMO).rows[4]
        self.assertIsNone(row.mark)
        self.assertFalse(row.stale)

    def test_a_cleared_row_is_not_stale_even_if_the_row_changed_afterwards(self):
        self.store.add_mark(self.REM, "delete")
        self.store.add_mark(self.REM, "clear")
        pl = self.root / "derived" / D.CLIENT / self.MEMO / "payload.json"
        data = json.loads(pl.read_text())
        data["reminders"][0]["title"] = "Something else"
        pl.write_text(json.dumps(data))
        row = self.memo(self.MEMO).rows[4]
        self.assertEqual((row.mark, row.stale), (None, False))

    def test_a_stale_mark_followed_by_a_clear_is_just_unmarked(self):
        self.store.add_mark(self.REM, "delete")
        pl = self.root / "derived" / D.CLIENT / self.MEMO / "payload.json"
        data = json.loads(pl.read_text())
        data["reminders"][0]["title"] = "Something else"
        pl.write_text(json.dumps(data))
        self.assertTrue(self.memo(self.MEMO).rows[4].stale)
        self.store.add_mark(self.REM, "clear")
        self.assertEqual((self.memo(self.MEMO).rows[4].mark, self.memo(self.MEMO).rows[4].stale), (None, False))

    def test_open_memos_are_held_and_failed_ones_from_every_day(self):
        self.assertEqual([m.memo_id for m in self.store.open_memos()], ["DEMO-20261127-1200-100005", "DEMO-20261127-1500-100006"])

    def test_days_with_changes_are_client_days_oldest_first(self):
        self.assertEqual(self.store.days_with_changes(), [date(2026, 11, 27), date(2026, 11, 28)])

    def test_marks_on_rows_that_vanished_are_listed_not_dropped(self):
        self.store.add_mark(self.REM, "accept")
        pl = self.root / "derived" / D.CLIENT / self.MEMO / "payload.json"
        data = json.loads(pl.read_text())
        data["reminders"] = []
        pl.write_text(json.dumps(data))
        self.assertEqual([o["row_id"] for o in self.store.orphaned_marks()], [self.REM])
        self.assertTrue(self.store.mark_path(self.MEMO).exists())          # still in the file


class QueueBase(Base):
    HELD = "DEMO-20261127-1200-100005"      # Lead Three: contact email, a sell property, one reminder (3 rows)
    FULL = "DEMO-20261127-1800-100010"

    def setUp(self):
        super().setUp()
        self.due = "2026-12-02T09:00:00-08:00"
        D.write_memo(self.root, self.FULL, "2026-11-28T02:00:00+00:00",
                     {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T02:01:00+00:00"},
                     D.payload(D.lead("Test", "Testerston", phonenumber="555-0142", email="t@example.test"),
                               [D.prop("sell", "100 Sample Road", "wants to list", bd=3, value=700000), D.prop("buy", None, "looked at a house")],
                               "Met Test Testerston today.",
                               [D.reminder(self.due, "Call Test Testerston about the listing", "call him about the listing on Wednesday"),
                                D.reminder("2026-12-05T09:00:00-08:00", "Send the agreement", "send the agreement on Saturday")]), [])

    def rid(self, kind, i=0, memo=None):
        return f"{memo or self.FULL}:{kind}:{i}"

    def accept_all(self, memo=None):
        for r in self.store.load_memo(memo or self.FULL).rows:
            self.store.add_mark(r.id, "accept")


class Queue(QueueBase):
    def test_held_memos_are_the_queue_and_each_row_starts_unreviewed(self):
        ids = [i.memo.memo_id for i in self.store.queue()]
        self.assertEqual(ids, [self.HELD, self.FULL])                      # oldest recording first
        item = self.store.queue()[1]
        self.assertEqual((item.ready, item.unreviewed, item.why), (False, 6, "6 still to look at"))   # lead, 2 props, note, 2 reminders

    def test_a_memo_is_ready_only_when_every_row_has_a_decision(self):
        self.accept_all()
        rows = self.store.load_memo(self.FULL).rows
        self.store.add_mark(rows[0].id, "clear")
        self.assertEqual(self.store.queue()[1].why, "1 still to look at")
        self.store.add_mark(rows[0].id, "delete")                          # a delete is a decision too
        self.assertTrue(self.store.queue()[1].ready)

    def test_held_ignores_the_calls_of_an_earlier_push_that_wrote_nothing(self):
        d = self.root / "derived" / D.CLIENT / self.HELD
        (d / "applied.json").write_text(json.dumps(D.read_calls() + [D.call("manage_leads", "add_note", {"content": "x"}, ok=False, text="403")]))
        mv = self.memo(self.HELD)
        self.assertEqual({r.lofty for r in mv.rows}, {"not_sent"})         # not "failed": nothing of this was ever in Lofty
        self.assertEqual(mv.problems, [])

    def test_the_blocking_reasons_and_the_last_push_error_are_carried(self):
        st = self.root / "derived" / D.CLIENT / self.HELD / "state.json"
        st.write_text(json.dumps({**json.loads(st.read_text()), "blocking": ["lead first name 'Lead' does not appear in the transcript"],
                                  "push_error": "Nothing was sent."}))
        mv = self.memo(self.HELD)
        self.assertEqual((mv.push_error, len(mv.blocking)), ("Nothing was sent.", 1))


class FinalPayload(QueueBase):
    def final(self):
        return self.store.final_payload(self.store.load_memo(self.FULL))

    def test_with_everything_accepted_it_is_payload_json_exactly(self):
        self.accept_all()
        original = json.loads((self.root / "derived" / D.CLIENT / self.FULL / "payload.json").read_text())
        original["lead"].update(phone_mode="replace", email_mode="replace")   # the one addition: an accepted number carries its (default) replace-or-add choice
        self.assertEqual(self.final(), original)

    def test_delete_drops_the_item_and_change_replaces_it_and_payload_json_is_never_touched(self):
        path = self.root / "derived" / D.CLIENT / self.FULL / "payload.json"
        before = path.read_bytes()
        self.accept_all()
        self.store.add_mark(self.rid("property", 1), "delete")                                    # the buy-side property
        self.store.add_mark(self.rid("reminder", 0), "change", {"title": "Call Test Testerson about the listing"})
        self.store.add_mark(self.rid("reminder", 1), "delete")
        self.store.add_mark(self.rid("note"), "change", {"notes": "Met Test Testerson today."})
        self.store.add_mark(self.rid("lead"), "change", {"phonenumber": "555-0199", "email": ""})
        f = self.final()
        self.assertEqual([p["agent_representation"] for p in f["properties"]], ["sell"])
        self.assertEqual([r["title"] for r in f["reminders"]], ["Call Test Testerson about the listing"])
        self.assertEqual(f["reminders"][0]["timedueby"], self.due)                                  # what was not changed is carried over
        self.assertEqual(f["notes"], "Met Test Testerson today.")
        self.assertEqual((f["lead"]["phonenumber"], f["lead"]["email"]), ("555-0199", None))
        self.assertEqual(path.read_bytes(), before)

    def test_deleting_the_lead_details_clears_them_but_keeps_the_name(self):
        self.accept_all()
        self.store.add_mark(self.rid("lead"), "delete")
        f = self.final()
        self.assertEqual((f["lead"]["address"], f["lead"]["phonenumber"], f["lead"]["email"]), (None, None, None))
        self.assertEqual(f["lead"]["firstname"], "Test")

    def test_deleting_the_note_and_every_property_and_reminder_leaves_nothing_to_send(self):
        for r in self.store.load_memo(self.FULL).rows:
            self.store.add_mark(r.id, "delete")
        f = self.final()
        self.assertFalse(P.has_content(f))                                  # the runner dismisses such a memo: no agent run

    def test_a_row_without_a_decision_is_never_dropped_or_changed_silently(self):
        f = self.final()                                                   # nothing marked yet: the payload as heard
        self.assertEqual(len(f["reminders"]), 2)
        self.assertEqual(len(f["properties"]), 2)


class NameFix(QueueBase):
    NAME = f"{QueueBase.FULL}:name:0"

    def test_fixing_the_name_changes_who_the_memo_is_for_and_keeps_what_was_heard(self):
        ev = self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"})
        mv = self.memo(self.FULL)
        self.assertEqual((mv.lead_name, mv.heard["lastname"]), ("Test Testerson", "Testerston"))
        self.assertEqual(ev["old"], {"firstname": "Test", "lastname": "Testerston"})
        self.assertEqual(ev["effect"], "decides who Send writes to")
        self.assertEqual(self.store.final_payload(mv)["lead"]["lastname"], "Testerson")
        pl = json.loads((self.root / "derived" / D.CLIENT / self.FULL / "payload.json").read_text())
        self.assertEqual(pl["lead"]["lastname"], "Testerston")             # payload.json still says what was heard

    def test_the_name_fix_can_be_undone(self):
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"})
        self.store.add_mark(self.NAME, "clear")
        self.assertEqual(self.memo(self.FULL).lead_name, "Test Testerston")
        self.assertIsNone(self.memo(self.FULL).name_edit)

    def test_bad_names_are_refused(self):
        for new in ({"firstname": "", "lastname": "X"}, {"firstname": "A" * 31}, {"lastname": "Only"}, {"firstname": "Test", "lastname": "Testerston"},
                    {"firstname": "Te\x00st"}, None):
            with self.assertRaises(R.ReviewError, msg=str(new)):
                self.store.add_mark(self.NAME, "change", new)
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.NAME, "accept")                         # a name can only be changed
        self.assertFalse(self.store.mark_path(self.FULL).exists())

    def test_a_name_cannot_be_fixed_once_the_memo_left_the_queue_or_is_on_its_way(self):
        self.accept_all()
        self.store.send()
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"})
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(f"{self.rid('x', 0, 'DEMO-20261127-0916-100001')}".replace(":x:0", ":name:0"), "change", {"firstname": "Q"})   # an applied memo

    def test_a_name_fix_is_not_inherited_by_a_memo_that_was_re_extracted_with_another_name(self):
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"})
        pl = self.root / "derived" / D.CLIENT / self.FULL / "payload.json"
        data = json.loads(pl.read_text())
        data["lead"]["lastname"] = "Testersen"                              # `--retry` heard it differently this time
        pl.write_text(json.dumps(data))
        self.assertEqual(self.memo(self.FULL).lead_name, "Test Testersen")   # the old fix does not apply to a different mishearing

    def test_the_name_mark_is_not_an_orphan(self):
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"})
        self.assertEqual(self.store.orphaned_marks(), [])

    def test_rows_that_still_have_the_old_spelling_cannot_count_as_looked_at(self):
        """Will's scenario: the name is heard wrong, the rows are accepted, THEN the name is fixed. The reminder title and the
        note still say 'Testerston': they must go back to needing a look, or the misspelling ships under the earlier OK."""
        self.accept_all()
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"}, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
        mv = self.memo(self.FULL)
        rows = {r.id.split(":", 1)[1]: r for r in mv.rows}
        for key in ("reminder:0", "note:0"):
            self.assertIsNone(rows[key].mark, key)
            self.assertEqual(rows[key].recheck, "Testerston")
            self.assertIn("still says", rows[key].mark_text)
        for key in ("reminder:1", "lead:0", "property:0"):                   # these never mention the old spelling: their OK stands
            self.assertEqual(rows[key].mark, "accept", key)
        ready, left, why = self.store.readiness(mv)
        self.assertEqual((ready, left), (False, 2))

    def test_looking_at_the_row_after_the_fix_clears_the_flag(self):
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"}, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.memo(self.FULL).rows[3].recheck, "Testerston")      # unmarked rows are flagged too
        self.store.add_mark(self.rid("note"), "change", {"notes": "Met Test Testerson today."}, now=datetime(2030, 1, 2, tzinfo=timezone.utc))
        self.store.add_mark(self.rid("reminder", 0), "accept", now=datetime(2030, 1, 2, tzinfo=timezone.utc))     # saw the old spelling, let it stand
        rows = {r.id.split(":", 1)[1]: r for r in self.memo(self.FULL).rows}
        self.assertEqual((rows["note:0"].mark, rows["note:0"].recheck), ("change", None))
        self.assertEqual((rows["reminder:0"].mark, rows["reminder:0"].recheck), ("accept", None))

    def test_a_row_that_was_deleted_does_not_need_a_recheck(self):
        self.store.add_mark(self.rid("note"), "delete", now=datetime(2029, 1, 1, tzinfo=timezone.utc))
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"}, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(self.memo(self.FULL).rows[3].mark, "delete")

    def test_undoing_the_name_fix_brings_the_earlier_marks_back(self):
        self.accept_all()
        self.store.add_mark(self.NAME, "change", {"firstname": "Test", "lastname": "Testerson"}, now=datetime(2030, 1, 1, tzinfo=timezone.utc))
        self.store.add_mark(self.NAME, "clear", now=datetime(2030, 1, 2, tzinfo=timezone.utc))
        self.assertTrue(all(r.mark == "accept" and not r.recheck for r in self.memo(self.FULL).rows))


class Send(QueueBase):
    def test_send_queues_only_ready_memos_and_writes_nothing_else(self):
        self.accept_all()
        res = self.store.send(by="client")
        self.assertEqual(res, {"queued": [self.FULL], "waiting": 1})                  # the other held memo (Lead Three) is unreviewed
        req = json.loads((self.store.outbox / f"{self.FULL}.json").read_text())
        self.assertEqual(req["memo_id"], self.FULL)
        self.assertEqual(req["payload_sha"], self.store.payload_sha(self.FULL))
        self.assertEqual(req["marks_sha"], self.store.marks_sha(self.FULL))
        self.assertEqual(sorted(x.name for x in self.store.outbox.iterdir()), [f"{self.FULL}.json"])    # no half-written temp file left
        self.assertNotIn("derived", self.store.outbox.parts)                          # outside what the agent container mounts

    def test_a_sent_memo_reads_as_sending_and_is_not_queued_twice(self):
        self.accept_all()
        self.store.send()
        item = next(i for i in self.store.queue() if i.memo.memo_id == self.FULL)
        self.assertEqual((item.ready, item.why, item.memo.queued), (False, "sending", True))
        self.assertEqual(self.store.send(), {"queued": [], "waiting": 1})

    def test_nothing_ready_queues_nothing_and_creates_no_folder(self):
        self.assertEqual(self.store.send(), {"queued": [], "waiting": 2})
        self.assertFalse(self.store.outbox.exists())

    def test_a_memo_whose_name_is_missing_is_not_ready(self):
        pl = self.root / "derived" / D.CLIENT / self.FULL / "payload.json"
        data = json.loads(pl.read_text())
        data["lead"]["firstname"] = None
        pl.write_text(json.dumps(data))
        self.accept_all()
        self.assertEqual(self.store.queue()[1].why, "needs a name")
        self.store.add_mark(f"{self.FULL}:name:0", "change", {"firstname": "Test", "lastname": "Testerston"})   # only the missing first name is added
        self.assertTrue(self.store.queue()[1].ready)

    def test_the_hashes_change_when_the_marks_or_the_payload_change(self):
        self.accept_all()
        a, b = self.store.marks_sha(self.FULL), self.store.payload_sha(self.FULL)
        self.store.add_mark(self.rid("note"), "delete")
        self.assertNotEqual(self.store.marks_sha(self.FULL), a)
        pl = self.root / "derived" / D.CLIENT / self.FULL / "payload.json"
        pl.write_text(pl.read_text() + " ")
        self.assertNotEqual(self.store.payload_sha(self.FULL), b)


class AfterTheRunnerTookIt(Base):
    """Once the runner has applied a reviewed memo, its rows are read from what it applied, and its marks are spent."""

    def test_rows_come_from_the_reviewed_payload_and_the_spent_marks_are_not_shown_again(self):
        memo = "DEMO-20261127-0916-100001"
        d = self.root / "derived" / D.CLIENT / memo
        self.store.add_mark(f"{memo}:reminder:0", "change", {"title": "Call the plumber"})
        reviewed = json.loads((d / "payload.json").read_text())
        reviewed.pop("review_notes")
        (d / "payload.apply.json").write_text(json.dumps(reviewed))          # what the runner writes for every memo: the payload as heard
        before = self.memo(memo).rows[4]
        self.assertEqual((before.mark, before.value["title"]), ("change", "Link Lead One with the plumber"))   # a legacy memo keeps its marks
        reviewed["reminders"][0]["title"] = "Call the plumber"                # the reviewed payload the runner applied
        (d / "payload.apply.json").write_text(json.dumps(reviewed))
        self.store.sent.mkdir(parents=True)
        (self.store.sent / f"{memo}.json").write_text("{}")
        after = self.memo(memo).rows[4]
        self.assertEqual((after.mark, after.stale, after.value["title"]), (None, False, "Call the plumber"))
        self.assertEqual(self.memo(memo).review_notes, ["\"January 17th\" has no year, so I used the next one after the recording date: Jan 17, 2027."])


class SampleData(unittest.TestCase):
    """The made-up data must never pass for real data, and never land in a real data folder."""

    def test_builders_refuse_a_folder_that_already_has_files_and_leave_it_alone(self):
        for builder in (D.build, D.build_demo):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "keep.txt").write_text("real")
                with self.assertRaises(SystemExit):
                    builder(Path(tmp))
                self.assertEqual(sorted(x.name for x in Path(tmp).iterdir()), ["keep.txt"])    # nothing was added

    def test_builders_refuse_the_real_data_folders(self):
        for target in ("/srv/declankify", "/opt/declankify", "/opt/declankify/review", "/srv/declankify/derived/example-realty"):
            for builder in (D.build, D.build_demo):
                with self.assertRaises(SystemExit):
                    builder(Path(target))
        self.assertFalse(Path("/srv/declankify").exists() and (Path("/srv/declankify") / "clients" / "demo.json").exists())

    def test_the_sample_holds_only_the_test_lead_and_never_looks_like_the_real_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = D.build_demo(Path(tmp))
            files = [f for f in root.rglob("*") if f.is_file()]
            self.assertTrue(all("example" not in str(f) for f in files))
            ids = {d.name for d in (root / "derived" / D.CLIENT).iterdir() if d.is_dir() and not d.name.startswith(".")}
            self.assertTrue(ids and all(i.startswith("DEMO-") for i in ids))
            names = set()
            for f in files:
                if f.name == "payload.json":
                    ld = json.loads(f.read_text())["lead"]
                    names.add(f"{ld['firstname']} {ld['lastname']}")
            self.assertEqual(names, {"Test Testerson", "Test Testerston"})      # the second is the SAME lead heard wrong: it shows the name fix
            text = "\n".join(f.read_text() for f in files)
            for fake in ("Jameson", "Francis", "Lopez", "Broadway", "Cedar"):
                self.assertNotIn(fake, text)

    def test_the_sample_is_in_the_states_the_real_memos_were_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = D.build_demo(Path(tmp))
            store = R.Store(D.CLIENT, root, root)
            self.assertEqual(store.days_with_changes(), [date(2026, 11, 26)])
            rows = {m.memo_id: [r.lofty for r in m.rows] for m in store.memos()}
            self.assertEqual(rows["DEMO-20261126-1530-100001"], ["sent"] * 5)
            self.assertEqual(rows["DEMO-20261126-2316-100002"], ["failed", "sent"])      # the refused note, the reminder that went through
            self.assertEqual(rows["DEMO-20261126-2341-100003"], ["already"] * 2)          # the re-run that wrote nothing
            self.assertEqual([m.phase for m in store.open_memos()], ["held", "extract_failed", "held"])           # oldest recording first
            self.assertEqual([i.memo.lead_name for i in store.queue()], ["Test Testerson", "Test Testerston"])   # the queue, oldest first
            groups = store.day_list(date(2026, 11, 26)).leads
            self.assertEqual([g.name for g in groups], ["Test Testerson"])

    def test_the_label_appears_for_the_demo_client_and_for_no_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = D.build_demo(Path(tmp))
            demo = R.render_markdown(R.Store(D.CLIENT, root, root).day_list(date(2026, 11, 26)))
            other = R.render_markdown(R.Store("acme-realty", root, root).day_list(date(2026, 11, 26)))
            self.assertIn(R.SAMPLE_LINE, demo)
            self.assertNotIn("Sample data", other)


class Cli(Base):
    def test_day_and_mark_commands(self):
        import contextlib
        import io
        buf = io.StringIO()
        base = ["--client", D.CLIENT, "--data-dir", str(self.root), "--home-dir", str(self.root)]
        with contextlib.redirect_stdout(buf):
            self.assertEqual(R.main(base + ["mark", "DEMO-20261127-0916-100001:reminder:1", "change", "--set", "title=Wish them a happy birthday"]), 0)
            self.assertEqual(R.main(base + ["day", "--day", "2026-11-27"]), 0)
        self.assertIn("nothing was sent to Lofty", buf.getvalue())
        self.assertIn("title -> Wish them a happy birthday", buf.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(R.main(base + ["mark", "nope:note:0", "accept"]), 2)


if __name__ == "__main__":
    unittest.main()


class ContactMode(QueueBase):
    """Replace or add a phone number or email (contact mode, decision 2026-11-29): the choice lives on the lead row, default replace, set only here."""
    HELD_EMAIL_ONLY = "DEMO-20261127-1200-100005"      # Lead Three: an email, no phone

    def lead_row(self, memo=None):
        return next(r for r in self.store.load_memo(memo or self.FULL).rows if r.kind == "lead")

    def test_the_lead_row_carries_a_choice_for_each_number_it_has_default_replace(self):
        r = self.lead_row()
        self.assertEqual((r.value["phone_mode"], r.value["email_mode"]), ("replace", "replace"))
        self.assertNotIn("mode", r.summary)                           # the words of the change do not mention it
        self.assertEqual(self.lead_row(self.HELD_EMAIL_ONLY).value.get("phone_mode"), None)   # no phone, no choice
        self.assertEqual(self.lead_row(self.HELD_EMAIL_ONLY).value["email_mode"], "replace")

    def test_a_row_knows_whether_contact_mode_is_on_for_the_client(self):
        self.assertFalse(self.lead_row().contact)                                      # no client config: off
        (self.root / "clients").mkdir(exist_ok=True)
        (self.root / "clients" / f"{D.CLIENT}.json").write_text(json.dumps({"contact_mode": True}))
        self.store = R.Store(D.CLIENT, self.root, self.root)
        self.assertTrue(self.lead_row().contact)
        (self.root / "clients" / f"{D.CLIENT}.json").write_text(json.dumps({"contact_mode": "true"}))     # only a real true counts, as in the runner
        self.store = R.Store(D.CLIENT, self.root, self.root)
        self.assertFalse(self.lead_row().contact)

    def test_accepting_sends_the_default_and_the_final_payload_passes_the_strict_check(self):
        self.accept_all()
        lead = self.store.final_payload(self.store.load_memo(self.FULL))["lead"]
        self.assertEqual((lead["phone_mode"], lead["email_mode"]), ("replace", "replace"))
        ctx = P.context_for(self.FULL, {}, "America/Los_Angeles", "09:00")
        out = P.revalidate(self.store.final_payload(self.store.load_memo(self.FULL)), ctx, contact=True).payload["lead"]
        self.assertEqual((out["phone_mode"], out["email_mode"]), ("replace", "replace"))

    def test_an_edit_can_choose_add_for_one_number_and_leaves_the_other_alone(self):
        self.accept_all()
        self.store.add_mark(self.lead_row().id, "clear")
        self.store.add_mark(self.lead_row().id, "change", {"phone_mode": "add"})
        r = self.lead_row()
        self.assertEqual((r.mark, r.new_value["phone_mode"], r.new_value["email_mode"]), ("change", "add", "replace"))
        lead = self.store.final_payload(self.store.load_memo(self.FULL))["lead"]
        self.assertEqual((lead["phone_mode"], lead["email_mode"], lead["phonenumber"]), ("add", "replace", "555-0142"))

    def test_a_bad_choice_is_refused_never_defaulted(self):
        for bad in ("overwrite", "ADD ", "yes"):
            with self.subTest(bad=bad):
                if bad.strip().lower() == "add":
                    continue                                          # case and spaces are tidied, not refused
                with self.assertRaises(R.ReviewError):
                    self.store.add_mark(self.lead_row().id, "change", {"phone_mode": bad})
        self.assertIsNone(self.lead_row().mark)
        self.store.add_mark(self.lead_row().id, "change", {"phone_mode": "ADD "})
        self.assertEqual(self.lead_row().new_value["phone_mode"], "add")

    def test_deleting_the_lead_row_clears_the_choices_with_the_numbers(self):
        self.accept_all()
        self.store.add_mark(self.lead_row().id, "delete")
        lead = self.store.final_payload(self.store.load_memo(self.FULL))["lead"]
        self.assertEqual([lead.get(k) for k in ("phonenumber", "email", "phone_mode", "email_mode")], [None, None, None, None])

    def test_clearing_a_number_drops_its_choice_and_typing_one_into_an_empty_field_gets_the_default(self):
        self.store.add_mark(self.lead_row().id, "change", {"phonenumber": ""})
        self.assertNotIn("phone_mode", self.lead_row().new_value)
        self.assertEqual(self.lead_row().new_value["email_mode"], "replace")
        self.store.add_mark(self.lead_row(self.HELD_EMAIL_ONLY).id, "change", {"phonenumber": "555-0100"})
        self.assertEqual(self.lead_row(self.HELD_EMAIL_ONLY).new_value["phone_mode"], "replace")

    def test_accept_after_an_edit_is_refused_so_the_choice_cannot_be_dropped_but_undo_then_accept_works(self):
        rid = self.lead_row().id
        self.store.add_mark(rid, "change", {"phone_mode": "add"})
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(rid, "accept")
        self.assertEqual(self.lead_row().mark, "change")
        self.store.add_mark(rid, "clear")
        self.store.add_mark(rid, "accept")
        self.assertEqual(self.lead_row().mark, "accept")

    def test_a_mark_made_before_the_choice_existed_is_stale_and_must_be_looked_at_again(self):
        rid = self.lead_row().id
        self.store.add_mark(rid, "accept")
        path = self.store.mark_path(self.FULL)
        ev = json.loads(path.read_text().splitlines()[-1])
        ev["old"] = {k: v for k, v in ev["old"].items() if k not in ("phone_mode", "email_mode")}      # what the row was before this feature
        path.write_text(json.dumps(ev) + "\n")
        r = self.lead_row()
        self.assertTrue(r.stale)
        self.assertIsNone(r.mark)
        self.assertFalse(self.store.queue()[1].ready)

    def test_a_model_reply_cannot_carry_a_choice_and_an_old_payload_json_never_does(self):
        ctx = P.context_for(self.FULL, {}, "America/Los_Angeles", "09:00")
        reply = {"lead": {"firstname": "Test", "lastname": "Testerston", "phonenumber": "555-0142", "phone_mode": "add"},
                 "properties": [], "notes": None, "reminders": [], "review_notes": []}
        checked = P.normalise(reply, ctx, "Test Testerston 555 0142")
        self.assertNotIn("phone_mode", checked.payload["lead"])

    def test_rows_get_a_status_per_detail_a_written_address_does_not_hide_a_skipped_phone(self):
        lead = D.lead("Test", "Testerson", phonenumber="503 5550142", address="9 Mail St")
        payload = D.payload(lead, [], None, [])
        addr = D.call("manage_leads", "update_property", {"streetAddress": "9 Mail St", "mailAddress": True})
        rows = R.build_rows("M-1", "applied", payload, [addr], False)
        self.assertEqual((rows[0].lofty, rows[0].error), ("partial", "not written: phone"))
        upd = D.call("manage_leads", "update", {"phones": ["5035550142"]})
        rows = R.build_rows("M-1", "applied", payload, [addr, upd], False)
        self.assertEqual(rows[0].lofty, "sent")
        note = D.call("manage_leads", "add_note", {"content": "Phone from memo: 503 5550142 (lead already has 503 555 0188). [memo M-1]"})
        rows = R.build_rows("M-1", "applied", D.payload(D.lead("Test", "Testerson", phonenumber="503 5550142"), [], None, []), [note], False)
        self.assertEqual((rows[0].lofty, rows[0].via), ("sent", "note"))      # in the note, and it says so, instead of "not sent"

    def test_an_audit_note_alone_is_not_the_number_being_written(self):
        audit = D.call("manage_leads", "add_note", {"content": "Contact changed from 503 555 0188 to 503 5550142. [contact-change M-1]"})
        rows = R.build_rows("M-1", "applied", D.payload(D.lead("Test", "Testerson", phonenumber="503 5550142"), [], None, []), [audit], False)
        self.assertEqual(rows[0].lofty, "not_sent")

    def test_a_failed_run_shows_its_real_error_not_the_held_time_text(self):
        st = self.root / "derived" / D.CLIENT / self.FULL / "state.json"
        st.write_text(json.dumps({**json.loads(st.read_text()), "phase": "apply_failed", "reason": "waiting for review (apply_mode hold)",
                                  "error": "agent run failed (exit 1, stop error)"}))
        self.assertEqual(self.memo(self.FULL).reason, "agent run failed (exit 1, stop error)")
        st.write_text(json.dumps({**json.loads(st.read_text()), "phase": "held", "error": None}))
        self.assertEqual(self.memo(self.FULL).reason, "waiting for review (apply_mode hold)")


    def test_with_a_chosen_mode_a_number_that_only_went_into_a_note_is_not_written(self):
        note = D.call("manage_leads", "add_note", {"content": "Phone from memo: 503 5550142 (lead already has 503 555 0188). [memo M-1]"})
        chosen = D.payload(D.lead("Test", "Testerson", phonenumber="503 5550142", phone_mode="replace"), [], None, [])
        self.assertEqual(R.build_rows("M-1", "applied", chosen, [note], False)[0].lofty, "not_sent")
        old_rule = D.payload(D.lead("Test", "Testerson", phonenumber="503 5550142"), [], None, [])
        self.assertEqual(R.build_rows("M-1", "applied", old_rule, [note], False)[0].via, "note")      # the old rule's note is still read as before

    def test_a_number_the_lead_already_had_is_not_called_unsent(self):
        read = {**D.call("search_leads", None, {}), "read_contact": {"phones": ["+1 (503) 555-0142"], "emails": []}}
        payload = D.payload(D.lead("Test", "Testerson", phonenumber="503 5550142", phone_mode="replace"), [], None, [])
        self.assertEqual(R.build_rows("M-1", "applied", payload, [read], False)[0].lofty, "already")
        read["read_contact"]["phones"] = ["503 555 0188"]
        self.assertEqual(R.build_rows("M-1", "applied", payload, [read], False)[0].lofty, "not_sent")
