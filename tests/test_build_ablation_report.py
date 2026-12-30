from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
TESTS_DIR = PROJECT_ROOT / "tests"
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(TESTS_DIR))

from build_ablation_report import build_ablation  # noqa: E402
from helpers import TempAgentHome  # noqa: E402


D1 = "2026-01-05"
REPORT_DATE = "2026-01-31"


class BuildAblationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = TempAgentHome()
        # decision_shadow（L0 纯量化）：F1/F2/F3 add, F4 hold
        self.agent.write_json(f"db/decision_shadow/{D1}.json", {
            "report_date": D1,
            "status": "ok",
            "active_mode": "quant_v2",
            "funds": [
                {"fund_code": "F1", "category": "equity",
                 "legacy": {"direction": "hold", "size_tier": "none"},
                 "quant_v2": {"direction": "add", "size_tier": "medium", "quant_score": 72.0, "confidence": 0.7}},
                {"fund_code": "F2", "category": "equity",
                 "legacy": {"direction": "hold", "size_tier": "none"},
                 "quant_v2": {"direction": "add", "size_tier": "medium", "quant_score": 72.0, "confidence": 0.7}},
                {"fund_code": "F3", "category": "equity",
                 "legacy": {"direction": "hold", "size_tier": "none"},
                 "quant_v2": {"direction": "add", "size_tier": "medium", "quant_score": 72.0, "confidence": 0.7}},
                {"fund_code": "F4", "category": "bond",
                 "legacy": {"direction": "hold", "size_tier": "none"},
                 "quant_v2": {"direction": "hold", "size_tier": "small", "quant_score": 50.0, "confidence": 0.6}},
            ],
        })
        # daily_scores：F3 负面新闻 -15 → L1 重放把 F3 从 bullish 降为 hold
        self.agent.write_json(f"db/daily_scores/{D1}.json", {"report_date": D1, "funds": [
            {"code": "F1", "news_breakdown": [{"score": 2.0}]},
            {"code": "F2", "news_breakdown": []},
            {"code": "F3", "news_breakdown": [{"score": -15.0}]},
            {"code": "F4", "news_breakdown": []},
        ]})
        # action_debates：裁判对 F1 给出 reduce → L2 重放覆盖
        self.agent.write_json(f"db/action_debates/{D1}.json", {"report_date": D1, "debates": [
            {"target": {"fund_code": "F1"}, "node_outputs": {"debate_referee": {"verdict": "reduce"}}},
        ]})
        # llm_layer 正式 ticket（L3）
        self.agent.write_json(f"db/action_tickets/{D1}.json", {"report_date": D1, "tickets": [
            {"ticket_id": "t:F1", "fund_code": "F1", "category": "equity", "action_verb": "add", "confidence": 0.8},
            {"ticket_id": "t:F2", "fund_code": "F2", "category": "equity", "action_verb": "add", "confidence": 0.8},
            {"ticket_id": "t:F3", "fund_code": "F3", "category": "equity", "action_verb": "add", "confidence": 0.8},
            {"ticket_id": "t:F4", "fund_code": "F4", "category": "bond", "action_verb": "hold", "confidence": 0.7},
            {"ticket_id": "t:F5", "fund_code": "F5", "category": "equity", "action_verb": "reduce", "confidence": 0.7},
        ]})
        self.agent.write_json(f"db/outcome_events/{D1}__T+5.json", {"events": [
            {"outcome_id": "e:F1", "base_date": D1, "evaluation_date": "2026-01-12", "horizon": "T+5",
             "fund_code": "F1", "action_verb": "add", "scoring_status": "scored",
             "excess_return_pct": 1.0, "actual_return_pct": 1.0},
            {"outcome_id": "e:F2", "base_date": D1, "evaluation_date": "2026-01-12", "horizon": "T+5",
             "fund_code": "F2", "action_verb": "add", "scoring_status": "scored",
             "excess_return_pct": -1.0, "actual_return_pct": -1.0},
            {"outcome_id": "e:F3", "base_date": D1, "evaluation_date": "2026-01-12", "horizon": "T+5",
             "fund_code": "F3", "action_verb": "add", "scoring_status": "scored",
             "excess_return_pct": 2.0, "actual_return_pct": 2.0},
            {"outcome_id": "e:F4", "base_date": D1, "evaluation_date": "2026-01-12", "horizon": "T+5",
             "fund_code": "F4", "action_verb": "hold", "scoring_status": "scored",
             "excess_return_pct": 0.5, "actual_return_pct": 0.5},
            {"outcome_id": "e:F5", "base_date": D1, "evaluation_date": "2026-01-12", "horizon": "T+5",
             "fund_code": "F5", "action_verb": "reduce", "scoring_status": "scored",
             "excess_return_pct": -1.0, "actual_return_pct": -1.0},
        ]})
        # 成本敏感性 fixture
        self.agent.write_json("db/model_runs/2026-01-15/run1.json", {
            "inputTokenCount": 1000, "outputTokenCount": 500,
        })

    def tearDown(self) -> None:
        self.agent.cleanup()

    def test_layers_reconstruction_and_metrics(self) -> None:
        report = build_ablation(self.agent.root, REPORT_DATE, min_samples=3)
        self.assertEqual(report["status"], "ok")
        layers = report["layers"]
        # L0：F1..F4 四个 quant_v2 样本；hits = F1 1, F2 0, F3 1, F4(hold) 1 -> 0.75
        self.assertEqual(layers["L0"]["metrics"]["n"], 4)
        self.assertAlmostEqual(layers["L0"]["metrics"]["hit_rate"], 0.75, places=6)
        # L1 重放成功
        self.assertTrue(layers["L1"]["reconstruction"]["available"])
        self.assertEqual(layers["L1"]["metrics"]["n"], 4)
        # L2 可解析（debate fixture 给出了裁判方向）
        self.assertTrue(layers["L2"]["reconstruction"]["available"])
        # L3：5 张正式 ticket
        self.assertEqual(layers["L3"]["metrics"]["n"], 5)
        # L4 始终不可用（需前向积累）
        self.assertFalse(layers["L4"]["reconstruction"]["available"])
        self.assertIn("前向积累", layers["L4"]["reconstruction"]["note"])

    def test_verdict_and_cost(self) -> None:
        report = build_ablation(self.agent.root, REPORT_DATE, min_samples=3)
        self.assertIn(report["t5_verdict"]["verdict"], {"辩论增益显著（L3 相对 L1 的 T+5 超额提升统计显著）", "辩论增益不显著（建议优先精简辩论轮次，把预算投向数据层与复盘校准）", "样本不足"})
        self.assertEqual(report["cost"]["model_runs"]["status"], "ok")
        self.assertEqual(report["cost"]["model_runs"]["llm_calls"], 1)
        # overfit_guard 模块未就绪时台账降级，报告仍 ok
        self.assertIn(report["overfit_guard"]["ledger"]["status"], {"not_recorded", "unavailable", "recorded", "error"})

    def test_disabled_fallback(self) -> None:
        env = os.environ.copy()
        env["OKRA_QUANT_DISABLE"] = "1"
        import subprocess
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "build_ablation_report.py"),
             "--agent-home", str(self.agent.root), "--date", REPORT_DATE],
            capture_output=True, text=True, env=env, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        degraded = json.loads((self.agent.root / "db" / "ablation" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(degraded["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
