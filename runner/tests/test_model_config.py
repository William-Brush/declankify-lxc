"""The model config the runner and the agent home ship with (D16): the default model is a real entry of the models.json template,
and the api-portal provider never sends a reasoning level, so Inkling thinks at its own default (what Will tested)."""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run_memos as RM  # noqa: E402

BUNDLE = HERE.parents[1]
TEMPLATE = json.loads((BUNDLE / "pi/client-template/models.json.example").read_text())
CLIENT_EXAMPLE = json.loads((BUNDLE / "runner/client-config.example.json").read_text())


def entry(ref):
    provider, model = ref.split("/", 1)
    p = TEMPLATE["providers"].get(provider)
    return p, next((m for m in (p or {}).get("models", []) if m["id"] == model), None)


class ModelConfig(unittest.TestCase):
    def test_the_default_model_and_the_example_client_use_a_model_the_template_defines(self):
        for ref in (RM.DEFAULTS["model"], CLIENT_EXAMPLE["model"]):
            p, m = entry(ref)
            self.assertIsNotNone(m, ref)
        self.assertEqual(RM.DEFAULTS["model"], "portal/Inkling-2-Mini")
        self.assertEqual(CLIENT_EXAMPLE["model"], RM.DEFAULTS["model"])

    def test_the_portal_provider_sends_no_reasoning_level_and_names_itself(self):
        p, m = entry("portal/Inkling-2-Mini")
        self.assertIs(p["compat"]["supportsReasoningEffort"], False)
        self.assertNotIn("thinkingLevelMap", m)
        self.assertTrue(m["reasoning"])
        # Cloudflare refuses some default user agents; the portal attributes usage by X-App
        self.assertTrue(p["headers"]["User-Agent"])
        self.assertTrue(p["headers"]["X-App"].startswith("declankify-"))
        # thinking shares the output budget with the answer: room for the extraction JSON after a long think
        self.assertGreaterEqual(m["maxTokens"], 16384)
        self.assertLessEqual(m["contextWindow"], 128000)

    def test_the_template_holds_no_real_key(self):
        for name, p in TEMPLATE["providers"].items():
            self.assertIn("REPLACE", p["apiKey"].upper(), name)

    def test_an_interactive_session_starts_on_the_portal_model(self):
        """install-agent-home.sh sets Pi's startup model, so `pi --<client>` is logged by the portal too (D16)."""
        sh = (BUNDLE / "install-agent-home.sh").read_text()
        self.assertIn('s["defaultProvider"], s["defaultModel"] = "portal", "Inkling-2-Mini"', sh)
        self.assertEqual(RM.DEFAULTS["model"], "portal/Inkling-2-Mini")

    def test_the_old_provider_stays_for_a_one_line_rollback(self):
        p, m = entry("local-vllm/Qwen3.8-27B-INT8")
        self.assertIsNotNone(m)


if __name__ == "__main__":
    unittest.main()
