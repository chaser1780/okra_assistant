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

from build_signal_stats import build_report, write_report  # noqa: E402
from helpers import TempAgentHome  # noqa: E402


D1 = "2026-01-05"
D2 = "2026-01-06"
REPORT_DATE = "2026-01-31"


def _ticket(code: str, verb: str, confidence: float, category: str = "equity") -> dict:
    return {
        "ticket_id": f"ticket:{D1}:{code}:{verb}:001",
        "fund_code": code,
        "category": category,
        "action_verb": verb,
        "confidence": confidence,
    }


def _event(code: str, verb: str, excess: float | None, eval_date: str, status: str = "scored", base_date: str = D1) -> dict:
    return {
        "outcome_id": f"outcome:{base_date}:T+5:{code}:{verb}",
        "base_date": base_date,
        "evaluation_date": eval_date,
        "horizon": "T+5",
        "fund_code": code,
        "action_verb": verb,
        "scoring_status": status,
        "excess_return_pct": excess,
        "actual_return_pct": excess,
    }


class BuildSignalStatsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = TempAgentHome()
        # min_samples=3，便于在小样本 fixture 上触发 ok 与 insufficient 两档
        self.agent.write_text("config/quant.toml", "[evaluation]\nmin_samples = 3\nn_bins = 5\nbootstrap_n_boot = 200\n")
        # llm tickets：bullish/equity 4 张 + bearish/bond 1 张 + hold 1 张
        self.agent.write_json(f"db/action_tickets/{D1}.json", {"report_date": D1, "tickets": [
            _ticket("F1", "add", 0.85),
            _ticket("F2", "add", 0.85),
            _ticket("F3", "add", 0.85),
            _ticket("F4", "add", 0.55),
            _ticket("F5", "reduce", 0.8, "bond"),
            _ticket("F6", "hold", 0.7),
        ]})
        self.agent.write_json(f"db/outcome_events/{D1}__T+5.json", {"events": [
            _event("F1", "add", 1.0, "2026-01-12"),
            _event("F2", "add", -2.0, "2026-01-12"),
            _event("F3", "add", 3.0, "2026-01-12"),
            _event("F4", "add", 0.5, "2026-01-12"),
            _event("F5", "reduce", -1.0, "2026-01-12"),
            _event("F6", "hold", 0.5, "2026-01-12"),
        ]})
        # 无前视 fixture：F7 的 T+5 结算日晚于 report_date，必须被排除；T+1 已结算
        self.agent.write_json(f"db/action_tickets/{D2}.json", {"report_date": D2, "tickets": [_ticket("F7", "add", 0.9)]})
        self.agent.write_json(f"db/outcome_events/{D2}__T+5.json", {"events": [
            _event("F7", "add", 9.9, "2026-02-10", base_date=D2),
        ]})
        self.agent.write_json(f"db/outcome_events/{D2}__T+1.json", {"events": [
            _event("F7", "add", 1.1, "2026-01-08", base_date=D2),
        ]})
        # quant_v2 shadow：F1 同一基金同一 base_date，用同一套 outcome 标签评价
        self.agent.write_json(f"db/decision_shadow/{D1}.json", {
            "report_date": D1,
            "status": "ok",
            "active_mode": "quant_v2",
            "funds": [
                {
                    "fund_code": "F1",
                    "category": "etf",
                    "legacy": {"direction": "add", "size_tier": "small", "score": 72.0},
                    "quant_v2": {"direction": "add", "size_tier": "medium", "quant_score": 75.0, "confidence": 0.7},
                }
            ],
        })

    def tearDown(self) -> None:
        self.agent.cleanup()

    def _groups(self, report: dict) -> list[dict]:
        return report["bright_line"]["groups"]

    def test_group_counts_and_hand_values(self) -> None:
        report = build_report(self.agent.root, REPORT_DATE)
        self.assertEqual(report["status"], "ok")
        bullish_equity = [
            g for g in self._groups(report)
            if g["rule_set"] == "llm_layer" and g["direction"] == "bullish" and g["category"] == "equity" and g["horizon"] == "T+5"
        ]
        # confidence_tier 分组：F1-F3(0.85->high) 与 F4(0.55->low) 两组
        high = [g for g in bullish_equity if g["confidence_tier"] == "high"]
        self.assertEqual(len(high), 1)
        group = high[0]
        self.assertEqual(group["n"], 3)
        self.assertEqual(group["status"], "ok")
        # 手算：hits = [1,0,1] -> 2/3；平均超额 = (1-2+3)/3
        self.assertAlmostEqual(group["hit_rate"], 2.0 / 3.0, places=6)
        self.assertAlmostEqual(group["avg_excess_pct"], 2.0 / 3.0, places=6)
        # Brier：probs=[0.85,0.85,0.85] outcomes=[1,0,1]
        expected_brier = ((0.85 - 1) ** 2 + (0.85 - 0) ** 2 + (0.85 - 1) ** 2) / 3.0
        self.assertAlmostEqual(group["brier"], expected_brier, places=6)
        self.assertGreater(group["ece"], 0.0)
        low = [g for g in bullish_equity if g["confidence_tier"] == "low"]
        self.assertEqual(len(low), 1)
        self.assertEqual(low[0]["n"], 1)
        self.assertEqual(low[0]["status"], "insufficient")

    def test_insufficient_group_marked(self) -> None:
        report = build_report(self.agent.root, REPORT_DATE)
        bearish = [
            g for g in self._groups(report)
            if g["rule_set"] == "llm_layer" and g["direction"] == "bearish" and g["horizon"] == "T+5"
        ]
        self.assertEqual(len(bearish), 1)
        self.assertEqual(bearish[0]["n"], 1)
        self.assertEqual(bearish[0]["status"], "insufficient")
        self.assertIn("min_samples", bearish[0]["note"])

    def test_no_lookahead_exclusion(self) -> None:
        report = build_report(self.agent.root, REPORT_DATE)
        by_rule = report["bright_line"]["by_rule_set"]["llm_layer"]
        # F7 的 T+5 结算日 2026-02-10 > report_date，必须排除；T+1 计入
        self.assertEqual(by_rule["n_by_horizon"]["T+5"], 6)  # F1..F6 共 6 张
        self.assertEqual(by_rule["n_by_horizon"]["T+1"], 1)   # 仅 F7
        t5_equity_bullish = [g for g in self._groups(report) if g.get("horizon") == "T+5" and g.get("direction") == "bullish" and g.get("category") == "equity"]
        # F7 excess=9.9 若误入会把均值拉高；确认 T+5 bullish equity 合计仍为 F1..F4
        self.assertEqual(sum(g["n"] for g in t5_equity_bullish), 4)

    def test_shadow_quant_v2_scored_with_same_outcome(self) -> None:
        report = build_report(self.agent.root, REPORT_DATE)
        self.assertEqual(report["bright_line"]["by_rule_set"]["quant_v2"]["n_scored_signals"], 1)
        qv2 = [g for g in self._groups(report) if g["rule_set"] == "quant_v2"]
        self.assertEqual(len(qv2), 1)  # T+5（fixture 未提供 F1 的 T+1 结算）
        t5 = qv2[0]
        self.assertEqual(t5["n"], 1)
        self.assertEqual(t5["hit_rate"], 1.0)  # F1 add, excess=1.0 > 0

    def test_write_report_and_disabled_fallback(self) -> None:
        path = write_report(self.agent.root, REPORT_DATE)
        self.assertTrue(path.exists())
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["kind"], "signal_stats")
        # OKRA_QUANT_DISABLE=1：写 unavailable 产物，退出码 0
        env = os.environ.copy()
        env["OKRA_QUANT_DISABLE"] = "1"
        import subprocess
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "build_signal_stats.py"), "--agent-home", str(self.agent.root), "--date", REPORT_DATE],
            capture_output=True, text=True, env=env, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        degraded = json.loads((self.agent.root / "db" / "signal_stats" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(degraded["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
