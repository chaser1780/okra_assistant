"""决策开关测试（WP-C，契约 §5）：reconcile 规则、回退、legacy 等价。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

from quant_decision_rules import (  # noqa: E402
    load_decision_mode,
    load_decision_shadow,
    load_quant_config,
    notch_down,
    reconcile_model_decision,
)

REPORT_DATE = "2026-10-30"


class TestReconcileRules(unittest.TestCase):
    def test_same_direction_tier_swap(self):
        model = {"action": "add", "size_tier": "small", "evidence_quality": "low", "confidence": 0.6, "requested_amount": 100.0}
        shadow_entry = {"quant_v2": {"direction": "add", "size_tier": "large", "confidence": "high", "confidence_score": 0.9, "quant_score": 88.0}}
        new_model, meta = reconcile_model_decision(model, shadow_entry)
        self.assertEqual(new_model["size_tier"], "large")
        self.assertEqual(new_model["action"], "add")
        self.assertEqual(new_model["evidence_quality"], "high")
        self.assertEqual(meta["outcome"], "applied")

    def test_direction_conflict_downgrades_to_hold_none(self):
        model = {"action": "add", "size_tier": "medium", "evidence_quality": "medium", "confidence": 0.75, "requested_amount": 200.0}
        shadow_entry = {"quant_v2": {"direction": "reduce", "size_tier": "small", "confidence": "high", "confidence_score": 0.9, "quant_score": 20.0}}
        new_model, meta = reconcile_model_decision(model, shadow_entry)
        self.assertEqual(new_model["action"], "hold")
        self.assertEqual(new_model["size_tier"], "none")
        self.assertEqual(new_model["requested_amount"], 0.0)
        self.assertEqual(meta["outcome"], "conflict_hold")

    def test_legacy_non_executable_passes_through(self):
        model = {"action": "hold", "size_tier": "none", "evidence_quality": "unavailable", "confidence": 0.5}
        shadow_entry = {"quant_v2": {"direction": "add", "size_tier": "large", "confidence": "high", "confidence_score": 0.9, "quant_score": 95.0}}
        new_model, meta = reconcile_model_decision(model, shadow_entry)
        # 旧规则 hold：quant_v2 不新建交易。
        self.assertIsNone(meta)
        self.assertEqual(new_model["action"], "hold")

    def test_quant_none_zeros_amount(self):
        model = {"action": "add", "size_tier": "medium", "evidence_quality": "medium", "confidence": 0.75, "requested_amount": 200.0}
        shadow_entry = {"quant_v2": {"direction": "hold", "size_tier": "none", "confidence": "unavailable", "confidence_score": 0.5, "quant_score": 50.0}}
        new_model, meta = reconcile_model_decision(model, shadow_entry)
        self.assertEqual(new_model["size_tier"], "none")
        self.assertEqual(new_model["requested_amount"], 0.0)
        self.assertEqual(meta["outcome"], "quant_none")

    def test_notch_down(self):
        self.assertEqual(notch_down("large"), "medium")
        self.assertEqual(notch_down("medium"), "small")
        self.assertEqual(notch_down("small"), "none")
        self.assertEqual(notch_down("none"), "none")


class TestSwitchConfigAndFallback(unittest.TestCase):
    def test_default_mode_is_legacy(self):
        home = TempAgentHome()
        self.assertEqual(load_decision_mode(home.root), "legacy")
        home.cleanup()

    def test_quant_v2_mode_reads_toml(self):
        home = TempAgentHome()
        home.write_text("config/simulation.toml", home.root.joinpath("config/strategy.toml").read_text(encoding="utf-8") + '\n\n[decision_rules]\nmode = "quant_v2"\n')
        self.assertEqual(load_decision_mode(home.root), "quant_v2")
        home.cleanup()

    def test_disable_env_forces_legacy(self):
        import os

        home = TempAgentHome()
        home.write_text("config/simulation.toml", '\n[decision_rules]\nmode = "quant_v2"\n')
        old = os.environ.get("OKRA_QUANT_DISABLE")
        os.environ["OKRA_QUANT_DISABLE"] = "1"
        try:
            self.assertEqual(load_decision_mode(home.root), "legacy")
        finally:
            if old is None:
                os.environ.pop("OKRA_QUANT_DISABLE", None)
            else:
                os.environ["OKRA_QUANT_DISABLE"] = old
        home.cleanup()

    def test_shadow_missing_returns_none(self):
        home = TempAgentHome()
        self.assertIsNone(load_decision_shadow(home.root, REPORT_DATE))
        home.cleanup()

    def test_shadow_non_ok_status_returns_none(self):
        home = TempAgentHome()
        home.write_json(f"db/decision_shadow/{REPORT_DATE}.json", {"status": "unavailable", "funds": {"110011": {}}})
        self.assertIsNone(load_decision_shadow(home.root, REPORT_DATE))
        home.cleanup()

    def test_quant_config_deep_merge_defaults(self):
        home = TempAgentHome()
        cfg = load_quant_config(home.root)
        self.assertEqual(cfg["decision"]["add_score"], 65.0)
        self.assertEqual(cfg["r6_confidence"]["high"], "large")
        home.cleanup()


if __name__ == "__main__":
    unittest.main()
