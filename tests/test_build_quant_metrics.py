"""R1 build_quant_metrics CLI 测试（WP-C）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

REPORT_DATE = "2026-10-30"


def _nav_series(start: str, end: str, step_days: int = 1, drift: float = 0.001) -> list[dict]:
    from datetime import date, timedelta

    items = []
    d = date.fromisoformat(start)
    end_d = date.fromisoformat(end)
    nav = 1.0
    i = 0
    while d <= end_d:
        nav *= 1.0 + (drift if i % 7 else drift * 2)
        items.append({"date": d.isoformat(), "nav": round(nav, 4), "cumulative_nav": round(nav, 4)})
        d += timedelta(days=step_days)
        i += 1
    return items


class TestBuildQuantMetrics(unittest.TestCase):
    def _setup_home(self) -> TempAgentHome:
        home = TempAgentHome()
        home.write_json(
            "config/watchlist.json",
            {
                "funds": [
                    {"code": "110011", "name": "易方达", "category": "active_equity"},
                    {"code": "000001", "name": "华夏", "category": "active_equity"},
                ]
            },
        )
        home.write_json(
            "config/benchmark_mappings.json",
            {
                "fund_benchmarks": {
                    "110011": {"benchmark_key": "csi300", "benchmark_name": "沪深300", "benchmark_type": "index"},
                    "000001": {"benchmark_key": "csi300", "benchmark_name": "沪深300", "benchmark_type": "index"},
                }
            },
        )
        for code in ("110011", "000001"):
            home.write_json(f"db/fund_nav_history/{code}.json", {"items": _nav_series("2025-01-01", "2026-10-30")})
        home.write_json("db/benchmark_history/csi300.json", {"items": _nav_series("2025-01-01", "2026-10-30", drift=0.0008)})
        return home

    def test_runs_and_writes_artifact(self):
        home = self._setup_home()
        result = home.run_script("build_quant_metrics.py", "--date", REPORT_DATE)
        self.assertEqual(result.returncode, 0, result.stderr)
        import json as _json

        artifact = _json.loads((home.root / "db" / "quant_metrics" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "ok")
        self.assertIn("110011", artifact["funds"])
        for entry in artifact["funds"].values():
            score = entry.get("quant_score")
            if score is not None:
                self.assertGreaterEqual(score, 0.0)
                self.assertLessEqual(score, 100.0)
        home.cleanup()

    def test_point_in_time_ignores_future_nav(self):
        home = self._setup_home()
        # 往净值里追加未来日期，必须被 PIT 过滤。
        import json as _json

        path = home.root / "db" / "fund_nav_history" / "110011.json"
        payload = _json.loads(path.read_text(encoding="utf-8"))
        expected_pit_points = len(payload["items"])
        future_nav = payload["items"][-1]["nav"] * 2.0  # 翻倍伪造一个暴涨未来点
        payload["items"].append({"date": "2026-11-15", "nav": round(future_nav, 4)})
        path.write_text(_json.dumps(payload), encoding="utf-8")
        home.run_script("build_quant_metrics.py", "--date", REPORT_DATE)
        artifact = _json.loads((home.root / "db" / "quant_metrics" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        profile = artifact["funds"]["110011"]["risk_profile"]
        self.assertEqual(profile["n_nav"], expected_pit_points)  # 未来点没被纳入
        home.cleanup()

    def test_empty_watchlist_is_degraded(self):
        home = TempAgentHome()
        home.run_script("build_quant_metrics.py", "--date", REPORT_DATE)
        import json as _json

        artifact = _json.loads((home.root / "db" / "quant_metrics" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "degraded")
        self.assertFalse(artifact["funds"])
        home.cleanup()


if __name__ == "__main__":
    unittest.main()
