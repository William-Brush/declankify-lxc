"""compose.py: the exact words a Send writes (D17). Sample data: the test lead only."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import compose as C  # noqa: E402

MEMO = "RR-20261130-0900-111111"


def payload(**kw):
    p = {"lead": {"firstname": "Test", "lastname": "Testerson", "address": None, "phonenumber": None, "email": None},
         "properties": [], "notes": None, "reminders": [], "review_notes": []}
    p.update(kw)
    return p


class Compose(unittest.TestCase):
    def test_a_note_ends_with_its_own_content_tag(self):
        plan = C.compose(payload(notes="She liked the kitchen."), MEMO)
        (n,) = plan["notes"]
        self.assertTrue(n["content"].startswith("She liked the kitchen. [memo " + MEMO + " n-"))
        self.assertTrue(n["content"].endswith("]"))
        self.assertEqual(n["content"], f"{n['body']} {n['tag']}")
        self.assertNotIn(f"[memo {MEMO}]", n["content"])            # never the old whole-memo tag

    def test_the_tag_follows_the_content_not_the_position(self):
        a = {"timedueby": "2026-12-01T09:00:00-08:00", "title": "Call Test Testerson", "message": "call him"}
        b = {"timedueby": "2026-12-02T09:00:00-08:00", "title": "Text Test Testerson", "message": "text him"}
        both = C.compose(payload(reminders=[a, b]), MEMO)["tasks"]
        only_b = C.compose(payload(reminders=[b]), MEMO)["tasks"]
        self.assertEqual(both[1]["tag"], only_b[0]["tag"])           # deleting the first never gives the second the first's tag
        self.assertNotEqual(both[0]["tag"], both[1]["tag"])
        moved = dict(a, timedueby="2026-12-03T09:00:00-08:00")
        self.assertNotEqual(C.compose(payload(reminders=[moved]), MEMO)["tasks"][0]["tag"], both[0]["tag"])   # a new due time is a new task

    def test_task_content_is_title_blank_line_quoted_words_and_tag(self):
        r = {"timedueby": "2026-12-04T09:00:00-08:00", "title": "Call and wish Test Testerson a happy birthday", "message": "call him next Friday"}
        (t,) = C.compose(payload(reminders=[r]), MEMO)["tasks"]
        self.assertTrue(t["content"].startswith('Call and wish Test Testerson a happy birthday\n\nFrom the memo: "call him next Friday" [memo '))
        self.assertEqual(t["endAt"], "2026-12-04T09:00:00-08:00")

    def test_a_long_note_is_split_inside_lofty_limit_at_a_space_each_part_tagged(self):
        words = ("kitchen " * 400).strip()            # 3,199 characters
        plan = C.compose(payload(notes=words), MEMO)
        self.assertEqual(len(plan["notes"]), 2)
        for n in plan["notes"]:
            self.assertLessEqual(len(n["content"]), C.NOTE_MAX)
            self.assertFalse(n["body"].endswith(" ") or n["body"].startswith(" "))
            self.assertTrue(n["body"].split()[-1] == "kitchen")       # never cut inside a word
        self.assertEqual(" ".join(n["body"] for n in plan["notes"]), words)
        self.assertNotEqual(plan["notes"][0]["tag"], plan["notes"][1]["tag"])

    def test_buy_side_properties_and_values_without_a_field_go_into_the_note(self):
        props = [{"agent_representation": "buy", "address": "12 Oak Lane", "description": "liked the yard", "bd": None, "bth": None, "sqft": None,
                  "style": None, "value": None, "daysonmarket": None},
                 {"agent_representation": "buy", "address": None, "description": None, "bd": None, "bth": None, "sqft": None, "style": None,
                  "value": None, "daysonmarket": None},
                 {"agent_representation": "sell", "address": "256 North Oak Street", "description": None, "bd": 3, "bth": 2.0, "sqft": None,
                  "style": "Victorian", "value": 500000, "daysonmarket": 12}]
        plan = C.compose(payload(notes="Met him today.", properties=props), MEMO)
        body = plan["notes"][0]["body"]
        self.assertEqual(body.splitlines(), ["Met him today.", "12 Oak Lane: liked the yard",
                                             "256 North Oak Street: 12 days on market", "256 North Oak Street: Victorian"])
        (p,) = plan["properties"]                  # only the sell-side one is a property
        self.assertEqual(p["fields"], {"streetAddress": "256 North Oak Street", "price": 500000, "bedrooms": 3, "bathrooms": 2.0})

    def test_property_type_only_from_lofty_list_and_description_as_property_note(self):
        p = {"agent_representation": "sell", "address": "12 Oak Lane", "description": "needs a roof", "bd": None, "bth": None, "sqft": 1800,
             "style": "Condo", "value": None, "daysonmarket": None}
        (prop,) = C.compose(payload(properties=[p]), MEMO)["properties"]
        self.assertEqual(prop["fields"], {"streetAddress": "12 Oak Lane", "squareFeet": 1800, "propertyType": "Condo", "note": "needs a roof"})
        self.assertEqual(C.compose(payload(properties=[p]), MEMO)["notes"], [])

    def test_contact_mode_carries_the_clients_choice_and_off_carries_none(self):
        lead = {"firstname": "Test", "lastname": "Testerson", "address": "1234 Test ave", "phonenumber": "503 555 0142", "email": None,
                "phone_mode": "add"}
        on = C.compose(payload(lead=lead), MEMO, contact_mode=True)
        off = C.compose(payload(lead=lead), MEMO, contact_mode=False)
        self.assertEqual(on["contact"], {"phone": {"value": "503 555 0142", "mode": "add"}})
        self.assertEqual(off["contact"], {"phone": {"value": "503 555 0142", "mode": None}})
        self.assertEqual(on["mailing_address"], "1234 Test ave")
        self.assertIsNone(on["address_mode"])                           # no choice made: the old rule (only if he has none)
        both = C.compose(payload(lead=dict(lead, address_mode="replace")), MEMO, contact_mode=True)
        self.assertEqual(both["address_mode"], "replace")
        self.assertIsNone(C.compose(payload(lead=dict(lead, address_mode="replace")), MEMO, contact_mode=False)["address_mode"])
        self.assertIn("stays on the lead as an ordinary property", C.address_words("9 New St", "replace"))

    def test_nothing_to_write(self):
        plan = C.compose(payload(), MEMO)
        self.assertFalse(C.has_writes(plan))
        self.assertEqual((plan["notes"], plan["tasks"], plan["properties"], plan["contact"]), ([], [], [], {}))

    def test_same_input_same_plan(self):
        p = payload(notes="Met him.", reminders=[{"timedueby": "2026-12-01T09:00:00-08:00", "title": "Call Test Testerson", "message": "call"}])
        self.assertEqual(C.compose(p, MEMO), C.compose(p, MEMO))

    def test_card_words(self):
        self.assertIn("replaces his phone numbers", C.contact_words("phone", {"value": "5035550142", "mode": "replace"}))
        self.assertIn("added to his emails", C.contact_words("email", {"value": "a@example.com", "mode": "add"}))
        self.assertIn("only if he has no phone number", C.contact_words("phone", {"value": "5035550142", "mode": None}))
        words = C.property_words({"fields": {"streetAddress": "12 Oak Lane", "bedrooms": 3}})
        self.assertIn("Added to his properties as 12 Oak Lane (3 bd", words)
        self.assertIn("If he already has this address, it is left as it is", words)


if __name__ == "__main__":
    unittest.main()
