"""Choosing the right lead by address when a name matches several (decision D14). Offline, invented data. Standard library only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_lead_pick.py" -v

The runner's name check leaves candidates (id, name, nullable address) in lead-check.json. The card lists them, the client picks one, the pick is
a mark that carries the id (the page never renders an id), and it counts only while it is about that very check.
"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import demo_data as D  # noqa: E402
import review as R  # noqa: E402
import web as W  # noqa: E402
from test_web import FULL, Base, card, visible  # noqa: E402

NAME = f"{FULL}:name:0"
PICK = f"{FULL}:pick:0"


def cand(i, first="Test", last="Testerston", address=None):
    return {"id": str(7000 + i), "firstname": first, "lastname": last, "address": address}


TWO = [cand(1, address="12 Oak Lane, Springfield, OR 97321"), cand(2, address=None)]


class PickBase(Base):
    def check(self, status="several", candidates=None, n=None, named=None, checked_at="2026-11-28T02:01:05+00:00", **extra):
        candidates = TWO if candidates is None else candidates
        rec = {"status": status, "searched": {"firstname": "Test", "lastname": "Testerston"}, "n": len(candidates) if n is None else n,
               "named": len(candidates) if named is None else named, "candidates": candidates, "checked_at": checked_at, **extra}
        (self.root / "derived" / D.CLIENT / FULL / "lead-check.json").write_text(json.dumps(rec))

    def mv(self):
        return self.store.load_memo(FULL)

    def pick(self, index, mv=None, **kw):
        mv = mv or self.mv()
        form = {"action": ["fix"], "row_id": [PICK], "fp": [W.pick_fp(mv)], "cand": [str(index)], **kw}
        return W.do_mark(self.store, form)

    def card(self):
        return card(self.page(), "Test Testerston")


class WhatTheCardShows(PickBase):
    def test_every_candidate_is_listed_with_its_address_or_no_address_on_file(self):
        self.check()
        c = self.card()
        v = visible(c)
        self.assertIn("More than one lead in Lofty is named Test Testerston", v)
        self.assertIn("12 Oak Lane, Springfield, OR 97321", v)
        self.assertIn("No address on file", v)
        self.assertEqual(c.count('class="pickform"'), 2)

    def test_no_lead_id_is_ever_on_the_page(self):
        self.check()
        page = self.page()
        self.assertNotIn("7001", page)
        self.assertNotIn("7002", page)
        self.assertNotIn("leadId", page)

    def test_the_form_posts_the_position_not_an_id(self):
        self.check()
        c = self.card()
        self.assertIn('name="cand" value="0"', c)
        self.assertIn('name="cand" value="1"', c)
        self.assertIn(f'value="{PICK}"', c)

    def test_hostile_text_from_lofty_is_escaped(self):
        self.check(candidates=[cand(1, first="<img src=x onerror=1>", address='<script>alert(1)</script>"'), cand(2)])
        c = self.card()
        self.assertNotIn("<script>alert", c)
        self.assertNotIn("<img src=x", c)
        self.assertIn("&lt;script&gt;", c)

    def test_one_matched_lead_shows_its_address_beside_found_in_lofty(self):
        self.check("matched", candidates=[cand(1, address="12 Oak Lane, Springfield, OR 97321")], n=1)
        v = visible(self.card())
        self.assertIn("Found in Lofty · 12 Oak Lane, Springfield, OR 97321", v)
        self.assertNotIn("Chosen", v)

    def test_a_matched_lead_whose_full_name_differs_from_what_was_said_is_named(self):
        # One spoken name may be a last name ("Testerson" for Test Testerson, 2026-11-29): the card says which lead it found.
        self.check("matched", candidates=[cand(1, first="Tester", last="Testerston", address="12 Oak Lane")], n=1)
        self.assertIn("Found in Lofty as Tester Testerston · 12 Oak Lane", visible(self.card()))
        self.check("matched", candidates=[cand(1, first="TEST", last=" testerston")], n=1)    # same name, other case: not repeated
        self.assertNotIn("Found in Lofty as", visible(self.card()))
        self.check("matched", candidates=[cand(1, first="<b>x</b>", last="Y")], n=1)
        self.assertIn("as &lt;b&gt;x&lt;/b&gt; Y", self.card())

    def test_a_matched_lead_with_no_address_just_says_found(self):
        self.check("matched", candidates=[cand(1)], n=1)
        v = visible(self.card())
        self.assertIn("Found in Lofty", v)
        self.assertNotIn("·", v.split("Found in Lofty", 1)[1][:4])

    def test_one_exact_name_among_other_leads_asks_for_confirmation_and_counts_the_others(self):
        self.check(candidates=[cand(1, address="1 A St")], n=3, named=1)
        v = visible(self.card())
        self.assertIn("found 3 leads, and one of them has exactly that name", v)
        self.assertIn("1 A St", v)
        self.check(candidates=TWO, n=5, named=2)
        self.assertIn("3 more came back with other names", visible(self.card()))

    def test_when_more_leads_have_the_name_than_the_card_can_list_it_says_how_many(self):
        self.check(candidates=TWO, n=14, named=14)
        self.assertIn("Showing 2 of 14 leads with this name.", visible(self.card()))
        self.check(candidates=TWO, n=2, named=2)
        self.assertNotIn("Showing", visible(self.card()))

    def test_candidates_with_format_or_control_characters_are_dropped_whole(self):
        for bad in ("12 Oak \u202eLane", "Al\u200bbany", "line\nbreak", "sep\u2028x"):
            self.check(candidates=[cand(1, address=bad), cand(2)])
            self.assertNotIn("pickform", self.card(), bad)

    def test_several_with_nothing_to_choose_keeps_the_old_wording(self):
        self.check(candidates=[], n=3, named=0)
        v = visible(self.card())
        self.assertIn("found 3 leads", v)
        self.assertIn("refused", v)
        self.assertNotIn("pickform", self.card())

    def test_an_old_check_file_without_candidates_still_renders(self):
        (self.root / "derived" / D.CLIENT / FULL / "lead-check.json").write_text(json.dumps(
            {"status": "several", "searched": {"firstname": "Test", "lastname": "Testerston"}, "n": 2, "checked_at": "2026-11-28T02:01:05+00:00"}))
        self.assertIn("found 2 leads", visible(self.card()))

    def test_malformed_candidates_are_dropped_whole(self):
        for bad in ([{"id": "7001"}], [dict(cand(1), id="abc")], [dict(cand(1), extra="x")], [dict(cand(1), address="")], "x", [cand(i) for i in range(11)]):
            self.check(candidates=bad)
            self.assertNotIn("pickform", self.card(), bad)


class ChoosingALead(PickBase):
    def test_a_pick_is_stored_with_the_id_and_shows_as_chosen_with_undo(self):
        self.check()
        err, anchor = self.pick(0)
        self.assertIsNone(err)
        mv = self.mv()
        self.assertEqual(mv.lead_pick["id"], "7001")
        c = self.card()
        self.assertIn("Chosen: Test Testerston · 12 Oak Lane, Springfield, OR 97321", visible(c))
        self.assertNotIn("pickform", c)
        self.assertIn("Undo", visible(c))
        ev = self.store.read_marks(FULL)[PICK]
        self.assertEqual((ev["mark"], ev["new"]["id"], ev["by"]), ("change", "7001", "client"))

    def test_undo_clears_it(self):
        self.check()
        self.pick(1)
        mv = self.mv()
        err, _ = W.do_mark(self.store, {"action": ["clear"], "row_id": [PICK], "fp": [W.pick_fp(mv)]})
        self.assertIsNone(err)
        self.assertIsNone(self.mv().lead_pick)
        self.assertIn("pickform", self.card())

    def test_the_second_candidate_has_no_address_and_can_be_chosen(self):
        self.check()
        self.pick(1)
        self.assertEqual(self.mv().lead_pick["id"], "7002")
        self.assertIn("no address on file", visible(self.card()))

    def test_an_index_outside_the_list_or_not_a_number_is_refused(self):
        self.check()
        for bad in ("2", "-1", "x", "", "1.5", "9999"):
            err, _ = self.pick(bad)
            self.assertIsNotNone(err, bad)
            self.assertIsNone(self.mv().lead_pick)
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(PICK, "change", {"cand": True})
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(PICK, "accept")

    def test_a_pick_made_from_a_page_that_has_since_changed_is_refused(self):
        self.check()
        stale = self.mv()
        self.check(checked_at="2026-11-28T03:00:00+00:00")                       # a new lookup since the page was drawn
        err, _ = self.pick(0, mv=stale)
        self.assertIn("just changed", err)
        self.assertIsNone(self.mv().lead_pick)

    def test_two_tabs_the_second_pick_is_refused_until_the_page_is_refreshed(self):
        self.check()
        tab_a = tab_b = self.mv()
        self.assertIsNone(self.pick(0, mv=tab_a)[0])
        err, _ = self.pick(1, mv=tab_b)
        self.assertIn("just changed", err)
        self.assertEqual(self.mv().lead_pick["id"], "7001")

    def test_a_new_lookup_voids_the_pick(self):
        self.check()
        self.pick(0)
        self.assertIsNotNone(self.mv().lead_pick)
        self.check(checked_at="2026-11-28T03:00:00+00:00")                       # same candidates, another check: choose again
        self.assertIsNone(self.mv().lead_pick)
        self.assertIn("pickform", self.card())

    def test_a_candidate_that_left_the_list_voids_the_pick(self):
        self.check()
        self.pick(0)
        self.check(candidates=[cand(2)])
        self.assertIsNone(self.mv().lead_pick)

    def test_fixing_the_name_voids_the_pick(self):
        self.check()
        self.pick(0)
        mv = self.mv()
        err, _ = W.do_mark(self.store, {"action": ["fix"], "row_id": [NAME], "fp": [W.name_fp(mv)], "f_firstname": ["Test"], "f_lastname": ["Testerson"]})
        self.assertIsNone(err)
        after = self.mv()
        self.assertIsNone(after.lead_check)                                       # the check was about the old name
        self.assertIsNone(after.lead_pick)
        self.assertNotIn("pickform", card(self.page(), "Test Testerson"))

    def test_a_status_that_is_no_longer_several_voids_the_pick(self):
        self.check()
        self.pick(0)
        self.check("matched", candidates=[cand(1)], n=1)
        self.assertIsNone(self.mv().lead_pick)

    def test_a_pick_cannot_be_made_with_no_list(self):
        for status in ("matched", "not_found", "unavailable"):
            self.check(status, candidates=[cand(1)] if status == "matched" else [])
            with self.assertRaises(R.ReviewError):
                self.store.add_mark(PICK, "change", {"cand": 0})

    def test_no_check_at_all_means_no_pick(self):
        with self.assertRaises(R.ReviewError):
            self.store.add_mark(PICK, "change", {"cand": 0})

    def test_a_pick_is_refused_once_the_memo_is_on_its_way(self):
        self.check()
        for r in self.mv().rows:
            self.store.add_mark(r.id, "accept")
        mv = self.mv()                                                           # drawn before the Send, so the fingerprint is current
        self.assertEqual(self.store.send(by="client")["queued"], [FULL])
        self.assertTrue(self.mv().queued)
        err, _ = self.pick(0, mv=mv)
        self.assertIn("on its way", err)
        self.assertIsNone(self.mv().lead_pick)

    def test_the_pick_survives_in_the_view_while_a_send_waits_so_the_runner_can_read_it(self):
        self.check()
        self.pick(0)
        for r in self.mv().rows:
            self.store.add_mark(r.id, "accept")
        self.assertEqual(self.store.send(by="client")["queued"], [FULL])
        mv = self.mv()
        self.assertTrue(mv.queued)
        self.assertEqual(mv.lead_pick["id"], "7001")
        self.assertIsNotNone(mv.lead_check)

    def test_the_pick_is_covered_by_the_marks_hash_so_a_change_after_send_is_caught(self):
        self.check()
        before = self.store.marks_sha(FULL)
        self.pick(0)
        self.assertNotEqual(self.store.marks_sha(FULL), before)

    def test_the_pick_row_is_not_listed_as_an_orphan(self):
        self.check()
        self.pick(0)
        self.assertEqual([o for o in self.store.orphaned_marks() if o["row_id"] == PICK], [])

    def test_the_pick_does_not_change_what_is_sent(self):
        self.check()
        before = json.dumps(self.store.final_payload(self.mv()), sort_keys=True)
        self.pick(0)
        self.assertEqual(json.dumps(self.store.final_payload(self.mv()), sort_keys=True), before)

    def test_picking_does_not_make_a_memo_ready_or_unready(self):
        self.check()
        before = [(i.ready, i.why) for i in self.store.queue() if i.memo.memo_id == FULL]
        self.pick(0)
        self.assertEqual([(i.ready, i.why) for i in self.store.queue() if i.memo.memo_id == FULL], before)


if __name__ == "__main__":
    unittest.main()
