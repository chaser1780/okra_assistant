"""R4（协方差/HRP/BL/MV）与 R8（波动率目标）在 decision_shadow 中的集成测试。"""
from __future__ import annotations

import json
import math
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

from build_decision_shadow import build_decision_shadow  # noqa: E402

REPORT_DATE = "2026-10-30"


def _nav_items(drift: float, daily_vol: float, seed: int, start: str = "2025-01-01"):
    import random

    rng = random.Random(seed)
    items, nav = [], 1.0
    day = date.fromisoformat(start)
    end = date.fromisoformat(REPORT_DATE)
    while day <= end:
        nav *= 1.0 + drift + rng.uniform(-daily_vol, daily_vol)
        items.append({"date": day.isoformat(), "nav": round(nav, 6), "cumulative_nav": round(nav, 6)})
        day += timedelta(days=1)
    return {"items": items}


def _home_with_navs(navs: dict[str, dict], scores: dict[str, float] | None = None, confidence: str = "high"):
    home = TempAgentHome()
    funds = [{"code": code, "name": code, "category": "active_equity"} for code in navs]
    home.write_json("config/watchlist.json", {"funds": funds})
    home.write_json(f"db/portfolio_state/snapshots/{REPORT_DATE}.json", {
        "as_of_date": REPORT_DATE,
        "funds": [{"fund_code": code, "current_value": 100} for code in navs],
    })
    for code, payload in navs.items():
        home.write_json(f"db/fund_nav_history/{code}.json", payload)
    home.write_json("db/quant_metrics/2026-10-30.json", {
        "status": "ok",
        "funds": {code: {"quant_score": score} for code, score in (scores or {}).items()},
    })
    home.write_json("db/manager_ability/2026-10-30.json", {
        "status": "ok",
        "funds": {code: {"confidence": confidence, "n_observations": 900} for code in navs},
    })
    return home


class TestR4Weights(unittest.TestCase):
    def test_historical_weights_are_frozen_and_fail_closed(self):
        home = _home_with_navs({c: _nav_items(0.0002, 0.001, i) for i, c in enumerate(("A", "B"))})
        self.addCleanup(home.cleanup)
        before = build_decision_shadow(home.root, REPORT_DATE)["portfolio"]
        home.write_json("db/portfolio_state/current.json", {"funds": [{"fund_code": "A", "current_value": 999}]})
        self.assertEqual(build_decision_shadow(home.root, REPORT_DATE)["portfolio"], before)
        self.assertEqual(before["r8_vol_target"]["weights_basis"], "dated_snapshot")
        for bad in ({}, {"state_metadata": {"updated_at": "2026-10-30T20:30:00Z"},
                         "funds": [{"fund_code": "A", "current_value": 9}]}):
            home.write_json(f"db/portfolio_state/snapshots/{REPORT_DATE}.json", bad)
            result = build_decision_shadow(home.root, REPORT_DATE)["portfolio"]
            self.assertEqual(result["r4_allocation"]["current_pct"], {})
            self.assertEqual(result["r8_vol_target"]["status"], "degraded")
            self.assertEqual(result["r4_allocation"]["model"]["status"], "degraded")

    def test_perfectly_correlated_funds_hrp_split_evenly(self):
        series = _nav_items(0.0005, 0.001, seed=7)
        home = _home_with_navs(
            {"110011": series, "000001": series},  # 完全相同的净值序列 → 相关=1
            scores={"110011": 80.0, "000001": 50.0},
        )
        p = build_decision_shadow(home.root, REPORT_DATE)
        model = p["portfolio"]["r4_allocation"]["model"]
        self.assertEqual(model["status"], "ok")
        w = model["funds"]
        self.assertAlmostEqual(w["110011"]["hrp_weight"], 0.5, delta=0.05)
        self.assertAlmostEqual(w["000001"]["hrp_weight"], 0.5, delta=0.05)
        home.cleanup()

    def test_insufficient_history_degraded_and_funds_unaffected(self):
        navs = {"110011": _nav_items(0.0005, 0.001, seed=1, start=REPORT_DATE)}  # 单日
        home = _home_with_navs(navs, scores={"110011": 80.0})
        p = build_decision_shadow(home.root, REPORT_DATE)
        self.assertEqual(p["portfolio"]["r4_allocation"]["model"]["status"], "degraded")
        # 基金条目仍正常产出，不因模型降级而损坏。
        self.assertIn("110011", p["funds"])
        self.assertEqual(p["funds"]["110011"]["quant_v2"]["direction"], "add")
        home.cleanup()

    def test_pit_future_nav_does_not_change_result(self):
        navs = {
            "110011": _nav_items(0.0005, 0.001, seed=3),
            "000001": _nav_items(0.0002, 0.0004, seed=4),
        }
        home = _home_with_navs(navs, scores={"110011": 80.0, "000001": 50.0})
        before = build_decision_shadow(home.root, REPORT_DATE)
        # 篡改 report_date 之后的净值（未来数据）。
        future_items = navs["110011"]["items"] + [
            {"date": "2026-11-15", "nav": 9.999, "cumulative_nav": 9.999},
            {"date": "2026-11-16", "nav": 9.998, "cumulative_nav": 9.998},
        ]
        home.write_json("db/fund_nav_history/110011.json", {"items": future_items})
        after = build_decision_shadow(home.root, REPORT_DATE)
        self.assertEqual(
            json.dumps(before["portfolio"]["r4_allocation"]["model"], sort_keys=True),
            json.dumps(after["portfolio"]["r4_allocation"]["model"], sort_keys=True),
        )
        home.cleanup()


class TestR8VolTarget(unittest.TestCase):
    def test_high_vol_scale_below_one_downgrades_add_tier(self):
        # 日波动 5% → 年化波动极高 → scale 被 cap 到 0.5（<0.8）。
        navs = {
            "110011": _nav_items(0.0005, 0.05, seed=11),
            "000001": _nav_items(0.0002, 0.05, seed=12),
        }
        home = _home_with_navs(navs, scores={"110011": 85.0, "000001": 50.0})
        p = build_decision_shadow(home.root, REPORT_DATE)
        r8 = p["portfolio"]["r8_vol_target"]
        self.assertEqual(r8["status"], "ok")
        self.assertLessEqual(r8["scale"], 0.5)  # cap 下界
        # quant_score=85 + confidence=high 本应为 large；scale<0.8 降一档 → medium。
        tier = p["funds"]["110011"]["quant_v2"]["size_tier"]
        self.assertEqual(tier, "medium")
        self.assertTrue(any("r8_vol_target" in r for r in p["funds"]["110011"]["quant_v2"]["reasons"]))
        home.cleanup()

    def test_reduce_tier_unaffected_by_scale(self):
        navs = {
            "110011": _nav_items(0.0005, 0.05, seed=21),
            "000001": _nav_items(0.0002, 0.05, seed=22),
        }
        home = _home_with_navs(navs, scores={"110011": 30.0, "000001": 50.0})
        p = build_decision_shadow(home.root, REPORT_DATE)
        q = p["funds"]["110011"]["quant_v2"]
        self.assertEqual(q["direction"], "reduce")
        self.assertFalse(any("r8_vol_target" in r for r in q["reasons"]))
        home.cleanup()


if __name__ == "__main__":
    unittest.main()
