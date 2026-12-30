from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

import manager_ability as ma  # noqa: E402


class ManagerAbilityCoreTests(unittest.TestCase):
    def test_carhart_recovers_alpha_and_betas(self):
        rng = np.random.default_rng(0)
        T = 3000
        mkt = rng.normal(0.0005, 0.01, T)
        smb = rng.normal(0.0001, 0.006, T)
        hml = rng.normal(0.0001, 0.005, T)
        mom = rng.normal(0.0002, 0.007, T)
        alpha_true = 0.0004
        fund = alpha_true + 1.1 * mkt + 0.4 * smb - 0.3 * hml + 0.2 * mom + rng.normal(0, 0.001, T)
        r = ma.carhart_regression(fund, {"MKT": mkt, "SMB": smb, "HML": hml, "MOM": mom})
        self.assertAlmostEqual(r["betas"]["MKT"], 1.1, delta=0.05)
        self.assertAlmostEqual(r["betas"]["SMB"], 0.4, delta=0.05)
        self.assertAlmostEqual(r["betas"]["HML"], -0.3, delta=0.05)
        self.assertGreater(r["alpha_annual"], 0)
        self.assertGreater(r["r2"], 0.9)

    def test_treynor_mazuy_recovers_gamma(self):
        rng = np.random.default_rng(1)
        T = 4000
        mkt = rng.normal(0.0005, 0.01, T)
        gamma_true = 0.6
        fund = 0.0003 + 0.9 * mkt + gamma_true * mkt ** 2 + rng.normal(0, 0.0005, T)
        r = ma.treynor_mazuy(fund, mkt)
        self.assertAlmostEqual(r["gamma"], gamma_true, delta=0.1)
        self.assertAlmostEqual(r["beta"], 0.9, delta=0.05)

    def test_henriksson_merton_recovers_gamma(self):
        rng = np.random.default_rng(2)
        T = 4000
        mkt = rng.normal(0.0005, 0.01, T)
        gamma_true = 0.5
        fund = 0.0003 + 0.9 * mkt + gamma_true * np.maximum(mkt, 0.0) + rng.normal(0, 0.0005, T)
        r = ma.henriksson_merton(fund, mkt)
        self.assertAlmostEqual(r["gamma"], gamma_true, delta=0.15)

    def test_ability_confidence_rules(self):
        # n>=750 且 |t|>=2 → high
        self.assertEqual(ma.ability_confidence(1000, 2.5), "high")
        # n<750 一律不超过 medium（即使 t 很大）
        self.assertEqual(ma.ability_confidence(700, 5.0), "medium")
        self.assertEqual(ma.ability_confidence(700, 1.6), "medium")
        # |t|<1.5 → low
        self.assertEqual(ma.ability_confidence(1000, 1.0), "low")

    def test_insufficient_samples_raise(self):
        with self.assertRaises(ValueError):
            ma.carhart_regression([0.01, 0.0], {"MKT": [0.01, 0.0]})

    def test_main_is_cli_implemented(self):
        # WP-C 已在 manager_ability.py 内实现 CLI（--agent-home/--date/--force）；空 watchlist 写 degraded 产物。
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        (tmp / "config").mkdir(parents=True, exist_ok=True)
        (tmp / "config" / "watchlist.json").write_text('{"funds": []}', encoding="utf-8")
        old = sys.argv
        sys.argv = ["manager_ability.py", "--agent-home", str(tmp), "--date", "2026-10-30"]
        try:
            ma.main()
        finally:
            sys.argv = old


if __name__ == "__main__":
    unittest.main()
