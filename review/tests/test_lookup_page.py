"""The review page's use of the runner's Lofty name check (decision D13). Offline, invented data. Standard library only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_lookup_page.py" -v

The check is a hint on the card; it is shown only while it is about the name the memo will be sent under, nothing Lofty returned
is rendered, and a memo with no check looks exactly as before.
"""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import demo_data as D  # noqa: E402
import review as R  # noqa: E402
import web as W  # noqa: E402
from test_web import FULL, Base, card, visible  # noqa: E402


class LookupPage(Base):
    NAME = f"{FULL}:name:0"

    def check(self, status, first="Test", last="Testerston", n=0, **extra):
        path = self.root / "derived" / D.CLIENT / FULL / "lead-check.json"
        path.write_text(json.dumps({"status": status, "searched": {"firstname": first, "lastname": last}, "n": n, "checked_at": "2026-11-28T02:01:05+00:00", **extra}))

    def card(self):
        return card(self.page(), "Test Testerston")

    def fix_name(self, first, last):
        mv = self.store.load_memo(FULL)
        err, _ = W.do_mark(self.store, {"action": ["fix"], "row_id": [self.NAME], "fp": [W.name_fp(mv)], "f_firstname": [first], "f_lastname": [last]})
        self.assertIsNone(err)

    def test_no_check_file_looks_as_before(self):
        c = self.card()
        for words in ("Found in Lofty", "No lead named", "More than one lead", "Lofty checks this name"):
            self.assertNotIn(words, visible(c))
        self.assertNotIn("rec-found", c)

    def test_matched_says_found_in_lofty(self):
        self.check("matched", n=1)
        c = self.card()
        self.assertIn('<p class="rec-found">', c)
        self.assertIn("Found in Lofty", visible(c))

    def test_not_found_says_so_with_the_name_and_what_to_do(self):
        self.check("not_found")
        v = visible(self.card())
        self.assertIn("No lead named Test Testerston found in Lofty", v)
        self.assertIn("add them in Lofty first", v)
        self.assertIn("Wrong name?", v)

    def test_several_says_what_the_search_found_and_that_sending_will_be_refused(self):
        self.check("several", n=3)
        v = visible(self.card())
        self.assertIn("Lofty\u2019s search for Test Testerston found 3 leads", v)      # honest: it does not claim all of them are named so
        self.assertIn("refused", v)
        self.assertNotIn("is named", v)

    def test_unavailable_shows_nothing(self):
        before = visible(self.card())
        self.check("unavailable")
        c = self.card()
        self.assertEqual(visible(c), before)                                       # byte-for-byte the same words as with no check at all
        for words in ("Found in Lofty", "No lead named", "Lofty\u2019s search", "Lofty checks this name"):
            self.assertNotIn(words, visible(c))
        self.assertNotIn("rec-found", c)
        self.assertNotIn("rec-hint", c)

    def test_a_matched_check_is_hidden_after_a_send_that_found_no_lead(self):
        self.check("matched", n=1)
        st = self.root / "derived" / D.CLIENT / FULL / "state.json"
        st.write_text(json.dumps({**json.loads(st.read_text()), "push_error": "Nothing was sent to Lofty: no single lead named Test Testerston was found there."}))
        v = visible(self.card())
        self.assertNotIn("Found in Lofty", v)
        self.assertIn("no single lead named Test Testerston was found there", v)

    def test_a_fixed_name_that_only_casefold_would_equate_is_not_the_checked_name(self):
        """The guard compares NFKC + lower case, not casefold: "Strasse" is not "Strasse" with a sharp s, so the answer must not carry over."""
        self.edit_payload(FULL, lambda pl: pl["lead"].update(firstname="Stra\u00dfe"))
        self.check("matched", first="Stra\u00dfe", last="Testerston", n=1)
        self.assertIn("Found in Lofty", visible(card(self.page(), "Stra\u00dfe Testerston")))
        self.fix_name("Strasse", "Testerston")
        v = visible(card(self.page(), "Strasse Testerston"))
        self.assertNotIn("Found in Lofty", v)
        self.assertIn("Lofty checks this name when you press Send", v)

    def test_a_full_width_letter_is_the_same_name_after_nfkc(self):
        self.edit_payload(FULL, lambda pl: pl["lead"].update(firstname="\uff34est"))     # full-width T
        self.check("matched", first="Test", last="Testerston", n=1)
        mv = self.store.load_memo(FULL)
        self.assertEqual(mv.lead_check["status"], "matched")

    def test_an_answer_for_another_name_is_never_shown(self):
        self.check("matched", first="Someone", last="Else", n=1)       # e.g. left over from a different extraction
        c = self.card()
        self.assertNotIn("Found in Lofty", visible(c))

    def test_the_answer_comes_back_when_the_name_is_fixed_to_what_was_checked(self):
        self.check("matched", first="Test", last="Testerson", n=1)
        self.fix_name("Test", "Testerson")
        self.assertIn("Found in Lofty", visible(card(self.page(), "Test Testerson")))

    def test_case_and_spacing_do_not_matter(self):
        self.check("matched", first=" test ", last="TESTERSTON", n=1)
        self.assertIn("Found in Lofty", visible(self.card()))

    def test_a_hostile_name_is_escaped_and_nothing_from_lofty_is_rendered(self):
        self.edit_payload(FULL, lambda pl: pl["lead"].update(firstname="<b>x</b>", lastname="\"><script>alert(1)</script>"))
        self.check("not_found", first="<b>x</b>", last="\"><script>alert(1)</script>", leads=[{"firstName": "Zed", "lastName": "Zeta"}], phones=["555-0199"])
        page = self.page()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("Zed", page)
        self.assertNotIn("555-0199", page)
        self.assertIn("No lead named", page)

    def test_garbage_in_the_file_is_ignored(self):
        path = self.root / "derived" / D.CLIENT / FULL / "lead-check.json"
        for junk in ("not json", "[]", '{"status": "bogus", "searched": {"firstname": "Test", "lastname": "Testerston"}}', '{"status": "matched"}',
                     '{"status": "matched", "searched": "Test Testerston"}'):
            path.write_text(junk)
            v = visible(self.card())
            self.assertNotIn("Found in Lofty", v, junk)
            self.assertNotIn("Lofty checks this name", v, junk)

    def test_a_memo_that_is_on_its_way_shows_no_check(self):
        self.check("not_found")
        mv = self.store.load_memo(FULL)
        self.assertEqual(mv.lead_check["status"], "not_found")
        mv.queued = True
        self.assertNotIn("No lead named", W.render_queue_card(R.QueueItem(mv, False, 0, "sending"), date(2026, 11, 27), W.ZoneInfo("America/Los_Angeles"), date(2026, 11, 28)))


if __name__ == "__main__":
    unittest.main()
