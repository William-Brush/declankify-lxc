"""python3 -m unittest discover -s runner/tests -v   (from the declankify-lxc folder; standard library only)"""
import json, sys, unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import payload as P  # noqa: E402

TZ = "America/Los_Angeles"
JAMESON_MEMO = ("Just spoke with John Jameson, got to remember to link him with the plumber by Friday at 6 p.m. Also, need to "
                "remember his daughter Jane's birthday on January 17th. He's interested in the property on 5th Street, and then "
                "I've got to sell his property on 1245 Broadway Avenue South.")
FRANCIS_MEMO = ("Just met with Francis.  She and Blake are expecting, super exciting!  Remind me in 6 months to check in and send "
                "congratulations and a lasagna.  Add to my Friday thank you card list.  Birthday is in March.  Talked about wanting "
                "to take up knitting this winter, remind me to wish her happy birthday in march and ask how the knitting went.")


def ctx(memo_id="EX-20261013-0930-482913"):
    return P.context_for(memo_id, None, TZ, "09:00")


def jameson_reply(offsets=("-07:00", "-08:00")):
    return {
        "lead": {"firstname": "John", "lastname": "Jameson", "address": None, "phonenumber": None, "email": None},
        "properties": [
            {"agent_representation": "buy", "address": "5th Street", "bd": None, "bth": None, "sqft": None, "style": None,
             "value": None, "daysonmarket": None, "description": "He's interested in the property on 5th Street"},
            {"agent_representation": "sell", "address": "1245 Broadway Avenue South", "bd": None, "bth": None, "sqft": None,
             "style": None, "value": None, "daysonmarket": None, "description": None}],
        "notes": "His daughter Jane's birthday is January 17th.",
        "reminders": [
            {"timedueby": f"2026-10-16T18:00:00{offsets[0]}", "title": "Link John Jameson with the plumber",
             "message": "link him with the plumber by Friday at 6 p.m."},
            {"timedueby": f"2027-01-17T09:00:00{offsets[1]}", "title": "Remember John Jameson's daughter Jane's birthday",
             "message": "remember his daughter Jane's birthday on January 17th"}],
        "review_notes": ["\"January 17th\" has no year, so I used the next one after the recording date: Jan 17, 2027."]}


class Context(unittest.TestCase):
    def test_memo_id_gives_date(self):
        c = P.context_for("EX-20261125-0930-482913", None, TZ, "09:00")
        self.assertEqual((c.recorded.isoformat(), c.date_source), ("2026-11-25", "memo_id"))

    def test_bad_memo_id_falls_back_to_received_at_in_local_time(self):
        c = P.context_for("some-name", {"received_at": "2026-11-26T03:30:00Z"}, TZ, "09:00")
        self.assertEqual((c.recorded.isoformat(), c.date_source), ("2026-11-25", "received_at"))  # 03:30Z is still the 25th in Pacific

    def test_nothing_usable_means_today(self):
        now = datetime(2026, 10, 13, 12, 0, tzinfo=ZoneInfo(TZ))
        c = P.context_for("x", {}, TZ, "09:00", now=now)
        self.assertEqual((c.recorded.isoformat(), c.date_source), ("2026-10-13", "today"))

    def test_impossible_date_in_memo_id_is_not_trusted(self):
        c = P.context_for("EX-20261399-0930-1", {"received_at": "2026-11-26T20:00:00Z"}, TZ, "09:00")
        self.assertEqual(c.date_source, "received_at")

    def test_header_names_weekday_and_source(self):
        h = ctx().header("extract")
        self.assertIn("RECORDING DATE: Tuesday 2026-10-13 (source: memo_id)", h)
        self.assertIn("STEP: extract", h)


class Offsets(unittest.TestCase):
    def fix(self, raw):
        notes = []
        return P.fix_timedueby(raw, ctx(), notes, "r"), notes

    def test_run3_error_mar_1_2027_is_standard_time(self):
        out, notes = self.fix("2027-03-01T09:00:00-07:00")
        self.assertEqual(out, "2027-03-01T09:00:00-08:00")
        self.assertTrue(any("corrected to -08:00" in n for n in notes))

    def test_apr_13_2027_is_daylight_time(self):
        out, notes = self.fix("2027-04-13T09:00:00-07:00")
        self.assertEqual((out, notes), ("2027-04-13T09:00:00-07:00", []))

    def test_dst_boundaries_2026_and_2027(self):
        self.assertEqual(self.fix("2026-11-01T09:00:00-07:00")[0], "2026-11-01T09:00:00-08:00")  # fell back at 2am
        self.assertEqual(self.fix("2027-03-14T09:00:00-08:00")[0], "2027-03-14T09:00:00-07:00")  # sprang forward at 2am

    def test_missing_time_uses_default_and_says_so(self):
        out, notes = self.fix("2026-10-16")
        self.assertEqual(out, "2026-10-16T09:00:00-07:00")
        self.assertEqual(len(notes), 2)  # no time of day, no offset

    def test_utc_z_is_read_as_local_wall_clock(self):
        out, notes = self.fix("2026-10-16T18:00:00Z")
        self.assertEqual(out, "2026-10-16T18:00:00-07:00")
        self.assertTrue(any("'Z'" in n for n in notes))

    def test_unreadable_date_becomes_day_after_recording(self):
        out, notes = self.fix("next friday")
        self.assertEqual(out, "2026-10-14T09:00:00-07:00")
        self.assertTrue(notes)

    def test_nonexistent_date_becomes_day_after_recording(self):
        out, _ = self.fix("2026-02-30T09:00:00-08:00")
        self.assertEqual(out, "2026-10-14T09:00:00-07:00")

    def test_due_before_recording_is_flagged_not_changed(self):
        out, notes = self.fix("2026-10-01T09:00:00-07:00")
        self.assertEqual(out, "2026-10-01T09:00:00-07:00")
        self.assertTrue(any("before the recording date" in n for n in notes))

    def test_offset_without_colon(self):
        out, notes = self.fix("2026-10-16T18:00:00-0700")
        self.assertEqual((out, notes), ("2026-10-16T18:00:00-07:00", []))


class Reply(unittest.TestCase):
    def test_plain(self):
        obj, stray = P.parse_reply('{"a": 1}')
        self.assertEqual((obj, stray), ({"a": 1}, False))

    def test_fenced(self):
        obj, stray = P.parse_reply('```json\n{"a": 1}\n```')
        self.assertEqual((obj, stray), ({"a": 1}, False))

    def test_stray_text_is_reported(self):
        obj, stray = P.parse_reply('Here you go:\n{"a": 1}\nHope that helps')
        self.assertEqual((obj, stray), ({"a": 1}, True))

    def test_not_json(self):
        for bad in ("", "no braces here", "{not json}", "[1, 2]"):
            with self.assertRaises(P.PayloadError):
                P.parse_reply(bad)


class Normalise(unittest.TestCase):
    def test_worked_example_survives_unchanged_apart_from_nothing_to_fix(self):
        out = P.normalise(jameson_reply(), ctx(), JAMESON_MEMO)
        self.assertEqual(out.blocking, [])
        self.assertEqual(out.notes_added, [])
        self.assertEqual(out.payload["reminders"][0]["timedueby"], "2026-10-16T18:00:00-07:00")
        self.assertEqual(out.payload["reminders"][1]["timedueby"], "2027-01-17T09:00:00-08:00")
        self.assertEqual(list(out.payload), list(P.TOP_KEYS))
        self.assertEqual(list(out.payload["lead"]), list(P.LEAD_KEYS))

    def test_wrong_offsets_are_fixed_and_logged_in_review_notes(self):
        out = P.normalise(jameson_reply(offsets=("-08:00", "-07:00")), ctx(), JAMESON_MEMO)
        self.assertEqual(out.payload["reminders"][0]["timedueby"], "2026-10-16T18:00:00-07:00")
        self.assertEqual(out.payload["reminders"][1]["timedueby"], "2027-01-17T09:00:00-08:00")
        self.assertEqual(sum("corrected" in n for n in out.payload["review_notes"]), 2)

    def test_name_not_in_transcript_blocks_apply(self):
        r = jameson_reply()
        r["lead"]["firstname"] = "Jonathan"
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertTrue(out.blocking)

    def test_missing_lead_blocks_apply(self):
        out = P.normalise({"properties": [], "notes": None, "reminders": [], "review_notes": []}, ctx(), JAMESON_MEMO)
        self.assertTrue(out.blocking)

    def test_extra_fields_dropped_and_noted(self):
        r = jameson_reply()
        r["send_to"] = "everyone"
        r["lead"]["ssn"] = "123"
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertNotIn("send_to", out.payload)
        self.assertNotIn("ssn", out.payload["lead"])
        self.assertTrue(any("send_to" in n for n in out.payload["review_notes"]))

    def test_property_with_bad_representation_dropped(self):
        r = jameson_reply()
        r["properties"][0]["agent_representation"] = "rent"
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertEqual([p["agent_representation"] for p in out.payload["properties"]], ["sell"])

    def test_numbers_are_coerced(self):
        r = jameson_reply()
        r["properties"][1].update({"bd": "3", "bth": "2.5", "sqft": "1,850", "value": "$450,000", "daysonmarket": 12.0})
        p = P.normalise(r, ctx(), JAMESON_MEMO).payload["properties"][1]
        self.assertEqual((p["bd"], p["bth"], p["sqft"], p["value"], p["daysonmarket"]), (3, 2.5, 1850, 450000, 12))

    def test_empty_strings_and_null_words_become_null(self):
        r = jameson_reply()
        r["lead"].update({"address": "", "phonenumber": "null", "email": "  "})
        lead = P.normalise(r, ctx(), JAMESON_MEMO).payload["lead"]
        self.assertEqual((lead["address"], lead["phonenumber"], lead["email"]), (None, None, None))

    def test_phone_not_in_transcript_is_flagged(self):
        r = jameson_reply()
        r["lead"]["phonenumber"] = "555-0199"
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertTrue(any("phone number" in n for n in out.payload["review_notes"]))

    def test_francis_single_name_and_reminders(self):
        reply = {
            "lead": {"firstname": "Francis", "lastname": None, "address": None, "phonenumber": None, "email": None},
            "properties": [], "notes": "She and Blake are expecting. Birthday is in March. Wants to take up knitting this winter.",
            "reminders": [
                {"timedueby": "2027-04-13T09:00:00-07:00", "title": "Check in with Francis and send congratulations and a lasagna",
                 "message": "check in and send congratulations and a lasagna"},
                {"timedueby": "2026-10-16T09:00:00-07:00", "title": "Add Francis to Friday thank you card list",
                 "message": "Add to my Friday thank you card list"},
                {"timedueby": "2027-03-01T09:00:00-07:00", "title": "Wish Francis happy birthday and ask how the knitting went",
                 "message": "wish her happy birthday in march and ask how the knitting went"}],
            "review_notes": []}
        out = P.normalise(reply, ctx(), FRANCIS_MEMO)
        self.assertEqual(out.blocking, [])
        self.assertEqual(out.payload["reminders"][2]["timedueby"], "2027-03-01T09:00:00-08:00")  # Run 3's error, fixed here

    def test_reminder_keeps_title_then_message_in_that_order(self):
        out = P.normalise(jameson_reply(), ctx(), JAMESON_MEMO)
        self.assertEqual(list(out.payload["reminders"][0]), ["timedueby", "title", "message"])

    def test_missing_title_falls_back_to_the_message_and_says_so(self):
        r = jameson_reply()
        del r["reminders"][0]["title"]
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertEqual(out.payload["reminders"][0]["title"], "link him with the plumber by Friday at 6 p.m.")
        self.assertTrue(any("no title was given" in n for n in out.payload["review_notes"]))

    def test_a_property_with_no_address_or_details_is_flagged_as_maybe_a_note(self):
        r = jameson_reply()
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertFalse(any("no address or details" in n for n in out.payload["review_notes"]))   # 5th Street has an address
        r["properties"][0]["address"] = None
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertTrue(any("property 1 has no address or details" in n for n in out.payload["review_notes"]))
        self.assertEqual(len(out.payload["properties"]), 2)        # flagged, never dropped: the client decides

    def test_title_that_does_not_name_the_lead_is_flagged(self):
        r = jameson_reply()
        r["reminders"][0]["title"] = "Link him with the plumber by Friday at 6 p.m."
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertTrue(any("does not name the lead" in n for n in out.payload["review_notes"]))

    def test_title_with_time_words_is_flagged_but_a_day_name_inside_a_list_name_is_not(self):
        for bad in ("Call John Jameson tomorrow about plumbers", "Link John Jameson with the plumber by Friday at 6 p.m.",
                    "Check in with John Jameson in 6 months", "Call John Jameson next week", "Call John Jameson at 2:30 pm"):
            r = jameson_reply()
            r["reminders"][0]["title"] = bad
            out = P.normalise(r, ctx(), JAMESON_MEMO)
            self.assertTrue(any("includes time words" in n for n in out.payload["review_notes"]), bad)
        r = jameson_reply()
        r["reminders"][0]["title"] = "Add John Jameson to Friday thank you card list"
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertFalse(any("includes time words" in n for n in out.payload["review_notes"]))

    def test_message_that_is_not_pasted_from_the_transcript_is_flagged(self):
        r = jameson_reply()
        r["reminders"][0]["message"] = "Call John about the plumber"
        out = P.normalise(r, ctx(), JAMESON_MEMO)
        self.assertTrue(any("not word for word" in n for n in out.payload["review_notes"]))

    def test_verbatim_check_ignores_case_curly_quotes_spacing_and_trailing_punctuation(self):
        transcript = "We talked about plumbing issues.  Remind me to call him tomorrow, it\u2019s urgent."
        self.assertTrue(P._verbatim("We talked about plumbing issues. Remind me to call him tomorrow, it's urgent.", transcript))
        self.assertTrue(P._verbatim("remind me to call him tomorrow", transcript))
        self.assertFalse(P._verbatim("Remind me to call him next week", transcript))

    def test_two_sentence_description_with_a_title_from_the_earlier_sentence(self):
        transcript = "Just spoke with John Jameson. We talked about plumbing issues. Remind me to call him tomorrow."
        reply = {"lead": {"firstname": "John", "lastname": "Jameson", "address": None, "phonenumber": None, "email": None},
                 "properties": [], "notes": None, "review_notes": [],
                 "reminders": [{"timedueby": "2026-10-14T09:00:00-07:00", "title": "Call John Jameson about plumbing issues",
                                "message": "We talked about plumbing issues. Remind me to call him tomorrow."}]}
        out = P.normalise(reply, ctx(), transcript)
        self.assertEqual(out.notes_added, [])
        self.assertEqual(out.payload["reminders"][0]["title"], "Call John Jameson about plumbing issues")

    def test_for_apply_drops_review_notes(self):
        out = P.normalise(jameson_reply(), ctx(), JAMESON_MEMO)
        self.assertNotIn("review_notes", P.for_apply(out.payload))

    def test_today_fallback_is_noted(self):
        c = P.context_for("x", {}, TZ, "09:00", now=datetime(2026, 10, 13, 12, 0, tzinfo=ZoneInfo(TZ)))
        out = P.normalise(jameson_reply(), c, JAMESON_MEMO)
        self.assertTrue(any("today's date" in n for n in out.payload["review_notes"]))


class ContactMode(unittest.TestCase):
    """Replace or add (contact mode, decision 2026-11-29): the choice is the client's; the model never sets it; a bad one is refused."""

    def reviewed(self, **lead):
        base = {"firstname": "John", "lastname": "Jameson", "address": None, "phonenumber": "503 5550142", "email": "j@example.test"}
        return {"lead": {**base, **lead}, "properties": [], "notes": None, "reminders": [], "review_notes": []}

    def test_a_reviewed_payload_keeps_a_valid_choice(self):
        out = P.revalidate(self.reviewed(phone_mode="add", email_mode="REPLACE"), ctx(), contact=True).payload["lead"]
        self.assertEqual((out["phone_mode"], out["email_mode"]), ("add", "replace"))

    def test_a_value_that_is_neither_is_refused_not_defaulted(self):
        for bad in ("overwrite", "both", "yes"):
            with self.subTest(bad=bad), self.assertRaises(P.PayloadError):
                P.revalidate(self.reviewed(phone_mode=bad, email_mode="add"), ctx(), contact=True)
            with self.subTest(bad=bad, flag="off"), self.assertRaises(P.PayloadError):
                P.revalidate(self.reviewed(phone_mode=bad), ctx(), contact=False)       # a bad value is wrong whether or not the flag is on

    def test_with_the_flag_on_a_number_without_a_choice_is_refused_so_nothing_replaces_by_omission(self):
        with self.assertRaises(P.PayloadError) as e:
            P.revalidate(self.reviewed(email_mode="add"), ctx(), contact=True)
        self.assertIn("phone number", str(e.exception))
        with self.assertRaises(P.PayloadError) as e:
            P.revalidate(self.reviewed(phone_mode="add"), ctx(), contact=True)
        self.assertIn("email", str(e.exception))

    def test_with_the_flag_off_nothing_is_demanded_and_nothing_is_invented(self):
        out = P.revalidate(self.reviewed(), ctx(), contact=False).payload["lead"]
        self.assertNotIn("phone_mode", out)
        self.assertNotIn("email_mode", out)

    def test_a_choice_with_no_number_is_dropped(self):
        out = P.revalidate(self.reviewed(phonenumber=None, phone_mode="add", email_mode="add"), ctx(), contact=True).payload["lead"]
        self.assertNotIn("phone_mode", out)
        self.assertEqual(out["email_mode"], "add")

    def test_the_model_reply_is_never_a_source_of_the_choice(self):
        reply = jameson_reply()
        reply["lead"].update(phonenumber="503 5550142", phone_mode="add", email_mode="add")
        out = P.normalise(reply, ctx(), JAMESON_MEMO + " 503 5550142").payload["lead"]
        self.assertEqual(set(out), set(P.LEAD_KEYS))

    def test_for_apply_hides_the_choices_unless_contact_mode_is_on(self):
        pl = {"lead": {"firstname": "A", "phonenumber": "1", "phone_mode": "add"}, "review_notes": ["x"], "notes": None}
        self.assertEqual(P.for_apply(pl), {"lead": {"firstname": "A", "phonenumber": "1"}, "notes": None})
        self.assertEqual(P.for_apply(pl, contact=True)["lead"]["phone_mode"], "add")
        self.assertNotIn("review_notes", P.for_apply(pl, contact=True))
        self.assertEqual(pl["lead"]["phone_mode"], "add")                      # the input is not changed


class LeadStatus(unittest.TestCase):
    @staticmethod
    def c(action, fields, ok=True, text="ok", tool="manage_leads"):
        return {"tool": tool, "args": {"action": action, "ids": ["1"], "fields": fields}, "isError": not ok, "text": text}

    def test_phone_numbers_match_on_their_last_ten_digits(self):
        for a, b in (("503 5550142", "5035550142"), ("+1 (503) 555-0142", "503-555-0142"), ("5035550142", "15035550142")):
            self.assertTrue(P.same_phone(a, b), (a, b))
        self.assertFalse(P.same_phone("503 5550142", "503 5550143"))
        self.assertFalse(P.same_phone("", "5035550142"))

    def test_each_detail_has_its_own_state(self):
        lead = {"phonenumber": "503 5550142", "email": "J@Example.test", "address": "9 Mail St"}
        calls = [self.c("update", {"phones": ["5035550142"]}), self.c("update", {"emails": ["j@example.test"]}, ok=False, text="403"),
                 self.c("update_property", {"streetAddress": "9 mail st", "mailAddress": True})]
        st = P.lead_field_status(lead, calls)
        self.assertEqual({k: v[0] for k, v in st.items()}, {"phonenumber": "sent", "email": "failed", "address": "sent"})
        self.assertEqual(P.lead_status(lead, calls, False)[:2], ("failed", "403"))

    def test_a_row_is_sent_only_when_every_detail_was_written(self):
        lead = {"phonenumber": "503 5550142", "address": "9 Mail St"}
        only_address = [self.c("update_property", {"streetAddress": "9 Mail St", "mailAddress": True})]
        self.assertEqual(P.lead_status(lead, only_address, False), ("partial", "not written: phone", None))
        both = only_address + [self.c("update", {"phones": ["5035550142"]})]
        self.assertEqual(P.lead_status(lead, both, False), ("sent", None, None))
        self.assertEqual(P.lead_status(lead, [], False), ("not_sent", None, None))
        self.assertEqual(P.lead_status(lead, [], True), ("already", None, None))

    def test_a_retry_that_worked_after_a_refusal_is_sent(self):
        lead = {"phonenumber": "503 5550142"}
        calls = [self.c("update", {"phones": ["5035550142"]}, ok=False, text="lofty-guard: no"), self.c("update", {"phones": ["5035550142"]})]
        self.assertEqual(P.lead_status(lead, calls, False)[0], "sent")

    def test_a_number_that_only_went_into_a_note_says_so(self):
        lead = {"phonenumber": "503 5550142"}
        note = self.c("add_note", {"content": "Phone from memo: 503 5550142 (lead already has 503 555 0188). [memo X]"})
        self.assertEqual(P.lead_status(lead, [note], False), ("sent", None, "note"))
        failed = self.c("add_note", {"content": "Phone from memo: 503 5550142"}, ok=False, text="403")
        self.assertEqual(P.lead_status(lead, [failed], False)[0], "failed")

    def test_the_audit_note_of_a_replace_is_not_the_number_being_written(self):
        lead = {"phonenumber": "503 5550142"}
        audit = self.c("add_note", {"content": "Contact changed from 503 555 0188 to 503 5550142. [contact-change X]"})
        self.assertEqual(P.lead_status(lead, [audit], False)[0], "not_sent")
        self.assertEqual(P.lead_status(lead, [audit, self.c("update", {"phones": ["5035550142"]})], False)[0], "sent")


if __name__ == "__main__":
    unittest.main()
