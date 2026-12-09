"""Review page tests: offline, invented data, standard library only. Real HTTP on an ephemeral loopback port.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_web.py" -v

The page is the queue (held memos: look, fix, remove, then Send) above a read-only history ("Sent to Lofty") with a date filter.
"""
import html
import http.client
import json
import re
import sys
import tempfile
import threading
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

TODAY = date(2026, 11, 28)
A = "DEMO-20261127-0916-100001"      # Lead One: applied, sent to Lofty at 09:20 Pacific on the 27th
B = "DEMO-20261127-1330-100002"      # same lead: a refused note and a reminder
HELD = "DEMO-20261127-1200-100005"  # Lead Three: queued; contact email, a sell property, a reminder
FULL = "DEMO-20261127-1800-100010"  # queued; the test lead's name heard wrong ("Testerston"); six items


def hidden_inputs(fragment: str) -> dict:
    out: dict = {}
    for name, value in re.findall(r'<input type="hidden" name="([^"]*)" value="([^"]*)">', fragment):
        out.setdefault(html.unescape(name), []).append(html.unescape(value))
    return out


def accept_form_for(page: str, memo_id: str) -> dict:
    forms = re.findall(r'<form class="rec-foot" method="post" action="/accept">(.*?)</form>', page, re.S)
    mine = [f for f in forms if memo_id in f]
    assert mine, f"no accept form containing {memo_id}"
    return hidden_inputs(mine[0])


def visible(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", re.sub(r"<style>.*?</style>", "", page, flags=re.S)))


def card(page: str, heading: str) -> str:
    """One recording's card in the queue, found by its (displayed) name."""
    return re.search(rf'<article class="rec" id="m-[^"]*"(?:(?!</article>).)*?<h3 class="rec-name"[^>]*>{re.escape(heading)}</h3>.*?</article>',
                     page, re.S).group(0)


def runbar(page: str) -> str:
    return re.search(r'<div class="runbar".*?</div>', page, re.S).group(0)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D.build(Path(self.tmp.name))
        self.due = "2026-12-02T09:00:00-08:00"
        D.write_memo(self.root, FULL, "2026-11-28T02:00:00+00:00",
                     {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T02:01:00+00:00"},
                     D.payload(D.lead("Test", "Testerston", phonenumber="555-0142", email="t@example.test"),
                               [D.prop("sell", "100 Sample Road", "wants to list", bd=3, value=700000), D.prop("buy", None, "looked at a house")],
                               "Met Test Testerston today.",
                               [D.reminder(self.due, "Call Test Testerston about the listing", "call him about the listing on Wednesday"),
                                D.reminder("2026-12-05T09:00:00-08:00", "Send the agreement", "send the agreement on Saturday")],
                               ["Heard the name only once: please check the spelling.", "[check] reminder 1: offset -07:00 corrected to -08:00."]), [])
        self.store = R.Store(D.CLIENT, self.root, self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def page(self, day=date(2026, 11, 27), error=None, info=None):
        return W.render_page(self.store, day, error, today=TODAY, info=info)

    def edit_payload(self, memo_id, fn):
        path = self.root / "derived" / D.CLIENT / memo_id / "payload.json"
        pl = json.loads(path.read_text())
        fn(pl)
        path.write_text(json.dumps(pl))

    def row(self, row_id):
        return self.store.find_row(row_id)[1]

    def accept_everything_in(self, memo_id):
        err, n = W.do_accept(self.store, accept_form_for(self.page(), memo_id))
        self.assertIsNone(err)
        return n


class Reading(Base):
    def test_page_reads_as_sentences_and_has_none_of_the_jargon(self):
        text = visible(self.page())
        for wanted in ("Lead One", "Link Lead One with the plumber", "Mon, Nov 30 · 2:00 PM", "9:20 AM", "100 Sample Road",
                       "3 bd · 2 ba · 1,800 sq ft · $750,000", "Buying", "Selling", "Contact", "Phone 555-0142",
                       "Lead Three", "Test Testerston"):
            self.assertIn(wanted, text)
        for jargon in ("DEMO-2026", "lead 4001", "heard as", "HTTP 403", "200127", "[check]", "In Lofty", "apply_mode", "phase", "applied",
                       "memo", "row_id", "fp", "payload", "held", "outbox", "runner"):
            # the exact words Lofty will get (D17) are quoted as they are: a reminder there has always started "From the memo:"
            self.assertNotIn(jargon, visible(re.sub(r'<pre class="plan-text">.*?</pre>', "", self.page(), flags=re.S)), jargon)
        self.assertIn('From the memo: "call him about the listing on Wednesday"', html.unescape(text))

    def test_the_queue_comes_first_and_says_nothing_goes_until_send(self):
        page = self.page()
        self.assertIn("<h1>Waiting to send</h1>", page)
        self.assertIn("Nothing goes to Lofty until you run it.", page)
        self.assertLess(page.index("Waiting to send"), page.index("Sent to Lofty"))
        self.assertLess(page.index("Test Testerston"), page.index("Sent to Lofty"))
        self.assertIn("2 recordings", visible(page))

    def test_an_empty_queue_says_nothing_is_waiting(self):
        for m in (HELD, FULL):
            st = self.root / "derived" / D.CLIENT / m / "state.json"
            st.write_text(json.dumps({**json.loads(st.read_text()), "phase": "dismissed"}))
        page = self.page()
        self.assertIn("<h1>Nothing waiting</h1>", page)
        self.assertNotIn("Nothing goes to Lofty until", page)
        self.assertNotIn('action="/send"', page)

    def test_a_refused_change_in_the_history_says_so_in_plain_words_without_the_error(self):
        page = self.page()
        self.assertIn("Didn’t save to Lofty", page)
        self.assertNotIn("not granted permission", page)

    def test_the_history_opens_on_the_latest_day_with_sent_changes_not_on_today(self):
        page = W.render_page(self.store, None, today=date(2026, 12, 5))
        self.assertIn('<h3 class="day">Saturday, November 28</h3>', page)
        self.assertIn("Likes the yellow house", page)
        self.assertNotIn("Lead One", page)

    def test_an_empty_day_links_to_the_nearest_day_with_changes(self):
        page = self.page(day=date(2026, 12, 3))
        self.assertIn("Nothing was sent on this day.", page)
        self.assertIn('href="/?day=2026-11-28#sent"', page)

    def test_day_arrows_skip_days_with_nothing(self):
        page = W.render_page(self.store, date(2026, 11, 28), today=TODAY)
        self.assertIn('href="/?day=2026-11-27#sent"', page)
        self.assertIn('<h3 class="day">Today</h3>', page)

    def test_there_is_a_date_filter_that_asks_for_that_day(self):
        page = self.page()
        self.assertIn('<form class="datef" method="get" action="/">', page)
        self.assertIn('<input type="date" name="day" value="2026-11-27" max="2026-11-28">', page)

    def test_times_are_the_clients_not_utc(self):
        self.assertIn("5:30 PM", self.page())                    # applied 01:30Z on the 28th = 17:30 on the 27th
        # FULL was recorded at 02:00Z on the 28th = 18:00 on the 27th in the client's zone, so with today = the 28th it reads "Yesterday"
        self.assertIn("Yesterday, 6:00 PM", self.page())

    def test_the_reminder_time_picker_is_prefilled_from_the_stored_wall_clock(self):
        self.assertIn('type="datetime-local" name="f_timedueby" value="2026-12-02T09:00"', self.page())

    def test_lowercase_names_are_capitalised_for_display_only(self):
        self.edit_payload("DEMO-20261127-1230-100007", lambda pl: pl["lead"].update(firstname="test", lastname="testerson"))
        self.assertIn("Test Testerson", self.page())
        self.assertEqual(self.store.load_memo("DEMO-20261127-1230-100007").lead_name, "test testerson")   # stored as heard

    def test_everything_from_a_transcript_is_escaped(self):
        self.edit_payload(FULL, lambda pl: pl.update(notes="<script>alert(1)</script> & more"))
        page = self.page()
        self.assertNotIn("<script>alert(1)", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; more", page)

    def test_models_doubts_show_but_runner_check_lines_do_not(self):
        page = self.page()
        self.assertIn("Worth a look", page)
        self.assertIn("Heard the name only once", page)
        self.assertNotIn("[check]", page)
        self.assertNotIn("corrected to", page)

    def test_a_failed_memo_is_listed_plainly(self):
        page = self.page(date(2026, 11, 28))
        self.assertIn("Needs a look", page)
        self.assertIn("Something went wrong with this one.", page)
        self.assertNotIn("the reply was not JSON", page)

    def test_the_sent_history_cannot_be_changed(self):
        sent = self.page().split('id="sent"', 1)[1]
        self.assertNotIn('action="/mark"', sent)
        self.assertNotIn('action="/accept"', sent)
        self.assertNotIn("Fix</summary>", sent)

    def test_a_memo_that_came_back_from_a_send_that_wrote_nothing_explains_why(self):
        st = self.root / "derived" / D.CLIENT / FULL / "state.json"
        st.write_text(json.dumps({**json.loads(st.read_text()), "push_error": "Nothing was sent to Lofty: no single lead there matches this name."}))
        self.assertIn("no single lead there matches this name", card(self.page(), "Test Testerston"))

    def test_the_runners_reasons_become_plain_flags(self):
        st = self.root / "derived" / D.CLIENT / HELD / "state.json"
        st.write_text(json.dumps({**json.loads(st.read_text()), "blocking": ["lead first name 'Lead' does not appear in the transcript"]}))
        c = card(self.page(), "Lead Three")
        self.assertIn("Check the name: it may have been heard wrong.", c)
        self.assertNotIn("transcript", c)


class Queue(Base):
    def test_each_recording_is_a_card_with_a_name_fix_and_its_items(self):
        c = card(self.page(), "Test Testerston")
        self.assertIn("Wrong name?", c)
        self.assertIn('name="f_firstname" maxlength="30" value="Test"', c)
        self.assertIn('name="f_lastname" maxlength="30" value="Testerston"', c)
        self.assertEqual(c.count('<li class="item item--'), 6)
        self.assertIn("All of this looks right", c)

    def test_the_run_bar_unlocks_only_when_a_recording_is_ready_and_counts_what_is_left(self):
        bar = runbar(self.page())
        self.assertIn('data-state="none" data-ready="0"', bar)                 # locked, and says why
        self.assertIn('aria-disabled="true"', bar)
        self.assertIn("Look at 9 more items to unlock", bar)                    # HELD 3 + FULL 6
        self.accept_everything_in(FULL)
        page = self.page()
        bar = runbar(page)
        self.assertIn('data-state="some" data-ready="1"', bar)
        self.assertNotIn("aria-disabled", bar)
        self.assertIn("Run queued changes now", bar)
        self.assertIn("1 recording ready · 3 items still to look at", bar)
        self.assertIn('<p class="rec-foot rec-done">', card(page, "Test Testerston"))
        self.assertIn("Ready to send</p>", card(page, "Test Testerston"))

    def test_a_sent_recording_is_read_only_and_says_it_is_on_its_way(self):
        self.accept_everything_in(FULL)
        self.store.send(by="client")
        page = self.page()
        c = card(page, "Test Testerston")
        self.assertIn("On its way to Lofty…", c)
        self.assertNotIn('action="/mark"', c)
        self.assertNotIn('action="/accept"', c)
        self.assertIn('<span class="num">1</span> on the way</span>', page)
        self.assertIn('data-state="none" data-ready="0"', runbar(page))       # HELD still needs a look; the sent one is not counted
        self.assertNotIn('data-swipe', c)
        self.assertNotIn('data-action=', c)

    def test_the_card_button_says_the_rest_when_something_is_set_aside(self):
        self.assertIn("All of this looks right", card(self.page(), "Test Testerston"))
        self.store.add_mark(f"{FULL}:reminder:1", "delete")
        self.assertIn("The rest looks right", card(self.page(), "Test Testerston"))

    def test_a_missing_name_must_be_added_before_the_memo_can_go(self):
        self.edit_payload(FULL, lambda pl: pl["lead"].update(firstname=None))
        self.accept_everything_in(FULL)
        page = self.page()
        self.assertIn("Add a name above before this can be sent.", page)
        self.assertIn('data-state="none" data-ready="0"', runbar(page))
        self.assertIn("Needs a name", card(page, "Testerston"))


class Actions(Base):
    def form_from(self, memo_id, day=date(2026, 11, 27)):
        return accept_form_for(self.page(day), memo_id)

    def test_accept_card_marks_what_was_on_screen(self):
        self.assertEqual(self.accept_everything_in(FULL), 6)
        self.assertTrue(all(r.mark == "accept" for r in self.store.load_memo(FULL).rows))
        self.assertTrue(all(r.mark is None for r in self.store.load_memo(HELD).rows))      # another recording is untouched

    def test_a_row_marked_in_another_tab_is_not_overwritten_by_the_card_button(self):
        form = self.form_from(FULL)
        self.store.add_mark(f"{FULL}:reminder:0", "delete")
        W.do_accept(self.store, form)
        self.assertEqual(self.row(f"{FULL}:reminder:0").mark, "delete")
        self.assertEqual(self.row(f"{FULL}:note:0").mark, "accept")

    def test_a_row_that_changed_after_the_page_loaded_is_skipped(self):
        form = self.form_from(FULL)
        self.edit_payload(FULL, lambda pl: pl["reminders"][0].update(title="A different reminder entirely"))
        W.do_accept(self.store, form)
        self.assertIsNone(self.row(f"{FULL}:reminder:0").mark)        # the person never saw this title
        self.assertEqual(self.row(f"{FULL}:reminder:1").mark, "accept")

    def test_a_forged_form_cannot_accept_a_row_that_was_already_sent_or_is_on_its_way(self):
        self.accept_everything_in(FULL)
        self.store.send(by="client")                                      # FULL is now on its way
        applied = f"{A}:reminder:0"
        sending = f"{FULL}:reminder:0"
        W.do_accept(self.store, {"row_id": [applied, sending],
                                 f"fp_{applied}": [W.fingerprint(self.row(applied))], f"fp_{sending}": [W.fingerprint(self.row(sending))]})
        self.assertIsNone(self.row(applied).mark)
        self.assertFalse(self.store.mark_path(A).exists())

    def test_remove_then_undo(self):
        rid = f"{FULL}:reminder:1"
        err, anchor = W.do_mark(self.store, {"action": ["remove"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))]})
        self.assertIsNone(err)
        self.assertEqual(anchor, "r-" + rid.replace(":", "-"))
        page = self.page()
        row = re.search(rf'<li [^>]*id="{anchor}".*?</li>', page, re.S).group(0)
        self.assertIn('data-mark="delete"', row)
        self.assertIn("Won’t be sent", row)
        self.assertIn('data-action="clear"', row)
        err, _ = W.do_mark(self.store, {"action": ["clear"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))]})
        self.assertIsNone(err)
        self.assertIsNone(self.row(rid).mark)
        row = re.search(rf'<li [^>]*id="{anchor}".*?</li>', self.page(), re.S).group(0)
        self.assertIn('data-mark="none" data-swipe', row)
        self.assertNotIn("Won’t be sent", row)

    def test_fix_a_reminder_with_the_date_picker_value(self):
        rid = f"{FULL}:reminder:0"
        err, _ = W.do_mark(self.store, {"action": ["fix"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))],
                                        "f_title": ["Call Test Testerston about the sale"], "f_timedueby": ["2026-12-04T14:00"]})
        self.assertIsNone(err)
        ev = self.store.read_marks(FULL)[rid]
        self.assertEqual(ev["new"]["timedueby"], "2026-12-04T14:00:00-08:00")      # the runner's own offset check
        page = self.page()
        self.assertIn("Call Test Testerston about the sale", page)
        self.assertIn("Fri, Dec 4 · 2:00 PM", page)
        self.assertIn("Edited · will be sent", page)

    def test_errors_are_plain_and_nothing_is_recorded(self):
        rid = f"{FULL}:reminder:0"
        fp = W.fingerprint(self.row(rid))
        sent = f"{A}:reminder:0"
        cases = [({"action": ["fix"], "row_id": [rid], "fp": [fp], "f_title": ["Call Test Testerston about the listing"],
                   "f_timedueby": ["2026-12-02T09:00"]}, "Nothing changed"),                                       # Save with no edits
                 ({"action": ["fix"], "row_id": [rid], "fp": [fp], "f_title": [""]}, "needs a title"),
                 ({"action": ["remove"], "row_id": [rid], "fp": ["0" * 12]}, "just changed"),
                 ({"action": ["remove"], "row_id": [sent], "fp": [W.fingerprint(self.row(sent))]}, "already gone to Lofty"),
                 ({"action": ["remove"], "row_id": ["nope"], "fp": [fp]}, "unknown row"),
                 ({"action": ["explode"], "row_id": [rid], "fp": [fp]}, "didn’t work")]
        for form, expect in cases:
            err, _ = W.do_mark(self.store, form)
            self.assertIn(expect.lower(), (err or "").lower(), str(form))
        self.assertFalse(self.store.mark_path(FULL).exists())
        self.assertFalse(self.store.mark_path(A).exists())

    def test_nothing_can_be_changed_once_it_is_on_its_way(self):
        self.accept_everything_in(FULL)
        self.store.send(by="client")
        rid = f"{FULL}:reminder:0"
        err, _ = W.do_mark(self.store, {"action": ["remove"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))]})
        self.assertIn("on its way to Lofty", err)
        self.assertEqual(self.row(rid).mark, "accept")


class NameFix(Base):
    NAME = f"{FULL}:name:0"

    def fix(self, first="Test", last="Testerson", fp=None):
        mv = self.store.load_memo(FULL)
        return W.do_mark(self.store, {"action": ["fix"], "row_id": [self.NAME], "fp": [fp or W.name_fp(mv)], "f_firstname": [first], "f_lastname": [last]})

    def test_the_name_can_be_fixed_and_undone_from_the_card(self):
        err, anchor = self.fix()
        self.assertIsNone(err)
        self.assertEqual(anchor, f"m-{FULL}")
        c = card(self.page(), "Test Testerson")
        self.assertIn("Changed from “Test Testerston”", c)
        self.assertNotIn("Wrong name?", c)
        mv = self.store.load_memo(FULL)
        err, _ = W.do_mark(self.store, {"action": ["clear"], "row_id": [self.NAME], "fp": [W.name_fp(mv)]})
        self.assertIsNone(err)
        self.assertIn("Wrong name?", card(self.page(), "Test Testerston"))

    def test_a_bad_or_stale_name_is_refused_in_plain_words(self):
        err, _ = self.fix(first="")
        self.assertIn("first name is needed", err)
        err, _ = self.fix(fp="0" * 12)
        self.assertIn("just changed", err)
        err, _ = self.fix(first="Test", last="Testerston")
        self.assertIn("Nothing changed", err)
        err, _ = W.do_mark(self.store, {"action": ["remove"], "row_id": [self.NAME], "fp": [W.name_fp(self.store.load_memo(FULL))]})
        self.assertIsNotNone(err)                                          # a name can be changed, not "removed"
        self.assertFalse(self.store.mark_path(FULL).exists())

    def test_a_sent_recordings_name_cannot_be_changed(self):
        mv = self.store.load_memo(A)
        err, _ = W.do_mark(self.store, {"action": ["fix"], "row_id": [f"{A}:name:0"], "fp": [W.name_fp(mv)], "f_firstname": ["X"], "f_lastname": ["Y"]})
        self.assertIn("already gone to Lofty", err)

    def test_rows_with_the_old_spelling_are_flagged_and_need_their_own_thats_fine(self):
        self.accept_everything_in(FULL)
        self.fix()
        page = self.page()
        c = card(page, "Test Testerson")
        self.assertEqual(c.count("Still says “Testerston”. Is that right?"), 2)      # the reminder title and the note
        self.assertEqual(c.count("That’s fine</button>"), 2)
        self.assertIn('data-state="none" data-ready="0"', runbar(page))             # not ready: two rows need a look
        form = accept_form_for(page, FULL) if "action=\"/accept\"" in c else {}
        self.assertTrue(all("reminder:0" not in rid and "note:0" not in rid for rid in form.get("row_id", [])))   # the blanket button skips them
        rid = f"{FULL}:note:0"                                                         # "That's fine" is the person's own look
        err, _ = W.do_mark(self.store, {"action": ["accept"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))]})
        self.assertIsNone(err)
        self.assertEqual(self.row(rid).mark, "accept")
        self.assertIsNone(self.row(rid).recheck)


class ContactMode(Base):
    """Replace or add a phone number or email: the choice is in the Edit sheet, default replace, and the card says what will happen."""

    def setUp(self):
        super().setUp()
        self.set_flag(True)

    def set_flag(self, on):
        (self.root / "clients").mkdir(exist_ok=True)
        (self.root / "clients" / f"{D.CLIENT}.json").write_text(json.dumps({"contact_mode": on}))
        self.store = R.Store(D.CLIENT, self.root, self.root)

    def test_with_contact_mode_off_the_page_promises_nothing_and_offers_no_choice(self):
        """The run keeps the old rule (a note, never an overwrite) while the flag is off, so the card must not say "Replaces" and the sheet must not ask."""
        self.set_flag(False)
        li = self.lead_li(FULL)
        self.assertNotIn("Replaces", li)
        self.assertNotIn("Added as another", li)
        self.assertNotIn("f_phone_mode", li)
        self.assertNotIn("f_email_mode", li)
        self.set_flag(True)
        self.assertIn("Replaces his phone number", self.lead_li(FULL))

    def lead_li(self, memo_id):
        rid = f"{memo_id}:lead:0"
        return re.search(rf'<li [^>]*id="r-{rid.replace(":", "-")}".*?</li>', self.page(), re.S).group(0)

    def test_the_card_says_what_will_happen_to_numbers_he_may_already_have(self):
        li = self.lead_li(FULL)
        self.assertIn("Replaces his phone number if he has one", li)
        self.assertIn("Replaces his email if he has one", li)

    def test_only_a_number_that_is_in_the_row_gets_a_choice_in_the_edit_sheet(self):
        full = self.lead_li(FULL)
        self.assertIn('<select name="f_phone_mode">', full)
        self.assertIn('<select name="f_email_mode">', full)
        self.assertIn('<option value="replace" selected>Replace it</option>', full)
        self.assertIn('<option value="add">Add as another number</option>', full)
        held = self.lead_li(HELD)                                  # Lead Three has an email and no phone
        self.assertIn('<select name="f_email_mode">', held)
        self.assertNotIn("f_phone_mode", held)

    def test_saving_the_sheet_with_add_records_the_choice_and_the_card_then_says_so(self):
        rid = f"{FULL}:lead:0"
        form = {"action": ["fix"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))],
                "f_phonenumber": ["555-0142"], "f_phone_mode": ["add"], "f_email": ["t@example.test"], "f_email_mode": ["replace"], "f_address": [""]}
        err, _ = W.do_mark(self.store, form)
        self.assertIsNone(err)
        self.assertEqual(self.row(rid).new_value["phone_mode"], "add")
        li = self.lead_li(FULL)
        self.assertIn("Added as another phone number", li)
        self.assertIn("Replaces his email if he has one", li)

    def test_a_bad_choice_in_a_forged_form_is_refused(self):
        rid = f"{FULL}:lead:0"
        err, _ = W.do_mark(self.store, {"action": ["fix"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))], "f_phone_mode": ["overwrite"]})
        self.assertIsNotNone(err)
        self.assertIsNone(self.row(rid).mark)

    def test_the_fingerprint_changes_with_the_choice_so_a_stale_tab_cannot_overwrite_it(self):
        rid = f"{FULL}:lead:0"
        before = W.fingerprint(self.row(rid))
        self.store.add_mark(rid, "change", {"phone_mode": "add"})
        self.assertNotEqual(W.fingerprint(self.row(rid)), before)
        err, _ = W.do_mark(self.store, {"action": ["remove"], "row_id": [rid], "fp": [before]})       # the old tab's Cancel
        self.assertIsNotNone(err)
        self.assertEqual(self.row(rid).mark, "change")

    def test_a_sent_memo_shows_no_promise_about_replacing(self):
        payload = D.payload(D.lead("Test", "Testerson", phonenumber="503 5550142"), [], None, [])
        for phase, expect in (("held", "Replaces his phone number if he has one"), ("applied", "")):
            row = R.build_rows("M-1", phase, payload, [], False)[0]
            row.contact = True
            self.assertEqual(W.row_view(row)["sub"], expect, phase)


class StaleTabs(Base):
    """The fingerprint covers the item's state, not only its words: a post from a page rendered before another tab (or a name
    fix) changed that state is refused, never applied on top of it."""
    RID = f"{FULL}:note:0"

    def post(self, action, fp):
        return W.do_mark(self.store, {"action": [action], "row_id": [self.RID], "fp": [fp]})

    def test_a_stale_accept_after_another_tabs_cancel_is_refused(self):
        seen = W.fingerprint(self.row(self.RID))                          # tab B renders
        self.assertIsNone(self.post("remove", W.fingerprint(self.row(self.RID)))[0])   # tab A cancels
        err, _ = self.post("accept", seen)                                 # tab B, stale, accepts
        self.assertEqual(err, "That item just changed. Please look at it again.")
        self.assertEqual(self.row(self.RID).mark, "delete")

    def test_a_stale_cancel_after_another_tabs_accept_is_refused(self):
        seen = W.fingerprint(self.row(self.RID))
        self.assertIsNone(self.post("accept", W.fingerprint(self.row(self.RID)))[0])
        err, _ = self.post("remove", seen)
        self.assertIn("just changed", err)
        self.assertEqual(self.row(self.RID).mark, "accept")
        self.assertEqual(len(self.store.read_marks(FULL)), 1)

    def test_a_stale_accept_after_a_name_fix_is_refused_and_the_row_asks_for_a_recheck(self):
        seen = W.fingerprint(self.row(self.RID))                           # rendered with the old name, no re-check prompt
        mv = self.store.load_memo(FULL)
        err, _ = W.do_mark(self.store, {"action": ["fix"], "row_id": [f"{FULL}:name:0"], "fp": [W.name_fp(mv)],
                                        "f_firstname": ["Test"], "f_lastname": ["Testerson"]})
        self.assertIsNone(err)
        err, _ = self.post("accept", seen)
        self.assertIn("just changed", err)
        row = self.row(self.RID)
        self.assertEqual((row.mark, row.recheck), (None, "Testerston"))     # "Testerston" cannot ship under a stale OK
        page = self.page()
        self.assertIn("Still says “Testerston”. Is that right?", re.search(rf'<li [^>]*data-row="{self.RID}".*?</li>', page, re.S).group(0))
        self.assertIsNone(self.post("accept", W.fingerprint(row))[0])       # the fresh "That's fine" works
        self.assertEqual((self.row(self.RID).mark, self.row(self.RID).recheck), ("accept", None))

    def test_a_fresh_undo_works_and_a_stale_undo_does_not(self):
        self.assertIsNone(self.post("accept", W.fingerprint(self.row(self.RID)))[0])
        marked = W.fingerprint(self.row(self.RID))                         # what the Undo form on the marked row carries
        page = self.page()
        row = re.search(rf'<li [^>]*data-row="{self.RID}".*?</li>', page, re.S).group(0)
        self.assertIn(f'name="fp" value="{marked}"', row)
        self.assertIsNone(self.post("clear", marked)[0])
        self.assertIsNone(self.row(self.RID).mark)
        self.assertIn("just changed", self.post("clear", marked)[0])      # the same Undo again, now stale

    def test_the_card_button_still_accepts_the_unmarked_rows_it_showed(self):
        form = accept_form_for(self.page(), FULL)
        self.assertEqual(W.do_accept(self.store, form)[1], 6)


class Send(Base):
    def test_send_leaves_a_request_and_says_so(self):
        self.accept_everything_in(FULL)
        err, info = W.do_send(self.store)
        self.assertIsNone(err)
        self.assertIn("Sending 1 recording to Lofty.", info)
        self.assertIn("1 still need a look.", info)
        self.assertTrue((self.store.outbox / f"{FULL}.json").exists())
        self.assertFalse((self.store.outbox / f"{HELD}.json").exists())               # never sent unlooked-at

    def test_send_with_nothing_ready_is_a_plain_error_and_leaves_nothing(self):
        err, info = W.do_send(self.store)
        self.assertEqual(err, "Nothing is ready to send yet. Look at each item first.")
        self.assertIsNone(info)
        self.assertFalse(self.store.outbox.exists())

    def test_send_with_an_empty_queue_says_there_is_nothing_to_send(self):
        for m in (HELD, FULL):
            st = self.root / "derived" / D.CLIENT / m / "state.json"
            st.write_text(json.dumps({**json.loads(st.read_text()), "phase": "dismissed"}))
        self.assertEqual(W.do_send(self.store)[0], "There is nothing to send.")

    def test_pressing_send_twice_does_not_queue_twice(self):
        self.accept_everything_in(FULL)
        W.do_send(self.store)
        err, info = W.do_send(self.store)
        self.assertIsNotNone(err)
        self.assertEqual(len(list(self.store.outbox.glob("*.json"))), 1)


class SampleLabel(unittest.TestCase):
    def test_the_page_says_sample_data_for_the_demo_client_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = D.build_demo(Path(tmp))
            demo = W.render_page(R.Store(D.CLIENT, root, root), None, today=TODAY)
            other = W.render_page(R.Store("acme-realty", root, root), None, today=TODAY)
            self.assertIn("Sample data, made up for testing. Nothing here came from Lofty.", demo)
            self.assertNotIn("Sample data", other)
            self.assertIn("Test Testerson", demo)
            before = demo.split('<p class="banner banner--sample">', 1)[0]
            self.assertNotIn("<h1>", before)                              # the label comes before everything else


class Server(Base):
    def setUp(self):
        super().setUp()
        self.srv = W.make_server(self.store, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read().decode("utf-8", "replace")
        c.close()
        return r, data

    def post(self, path, fields, **headers):
        body = "&".join(f"{k}={v}" for k, v in fields.items())
        h = {"Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://127.0.0.1:{self.port}", **headers}
        return self.req("POST", path, body, h)

    def test_remove_over_http_and_a_cross_site_remove_is_refused(self):
        form = remove_form(self.page(), FULL)
        fields = {k: v[0] for k, v in form.items()}
        for hdr in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            r, _ = self.post("/mark", fields, **hdr)
            self.assertEqual(r.status, 403, hdr)
        self.assertFalse(self.store.outbox.exists())
        r, _ = self.post("/mark", fields)
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/?day=2026-11-27")
        self.assertTrue(json.loads((self.store.outbox / f"{FULL}.json").read_text())["remove"])
        _, body = self.req("GET", "/?day=2026-11-27")
        self.assertNotIn(f'id="m-{FULL}"', body)

    def test_get_serves_the_page_with_safe_headers(self):
        r, body = self.req("GET", "/?day=2026-11-27")
        self.assertEqual(r.status, 200)
        self.assertIn("Lead One", body)
        self.assertIn("form-action 'self'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        # "no-referrer" makes browsers send `Origin: null` on form posts, which our own cross-site check refuses (found in a real browser).
        self.assertEqual(r.getheader("Referrer-Policy"), "same-origin")
        self.assertEqual(re.findall(r"<script[^>]*>", body), [f'<script data-cfasync="false" src="/app.js?v={W.ASSETS["/app.js"].version}" defer>'])
        self.assertIn("defer></script><title>", body)                 # an empty element: no inline code

    def test_a_foreign_host_header_is_refused(self):
        r, _ = self.req("GET", "/", headers={"Host": "evil.example"})
        self.assertEqual(r.status, 421)
        r, _ = self.req("GET", "/", headers={"Host": f"127.0.0.1.evil.example:{self.port}"})
        self.assertEqual(r.status, 421)
        r, _ = self.req("GET", "/", headers={"Host": f"localhost:{self.port + 1}"})       # a tunnel changes the port: still fine
        self.assertEqual(r.status, 200)

    def test_cross_site_posts_are_refused_and_record_nothing(self):
        rid = f"{FULL}:reminder:1"
        fields = {"action": "remove", "row_id": rid, "fp": W.fingerprint(self.row(rid)), "day": "2026-11-27"}
        for hdr in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            r, _ = self.post("/mark", fields, **hdr)
            self.assertEqual(r.status, 403, hdr)
        self.assertFalse(self.store.mark_path(FULL).exists())

    def test_a_cross_site_send_is_refused_and_queues_nothing(self):
        self.accept_everything_in(FULL)
        for hdr in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            r, _ = self.post("/send", {"day": "2026-11-27"}, **hdr)
            self.assertEqual(r.status, 403, hdr)
        self.assertFalse(self.store.outbox.exists())

    def test_a_post_redirects_back_and_the_page_shows_the_mark(self):
        rid = f"{FULL}:reminder:1"
        r, _ = self.post("/mark", {"action": "remove", "row_id": rid, "fp": W.fingerprint(self.row(rid)), "day": "2026-11-27"})
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), f"/?day=2026-11-27#r-{FULL}-reminder-1")
        _, body = self.req("GET", "/?day=2026-11-27")
        self.assertIn('data-mark="delete"', re.search(rf'<li [^>]*id="r-{FULL}-reminder-1".*?</li>', body, re.S).group(0))

    def test_send_over_http_queues_the_ready_recording_and_the_banner_says_so(self):
        self.accept_everything_in(FULL)
        r, _ = self.post("/send", {"day": "2026-11-27"})
        self.assertEqual(r.status, 303)
        self.assertIn("m=Sending", r.getheader("Location"))
        self.assertTrue((self.store.outbox / f"{FULL}.json").exists())
        _, body = self.req("GET", r.getheader("Location"))
        self.assertIn("Sending 1 recording to Lofty.", body)
        self.assertIn("On its way to Lofty…", body)

    def test_an_error_comes_back_as_a_plain_banner(self):
        r, _ = self.post("/mark", {"action": "remove", "row_id": f"{FULL}:reminder:1", "fp": "000000000000", "day": "2026-11-27"})
        self.assertEqual(r.status, 303)
        _, body = self.req("GET", r.getheader("Location").split("#")[0])
        self.assertIn("That item just changed. Please look at it again.", body)

    def test_the_date_filter_is_a_plain_get(self):
        r, body = self.req("GET", "/?day=2026-11-28")
        self.assertEqual(r.status, 200)
        self.assertIn("Likes the yellow house", body)
        r, body = self.req("GET", "/?day=not-a-date")
        self.assertEqual(r.status, 200)

    def test_bad_bodies_and_paths(self):
        r, _ = self.req("POST", "/mark", "x" * (W.MAX_BODY + 1), {"Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(r.status, 400)
        r, _ = self.req("POST", "/mark", "a=b", {"Content-Type": "text/plain", "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(r.status, 400)
        r, _ = self.post("/elsewhere", {"a": "b"})
        self.assertEqual(r.status, 404)
        r, _ = self.req("GET", "/etc/passwd")
        self.assertEqual(r.status, 404)
        r, body = self.req("GET", "/healthz")
        self.assertEqual((r.status, body), (200, "ok"))

    def test_it_will_not_bind_to_anything_but_loopback(self):
        for host in ("0.0.0.0", "10.0.0.5", "::"):
            with self.assertRaises(SystemExit):
                W.make_server(self.store, host, 0)

    def test_host_header_parsing(self):
        for good in ("127.0.0.1", "127.0.0.1:8080", "localhost", "LOCALHOST:9000", "[::1]:8080"):
            self.assertTrue(W.host_ok(good), good)
        for bad in (None, "", "evil.example", "127.0.0.1.evil.example", "localhost.evil.example:80", "0.0.0.0:80"):
            self.assertFalse(W.host_ok(bad), bad)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------------------------------
# D18 (Will, 2026-12-03): take a whole recording off the queue without running the others

EMPTY = "DEMO-20261128-0416-100020"   # a recording made by accident: no name heard, nothing to add


def remove_form(page: str, memo_id: str) -> dict | None:
    m = re.search(rf'<details class="rec-remove"(?:(?!</details>).)*?value="{re.escape(memo_id)}:remove:0".*?</details>', page, re.S)
    return hidden_inputs(m.group(0)) if m else None


class RemoveRecording(Base):
    def setUp(self):
        super().setUp()
        D.write_memo(self.root, EMPTY, "2026-11-28T04:16:00+00:00",
                     {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T04:17:00+00:00",
                      "blocking": ["no lead name was found in the memo"]},
                     D.payload(D.lead(None), [], None, [], ["Transcript reads only 'action button just talks.'"]), [])

    def queued_ids(self):
        return [i.memo.memo_id for i in self.store.queue()]

    def test_every_open_card_offers_remove_even_one_with_nothing_to_add_and_no_name(self):
        page = self.page()
        for memo in (EMPTY, FULL, HELD):
            form = remove_form(page, memo)
            self.assertIsNotNone(form, memo)
            self.assertEqual(form["action"], ["drop"])
        sheet = re.search(rf'<details class="rec-remove"(?:(?!</details>).)*?{EMPTY}:remove:0.*?</details>', page, re.S).group(0)
        self.assertIn('data-sheet-title="Remove this recording?"', sheet)           # it asks first; the sheet's own Close keeps it
        self.assertIn("nothing from it goes to Lofty", sheet)

    def test_remove_takes_it_off_the_list_and_leaves_one_request_flagged_remove(self):
        err, anchor = W.do_mark(self.store, remove_form(self.page(), FULL))
        self.assertIsNone(err)
        self.assertIsNone(anchor)
        req = json.loads((self.store.outbox / f"{FULL}.json").read_text())
        self.assertIs(req["remove"], True)
        self.assertEqual(req["marks_sha"], self.store.marks_sha(FULL))
        self.assertEqual(sorted(p.name for p in self.store.outbox.glob("*.json")), [f"{FULL}.json"])   # the others are not sent
        self.assertNotIn(FULL, self.queued_ids())
        self.assertNotIn(FULL, [m.memo_id for m in self.store.open_memos()])
        self.assertIn(HELD, self.queued_ids())
        page = self.page()
        self.assertNotIn(f'id="m-{FULL}"', page)
        self.assertNotIn("on the way", visible(page))                    # a removal is not "on its way to Lofty"
        import payload as P
        self.assertFalse(P.has_content(self.store.final_payload(self.store.load_memo(FULL))))
        self.assertEqual(self.store.orphaned_marks(), [])

    def test_the_empty_recording_with_no_name_can_be_removed(self):
        item = next(i for i in self.store.queue() if i.memo.memo_id == EMPTY)
        self.assertTrue(item.ready)
        err, _ = W.do_mark(self.store, remove_form(self.page(), EMPTY))
        self.assertIsNone(err)
        self.assertTrue(json.loads((self.store.outbox / f"{EMPTY}.json").read_text())["remove"])
        self.assertNotIn(EMPTY, self.queued_ids())

    def test_a_remove_from_an_older_view_is_refused(self):
        form = remove_form(self.page(), FULL)
        self.store.add_mark(f"{FULL}:reminder:0", "accept")             # decided in another tab after this page loaded
        err, anchor = W.do_mark(self.store, form)
        self.assertEqual(err, "That recording just changed. Please look at it again.")
        self.assertEqual(anchor, W.memo_anchor(FULL))
        self.assertFalse(self.store.outbox.exists())
        self.assertIn(FULL, self.queued_ids())

    def test_remove_is_refused_once_it_is_on_its_way_and_after_it_was_sent(self):
        self.accept_everything_in(FULL)
        form = remove_form(self.page(), FULL)
        self.store.send(by="client")
        err, _ = W.do_mark(self.store, form)
        self.assertEqual(err, "That one is on its way to Lofty now.")
        self.assertNotIn("remove", json.loads((self.store.outbox / f"{FULL}.json").read_text()))
        self.assertIsNone(remove_form(self.page(), FULL))                  # a queued card offers no Remove
        err, _ = W.do_mark(self.store, {"action": ["drop"], "row_id": [f"{A}:remove:0"], "fp": ["x"]})
        self.assertEqual(err, "That one has already gone to Lofty. Change it in Lofty.")
        with self.assertRaises(R.ReviewError):
            self.store.remove(A)

    def test_drop_works_only_on_the_whole_recording_and_its_row_only_takes_drop(self):
        rid = f"{FULL}:reminder:0"
        err, _ = W.do_mark(self.store, {"action": ["drop"], "row_id": [rid], "fp": [W.fingerprint(self.row(rid))]})
        self.assertEqual(err, "That didn’t work. Please try again.")
        fp = self.store.load_memo(FULL).fp
        for action in ("remove", "accept", "clear", "fix"):
            err, _ = W.do_mark(self.store, {"action": [action], "row_id": [f"{FULL}:remove:0"], "fp": [fp]})
            self.assertEqual(err, "That didn’t work. Please try again.", action)
        self.assertFalse(self.store.mark_path(FULL).exists())
        self.assertFalse(self.store.outbox.exists())
        for mark in ("accept", "clear", "change"):
            with self.assertRaises(R.ReviewError):
                self.store.add_mark(f"{FULL}:remove:0", mark)

    def test_a_remove_made_before_a_re_extraction_does_not_carry_over(self):
        self.store.add_mark(f"{FULL}:remove:0", "delete")
        self.assertTrue(self.store.load_memo(FULL).removed)
        (self.store.outbox / f"{FULL}.json").unlink()                     # the runner refused it (the payload changed under it)
        self.edit_payload(FULL, lambda pl: pl["reminders"][0].update(title="Heard again, differently"))
        mv = self.store.load_memo(FULL)
        self.assertFalse(mv.removed)
        self.assertIn(FULL, self.queued_ids())
        import payload as P
        self.assertTrue(P.has_content(self.store.final_payload(mv)))
