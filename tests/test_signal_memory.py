from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
TESTS_DIR = PROJECT_ROOT / "tests"
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(TESTS_DIR))

from helpers import TempAgentHome  # noqa: E402
from signal_memory import (  # noqa: E402
    signal_memory_db_path,
    signal_priors_for,
    sync_rows,
)
from sync_signal_memory import run_sync  # noqa: E402


BASE_DATE = "2026-01-05"
REPORT_DATE = "2026-01-31"


def _outcome_event(code: str, verb: str, excess: float, eval_date: str) -> dict:
    return {
        "outcome_id": f"outcome:{BASE_DATE}:T+5:{code}:{verb}",
        "base_date": BASE_DATE,
        "evaluation_date": eval_date,
        "horizon": "T+5",
        "fund_code": code,
        "action_verb": verb,
        "scoring_status": "scored",
        "excess_return_pct": excess,
        "actual_return_pct": excess,
    }


def _ticket(code: str, verb: str) -> dict:
    return {
        "ticket_id": f"ticket:{BASE_DATE}:{code}:{verb}:001",
        "fund_code": code,
        "category": "equity",
        "action_verb": verb,
        "confidence": 0.8,
    }


class SignalMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = TempAgentHome()
        # tickets + outcome events: F1/F2/F3 add (bullish), F4 reduce (bearish)
        self.agent.write_json(f"db/action_tickets/{BASE_DATE}.json", {"report_date": BASE_DATE, "tickets": [
            _ticket("F1", "add"), _ticket("F2", "add"), _ticket("F3", "add"), _ticket("F4", "reduce"),
        ]})
        self.agent.write_json(f"db/outcome_events/{BASE_DATE}__T+5.json", {"events": [
            _outcome_event("F1", "add", 1.0, "2026-01-12"),
            _outcome_event("F2", "add", -2.0, "2026-01-12"),
            _outcome_event("F3", "add", 3.0, "2026-01-12"),
            _outcome_event("F4", "reduce", -1.0, "2026-01-12"),
        ]})

    def tearDown(self) -> None:
        self.agent.cleanup()

    def test_sync_is_idempotent(self) -> None:
        result1 = run_sync(self.agent.root, report_date=REPORT_DATE)
        result2 = run_sync(self.agent.root, report_date=REPORT_DATE)
        self.assertEqual(result1["candidate_rows"], 4)
        self.assertEqual(result2["upserted_rows"], result1["upserted_rows"])
        self.assertEqual(result2["by_rule_set"].get("llm_layer"), 4)
        self.assertTrue(signal_memory_db_path(self.agent.root).exists())

    def test_priors_time_filter_and_hand_values(self) -> None:
        run_sync(self.agent.root, report_date=REPORT_DATE)
        # as_of = 2026-01-12：T+5 全部结算（4 行；F4 为 bearish，过滤 direction 后为 3 行）
        priors = signal_priors_for(self.agent.root, "F1", "equity", "bullish", "2026-01-12")
        self.assertIsNotNone(priors)
        self.assertEqual(priors["n"], 3)
        # F1/F2/F3 hits: excess 1.0 / -2.0 / 3.0 -> bullish hit = excess>0 -> 2/3
        self.assertAlmostEqual(priors["hit_rate"], 2.0 / 3.0, places=6)
        self.assertAlmostEqual(priors["avg_excess_pct"], (1.0 - 2.0 + 3.0) / 3.0, places=6)
        self.assertTrue(priors["insufficient"])  # n=3 < 20

        # as_of 早于结算日：全部排除
        priors_early = signal_priors_for(self.agent.root, "F1", "equity", "bullish", "2026-01-11")
        self.assertEqual(priors_early["n"], 0)
        self.assertIsNone(priors_early["hit_rate"])

    def test_missing_db_returns_none_and_creates_nothing(self) -> None:
        other = self.agent.root / "fresh"
        (other / "db").mkdir(parents=True, exist_ok=True)
        self.assertIsNone(signal_priors_for(other, "F1", "equity", "bullish", REPORT_DATE))
        self.assertFalse(signal_memory_db_path(other).exists())

    def test_pk_prevents_duplicate_rows(self) -> None:
        rows = [
            {
                "rule_set": "llm_layer", "fund_code": "X1", "category": "equity", "direction": "bullish",
                "confidence_tier": "high", "size_tier": "medium", "horizon": "T+5",
                "base_date": BASE_DATE, "evaluation_date": "2026-01-12",
                "excess_return_pct": 1.5, "hit": True, "source_ref": "ticket:dup",
            }
        ]
        conn_path = self.agent.root
        sync_rows(conn_path, rows)
        sync_rows(conn_path, rows)  # 重复同步
        import sqlite3
        conn = sqlite3.connect(f"file:{signal_memory_db_path(conn_path)}?mode=ro", uri=True)
        count = conn.execute("SELECT COUNT(*) FROM signal_outcomes WHERE source_ref='ticket:dup'").fetchone()[0]
        conn.close()
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
