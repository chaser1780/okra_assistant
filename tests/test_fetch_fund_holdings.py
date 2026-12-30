from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

import fetch_fund_holdings as fsh  # noqa: E402

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "quant" / "holdings"


class ParseJjccTests(unittest.TestCase):
    def test_parse_fixture_extracts_two_reports(self):
        body = (FIXTURE_DIR / "110011_jjcc.html").read_text(encoding="utf-8")
        html = fsh.extract_content_html(body)
        reports = fsh.parse_jjcc_html(html)
        self.assertEqual(2, len(reports))
        q3, semi = reports[0], reports[1]
        self.assertEqual("semi", q3["report_type"])
        self.assertEqual("2024-06-30", q3["report_date"])
        self.assertEqual("2024Q2", q3["report_period"])
        self.assertEqual("q3", semi["report_type"])
        self.assertEqual("2024-09-30", semi["report_date"])
        self.assertEqual("2024Q3", semi["report_period"])
        self.assertEqual(2, len(semi["holdings"]))
        self.assertEqual("600519", semi["holdings"][0]["stock_code"])
        self.assertAlmostEqual(9.85, semi["holdings"][0]["weight_pct"])

    def test_live_response_shape_locates_weight_column_by_header(self):
        # Trimmed real eastmoney response (2026-10-31): content ends with ",arryear",
        # the Q4 table has 最新价/涨跌幅 columns before 占净值比例, the Q3 table does not.
        body = (FIXTURE_DIR / "012348_jjcc_live.html").read_text(encoding="utf-8")
        reports = fsh.parse_jjcc_html(fsh.extract_content_html(body))
        by_period = {report["report_period"]: report for report in reports}
        self.assertEqual({"2025Q3", "2025Q4"}, set(by_period))
        q4 = by_period["2025Q4"]
        self.assertEqual("q4", q4["report_type"])
        self.assertEqual("2025-12-31", q4["report_date"])
        self.assertEqual(["03690", "00981"], [item["stock_code"] for item in q4["holdings"]])
        self.assertEqual("美团-W", q4["holdings"][0]["name"])
        self.assertAlmostEqual(2.44, q4["holdings"][0]["weight_pct"])
        q3 = by_period["2025Q3"]
        self.assertEqual("q3", q3["report_type"])
        self.assertEqual("09988", q3["holdings"][0]["stock_code"])
        self.assertAlmostEqual(8.59, q3["holdings"][0]["weight_pct"])

    def test_quarter_two_heading_is_quarterly_report_not_semi_annual(self):
        html = (
            "<div class='box'><h4><label>2026年2季度股票投资明细</label></h4>"
            "<table><thead><tr><th>序号</th><th>股票代码</th><th>股票名称</th><th>相关资讯</th><th>占净值比例</th></tr></thead>"
            "<tbody><tr><td>1</td><td>NVDA</td><td>英伟达</td><td>-</td><td>8.01%</td></tr></tbody></table></div>"
        )
        reports = fsh.parse_jjcc_html(html)
        self.assertEqual(1, len(reports))
        self.assertEqual("q2", reports[0]["report_type"])
        self.assertEqual("2026Q2", reports[0]["report_period"])
        self.assertEqual("NVDA", reports[0]["holdings"][0]["stock_code"])


class StatutoryDiscloseTests(unittest.TestCase):
    def test_q1_quarter_end_plus_15_weekdays(self):
        home = TempAgentHome()
        try:
            # 2024-03-31 is a Sunday. 15 business days after -> 2024-04-19
            disclose, source, calendar_based = fsh.estimate_disclose_date("q1", "2024-03-31", home.root)
            self.assertEqual("2024-04-19", disclose)
            self.assertEqual("statutory_estimate", source)
            self.assertTrue(calendar_based)
        finally:
            home.cleanup()

    def test_q3_cross_month_deadline(self):
        home = TempAgentHome()
        try:
            # 2024-09-30 Monday; weekday-only 15 business days -> 2024-10-21
            disclose, source, _ = fsh.estimate_disclose_date("q3", "2024-09-30", home.root)
            self.assertEqual("2024-10-21", disclose)
            self.assertEqual("statutory_estimate", source)
        finally:
            home.cleanup()

    def test_semi_and_annual_deadlines(self):
        disclose, source, _ = fsh.estimate_disclose_date("semi", "2024-06-30")
        self.assertEqual("2024-08-31", disclose)
        self.assertEqual("statutory_estimate", source)
        disclose, source, _ = fsh.estimate_disclose_date("annual", "2023-12-31")
        self.assertEqual("2024-03-31", disclose)
        self.assertEqual("statutory_estimate", source)

    def test_q2_and_q4_quarterly_reports_use_15_working_days(self):
        # Weekday fallback (no agent_home): 2024-06-30 is a Sunday -> 2024-07-19;
        # 2024-12-31 is a Tuesday -> 2025-01-21.
        disclose, source, _ = fsh.estimate_disclose_date("q2", "2024-06-30")
        self.assertEqual("2024-07-19", disclose)
        self.assertEqual("statutory_estimate", source)
        disclose, _, _ = fsh.estimate_disclose_date("q4", "2024-12-31")
        self.assertEqual("2025-01-21", disclose)

    def test_calendar_unavailable_falls_back_to_weekday(self):
        # no agent_home -> Monday-Friday fallback
        disclose, source, calendar_based = fsh.estimate_disclose_date("q1", "2024-03-31")
        self.assertEqual("2024-04-19", disclose)
        self.assertFalse(calendar_based)


class PointInTimeTests(unittest.TestCase):
    def _record(self):
        return {
            "fund_code": "110011",
            "reports": [
                {"report_period": "2024Q2", "report_type": "semi", "report_date": "2024-06-30",
                 "disclose_date": "2024-08-31", "disclose_date_source": "statutory_estimate",
                 "holdings": [{"stock_code": "600519", "name": "贵州茅台", "weight_pct": 9.1, "industry": ""}]},
                {"report_period": "2024Q3", "report_type": "q3", "report_date": "2024-09-30",
                 "disclose_date": "2024-10-21", "disclose_date_source": "statutory_estimate",
                 "holdings": [{"stock_code": "300750", "name": "宁德时代", "weight_pct": 6.4, "industry": ""}]},
            ],
        }

    def test_as_of_day_before_disclose_reads_previous_report(self):
        record = self._record()
        picked = fsh.holdings_as_of(record, "2024-10-20")
        self.assertIsNotNone(picked)
        self.assertEqual("2024Q2", picked["report_period"])

    def test_as_of_on_disclose_day_reads_new_report(self):
        record = self._record()
        picked = fsh.holdings_as_of(record, "2024-10-21")
        self.assertIsNotNone(picked)
        self.assertEqual("2024Q3", picked["report_period"])

    def test_as_of_before_any_disclose_returns_none(self):
        record = self._record()
        self.assertIsNone(fsh.holdings_as_of(record, "2024-08-30"))
        self.assertIsNone(fsh.holdings_as_of(None, "2024-10-21"))


class OfflineRunTests(unittest.TestCase):
    def test_offline_writes_holdings_for_watchlist_fund(self):
        home = TempAgentHome()
        try:
            home.write_json("config/watchlist.json", {"funds": [
                {"code": "110011", "name": "易方达消费行业股票", "category": "active_equity", "benchmark": "", "risk_level": "high"}
            ]})
            code = fsh.run(home.root, "2024-10-30", offline_fixture=str(FIXTURE_DIR))
            self.assertEqual(0, code)
            payload = json.loads((home.root / "db" / "fund_holdings" / "110011.json").read_text(encoding="utf-8"))
            self.assertEqual("quant.v1", payload["schema_version"])
            self.assertEqual("ok", payload["status"])
            periods = {r["report_period"] for r in payload["reports"]}
            self.assertEqual({"2024Q2", "2024Q3"}, periods)
            for report in payload["reports"]:
                self.assertTrue(report["disclose_date"])
                self.assertEqual("statutory_estimate", report["disclose_date_source"])
        finally:
            home.cleanup()

    def test_loader_failure_exit_zero_and_strict(self):
        home = TempAgentHome()
        try:
            home.write_json("config/watchlist.json", {"funds": [
                {"code": "110011", "name": "易方达消费行业股票", "category": "active_equity", "benchmark": "", "risk_level": "high"}
            ]})

            def boom(_fund):
                raise RuntimeError("network down")

            self.assertEqual(0, fsh.run(home.root, "2024-10-30", loader=boom))
            payload = json.loads((home.root / "db" / "fund_holdings" / "110011.json").read_text(encoding="utf-8"))
            self.assertEqual("unavailable", payload["status"])
            self.assertEqual(2, fsh.run(home.root, "2024-10-30", loader=boom, strict=True))
        finally:
            home.cleanup()


if __name__ == "__main__":
    unittest.main()
