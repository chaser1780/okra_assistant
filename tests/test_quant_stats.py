from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402
from scipy import stats as sps  # noqa: E402

import quant_stats as qs  # noqa: E402


class StatsTests(unittest.TestCase):
    def test_spearman_matches_scipy(self):
        rng = np.random.default_rng(0)
        x = rng.normal(size=200)
        y = 0.7 * x + rng.normal(size=200)
        self.assertAlmostEqual(
            qs.spearman_ic(x, y), float(sps.spearmanr(x, y)[0]), places=10
        )

    def test_spearman_perfect_monotonic(self):
        x = [1, 2, 3, 4, 5]
        y = [5, 4, 3, 2, 1]
        self.assertAlmostEqual(qs.spearman_ic(x, y), -1.0, places=10)

    def test_brier_hand_calc(self):
        probs = [1.0, 0.0, 1.0]
        outcomes = [1.0, 0.0, 0.0]
        # (0 + 0 + 1)^2 / 3
        self.assertAlmostEqual(qs.brier_score(probs, outcomes), 1.0 / 3.0, places=10)

    def test_ece_perfectly_calibrated_is_zero(self):
        # 箱内 mean_p == hit_rate：p=0 箱全 0、p=1 箱全 1
        probs = np.array([0.0] * 100 + [1.0] * 100)
        outcomes = np.array([0.0] * 100 + [1.0] * 100)
        r = qs.expected_calibration_error(probs, outcomes, n_bins=10)
        self.assertAlmostEqual(r["ece"], 0.0, places=8)

    def test_ece_uncalibrated(self):
        probs = [0.9] * 100
        outcomes = [0.0] * 100  # 说 90% 涨，实际全不涨
        r = qs.expected_calibration_error(probs, outcomes, n_bins=10)
        self.assertAlmostEqual(r["ece"], 0.9, places=8)

    def test_ic_summary(self):
        ics = [0.1, 0.2, 0.15, -0.05, 0.08]
        r = qs.ic_series_summary(ics)
        self.assertEqual(r["n"], 5)
        self.assertAlmostEqual(r["mean"], float(np.mean(ics)), places=10)
        self.assertAlmostEqual(
            r["t_stat"], r["mean"] / r["std"] * np.sqrt(5), places=10
        )

    def test_bootstrap_ci_estimate(self):
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        r = qs.bootstrap_ci(values, n_boot=500, seed=0)
        self.assertAlmostEqual(r["estimate"], 3.0, places=10)
        self.assertLessEqual(r["lo"], r["estimate"])
        self.assertLessEqual(r["estimate"], r["hi"])

    def test_paired_diff_test(self):
        a = [1.0, 2.0, 3.0, 4.0]
        b = [0.5, 1.5, 2.5, 3.5]  # 恒定差 0.5
        r = qs.paired_diff_test(a, b)
        self.assertAlmostEqual(r["mean_diff"], 0.5, places=10)
        self.assertEqual(r["n"], 4)

    def test_hit_rate(self):
        self.assertAlmostEqual(qs.hit_rate([0.01, -0.01, 0.02, -0.005]), 0.5, places=10)


if __name__ == "__main__":
    unittest.main()
