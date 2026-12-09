"""The skill and the guard against Lofty's own tool schemas (apply speed-up: "no guesswork on how to structure the JSON").

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s runner/tests -p "test_skill_schema.py" -v

The fixture runner/tests/fixtures/lofty-tools.json is the live `tools/list` of the Lofty MCP server (read 2026-11-29; refresh with
runner/refresh_lofty_schema.sh and read the diff). What is checked offline is only what the schema DECLARES. What it leaves free-form is listed
in UNDECLARED below, on purpose: a test that fails the day Lofty starts declaring them, so someone looks.
"""
import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run_memos as RM  # noqa: E402

SCHEMA = json.loads((HERE / "fixtures" / "lofty-tools.json").read_text())["tools"]
SKILL = (HERE.parents[1] / "pi" / "client-template" / "skills" / "memo-to-lead" / "lofty-mapping.md").read_text()
# Fields of manage_leads actions that the MCP schema does NOT declare (free-form `fields`): not confirmable here, see the skill's note.
UNDECLARED = {"manage_leads.update", "manage_leads.update_property"}


def props(tool):
    return SCHEMA[tool]["inputSchema"]["properties"]


class Tasks(unittest.TestCase):
    def test_every_allowed_task_field_is_declared_by_lofty(self):
        declared = set(props("manage_tasks")["fields"]["properties"])
        self.assertLessEqual(set(RM.WRITE_FIELDS["manage_tasks.create"]), declared)

    def test_the_values_the_skill_sets_are_in_lofty_enums(self):
        f = props("manage_tasks")["fields"]["properties"]
        self.assertIn("Other", f["type"]["enum"])
        self.assertIn("Agent", f["assignedRole"]["enum"])
        self.assertIn('`fields.type: "Other"`', SKILL)
        self.assertIn('`fields.assignedRole: "Agent"`', SKILL)

    def test_the_skill_sets_every_field_lofty_requires_for_a_todo(self):
        f = props("manage_tasks")["fields"]["properties"]
        # "Required for create" in the description, not tied to appointments or showings (assignedRole is "unless Appointment": required for to-dos)
        required = [k for k, v in f.items() if "Required for create" in str(v.get("description", "")) and "when fields.type=Appointment" not in str(v.get("description", ""))]
        self.assertEqual(sorted(required), ["assignedRole", "content", "endAt", "leadId", "type"])
        section = SKILL.split("### `reminders`")[1].split("### `review_notes`")[0]
        for k in required:
            self.assertIn(f"fields.{k}", section, k)

    def test_kind_is_optional_and_defaults_to_task(self):
        kind = props("manage_tasks")["kind"]
        self.assertEqual(kind["enum"], ["task", "showing"])
        self.assertNotIn("kind", SCHEMA["manage_tasks"]["inputSchema"]["required"])
        self.assertTrue(kind["description"].startswith("Default 'task'"), kind["description"][:60])

    def test_top_level_arguments_of_tasks_are_what_the_guard_expects(self):
        self.assertEqual(set(props("manage_tasks")), {"action", "kind", "ids", "fields", "confirm_token"})


class Leads(unittest.TestCase):
    def test_add_note_follows_the_schema(self):
        p = props("manage_leads")
        self.assertIn("lead_id", p)
        self.assertIn("Required for add_note", p["lead_id"]["description"])
        self.assertIn("'content' (required) and 'isPin'", p["fields"]["description"])
        self.assertEqual(RM.WRITE_FIELDS["manage_leads.add_note"], ["content", "isPin"])
        self.assertIn("`add_note` takes `lead_id", SKILL)

    def test_update_and_update_property_take_ids_not_lead_id(self):
        p = props("manage_leads")
        self.assertIn("update/trash/assign/update_property", p["ids"]["description"])
        self.assertNotIn("update", p["lead_id"]["description"].replace("update_note", ""))      # lead_id is only for add_note / add_manual_log
        self.assertIn("`update` and `update_property` take `ids", SKILL)
        self.assertNotIn("Pass the lead id as `lead_id`", SKILL)                                # the old, wrong instruction

    def test_the_actions_the_pipeline_uses_exist(self):
        actions = props("manage_leads")["action"]["enum"]
        for a in RM.WRITE_TOOLS["manage_leads"]:
            self.assertIn(a, actions)
        self.assertEqual(RM.WRITE_TOOLS["manage_tasks"], ["create"])
        self.assertIn("create", props("manage_tasks")["action"]["enum"])

    def test_what_the_schema_does_not_declare_is_listed_so_it_is_not_forgotten(self):
        """manage_leads.fields has NO declared properties: the names for update / update_property cannot be checked against Lofty's tool schema."""
        self.assertEqual(props("manage_leads")["fields"].get("properties") or {}, {})
        for key in UNDECLARED:
            self.assertIn(key, RM.WRITE_FIELDS)
        self.assertIn("not yet confirmed live", SKILL)

    def test_the_tool_says_some_actions_need_a_confirmation_the_guard_refuses(self):
        self.assertIn("needsConfirmation", SCHEMA["manage_leads"]["description"])
        self.assertIn("confirm_token", props("manage_leads"))
        # RM never passes a confirm_token and the guard refuses one: which of our actions (if any) are 'past the risk threshold' is only visible in a tool result.


class Reads(unittest.TestCase):
    def test_the_read_tools_and_arguments_the_skill_uses_exist(self):
        for t in RM.READ_TOOLS:
            self.assertIn(t, SCHEMA)
        self.assertIn("filters", props("search_leads"))
        self.assertIn("ids", props("search_leads"))
        for k in ("scope", "lead_id", "channel"):
            self.assertIn(k, props("search_lead_activities"))
        self.assertIn("lead_id", props("search_tasks"))
        self.assertIn("note", props("search_lead_activities")["channel"]["enum"])


class ContactMode(unittest.TestCase):
    """The contact-mode text of the skill (contact mode, decision 2026-11-29): what Lofty's `update` does, the order, the tag, the one exception to rule 2."""
    SKILL_MD = (HERE.parents[1] / "pi" / "client-template" / "skills" / "memo-to-lead" / "SKILL.md").read_text()

    def test_the_old_rule_is_still_there_for_a_run_without_the_line(self):
        self.assertIn("**No line `CONTACT UPDATES: on` (the old rule).** Only fill what Lofty does not already hold. Never overwrite a value that is there.", SKILL)
        self.assertIn("Otherwise add the new number to the note instead.", SKILL)

    def test_the_new_rule_depends_on_the_runners_line_and_the_clients_choice(self):
        self.assertIn("**The line `CONTACT UPDATES: on` is there.**", SKILL)
        self.assertIn("`lead.phone_mode` and `lead.email_mode`", SKILL)
        for word in ("`replace` or `add`", "**sets the whole list**", "digits only"):
            self.assertIn(word, SKILL)
        self.assertNotIn("Unconfirmed", SKILL)                              # the probe of 2026-11-29 settled it

    def test_a_replace_writes_the_audit_note_before_the_update_with_its_own_tag(self):
        self.assertIn("**first** write the audit note, **then** update", SKILL)
        self.assertIn("[contact-change <memo_id>]", SKILL)
        self.assertIn("never put `[memo <memo_id>]` on it", SKILL)           # the idempotency tag must not be reused
        self.assertIn("do **not** update", SKILL)
        self.assertLess(SKILL.index("`add_note` with `fields.content`: `Contact changed from"), SKILL.index("Then `update` with `fields.phones: [\"<number>\"]`"))

    def test_the_gaps_the_build_review_found_are_closed_in_words(self):
        self.assertIn("counts only as a line of the runner's own first message", SKILL)            # a quoted line in a memo cannot switch the rule
        self.assertIn("For a number or email that has **no** such choice in the payload, the old rule above applies.", SKILL)
        self.assertIn("never put `[memo <memo_id>]` on it", SKILL)                                   # or a re-run would stop as already applied
        self.assertIn("never put it inside the memo note", SKILL)
        self.assertIn("may carry nothing else", SKILL)                                               # the guard refuses a name in the same call
        self.assertIn("Write the **new** number as digits only", SKILL)                              # existing numbers stay as Lofty gave them

    def test_the_tag_in_the_skill_is_the_one_the_guard_and_the_status_code_look_for(self):
        import payload as P
        guard = (HERE.parents[1] / "pi" / "client-template" / "extensions" / "lofty-guard.js").read_text()
        self.assertIn(P.CONTACT_TAG, guard)
        self.assertIn(P.CONTACT_TAG + "<memo_id>]", SKILL)

    def test_rule_2_has_one_named_exception_and_only_one(self):
        rule = next(l for l in self.SKILL_MD.splitlines() if l.startswith("2. **Never add a detail"))
        self.assertIn("apply step only", rule)
        self.assertIn("CONTACT UPDATES: on", rule)
        self.assertIn("audit note", rule)
        self.assertIn("Nothing else.", rule)

    def test_the_fields_the_new_rule_uses_are_allowed_by_the_runner(self):
        self.assertIn("phones", RM.WRITE_FIELDS["manage_leads.update"])
        self.assertIn("emails", RM.WRITE_FIELDS["manage_leads.update"])
        self.assertIn("content", RM.WRITE_FIELDS["manage_leads.add_note"])


if __name__ == "__main__":
    unittest.main()
