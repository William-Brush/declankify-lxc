"""The read-only check of what reached Lofty. Made-up data only.

  cd /root/mindvault/30_Workflows/declankify-lxc && python3 -I -B -m unittest discover -s review/tests -p "test_check_writes.py" -v
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import check_writes as C  # noqa: E402
import demo_data as D  # noqa: E402


def run(root: Path):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = C.main(["--client", D.CLIENT, "--data-dir", str(root), "--home-dir", str(root)])
    return code, out.getvalue()


class CheckWrites(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = D.build_demo(Path(self.tmp.name))
        self.cfg = self.root / "clients" / f"{D.CLIENT}.json"

    def tearDown(self):
        self.tmp.cleanup()

    def allow(self, ids):
        self.cfg.write_text(json.dumps({"timezone": "America/Los_Angeles", "apply_mode": "auto", "allowed_lead_ids": ids}))

    def test_the_sample_passes_when_the_test_lead_is_allowed(self):
        self.allow(["100001"])
        code, text = run(self.root)
        self.assertEqual(code, 0, text)
        self.assertIn("every write went to an allowed lead", text)
        self.assertIn("DEMO-20261126-1530-100001 | Test Testerson | wrote to: ['100001']", text)
        self.assertIn(".rerun-backup-DEMO-20261126-2341-100003 | (no payload) | wrote to: -", text)       # backup folders are listed too
        self.assertIn("DEMO-20261127-0900-100005 | (no payload) | wrote to: -", text)                      # the failed extract: expected

    def test_a_write_to_a_lead_that_is_not_allowed_is_a_problem(self):
        self.allow(["999999"])
        code, text = run(self.root)
        self.assertEqual(code, 1)
        self.assertIn("OUTSIDE ALLOWED ['100001']", text)
        self.assertIn("PROBLEM", text)

    def test_with_no_fixed_list_the_ids_are_listed_and_nothing_is_flagged_as_outside(self):
        self.cfg.unlink()
        code, text = run(self.root)
        self.assertEqual(code, 0, text)
        self.assertIn("no fixed list: each run is pinned to the one lead its name search found", text)
        self.assertIn("DEMO-20261126-1530-100001 | Test Testerson | wrote to: ['100001']", text)
        self.assertNotIn("OUTSIDE ALLOWED", text)
        self.assertIn("no fixed list to compare with", text)

    def test_the_name_shown_is_the_reviewed_one_when_the_client_fixed_it(self):
        memo = "DEMO-20261127-1300-200003"
        D.write_memo(self.root, memo, "2026-11-27T21:00:00+00:00", {"phase": "applied", "updated_at": "2026-11-27T21:05:00+00:00", "writes_ok": 1},
                     D.payload(D.lead("test", "testerston"), [], "x"), [D.call("manage_leads", "add_note", {"content": "x"}, lead_id="100001")], {"lead_id": "100001"})
        (self.root / "derived" / D.CLIENT / memo / "payload.apply.json").write_text(json.dumps({"lead": D.lead("Test", "Testerson"), "notes": "x"}))
        code, text = run(self.root)
        self.assertIn(f"{memo} | Test Testerson | wrote to: ['100001']", text)       # not OTHER NAME: the client had fixed the heard name
        self.assertNotIn("testerston", text)

    def test_a_memo_for_someone_else_is_named_other_name_and_no_content_is_printed(self):
        self.allow(["100001", "4001"])
        memo = "DEMO-20261127-1100-200001"
        D.write_memo(self.root, memo, "2026-11-27T19:00:00+00:00", {"phase": "applied", "updated_at": "2026-11-27T19:05:00+00:00", "writes_ok": 1},
                     D.payload(D.lead("Lead", "One", phonenumber="555-0199"), [], "A private note about a client."),
                     [D.call("manage_leads", "add_note", {"content": "A private note about a client."}, lead_id="4001")], {"lead_id": "4001"})
        code, text = run(self.root)
        self.assertEqual(code, 0)                                  # allowed id, so not a write problem ...
        self.assertIn(f"{memo} | OTHER NAME | wrote to: ['4001']", text)
        self.assertIn("memo is for someone other than the test lead", text)    # ... but flagged for a look
        for secret in ("Lead One", "private note", "555-0199"):
            self.assertNotIn(secret, text)                         # safe to paste: names, notes and numbers never printed

    def test_failed_writes_and_reads_do_not_count_and_a_write_without_an_id_is_flagged(self):
        self.allow(["100001"])
        memo = "DEMO-20261127-1200-200002"
        D.write_memo(self.root, memo, "2026-11-27T20:00:00+00:00", {"phase": "applied", "updated_at": "2026-11-27T20:05:00+00:00"},
                     D.payload(D.lead("Test", "Testerson")),
                     [D.call("manage_leads", "add_note", {"content": "x"}, ok=False, text="403", lead_id="555"),      # refused: nothing written
                      {"id": "r", "tool": "search_leads", "args": {"ids": ["777"]}, "isError": False, "text": "{}"},   # a read
                      {"id": "w", "tool": "manage_tasks", "args": {"action": "create", "fields": {"endAt": "x"}}, "isError": False, "text": "ok"}],
                     {})
        code, text = run(self.root)
        self.assertEqual(code, 1)
        self.assertIn(f"{memo} | Test Testerson | wrote to: -", text)
        self.assertIn("1 write(s) with no lead id", text)
        self.assertNotIn("555", text.split(memo, 1)[1].split("\n", 1)[0].split("wrote to:")[1].split("|")[0])    # the refused id is not listed


if __name__ == "__main__":
    unittest.main()
