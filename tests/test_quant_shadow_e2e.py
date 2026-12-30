"""WP-C 端到端 v2：真正走官方链路切换点 build_validated_payload。

覆盖：
- mode 缺失 / mode=legacy / OKRA_QUANT_DISABLE=1（且 shadow 产物在场）四种输出逐字节一致；
- mode=quant_v2：档位替换并带 decision_rule_mode；
- shadow 缺失：回退 legacy 并带 decision_rule_fallback；
- shadow 条目 available=False（quant 无数据）：该基金回退 legacy 金额不变，并记录 fallback。

注：2026-10-31 舍弃静态配置目标后，正式链路与 r2 基线不再逐字节可比
（allocation_plan/optimizer 语义变更），原基线对比测试已删除，改由
test_portfolio_exposure 与本文件其余用例约束新旧行为。
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

from build_decision_shadow import build_decision_shadow  # noqa: E402
from promoted_advice_guardrails import build_validated_payload  # noqa: E402

REPORT_DATE = "2026-10-30"


def _portfolio() -> dict:
    return {
        "portfolio_name": "测试组合",
        "as_of_date": REPORT_DATE,
        "total_value": 20000.0,
        "funds": [
            {
                "fund_code": "110011",
                "fund_name": "易方达蓝筹",
                "role": "tactical",
                "current_value": 1000.0,
                "units": 100.0,
                "cost_basis": 1000.0,
                "cap_value": 50000.0,
                "strategy_bucket": "core_long_term",
            },
            {
                "fund_code": "000001",
                "fund_name": "华夏现金",
                "role": "cash_hub",
                "current_value": 10000.0,
                "units": 10000.0,
                "cost_basis": 10000.0,
            },
        ],
    }


def _advice() -> dict:
    return {
        "schema_version": "simulation_v2",
        "fund_decisions": [
            {
                "fund_code": "110011",
                "action": "add",
                "size_tier": "medium",
                "confidence": 0.75,
                "suggest_amount": 200.0,
                "requested_amount": 200.0,
                "priority": 10,
                "thesis": "legacy add",
                "evidence": [],
                "risks": [],
                "agent_support": [],
                "source_signal_ids": [],
                "opposing_signal_ids": [],
                "evidence_quality": "high",
            }
        ],
    }


def _run(home: TempAgentHome) -> dict:
    return build_validated_payload(
        home.root,
        REPORT_DATE,
        portfolio=_portfolio(),
        advice=_advice(),
        llm_raw={},
    )


def _dump(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


class TestSwitchPointE2E(unittest.TestCase):
    def _shadow_home(self, quant_score: float = 88.0, available: bool = True) -> TempAgentHome:
        home = TempAgentHome()
        home.write_json(
            "config/watchlist.json",
            {"funds": [{"code": "110011", "name": "易方达蓝筹", "category": "active_equity", "strategy_bucket": "core_long_term"}]},
        )
        metrics = {"status": "ok", "funds": {}}
        if available:
            metrics["funds"]["110011"] = {"fund_name": "易方达蓝筹", "quant_score": quant_score, "risk_profile": {"overall": {"sharpe": 1.2, "max_drawdown": 0.1}}}
        home.write_json(f"db/quant_metrics/{REPORT_DATE}.json", metrics)
        home.write_json(
            "db/manager_ability/2026-10-30.json",
            {"status": "ok", "funds": {"110011": {"confidence": "high", "n_observations": 900}}},
        )
        home.write_json("db/daily_scores/2026-10-30.json", {"funds": [{"code": "110011", "score": 75.0}]})
        from common import decision_shadow_path, dump_json
        dump_json(decision_shadow_path(home.root, REPORT_DATE), build_decision_shadow(home.root, REPORT_DATE))
        return home

    @patch("promoted_advice_guardrails.timestamp_now", return_value="2026-10-30T14:00:00+08:00")
    def test_legacy_modes_byte_identical(self, _clock):
        # (a) 无 decision_rules 段；(b) mode=legacy；(c) OKRA_QUANT_DISABLE=1；(d) shadow 在场 + mode=legacy。
        home = self._shadow_home()
        dumps = []
        # (a) 默认 TempAgentHome 无 simulation.toml -> 缺段。
        dumps.append(_dump(_run(home)))
        # (b) mode=legacy。
        home.write_text("config/simulation.toml", '\n[decision_rules]\nmode = "legacy"\n')
        dumps.append(_dump(_run(home)))
        # (c) DISABLE=1。
        old = os.environ.get("OKRA_QUANT_DISABLE")
        os.environ["OKRA_QUANT_DISABLE"] = "1"
        try:
            dumps.append(_dump(_run(home)))
        finally:
            if old is None:
                os.environ.pop("OKRA_QUANT_DISABLE", None)
            else:
                os.environ["OKRA_QUANT_DISABLE"] = old
        # 同一组输入，逐字节一致。
        self.assertEqual(dumps[0], dumps[1])
        self.assertEqual(dumps[1], dumps[2])
        # legacy 产物不含任何 decision_rule_* 键。
        self.assertNotIn("decision_rule_mode", json.loads(dumps[0]))
        home.cleanup()

    def test_quant_v2_swaps_tier(self):
        home = self._shadow_home(quant_score=88.0)
        home.write_text("config/simulation.toml", '\n[decision_rules]\nmode = "quant_v2"\n')
        payload = _run(home)
        self.assertEqual(payload["decision_rule_mode"], "quant_v2")
        record = self._record_for(payload, "110011")
        self.assertIsNotNone(record, "payload 中应有 110011 的记录")
        self.assertEqual(record.get("decision_rule_mode"), "quant_v2")
        override = record.get("decision_rule_override") or {}
        # quant_score=88 + confidence=high -> large，且方向同向 applied。
        self.assertEqual(override.get("outcome"), "applied")
        self.assertEqual(override.get("legacy_size_tier"), "medium")
        self.assertEqual(override.get("applied_size_tier"), "large")
        home.cleanup()

    def test_shadow_missing_falls_back(self):
        home = TempAgentHome()
        home.write_text("config/simulation.toml", '\n[decision_rules]\nmode = "quant_v2"\n')
        payload = _run(home)
        self.assertEqual(payload["decision_rule_mode"], "legacy_fallback")
        self.assertIn("decision_rule_fallback", payload)
        home.cleanup()

    def test_quant_unavailable_fund_falls_back_amount_unchanged(self):
        home = self._shadow_home(available=False)  # quant_metrics 有基金但无 score
        home.write_text("config/simulation.toml", '\n[decision_rules]\nmode = "quant_v2"\n')
        payload = _run(home)
        record = self._record_for(payload, "110011")
        self.assertIsNotNone(record)
        # available=False：该基金严格回退 legacy——model 不被 quant 归零/换档，无 override。
        self.assertEqual(record.get("model_action"), "add")
        self.assertNotIn("decision_rule_override", record)
        self.assertIn("decision_rule_fallback", payload)
        self.assertIn("quant_unavailable", payload.get("decision_rule_fallback", ""))
        home.cleanup()

    @staticmethod
    def _record_for(payload: dict, code: str):
        for key in ("tactical_actions", "hold_actions", "dca_actions"):
            for rec in payload.get(key, []) or []:
                if rec.get("fund_code") == code:
                    return rec
        return None


class TestQuantPipelineTolerance(unittest.TestCase):
    def test_disable_env_writes_unavailable_markers(self):
        home = TempAgentHome()
        old = os.environ.get("OKRA_QUANT_DISABLE")
        os.environ["OKRA_QUANT_DISABLE"] = "1"
        try:
            from run_daily_pipeline import run_quant_pipeline
            run_quant_pipeline(home.root, REPORT_DATE)
        finally:
            if old is None:
                os.environ.pop("OKRA_QUANT_DISABLE", None)
            else:
                os.environ["OKRA_QUANT_DISABLE"] = old
        from common import decision_shadow_path
        payload = json.loads(decision_shadow_path(home.root, REPORT_DATE).read_text(encoding="utf-8"))
        self.assertEqual(payload["status"], "unavailable")
        home.cleanup()

    def test_quant_step_failure_does_not_break_pipeline(self):
        from run_daily_pipeline import run_quant_pipeline
        import run_daily_pipeline as rdp

        home = TempAgentHome()
        home.write_json("config/watchlist.json", {"funds": []})
        boom = RuntimeError("boom: quant step failed")

        def fake_run_step(*_args, **_kwargs):
            raise boom

        old_available = rdp._quant_step_available
        old_run = rdp.run_step
        rdp._quant_step_available = lambda name: True
        rdp.run_step = fake_run_step
        try:
            timings = run_quant_pipeline(home.root, REPORT_DATE)  # 不应抛出
        finally:
            rdp._quant_step_available = old_available
            rdp.run_step = old_run
        self.assertIsInstance(timings, dict)
        home.cleanup()


if __name__ == "__main__":
    unittest.main()