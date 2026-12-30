"""R7 build_holdings_pit CLI 测试（WP-C）：严格 PIT（disclose_date<=report_date）。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

REPORT_DATE = "2026-10-30"


def _holding(stock: str, weight: float) -> dict:
    return {"stock_code": stock, "name": f"股票{stock}", "weight_pct": weight, "industry": "制造业"}


class TestBuildHoldingsPit(unittest.TestCase):
    def _home(self, record: dict) -> TempAgentHome:
        home = TempAgentHome()
        home.write_json("config/watchlist.json", {"funds": [{"code": "110011", "name": "易方达", "category": "active_equity"}]})
        home.write_json("db/fund_holdings/110011.json", record)
        return home

    def test_prefers_disclosed_report_only(self):
        record = {
            "status": "ok",
            "reports": [
                {
                    "report_period": "2026Q2",
                    "report_type": "q2",
                    "report_date": "2026-06-30",
                    "disclose_date": "2026-08-31",
                    "disclose_date_source": "statutory_estimate",
                    "holdings": [_holding("600000", 10.0), _holding("600001", 8.0), _holding("600002", 6.0)],
                },
                {
                    "report_period": "2026Q3",
                    "report_type": "q3",
                    "report_date": "2026-09-30",
                    "disclose_date": "2026-11-15",  # 披露日晚于 report_date：绝不可见
                    "disclose_date_source": "statutory_estimate",
                    "holdings": [_holding("999999", 90.0)],
                },
            ],
        }
        home = self._home(record)
        home.run_script("build_holdings_pit.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "holdings_pit" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "ok")
        entry = artifact["funds"]["110011"]
        self.assertEqual(entry["report_period"], "2026Q2")
        self.assertEqual(entry["stock_count"], 3)
        self.assertNotEqual(entry["top10_weight"], 90.0)  # 未来 Q3 报告未泄漏
        home.cleanup()

    def test_no_disclosed_report_degrades(self):
        record = {
            "status": "ok",
            "reports": [
                {
                    "report_period": "2026Q3",
                    "report_type": "q3",
                    "report_date": "2026-09-30",
                    "disclose_date": "2026-11-15",
                    "disclose_date_source": "statutory_estimate",
                    "holdings": [_holding("999999", 90.0)],
                }
            ],
        }
        home = self._home(record)
        home.run_script("build_holdings_pit.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "holdings_pit" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "degraded")
        home.cleanup()

    def test_missing_holdings_record_degrades(self):
        home = TempAgentHome()
        home.write_json("config/watchlist.json", {"funds": [{"code": "110011", "name": "易方达", "category": "active_equity"}]})
        home.run_script("build_holdings_pit.py", "--date", REPORT_DATE)
        artifact = json.loads((home.root / "db" / "holdings_pit" / f"{REPORT_DATE}.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["status"], "degraded")
        home.cleanup()


if __name__ == "__main__":
    unittest.main()
