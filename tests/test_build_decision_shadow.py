"""build_decision_shadow CLI 测试（WP-C，契约 §5）。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

REPORT_DATE = "2026-10-30"


class TestBuildDecisionShadow(unittest.TestCase):
    def _home(self, quant_score_high: float = 85.0, quant_score_low: float = 30.0) -> TempAgentHome:
        home = TempAgentHome()
        home.write_json(
            "config/watchlist.json",
            {
                "funds": [
                    {"code": "110011", "name": "易方达", "category": "active_equity", "strategy_bucket": "core_long_term"},
                    {"code": "000001", "name": "华夏", "category": "bond", "strategy_bucket": "cash_defense"},
                ]
            },
        )
        home.write_json(
            "db/quant_metrics/2026-10-30.json",
            {
                "schema_version": "quant.v1",
                "status": "ok",
                "report_date": REPORT_DATE,
                "funds": {
                    "110011": {"fund_name": "易方达", "quant_score": quant_score_high, "risk_profile": {"overall": {}}},
                    "000001": {"fund_name": "华夏", "quant_score": quant_score_low, "risk_profile": {"overall": {}}},
                },
            },
        )
        # legacy 侧：正常时点从 daily_scores 回退。
        home.write_json(
            "db/daily_scores/2026-10-30.json",
            {"funds": [{"code": "110011", "score": 75.0}, {"code": "000001", "score": 35.0}]},
        )
        return home

    def test_shadow_both_sides(self):
        home = self._home()
        home.run_script("build_decision_shadow.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "decision_shadow" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "ok")
        self.assertEqual(artifact["active_mode"], "legacy")  # 默认配置
        high = artifact["funds"]["110011"]
        low = artifact["funds"]["000001"]
        # 高分 -> add 方向；R6 缺数据 confidence=unavailable 封顶 none。
        self.assertEqual(high["quant_v2"]["direction"], "add")
        self.assertEqual(high["quant_v2"]["confidence"], "unavailable")
        self.assertEqual(high["quant_v2"]["size_tier"], "none")
        # 低分 -> reduce 方向，档位同样封顶 none。
        self.assertEqual(low["quant_v2"]["direction"], "reduce")
        # legacy 侧来自 daily_scores：75 -> add/medium；35 -> avoid/none。
        self.assertEqual(high["legacy"]["direction"], "add")
        self.assertEqual(high["legacy"]["source"], "daily_scores")
        self.assertEqual(low["legacy"]["direction"], "avoid")
        home.cleanup()

    def test_confidence_ceiling_allows_tier(self):
        home = self._home()
        home.write_json(
            "db/manager_ability/2026-10-30.json",
            {"status": "ok", "report_date": REPORT_DATE, "funds": {"110011": {"confidence": "high", "n_observations": 900}}},
        )
        home.run_script("build_decision_shadow.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "decision_shadow" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        entry = artifact["funds"]["110011"]["quant_v2"]
        self.assertEqual(entry["confidence"], "high")
        self.assertEqual(entry["size_tier"], "large")  # score=85 >= large_min=80 且 confidence=high
        home.cleanup()

    def test_shadow_missing_quant_metrics_is_degraded_but_still_writes(self):
        # 语义整改：quant 证据缺失时整体 degraded、基金条目 available=False，
        # 禁止被 guardrails 误判为"quant 判 none"而把金额归零。
        home = TempAgentHome()
        home.write_json("config/watchlist.json", {"funds": [{"code": "110011", "name": "易方达", "category": "active_equity"}]})
        home.run_script("build_decision_shadow.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "decision_shadow" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "degraded")
        self.assertEqual(artifact["funds"]["110011"]["status"], "unavailable")
        self.assertFalse(artifact["funds"]["110011"]["quant_v2"]["available"])
        home.cleanup()


if __name__ == "__main__":
    unittest.main()
