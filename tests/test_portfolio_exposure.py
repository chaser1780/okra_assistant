from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from portfolio_exposure import analyze_portfolio_exposure, infer_market_bucket, infer_strategy_bucket


class PortfolioExposureTests(unittest.TestCase):
    def test_infer_market_bucket(self):
        self.assertEqual(infer_market_bucket({"role": "cash_hub", "style_group": "cash_buffer"}), "cash_like")
        self.assertEqual(infer_market_bucket({"role": "fixed_hold", "style_group": "bond_anchor"}), "bond")
        self.assertEqual(infer_market_bucket({"role": "core_dca", "style_group": "sp500_core"}), "overseas_equity")
        self.assertEqual(infer_market_bucket({"role": "tactical", "style_group": "ai"}), "domestic_equity")

    def test_infer_strategy_bucket(self):
        self.assertEqual(infer_strategy_bucket({"role": "core_dca", "style_group": "sp500_core"}), "core_long_term")
        self.assertEqual(infer_strategy_bucket({"role": "cash_hub", "style_group": "cash_buffer"}), "cash_defense")
        self.assertEqual(infer_strategy_bucket({"role": "tactical", "style_group": "industrial_metal"}), "tactical_short_term")
        self.assertEqual(infer_strategy_bucket({"role": "tactical", "style_group": "ai"}), "satellite_mid_term")

    def test_analyze_portfolio_exposure_outputs_concentration(self):
        portfolio = {
            "funds": [
                {"fund_code": "A", "role": "tactical", "style_group": "ai", "current_value": 500.0},
                {"fund_code": "B", "role": "tactical", "style_group": "ai", "current_value": 300.0},
                {"fund_code": "C", "role": "core_dca", "style_group": "sp500_core", "current_value": 200.0},
                {"fund_code": "D", "role": "cash_hub", "style_group": "cash_buffer", "current_value": 200.0},
            ]
        }
        strategy = {
            "allocation": {
                "max_single_theme_family_pct": 30.0,
                "max_high_volatility_theme_pct": 45.0,
            }
        }
        exposure = analyze_portfolio_exposure(portfolio, strategy)
        plan = exposure["allocation_plan"]
        self.assertEqual(exposure["total_value"], 1200.0)
        self.assertEqual(exposure["largest_style_group"]["name"], "ai")
        self.assertGreaterEqual(exposure["largest_style_group"]["weight_pct"], 60.0)
        self.assertGreaterEqual(exposure["concentration_metrics"]["overseas_weight_pct"], 10.0)
        self.assertTrue(exposure["alerts"])
        self.assertIn("allocation_plan", exposure)
        self.assertIn("by_strategy_bucket", exposure)
        # 静态目标已舍弃：目标与偏离不再出现，分层结构仍完整。
        self.assertTrue(plan["static_targets_retired"])
        self.assertFalse(plan["rebalance_needed"])
        self.assertIn("satellite_mid_term", plan["current_pct"])
        self.assertIsNone(plan["targets_pct"]["satellite_mid_term"])
        self.assertIsNone(plan["drift_pct"]["satellite_mid_term"])
        self.assertNotIn("rebalance_band_pct", plan)
        # 集中度阈值仍然生效。
        self.assertEqual(30.0, plan["max_single_theme_family_pct"])
        self.assertEqual(45.0, plan["max_high_volatility_theme_pct"])
        self.assertTrue(any("集中度阈值" in item for item in plan["rebalance_suggestions"]))

    def test_retired_targets_in_config_are_ignored_not_applied(self):
        portfolio = {
            "funds": [
                {"fund_code": "A", "role": "tactical", "style_group": "ai", "current_value": 900.0},
                {"fund_code": "C", "role": "core_dca", "style_group": "sp500_core", "current_value": 100.0},
            ]
        }
        # 旧配置文件里仍写着 targets：不得被当成目标使用。
        strategy = {
            "allocation": {
                "targets": {"tactical_short_term": 10.0, "core_long_term": 50.0},
                "rebalance_band_pct": 5.0,
            }
        }
        plan = analyze_portfolio_exposure(portfolio, strategy)["allocation_plan"]
        self.assertTrue(plan["static_targets_retired"])
        self.assertIsNone(plan["targets_pct"]["tactical_short_term"])
        self.assertFalse(plan["rebalance_needed"])


if __name__ == "__main__":
    unittest.main()
