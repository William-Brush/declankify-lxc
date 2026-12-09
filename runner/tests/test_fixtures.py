"""The hand-written expected answers must survive the validator untouched: right offsets, mapped fields only."""
import json, sys, unittest
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import payload as P  # noqa: E402

FLOW = HERE.parents[3] / "projects" / "DeClankify" / "memo-to-json-flow" / "1-stuff"


@unittest.skipUnless(FLOW.is_dir(), "the skill's worked example lives in the vault (projects/DeClankify/memo-to-json-flow), not on the LXC")
class Fixtures(unittest.TestCase):
    def test_francis_expected_is_clean(self):
        transcript = (FLOW / "realestate-example-memo-101326.txt").read_text()
        expected = json.loads((FLOW / "expected" / "realestate-example-memo-101326.json").read_text())
        ctx = P.Context("realestate-example-memo-101326", date(2026, 10, 13), "America/Los_Angeles", "09:00", "filename")
        out = P.normalise(expected, ctx, transcript)
        self.assertEqual(out.blocking, [])
        self.assertEqual(out.notes_added, [])       # nothing had to be corrected
        self.assertEqual(out.payload, expected)     # and nothing was dropped or reshaped


if __name__ == "__main__":
    unittest.main()
