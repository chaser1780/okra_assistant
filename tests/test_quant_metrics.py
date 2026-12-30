from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import quant_metrics as qm  # noqa: E402


class MetricsTests(unittest.TestCase):
    def test_daily_returns_basic(self):
        got = qm.daily_returns([1.0, 1.1, 0.99])
        self.assertAlmostEqual(got[0], 0.1, places=10)
        self.assertAlmostEqual(got[1], 0.99 / 1.1 - 1, places=10)

    def test_constant_returns_annualized(self):
        rets = [0.001] * 252  # 每日 +0.1%
        self.assertAlmostEqual(qm.annualized_return(rets), 1.001 ** 252 - 1, places=6)
        self.assertEqual(qm.annualized_vol([0.01] * 252), 0.0)
        # 常数正收益 σ=0 → Sharpe = inf
        self.assertEqual(qm.sharpe([0.01] * 252), float("inf"))

    def test_max_drawdown_known_series(self):
        navs = [1.0, 1.5, 0.75, 1.0]
        r = qm.max_drawdown(navs)
        self.assertAlmostEqual(r["max_dd"], 0.5, places=10)
        self.assertAlmostEqual(r["peak_nav"], 1.5, places=10)
        self.assertAlmostEqual(r["trough_nav"], 0.75, places=10)

    def test_alpha_beta_recovery(self):
        bench = [0.01, -0.02, 0.015, 0.005, -0.01, 0.02, -0.005, 0.008, 0.011, -0.006]
        const = 0.001
        fund = [1.2 * b + const for b in bench]
        r = qm.alpha_beta(fund, bench)
        self.assertAlmostEqual(r["beta"], 1.2, places=8)
        self.assertAlmostEqual(r["alpha_daily"], const, places=8)
        self.assertAlmostEqual(r["r2"], 1.0, places=8)

    def test_tracking_error_and_ir_constant_excess(self):
        bench = [0.01, -0.02, 0.015, 0.005, -0.01, 0.02, -0.005, 0.008, 0.011, -0.006]
        fund = [b + 0.001 for b in bench]  # 恒定超额
        self.assertAlmostEqual(qm.tracking_error(fund, bench), 0.0, places=12)
        self.assertAlmostEqual(qm.information_ratio(fund, bench), 0.0, places=12)

    def test_capture_ratios_known(self):
        bench = [0.02, -0.01, 0.01, -0.02]
        fund = [0.01, -0.005, 0.005, -0.01]  # 0.5x 基准
        cap = qm.capture_ratios(fund, bench)
        self.assertAlmostEqual(cap["up"], 0.5, places=8)
        self.assertAlmostEqual(cap["down"], 0.5, places=8)

    def test_peer_percentile(self):
        pct = qm.peer_percentile({"a": 1.0, "b": 2.0, "c": 3.0})
        self.assertAlmostEqual(pct["a"], 0.0, places=8)
        self.assertAlmostEqual(pct["b"], 0.5, places=8)
        self.assertAlmostEqual(pct["c"], 1.0, places=8)

    def test_insufficient_samples_raise(self):
        with self.assertRaises(ValueError):
            qm.annualized_vol([0.01])
        with self.assertRaises(ValueError):
            qm.alpha_beta([0.01], [0.0])

    def test_risk_profile_as_of_cutoff(self):
        # as_of 严格只用 date<=as_of
        nav_items = [
            {"date": "2026-01-01", "nav": 1.0},
            {"date": "2026-01-02", "nav": 1.1},
            {"date": "2026-01-03", "nav": 1.2},
            {"date": "2026-01-04", "nav": 9.9},  # 未来数据，必须被截断
        ]
        prof = qm.fund_risk_profile(nav_items, None, "2026-01-03", windows=(2,))
        self.assertEqual(prof["n_nav"], 3)
        self.assertIn("overall", prof)


if __name__ == "__main__":
    unittest.main()
