from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_fund_quotes import build_real_quote, compute_return  # noqa: E402
from helpers import TempAgentHome  # noqa: E402
import score_funds  # noqa: E402


class QuoteReturnTests(unittest.TestCase):
    def test_missing_nav_is_unavailable(self):
        self.assertIsNone(compute_return(None, 1.2))
        self.assertIsNone(compute_return(1.2, None))

    def test_zero_nav_is_unavailable(self):
        self.assertIsNone(compute_return(0.0, 1.2))
        self.assertIsNone(compute_return(1.2, 0.0))

    def test_valid_nav_returns_percent(self):
        self.assertEqual(10.0, compute_return(1.1, 1.0))

    def test_quote_fields_remain_unavailable_when_nav_and_source_returns_are_missing(self):
        rows = [
            {"FSRQ": "2026-01-02", "DWJZ": "--", "LJJZ": "--", "JZZZL": "--"},
            {"FSRQ": "2026-01-01", "DWJZ": "1.0", "LJJZ": "1.0", "JZZZL": "0.00"},
        ]
        with patch("fetch_fund_quotes.fetch_nav_history", return_value=rows):
            quote = build_real_quote(
                session=None,
                fund={"code": "F1", "name": "基金一"},
                settings={"providers": {"quotes": {"timeout_seconds": 1, "history_page_size": 10}}},
                report_date="2026-01-02",
            )

        self.assertIsNone(quote["nav"])
        self.assertIsNone(quote["day_change_pct"])
        self.assertIsNone(quote["week_change_pct"])
        self.assertIsNone(quote["month_change_pct"])
        self.assertFalse(quote["day_change_pct_available"])
        self.assertFalse(quote["week_change_pct_available"])
        self.assertFalse(quote["month_change_pct_available"])

    def test_score_does_not_create_a_return_or_tactical_action_without_market_or_news_evidence(self):
        agent = TempAgentHome()
        try:
            agent.write_json("config/watchlist.json", {"funds": [{"code": "F1", "name": "基金一", "category": "index", "risk_level": "medium"}]})
            agent.write_json("raw/quotes/2026-01-02.json", {"funds": [{"code": "F1", "name": "基金一", "day_change_pct": None, "month_change_pct": None}]})
            agent.write_json("raw/news/2026-01-02.json", {"items": []})
            with patch("sys.argv", ["score_funds.py", "--agent-home", str(agent.root), "--date", "2026-01-02"]):
                score_funds.main()

            score = agent.root.joinpath("db/daily_scores/2026-01-02.json")
            fund_score = json.loads(score.read_text(encoding="utf-8"))["funds"][0]
            self.assertIsNone(fund_score["score"])
            self.assertEqual("unavailable", fund_score["score_status"])
            self.assertIsNone(fund_score["action"])
            self.assertFalse(fund_score["decision_eligible"])
        finally:
            agent.cleanup()


if __name__ == "__main__":
    unittest.main()
