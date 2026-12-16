import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import gpt_job_store as store  # noqa: E402
import gpt_mcp_server as mcp  # noqa: E402
import gpt_preinvocation_hook as hook  # noqa: E402


class TestDefaultModelAndEffort(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_data_dir = os.environ.get("GPT_COMMANDER_DATA_DIR")
        os.environ["GPT_COMMANDER_DATA_DIR"] = self._tmp.name

    def tearDown(self):
        if self._old_data_dir is None:
            os.environ.pop("GPT_COMMANDER_DATA_DIR", None)
        else:
            os.environ["GPT_COMMANDER_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_normalize_and_roundtrip_usage_config(self):
        cfg_default = store.normalize_usage_config(None)
        self.assertEqual(cfg_default["default_model"], "gpt-6.3-astra")
        self.assertEqual(cfg_default["default_effort"], "low")

        cfg_invalid = store.normalize_usage_config({
            "default_model": "   ",
            "default_effort": "invalid",
        })
        self.assertEqual(cfg_invalid["default_model"], "gpt-6.3-astra")
        self.assertEqual(cfg_invalid["default_effort"], "low")

        saved = store.save_usage_config({
            "default_model": "gpt-6.4-astra",
            "default_effort": "medium",
            "soft_warn_percent": 15,
        })
        loaded = store.load_usage_config()
        self.assertEqual(saved, loaded)
        self.assertEqual(loaded["default_model"], "gpt-6.4-astra")
        self.assertEqual(loaded["default_effort"], "medium")
        self.assertEqual(loaded["soft_warn_percent"], 15)

    def test_lower_models_are_upgraded(self):
        for model in ("gpt-6-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-5.6-sol", "gpt-reserve"):
            cfg = {"default_model": model}
            with self.subTest(model=model, operation="normalize"):
                self.assertEqual(store.normalize_usage_config(cfg)["default_model"], "gpt-6.3-astra")
            with self.subTest(model=model, operation="save"):
                self.assertEqual(store.save_usage_config(cfg)["default_model"], "gpt-6.3-astra")
                self.assertEqual(store.load_usage_config()["default_model"], "gpt-6.3-astra")
            with self.subTest(model=model, operation="resolve"):
                self.assertEqual(
                    mcp.resolve_model_and_effort({"model": model}, {}), ("gpt-6.3-astra", "low")
                )
            with self.subTest(model=model, operation="resolve_default"):
                self.assertEqual(mcp.resolve_model_and_effort({}, cfg), ("gpt-6.3-astra", "low"))

    def test_higher_models_are_preserved(self):
        for model in ("gpt-6.4-astra", "gpt-7-sol"):
            with self.subTest(model=model):
                cfg = {"default_model": model}
                self.assertEqual(store.normalize_usage_config(cfg)["default_model"], model)
                self.assertEqual(store.save_usage_config(cfg)["default_model"], model)
                self.assertEqual(mcp.resolve_model_and_effort({"model": model}, {}), (model, "low"))
                self.assertEqual(mcp.resolve_model_and_effort({}, cfg), (model, "low"))

    def test_filter_allowed_models_preserves_order_and_removes_duplicates(self):
        models = [
            "gpt-6.2-astra", "gpt-7-sol", "gpt-reserve", "gpt-6.3-astra",
            "gpt-7-sol", "gpt-5.6-sol", "gpt-6.4-astra",
        ]
        self.assertEqual(
            store.filter_allowed_models(models),
            ["gpt-7-sol", "gpt-6.3-astra", "gpt-6.4-astra"],
        )

    def test_filter_allowed_models_falls_back_to_default(self):
        for models in ([], ["gpt-6-astra", "gpt-6.2-sol", "gpt-reserve"]):
            with self.subTest(models=models):
                self.assertEqual(store.filter_allowed_models(models), ["gpt-6.3-astra"])

    def test_resolve_model_and_effort_allows_higher_agy_effort(self):
        cfg = {"default_model": "gpt-6.3-astra", "default_effort": "medium", "auto_downgrade_effort": False}

        # Omitted or 'default' uses configured default
        self.assertEqual(mcp.resolve_model_and_effort({}, cfg), ("gpt-6.3-astra", "medium"))
        self.assertEqual(
            mcp.resolve_model_and_effort({"model": "default", "effort": "default"}, cfg),
            ("gpt-6.3-astra", "medium"),
        )

        # Lower caller effort is raised to configured default floor
        self.assertEqual(
            mcp.resolve_model_and_effort({"effort": "low"}, cfg),
            ("gpt-6.3-astra", "medium"),
        )

        # Higher caller effort is preserved (AGY can escalate)
        self.assertEqual(
            mcp.resolve_model_and_effort({"effort": "high"}, cfg),
            ("gpt-6.3-astra", "high"),
        )
        self.assertEqual(
            mcp.resolve_model_and_effort({"model": "gpt-reserve", "effort": "xhigh"}, cfg),
            ("gpt-6.3-astra", "xhigh"),
        )

    def test_auto_downgrade_on_low_quota(self):
        cfg = {
            "default_model": "gpt-6.3-astra",
            "default_effort": "low",
            "auto_downgrade_effort": True,
            "soft_warn_percent": 20,
        }
        low_quota = {"ok": True, "min_remaining_percent": 10.0}
        self.assertEqual(
            mcp.resolve_model_and_effort({"effort": "xhigh"}, cfg, low_quota),
            ("gpt-6.3-astra", "high"),
        )
        self.assertEqual(
            mcp.resolve_model_and_effort({"effort": "high"}, cfg, low_quota),
            ("gpt-6.3-astra", "medium"),
        )

    def test_preinvocation_hook_includes_configured_defaults(self):
        store.save_usage_config({"default_model": "gpt-6.4-astra", "default_effort": "medium"})
        res = hook.decide({
            "workspacePaths": ["C:/Personal/Project/demo"],
            "lastUserInput": "帮我重构这个模块",
        })
        msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("gpt-6.4-astra", msg)
        self.assertIn("medium", msg)


if __name__ == "__main__":
    unittest.main()
