"""build_long_horizon_judgments CLI 测试（WP-C，§6 暗线）。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

REPORT_DATE = "2026-10-30"


class TestLongHorizonJudgments(unittest.TestCase):
    def _home(self, high_score: float = 88.0, low_score: float = 20.0) -> TempAgentHome:
        home = TempAgentHome()
        home.write_json(
            "config/watchlist.json",
            {
                "funds": [
                    {"code": "110011", "name": "易方达", "category": "active_equity"},
                    {"code": "000001", "name": "华夏", "category": "bond"},
                ]
            },
        )
        home.write_json(
            "db/quant_metrics/2026-10-30.json",
            {
                "status": "ok",
                "funds": {
                    "110011": {"quant_score": high_score},
                    "000001": {"quant_score": low_score},
                },
            },
        )
        return home

    def test_verdicts_and_dark_line_shape(self):
        home = self._home()
        home.run_script("build_long_horizon_judgments.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "long_horizon_judgments" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["kind"], "long_horizon_judgments")
        self.assertEqual(artifact["write_scope"], "dark_line")
        self.assertTrue(artifact["non_executable"])
        # 高分 accumulate；R6 缺证据 → 封顶 hold。
        self.assertEqual(artifact["judgments"]["110011"]["verdict"], "hold")
        self.assertIn("r6_unavailable_capped_from_accumulate", artifact["judgments"]["110011"]["notes"])
        self.assertEqual(artifact["judgments"]["000001"]["verdict"], "hold")  # avoid 被封顶
        home.cleanup()

    def test_r6_evidence_unlocks_extreme_verdicts(self):
        home = self._home()
        home.write_json(
            "db/manager_ability/2026-10-30.json",
            {"status": "ok", "funds": {"110011": {"confidence": "high", "n_observations": 900}, "000001": {"confidence": "high", "n_observations": 900}}},
        )
        home.run_script("build_long_horizon_judgments.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "long_horizon_judgments" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["judgments"]["110011"]["verdict"], "accumulate")
        self.assertEqual(artifact["judgments"]["000001"]["verdict"], "avoid")
        home.cleanup()

    def test_empty_watchlist_degraded(self):
        home = TempAgentHome()
        home.run_script("build_long_horizon_judgments.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "long_horizon_judgments" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "degraded")
        home.cleanup()


if __name__ == "__main__":
    unittest.main()
