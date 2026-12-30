from __future__ import annotations

import json
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

import fetch_factor_series as ffs  # noqa: E402
from common import style_index_history_path  # noqa: E402


def write_index(home, key, closes):
    dates = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    items = [{"date": d, "close": c} for d, c in zip(dates, closes)]
    payload = {
        "schema_version": "quant.v1", "kind": "style_index_history", "key": key,
        "name": key, "provider": "test", "report_date": "2024-01-05",
        "generated_at": "2024-01-05T00:00:00", "status": "ok", "warnings": [],
        "items": items,
    }
    path = style_index_history_path(home.root, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def write_fixture_indices(home):
    # csi300: +1% per day; csi1000: +2% per day
    # cnsc_value: +1% per day; cnsc_growth: +0.5% per day
    write_index(home, "csi300", [100.0, 101.0, 102.01, 103.0301])
    write_index(home, "csi1000", [100.0, 102.0, 104.04, 106.1208])
    write_index(home, "cnsc_value", [100.0, 101.0, 102.01, 103.0301])
    write_index(home, "cnsc_growth", [100.0, 100.5, 101.0025, 101.5075125])


class FactorNumericTests(unittest.TestCase):
    def test_daily_returns(self):
        items = [{"date": "2024-01-02", "close": 100.0}, {"date": "2024-01-03", "close": 101.0}]
        rets = ffs.daily_returns(items)
        self.assertEqual(1, len(rets))
        self.assertAlmostEqual(0.01, rets[0]["ret"], places=6)

    def test_mkt_smb_hml_values(self):
        home = TempAgentHome()
        try:
            write_fixture_indices(home)
            cfg = ffs.load_factor_config(home.root)
            self.assertAlmostEqual(0.018, cfg["risk_free_annual"])
            rf_daily = 0.018 / 252

            for name in ("MKT", "SMB", "HML"):
                _, payload = ffs.compute_factor(name, home.root, "2024-01-05", cfg)
                self.assertEqual("ok", payload["status"], payload.get("reason"))
                rows = payload["items"]
                self.assertEqual(3, len(rows))
                if name == "MKT":
                    self.assertAlmostEqual(0.01 - rf_daily, rows[0]["ret"], places=6)
                elif name == "SMB":
                    # small(+2%) - large(+1%) = 1%
                    self.assertAlmostEqual(0.01, rows[0]["ret"], places=6)
                elif name == "HML":
                    # value(+1%) - growth(+0.5%) = 0.5%
                    self.assertAlmostEqual(0.005, rows[0]["ret"], places=6)
        finally:
            home.cleanup()

    def test_mom_sign_flips_with_market_trend(self):
        home = TempAgentHome()
        try:
            # market rises every day -> TSMOM signal +1 -> MOM == market return
            write_fixture_indices(home)
            cfg = {"risk_free_annual": 0.018, "mom_lookback": 2, "mom_skip": 0}
            _, payload = ffs.compute_factor("MOM", home.root, "2024-01-05", cfg)
            self.assertEqual("ok", payload["status"], payload.get("reason"))
            # with lookback=2, skip=0, first usable row is i=2 (third return)
            rows = payload["items"]
            self.assertEqual(1, len(rows))
            self.assertAlmostEqual(0.01, rows[0]["ret"], places=6)

            # now a falling market -> signal -1 -> MOM = -(-1%) = +1%
            write_index(home, "csi300", [100.0, 99.0, 98.01, 97.0299])
            _, payload = ffs.compute_factor("MOM", home.root, "2024-01-05", cfg)
            rows = payload["items"]
            self.assertEqual(1, len(rows))
            self.assertAlmostEqual(0.01, rows[0]["ret"], places=6)
        finally:
            home.cleanup()

    def test_missing_input_marks_unavailable(self):
        home = TempAgentHome()
        try:
            cfg = ffs.load_factor_config(home.root)
            _, payload = ffs.compute_factor("MKT", home.root, "2024-01-05", cfg)
            self.assertEqual("unavailable", payload["status"])
            self.assertEqual([], payload["items"])
        finally:
            home.cleanup()

    def test_run_exit_zero_on_degraded(self):
        home = TempAgentHome()
        try:
            code = ffs.run(home.root, "2024-01-05")
            self.assertEqual(0, code)
            code_strict = ffs.run(home.root, "2024-01-05", strict=True)
            self.assertEqual(2, code_strict)
        finally:
            home.cleanup()


if __name__ == "__main__":
    unittest.main()
