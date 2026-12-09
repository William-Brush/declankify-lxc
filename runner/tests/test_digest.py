"""The digest must show a failed write where the agent will look for it. python3 -I -m unittest discover -s runner/tests -p "test_digest.py" """
import sys, tempfile, unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import payload as P  # noqa: E402
import run_memos as R  # noqa: E402

CTX = P.Context("EX-20261126-2316-338844", date(2026, 11, 26), "America/Los_Angeles", "09:00", "memo_id")
PAYLOAD = {
    "lead": {"firstname": "test", "lastname": "testerson", "address": None, "phonenumber": None, "email": None},
    "properties": [{"agent_representation": "buy", "address": None, "bd": None, "bth": None, "sqft": None, "style": None,
                    "value": None, "daysonmarket": None, "description": "showed him the house"}],
    "notes": None,
    "reminders": [{"timedueby": "2026-11-27T14:00:00-08:00", "title": "Contact test testerson to review plumbing",
                   "message": "contact him on Friday at 2 PM to review plumbing"}],
    "review_notes": ["kept as heard"],
}
DENIED = "The Lofty API returned HTTP 403: {\"code\":200127,\"message\":\"This API Key was not granted permission for this endpoint.\"}"


def call(tool, action, is_error, text="ok"):
    return {"id": "x", "tool": tool, "args": {"action": action}, "isError": is_error, "text": text}


class Digest(unittest.TestCase):
    def digest(self, calls, payload=PAYLOAD, already=False):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / CTX.memo_id
            out.mkdir()
            runner = R.Runner("example-realty", {}, Path(d), Path(d))
            runner.write_digest(out, CTX, payload, calls, "status", already=already)
            return (out / "digest.md").read_text()

    def test_failed_note_is_shown_on_the_buy_row_and_in_the_problem_list(self):
        text = self.digest([call("search_leads", None, False), call("search_lead_activities", "x", True, DENIED),
                            call("manage_leads", "add_note", True, DENIED), call("manage_tasks", "create", False)])
        self.assertIn("in note: BLOCKED/FAILED", text)
        self.assertIn("Blocked or failed", text)
        self.assertIn("manage_leads.add_note: The Lofty API returned HTTP 403", text)
        self.assertIn("search_lead_activities.x", text)            # a refused read is listed too
        self.assertRegex(text, r"Reminder 2026-11-27T14:00:00-08:00: Contact test testerson to review plumbing \| contact him on Friday at 2 PM to review plumbing \| sent")

    def test_sent_note_and_no_problem_section_when_all_went_through(self):
        text = self.digest([call("manage_leads", "add_note", False), call("manage_tasks", "create", False)])
        self.assertIn("in note: sent", text)
        self.assertNotIn("Blocked or failed", text)

    def test_buy_row_says_not_sent_when_there_was_no_note_call(self):
        text = self.digest([call("manage_tasks", "create", False)])
        self.assertIn("in note (not sent)", text)

    def test_rerun_of_an_applied_memo_says_already_in_lofty_not_not_sent(self):
        reads = [call("search_leads", None, False), call("search_lead_activities", "x", False)]
        text = self.digest(reads, payload={**PAYLOAD, "notes": "Just checked in today."}, already=True)
        self.assertRegex(text, r"Note: Just checked in today\. \| \| already in Lofty \(earlier run\)")
        self.assertRegex(text, r"Reminder .* \| already in Lofty \(earlier run\)")
        self.assertIn("in note: already in Lofty (earlier run)", text)   # the buy-side row follows the note
        self.assertNotIn("not sent", text)

    def test_held_memo_has_no_lofty_calls_and_no_problem_section(self):
        text = self.digest([])
        self.assertIn("in note (not sent)", text)
        self.assertIn("not sent", text)
        self.assertNotIn("Blocked or failed", text)


class DigestLeadDetails(Digest):
    """The lead-details row: a status per detail, the choices kept out of the words, a number that went into a note said so."""
    LEAD = {**PAYLOAD["lead"], "phonenumber": "503 5550142", "address": "9 Mail St", "phone_mode": "replace"}

    def upd(self, fields, action="update", ok=True, text="ok"):
        return {"id": "u", "tool": "manage_leads", "args": {"action": action, "ids": ["1"], "fields": fields}, "isError": not ok, "text": text}

    def row(self, calls, lead=None, **kw):
        text = self.digest(calls, payload={**PAYLOAD, "lead": lead or self.LEAD}, **kw)
        return next(l for l in text.splitlines() if l.startswith("| Lead details"))

    def test_the_choice_is_not_printed_as_a_detail(self):
        self.assertNotIn("phone_mode", self.row([]))

    def test_a_written_address_does_not_hide_a_phone_that_was_not_written(self):
        row = self.row([self.upd({"streetAddress": "9 Mail St", "mailAddress": True}, "update_property")])
        self.assertIn("PART SENT (not written: phone)", row)

    def test_both_written_is_sent_and_the_mail_address_is_not_taken_for_a_property(self):
        calls = [self.upd({"streetAddress": "9 Mail St", "mailAddress": True}, "update_property"), self.upd({"phones": ["5035550142"]})]
        text = self.digest(calls, payload={**PAYLOAD, "lead": self.LEAD, "properties": [{"agent_representation": "sell", "address": "1 Oak Ln", "bd": None, "bth": None,
                                                                                        "sqft": None, "style": None, "value": None, "daysonmarket": None, "description": None}]})
        self.assertIn("| sent |", next(l for l in text.splitlines() if l.startswith("| Lead details")))
        self.assertIn("Sell property: 1 Oak Ln | ", text)
        self.assertRegex(next(l for l in text.splitlines() if l.startswith("| Sell property")), r"\| not sent \|")     # its own call is missing: the mailing address is not counted for it

    def test_a_refused_phone_update_is_shown_as_failed(self):
        row = self.row([self.upd({"phones": ["5035550142"]}, ok=False, text="lofty-guard: replacing a phone number drops 1 he has now")])
        self.assertIn("BLOCKED/FAILED", row)

    def test_a_number_that_only_went_into_a_note_says_so(self):
        note = {"id": "n", "tool": "manage_leads", "args": {"action": "add_note", "lead_id": "1", "fields": {"content": "Phone from memo: 503 5550142 (lead already has 503 555 0188). [memo X]"}},
                "isError": False, "text": "ok"}
        row = self.row([note], lead={**PAYLOAD["lead"], "phonenumber": "503 5550142"})
        self.assertIn("in note: sent", row)


if __name__ == "__main__":
    unittest.main()
