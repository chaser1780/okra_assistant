from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

import style_analysis as sa  # noqa: E402


class StyleAnalysisCoreTests(unittest.TestCase):
    def _synthesize(self, weights, T=600, seed=0):
        rng = np.random.default_rng(seed)
        styles = rng.normal(0.0005, 0.01, size=(T, len(weights)))
        fund = styles @ np.asarray(weights)
        return fund, styles

    def test_rbsa_recovers_known_weights(self):
        true_w = [0.5, 0.3, 0.2]
        fund, styles = self._synthesize(true_w)
        r = sa.rbsa(fund, styles, ["large", "value", "bond"])
        for name, tw in zip(["large", "value", "bond"], true_w):
            self.assertAlmostEqual(r["weights"][name], tw, places=3)
        # 约束满足
        self.assertAlmostEqual(sum(r["weights"].values()), 1.0, places=8)
        self.assertTrue(all(w >= -1e-9 for w in r["weights"].values()))
        self.assertGreater(r["r2"], 0.99)

    def test_rbsa_insufficient_samples_raise(self):
        with self.assertRaises(ValueError):
            sa.rbsa([0.01, 0.0], [[0.01, 0.0], [0.0, 0.01]], ["a", "b"])

    def test_rolling_rbsa_shape(self):
        fund, styles = self._synthesize([0.6, 0.4], T=200)
        out = sa.rolling_rbsa(fund, styles, ["a", "b"], window=60, step=40)
        self.assertEqual(len(out), 4)  # start=0,40,80,120 (120+60<=200)
        for row in out:
            self.assertIn("weights", row)

    def test_style_drift_constant_is_zero(self):
        series = [{"a": 0.6, "b": 0.4}] * 5
        r = sa.style_drift(series)
        self.assertAlmostEqual(r["drift_score"], 0.0, places=10)

    def test_main_is_cli_implemented(self):
        # WP-C 已在 style_analysis.py 内实现 CLI（--agent-home/--date/--strict）；空 watchlist 写 degraded 产物。
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp())
        (tmp / "config").mkdir(parents=True, exist_ok=True)
        (tmp / "config" / "watchlist.json").write_text('{"funds": []}', encoding="utf-8")
        old = sys.argv
        sys.argv = ["style_analysis.py", "--agent-home", str(tmp), "--date", "2026-10-30"]
        try:
            sa.main()  # 不应抛 NotImplementedError；空 watchlist -> degraded
        finally:
            sys.argv = old


if __name__ == "__main__":
    unittest.main()
