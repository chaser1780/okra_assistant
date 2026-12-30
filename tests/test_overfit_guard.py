from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

import overfit_guard as og  # noqa: E402


class OverfitGuardTests(unittest.TestCase):
    def test_dsr_single_trial_equals_psr(self):
        r = og.deflated_sharpe_ratio(
            sr=0.5, n_trials=1, n_obs=252, skew=0.0, kurt=0.0, sr_var_trials=0.0
        )
        self.assertAlmostEqual(r["dsr"], r["psr"], places=12)
        self.assertAlmostEqual(r["sr0"], 0.0, places=12)

    def test_dsr_monotonic_in_sr(self):
        low = og.deflated_sharpe_ratio(
            sr=0.2, n_trials=20, n_obs=252, skew=0.0, kurt=0.0, sr_var_trials=0.02
        )
        high = og.deflated_sharpe_ratio(
            sr=1.0, n_trials=20, n_obs=252, skew=0.0, kurt=0.0, sr_var_trials=0.02
        )
        self.assertGreater(high["dsr"], low["dsr"])

    def test_pbo_pure_noise_near_half(self):
        rng = np.random.default_rng(0)
        # 纯噪声策略：CSCV 下选优应接近掷硬币 → PBO≈0.5
        M = rng.normal(size=(10, 400))
        r = og.probability_of_backtest_overfitting(M, n_splits=8)
        self.assertGreater(r["pbo"], 0.25)
        self.assertLess(r["pbo"], 0.75)

    def test_pbo_single_best_strategy_near_zero(self):
        rng = np.random.default_rng(1)
        others = rng.normal(0.0, 1.0, size=(5, 400))
        best = rng.normal(3.0, 1.0, size=(1, 400))  # 显著最优
        M = np.vstack([best, others])
        r = og.probability_of_backtest_overfitting(M, n_splits=8)
        self.assertLessEqual(r["pbo"], 0.1)

    def test_record_and_ledger_summary(self):
        with tempfile.TemporaryDirectory() as td:
            path = og.record_trial(
                td, experiment="r1_tune", variant="threshold_70",
                metrics={"sharpe": 0.8, "n_trials": 5},
            )
            og.record_trial(
                td, experiment="r1_tune", variant="threshold_75",
                metrics={"sharpe": 0.7},
            )
            og.record_trial(td, experiment="other", variant="v", metrics={})
            self.assertTrue(path.exists())
            summ = og.ledger_summary(td, "r1_tune")
            self.assertEqual(summ["n"], 2)
            self.assertEqual(summ["records"][0]["variant"], "threshold_70")
            all_summ = og.ledger_summary(td)
            self.assertEqual(all_summ["n"], 3)

    def test_ledger_summary_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as td:
            r = og.ledger_summary(td, "nonexistent")
            self.assertEqual(r["n"], 0)


if __name__ == "__main__":
    unittest.main()
