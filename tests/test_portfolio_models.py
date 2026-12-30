from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

import portfolio_models as pm  # noqa: E402


class PortfolioModelsTests(unittest.TestCase):
    def test_ledoit_wolf_shrinkage_in_unit_interval(self):
        rng = np.random.default_rng(0)
        X = rng.normal(size=(300, 4))
        r = pm.ledoit_wolf_shrinkage(X)
        self.assertGreaterEqual(r["shrinkage"], 0.0)
        self.assertLessEqual(r["shrinkage"], 1.0)
        self.assertEqual(r["cov"].shape, (4, 4))

    def test_ledoit_wolf_large_sample_approaches_sample_cov(self):
        rng = np.random.default_rng(2)
        true_cov = np.array([[1.0, 0.3, 0.1], [0.3, 1.0, 0.2], [0.1, 0.2, 1.0]])
        X = rng.multivariate_normal(mean=[0, 0, 0], cov=true_cov, size=8000)
        r = pm.ledoit_wolf_shrinkage(X)
        sample_cov = np.cov(X, rowvar=False, ddof=0)
        diff = np.max(np.abs(r["cov"] - sample_cov))
        self.assertLess(diff, 0.05)
        self.assertLess(r["shrinkage"], 0.05)

    def test_black_litterman_no_views_equals_equilibrium(self):
        w = np.array([0.4, 0.3, 0.3])
        cov = np.array([[0.04, 0.01, 0.0], [0.01, 0.05, 0.02], [0.0, 0.02, 0.06]])
        delta = 2.5
        r = pm.black_litterman(w, cov, None, None, None, tau=0.05, risk_aversion=delta)
        expected = delta * cov @ w
        np.testing.assert_allclose(r["posterior_returns"], expected, atol=1e-10)
        np.testing.assert_allclose(r["prior_returns"], expected, atol=1e-10)

    def test_hrp_diagonal_cov_is_inverse_variance(self):
        cov = np.diag([1.0, 4.0])
        r = pm.hrp_weights(cov, ["a", "b"])
        # ivp: (1, 1/4) 归一化 → (0.8, 0.2)
        self.assertAlmostEqual(r["weights"]["a"], 0.8, places=6)
        self.assertAlmostEqual(r["weights"]["b"], 0.2, places=6)

    def test_hrp_two_block_symmetry(self):
        # 两块对角相关：(0,1) 高相关、(2,3) 高相关、块间 0
        cov = np.array([
            [1.0, 0.9, 0.0, 0.0],
            [0.9, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.9],
            [0.0, 0.0, 0.9, 1.0],
        ])
        r = pm.hrp_weights(cov, ["a", "b", "c", "d"])
        w = r["weights"]
        # 块内对称
        self.assertAlmostEqual(w["a"], w["b"], places=6)
        self.assertAlmostEqual(w["c"], w["d"], places=6)
        # 两块对称
        self.assertAlmostEqual(w["a"] + w["b"], w["c"] + w["d"], places=6)

    def test_mean_variance_single_asset(self):
        r = pm.mean_variance_weights([0.01], [[0.04]], bounds=[(0.0, 1.0)], risk_aversion=1.0)
        self.assertAlmostEqual(float(r["weights"][0]), 1.0, places=6)

    def test_mean_variance_sum_to_one(self):
        mu = [0.01, 0.02, 0.015]
        cov = np.diag([0.04, 0.05, 0.06])
        r = pm.mean_variance_weights(mu, cov)
        self.assertAlmostEqual(float(np.sum(r["weights"])), 1.0, places=6)
        self.assertTrue(np.all(r["weights"] >= -1e-9))

    def test_vol_target_scale(self):
        # 交替 ±1%：样本 std 恰为 0.01（ddof=1）
        rets = [0.01, -0.01] * 100
        window = np.asarray(rets[-100:])
        realized = float(np.std(window, ddof=1) * np.sqrt(252))
        r = pm.vol_target_scale(rets, target_vol=0.10, lookback=100, cap=(0.5, 1.5))
        self.assertAlmostEqual(r["realized_vol"], realized, places=6)
        self.assertAlmostEqual(r["raw_scale"], 0.10 / realized, places=6)
        self.assertGreaterEqual(r["scale"], 0.5)
        self.assertLessEqual(r["scale"], 1.5)

    def test_portfolio_vol(self):
        cov = np.diag([0.04, 0.09])
        v = pm.portfolio_vol([0.5, 0.5], cov)
        self.assertAlmostEqual(v, np.sqrt(0.25 * 0.04 + 0.25 * 0.09), places=10)


if __name__ == "__main__":
    unittest.main()
