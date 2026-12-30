from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from provider_adapters import attach_provider_metadata, build_provider_payload, build_provider_result, resolve_provider_config, stale_fallback_from_recent_snapshot, stale_fallback_payload, summarize_provider_attempts

from helpers import TempAgentHome


class ProviderAdaptersTests(unittest.TestCase):
    def test_resolve_provider_config(self):
        settings = {
            "providers": {
                "quotes": {"name": "eastmoney_nav_api", "timeout_seconds": 15},
            }
        }
        config = resolve_provider_config(settings, "quotes", None)
        self.assertEqual(config.name, "eastmoney_nav_api")
        self.assertEqual(config.timeout_seconds, 15)

    def test_build_provider_payload(self):
        payload = build_provider_payload("2026-03-11", "demo_provider", "items", [{"a": 1}], enabled=True)
        self.assertEqual(payload["report_date"], "2026-03-11")
        self.assertEqual(payload["provider"], "demo_provider")
        self.assertEqual(payload["items"][0]["a"], 1)
        self.assertTrue(payload["enabled"])

    def test_build_provider_result_adds_unified_metadata(self):
        payload = build_provider_result(build_provider_payload("2026-03-11", "demo_provider", "items", [{"a": 1}]), provider_name="demo_provider")
        metadata = payload["provider_metadata"]
        self.assertEqual(metadata["provider_name"], "demo_provider")
        self.assertEqual(metadata["freshness_status"], "fresh")
        self.assertEqual(metadata["confidence"], "high")
        self.assertEqual(metadata["normalized_schema_version"], 1)

    def test_attach_provider_metadata_marks_fallback(self):
        payload = attach_provider_metadata(
            {"report_date": "2026-03-11", "provider": "stale_snapshot", "fallback_reason": "network"},
            selected_provider="stale_snapshot",
            provider_chain=["eastmoney", "stale_snapshot"],
            provider_attempts=[],
            fallback_kind="stale_snapshot",
        )
        summary = summarize_provider_attempts(payload)
        self.assertEqual(summary["freshness_status"], "fallback")
        self.assertEqual(summary["confidence"], "medium")

    def test_stale_fallback_payload_marks_items(self):
        payload = stale_fallback_payload(
            {"report_date": "2026-03-11", "proxies": [{"symbol": "x", "stale": False}]},
            "proxy_fallback",
            "proxies",
            "network error",
        )
        self.assertEqual(payload["provider"], "proxy_fallback")
        self.assertTrue(payload["proxies"][0]["stale"])
        self.assertEqual(payload["proxies"][0]["fallback_reason"], "network error")

    def test_stale_fallback_from_recent_snapshot_uses_previous_date(self):
        agent = TempAgentHome()
        try:
            target_path = agent.root / "raw" / "quotes" / "2026-03-11.json"
            agent.write_json(
                "raw/quotes/2026-03-10.json",
                {
                    "report_date": "2026-03-10",
                    "provider": "eastmoney_nav_api",
                    "funds": [{"code": "F1", "stale": False}],
                },
            )
            payload = stale_fallback_from_recent_snapshot(target_path, "2026-03-11", "stale_snapshot", "funds", "network error")
            self.assertIsNotNone(payload)
            self.assertEqual(payload["report_date"], "2026-03-11")
            self.assertEqual(payload["source_report_date"], "2026-03-10")
            self.assertEqual(payload["fallback_source_date"], "2026-03-10")
            self.assertTrue(payload["funds"][0]["stale"])
        finally:
            agent.cleanup()

    def test_stale_fallback_does_not_reuse_target_or_fallback_payload(self):
        agent = TempAgentHome()
        try:
            target_path = agent.root / "db" / "estimated_nav" / "2026-03-11.json"
            agent.write_json(
                "db/estimated_nav/2026-03-11.json",
                {"report_date": "2026-03-11", "provider": "fundgz_1234567", "items": [{"estimate_date": "2026-03-11"}]},
            )
            agent.write_json(
                "db/estimated_nav/2026-03-10.json",
                {
                    "report_date": "2026-03-10",
                    "provider": "stale_snapshot",
                    "fallback_reason": "network",
                    "items": [{"estimate_date": "2026-03-01", "stale": True}],
                },
            )

            payload = stale_fallback_from_recent_snapshot(
                target_path,
                "2026-03-11",
                "stale_snapshot",
                "items",
                "network",
                max_business_day_gap=1,
            )

            self.assertIsNone(payload)
        finally:
            agent.cleanup()

    def test_stale_fallback_enforces_item_age(self):
        agent = TempAgentHome()
        try:
            target_path = agent.root / "db" / "estimated_nav" / "2026-03-11.json"
            agent.write_json(
                "db/estimated_nav/2026-03-10.json",
                {
                    "report_date": "2026-03-10",
                    "provider": "fundgz_1234567",
                    "items": [{"estimate_date": "2026-03-02", "stale": False}],
                },
            )

            payload = stale_fallback_from_recent_snapshot(
                target_path,
                "2026-03-11",
                "stale_snapshot",
                "items",
                "network",
                max_business_day_gap=1,
            )

            self.assertIsNone(payload)
        finally:
            agent.cleanup()

    def test_stale_fallback_rejects_snapshot_when_calendar_is_unavailable(self):
        agent = TempAgentHome()
        try:
            target_path = agent.root / "db" / "estimated_nav" / "2026-03-11.json"
            agent.write_json(
                "db/estimated_nav/2026-03-10.json",
                {
                    "report_date": "2026-03-10",
                    "provider": "fundgz_1234567",
                    "items": [{"estimate_date": "2026-03-10", "stale": False}],
                },
            )
            calendar = {
                "source": "test-fixture",
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "coverage_start": "2026-01-01",
                "coverage_end": "2026-12-31",
                "holidays": [],
                "makeup_trading_days": [],
            }
            for case, override in (
                ("unconfigured", {"source": "unconfigured"}),
                ("expired", {"checked_at": "2000-01-01T00:00:00+00:00"}),
                ("out_of_coverage", {"coverage_end": "2026-03-09"}),
            ):
                with self.subTest(calendar=case):
                    agent.write_json("config/trading_calendar.json", {**calendar, **override})
                    payload = stale_fallback_from_recent_snapshot(
                        target_path,
                        "2026-03-11",
                        "stale_snapshot",
                        "items",
                        "network",
                        max_business_day_gap=1,
                        agent_home=agent.root,
                    )
                    self.assertIsNone(payload)
        finally:
            agent.cleanup()

    def test_stale_fallback_uses_verified_calendar_to_check_age(self):
        agent = TempAgentHome()
        try:
            target_path = agent.root / "db" / "estimated_nav" / "2026-03-11.json"
            agent.write_json(
                "config/trading_calendar.json",
                {
                    "source": "test-fixture",
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                    "coverage_start": "2026-01-01",
                    "coverage_end": "2026-12-31",
                    "holidays": ["2026-03-10"],
                    "makeup_trading_days": [],
                },
            )
            agent.write_json(
                "db/estimated_nav/2026-03-09.json",
                {
                    "report_date": "2026-03-09",
                    "provider": "fundgz_1234567",
                    "items": [{"estimate_date": "2026-03-09", "stale": False}],
                },
            )
            payload = stale_fallback_from_recent_snapshot(
                target_path,
                "2026-03-11",
                "stale_snapshot",
                "items",
                "network",
                max_business_day_gap=1,
                agent_home=agent.root,
            )
            self.assertIsNotNone(payload)
            self.assertEqual(payload["fallback_source_date"], "2026-03-09")
            self.assertTrue(payload["items"][0]["stale"])
        finally:
            agent.cleanup()


if __name__ == "__main__":
    unittest.main()
