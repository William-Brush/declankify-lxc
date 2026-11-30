"""D17, Will 2026-11-30: send an item as another kind (a reminder or a property into the note, a note as a reminder), the card's exact-words
panel, and the review image importing the composer. Made-up data only (the test lead).

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_moves.py" -v
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUNDLE = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import demo_data as D  # noqa: E402
import review as R  # noqa: E402
import web as W  # noqa: E402

MEMO = "DEMO-20261130-0900-100050"
DUE = "2026-12-02T09:00:00-08:00"


class Moves(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D._fresh(Path(self.tmp.name))
        D.write_memo(self.root, MEMO, "2026-11-30T17:00:00+00:00", {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-30T17:01:00+00:00"},
                     D.payload(D.lead("Test", "Testerson"),
                               [D.prop("sell", "12 Oak Lane", "wants to list", bd=3), D.prop("buy", "9 Elm Court", "liked the yard")],
                               "Met Test Testerson today.",
                               [D.reminder(DUE, "Call Test Testerson about the listing", "call him about the listing on Wednesday")]), [])
        self.store = R.Store(D.CLIENT, self.root, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def mv(self):
        return self.store.load_memo(MEMO)

    def row(self, kind, i=0):
        return next(r for r in self.mv().rows if r.kind == kind and r.index == i)

    def test_a_reminder_into_the_note(self):
        self.store.add_mark(self.row("reminder").id, "move", {"to": "note"})
        mv = self.mv()
        r = next(x for x in mv.rows if x.kind == "reminder")
        self.assertEqual((r.mark, r.new_value), ("move", {"to": "note"}))
        fp = self.store.final_payload(mv)
        self.assertEqual(fp["reminders"], [])
        self.assertEqual(fp["notes"], "Met Test Testerson today.\nCall Test Testerson about the listing: call him about the listing on Wednesday")
        self.assertEqual(mv.plan["tasks"], [])
        self.assertIn("Call Test Testerson about the listing: call him about the listing on Wednesday", mv.plan["notes"][0]["body"])
        self.assertEqual(self.store.readiness(mv)[1], 3)                 # the moved row counts as decided; three others are still open

    def test_a_sell_property_into_the_note_and_a_buy_one_cannot(self):
        self.store.add_mark(self.row("property", 0).id, "move", {"to": "note"})
        fp = self.store.final_payload(self.mv())
        self.assertEqual([p["address"] for p in fp["properties"]], ["9 Elm Court"])
        self.assertIn("12 Oak Lane: wants to list (3 bd)", fp["notes"])
        self.assertEqual(self.mv().plan["properties"], [])
        with self.assertRaisesRegex(R.ReviewError, "already goes into the note"):
            self.store.add_mark(self.row("property", 1).id, "move", {"to": "note"})

    def test_a_note_as_a_reminder_needs_its_words_and_a_real_date_and_gets_the_right_offset(self):
        rid = self.row("note").id
        with self.assertRaisesRegex(R.ReviewError, "title"):
            self.store.add_mark(rid, "move", {"to": "reminder", "title": "", "message": "x", "timedueby": "2026-12-03T10:00"})
        with self.assertRaisesRegex(R.ReviewError, "does not exist"):
            self.store.add_mark(rid, "move", {"to": "reminder", "title": "Call", "message": "x", "timedueby": "2026-02-30T10:00"})
        with self.assertRaisesRegex(R.ReviewError, "cannot set"):
            self.store.add_mark(rid, "move", {"to": "reminder", "title": "Call", "message": "x", "timedueby": "2026-12-03T10:00", "kind": "showing"})
        self.store.add_mark(rid, "move", {"to": "reminder", "title": "Follow up with Test Testerson", "message": "Met Test Testerson today.",
                                          "timedueby": "2026-12-03T10:00"})
        fp = self.store.final_payload(self.mv())
        self.assertIsNone(fp["notes"].split("\n")[0] if fp["notes"] and not fp["notes"].startswith("9 Elm") else None)
        self.assertEqual(fp["reminders"][-1], {"timedueby": "2026-12-03T10:00:00-08:00", "title": "Follow up with Test Testerson",
                                               "message": "Met Test Testerson today."})
        plan = self.mv().plan
        self.assertEqual([t["endAt"] for t in plan["tasks"]], [DUE, "2026-12-03T10:00:00-08:00"])
        self.assertEqual([n["body"] for n in plan["notes"]], ["9 Elm Court: liked the yard"])      # the buy-side line still goes in a note

    def test_kinds_that_cannot_move_and_a_move_over_an_edit(self):
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.row("note").id, "move", {"to": "note"})
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.row("reminder").id, "move", {"to": "property"})
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(self.row("lead").id if any(r.kind == "lead" for r in self.mv().rows) else self.row("note").id, "move", {"to": "reminder"})
        self.store.add_mark(self.row("reminder").id, "change", {"title": "Call Test Testerson Wednesday"})
        with self.assertRaisesRegex(R.ReviewError, "undo the change first"):
            self.store.add_mark(self.row("reminder").id, "move", {"to": "note"})

    def test_undo_puts_it_back(self):
        rid = self.row("reminder").id
        self.store.add_mark(rid, "move", {"to": "note"})
        self.store.add_mark(rid, "clear")
        fp = self.store.final_payload(self.mv())
        self.assertEqual(len(fp["reminders"]), 1)
        self.assertEqual(fp["notes"], "Met Test Testerson today.")

    def test_a_rerun_that_changes_the_row_makes_the_move_stale(self):
        self.store.add_mark(self.row("reminder").id, "move", {"to": "note"})
        pl = json.loads((self.root / "derived" / D.CLIENT / MEMO / "payload.json").read_text())
        pl["reminders"][0]["title"] = "Call Test Testerson on Wednesday"
        (self.root / "derived" / D.CLIENT / MEMO / "payload.json").write_text(json.dumps(pl))
        r = self.row("reminder")
        self.assertTrue(r.stale)
        self.assertIsNone(r.mark)
        self.assertEqual(len(self.store.final_payload(self.mv())["reminders"]), 1)

    def test_a_name_fix_after_a_move_asks_for_a_new_look(self):
        rid = self.row("reminder").id
        self.store.add_mark(rid, "move", {"to": "note"})
        self.store.add_mark(f"{MEMO}:name:0", "change", {"firstname": "Test", "lastname": "Testersen"})
        r = self.row("reminder")
        self.assertEqual((r.mark, r.recheck), (None, "Testerson"))

    def test_the_page_offers_the_moves_and_posts_them_with_fingerprints(self):
        page = W.render_page(self.store, today=__import__("datetime").date(2026, 11, 30))
        rem = self.row("reminder")
        block = re.search(rf'<li [^>]*data-row="{re.escape(rem.id)}".*?</li>', page, re.S).group(0)
        self.assertIn('value="to_note"', block)
        self.assertIn("Make it a note", block)
        note = self.row("note")
        nblock = re.search(rf'<li [^>]*data-row="{re.escape(note.id)}".*?</li>', page, re.S).group(0)
        self.assertIn('data-sheet-title="Make it a reminder"', nblock)
        self.assertIn('name="f_timedueby" value="2026-12-01T09:00"', nblock)          # the day after the recording, default time
        buy = self.row("property", 1)
        self.assertNotIn("Make it a note", re.search(rf'<li [^>]*data-row="{re.escape(buy.id)}".*?</li>', page, re.S).group(0))
        err, _ = W.do_mark(self.store, {"action": ["to_note"], "row_id": [rem.id], "fp": [W.fingerprint(rem)]})
        self.assertIsNone(err)
        err, _ = W.do_mark(self.store, {"action": ["to_note"], "row_id": [rem.id], "fp": [W.fingerprint(rem)]})
        self.assertIn("just changed", err)                               # a stale tab's second post is refused
        err, _ = W.do_mark(self.store, {"action": ["to_reminder"], "row_id": [note.id], "fp": [W.fingerprint(note)], "f_title": ["Follow up"],
                                        "f_message": ["Met Test Testerson today."], "f_timedueby": ["2026-12-03T10:00"]})
        self.assertIsNone(err)
        page = W.render_page(self.store, today=__import__("datetime").date(2026, 11, 30))
        self.assertIn("Will be sent inside the note", page)
        self.assertIn("Will be sent as a reminder · Thu, Dec 3 · 10:00 AM", page)

    def test_the_exact_words_panel_shows_what_the_runner_would_send(self):
        page = W.render_page(self.store, today=__import__("datetime").date(2026, 11, 30))
        panel = re.search(r'<details class="plan">.*?</details>', page, re.S).group(0)
        plan = self.mv().plan
        import html as H
        self.assertIn(H.escape(plan["notes"][0]["body"]), panel)
        self.assertIn(H.escape(plan["tasks"][0]["body"]), panel)
        self.assertNotIn("[memo", panel)                                 # the tag is said in words, not shown
        self.assertIn("Added to his properties as 12 Oak Lane", panel)


class AddressChoice(unittest.TestCase):
    """D17: replace or keep the mailing address (probed 2026-11-30: a new mailing address is added as a property with the flag, the old one stays)."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D._fresh(Path(self.tmp.name))
        (self.root / "clients").mkdir(exist_ok=True)
        (self.root / "clients" / f"{D.CLIENT}.json").write_text(json.dumps({"contact_mode": True}))
        D.write_memo(self.root, MEMO, "2026-11-30T17:00:00+00:00", {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-30T17:01:00+00:00"},
                     D.payload(D.lead("Testerson", None, address="12345 South Avenue West", phonenumber="645-111-9945"), [], None,
                               [D.reminder(DUE, "Tell Testerson about pickup", "remind me to tell him about pickup")]), [])
        self.store = R.Store(D.CLIENT, self.root, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_replace_shown_offered_and_sent_and_keep_can_be_chosen(self):
        mv = self.store.load_memo(MEMO)
        lead = next(r for r in mv.rows if r.kind == "lead")
        self.assertEqual(lead.value["address_mode"], "replace")
        self.assertEqual(mv.plan["address_mode"], "replace")
        page = W.render_page(self.store, today=__import__("datetime").date(2026, 11, 30))
        self.assertIn('name="f_address_mode"', page)
        self.assertIn("Becomes his mailing address (his current one stays as a property)", page)
        self.assertIn("stays on the lead as an ordinary property", page)
        self.store.add_mark(lead.id, "change", {"address_mode": "keep"})
        mv = self.store.load_memo(MEMO)
        self.assertEqual(self.store.final_payload(mv)["lead"]["address_mode"], "keep")
        self.assertEqual(mv.plan["address_mode"], "keep")
        self.store.add_mark(lead.id, "clear")
        with self.assertRaisesRegex(R.ReviewError, "replace or keep"):
            self.store.add_mark(lead.id, "change", {"address_mode": "add"})


class ReviewImage(unittest.TestCase):
    def test_the_page_imports_from_only_what_the_dockerfile_copies(self):
        """The review container has only the files Dockerfile.review copies. A module the page needs that is not copied must fail HERE."""
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "app"
            for line in (BUNDLE / "Dockerfile.review").read_text().splitlines():
                m = re.match(r"COPY\s+(.+?)\s+(/app/\S*)$", line.strip())
                if not m:
                    continue
                srcs, dst = m.group(1).split(), m.group(2)
                for s in srcs:
                    src = BUNDLE / s
                    target = app / dst[len("/app/"):]
                    if src.is_dir():
                        shutil.copytree(src, target, dirs_exist_ok=True)
                    elif dst.endswith("/"):
                        target.mkdir(parents=True, exist_ok=True)
                        shutil.copy(src, target / src.name)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy(src, target)
            p = subprocess.run([sys.executable, "-I", "-B", "-c", "import runpy,sys; sys.argv=['web.py','--help']; runpy.run_path('/x', run_name='x')".replace("/x", str(app / "review" / "web.py"))],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr[-800:])
            q = subprocess.run([sys.executable, "-I", "-B", "-c", f"import sys; sys.path.insert(0, {str(app / 'review')!r}); import web; print(web.C.COMPOSE_VERSION)"],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual((q.returncode, q.stdout.strip()), (0, "1"), q.stderr[-800:])


if __name__ == "__main__":
    unittest.main()
