from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_portfolio_report import build_markdown
from helpers import TempAgentHome


class PortfolioReportTests(unittest.TestCase):
    def setUp(self):
        self.agent = TempAgentHome()
        self.portfolio = {
            "portfolio_name": "test",
            "funds": [{"fund_code": "F1", "fund_name": "Fund 1", "role": "tactical", "current_value": 100.0}],
        }
        self.advice = {
            "generated_at": "2026-11-12T18:10:00+08:00",
            "risk_profile": "balanced",
            "daily_max_trade_amount": 1000.0,
            "fixed_dca_total": 0.0,
            "cash_hub_available": None,
            "immediately_available_cash": None,
            "remaining_budget_after_validation": None,
            "remaining_gross_trade_budget_after_validation": None,
            "remaining_net_buy_budget_after_validation": None,
            "funding_mode": "virtual_external_flows",
        }

    def tearDown(self):
        self.agent.cleanup()

    def test_simulation_report_preserves_unknown_cash(self):
        for missing_key in (False, True):
            with self.subTest(missing_key=missing_key):
                advice = dict(self.advice)
                if missing_key:
                    del advice["cash_hub_available"]
                markdown = build_markdown(self.agent.root, self.portfolio, advice, {}, "2026-11-12")
                self.assertIn("- 资金存储仓可调拨参考：未知", markdown)
                self.assertNotIn("- 资金存储仓可调拨参考：0.00 元", markdown)
                self.assertIn("## 说明", markdown)

    def test_legacy_report_preserves_known_cash_including_zero(self):
        for available, expected in ((0.0, "0.00 元"), (125.5, "125.50 元")):
            with self.subTest(available=available):
                advice = {**self.advice, "cash_hub_available": available}
                markdown = build_markdown(self.agent.root, self.portfolio, advice, {}, "2026-11-12")
                self.assertIn(f"- 资金存储仓可调拨参考：{expected}", markdown)


if __name__ == "__main__":
    unittest.main()
