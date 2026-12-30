from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import TempAgentHome  # noqa: E402

import fetch_style_indices as fsi  # noqa: E402

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "quant" / "style_indices"


class ParseKlinesTests(unittest.TestCase):
    def test_parse_fixture_returns_date_close_rows(self):
        raw = json.loads((FIXTURE_DIR / "csi300.json").read_text(encoding="utf-8"))
        items = fsi.parse_klines(raw)
        self.assertEqual(5, len(items))
        self.assertEqual("2024-01-02", items[0]["date"])
        self.assertAlmostEqual(100.0, items[0]["close"])
        self.assertAlmostEqual(104.0, items[-1]["close"])

    def test_parse_rejects_malformed_payload(self):
        with self.assertRaises(ValueError):
            fsi.parse_klines({"data": {"klines": []}})
        with self.assertRaises(ValueError):
            fsi.parse_klines({})

    def test_merge_items_dedupes_and_sorts(self):
        old = [{"date": "2024-01-02", "close": 100.0}, {"date": "2024-01-03", "close": 101.0}]
        new = [{"date": "2024-01-03", "close": 101.5}, {"date": "2024-01-04", "close": 102.0}]
        merged = fsi.merge_items(old, new)
        self.assertEqual(["2024-01-02", "2024-01-03", "2024-01-04"], [row["date"] for row in merged])
        self.assertAlmostEqual(101.5, merged[1]["close"])


class OfflineRunTests(unittest.TestCase):
    def test_offline_fixture_writes_ok_products(self):
        home = TempAgentHome()
        try:
            code = fsi.run(home.root, "2024-01-08", offline_fixture=str(FIXTURE_DIR))
            self.assertEqual(0, code)
            payload = json.loads((home.root / "db" / "style_index_history" / "csi300.json").read_text(encoding="utf-8"))
            self.assertEqual("quant.v1", payload["schema_version"])
            self.assertEqual("style_index_history", payload["kind"])
            self.assertEqual("ok", payload["status"])
            self.assertEqual("csi300", payload["key"])
            self.assertGreaterEqual(len(payload["items"]), 5)
            # all default indices produced a file
            for index in fsi.DEFAULT_INDICES:
                path = home.root / "db" / "style_index_history" / f"{index['key']}.json"
                self.assertTrue(path.exists(), f"missing {index['key']}")
        finally:
            home.cleanup()

    def test_loader_failure_degrades_exit_zero(self):
        home = TempAgentHome()
        try:
            def boom(_index):
                raise RuntimeError("network down")

            code = fsi.run(home.root, "2024-01-08", loader=boom)
            self.assertEqual(0, code)
            payload = json.loads((home.root / "db" / "style_index_history" / "csi300.json").read_text(encoding="utf-8"))
            self.assertEqual("unavailable", payload["status"])
            self.assertEqual([], payload["items"])
            self.assertIn("network down", payload["warnings"][0])
        finally:
            home.cleanup()

    def test_loader_failure_strict_returns_nonzero(self):
        home = TempAgentHome()
        try:
            def boom(_index):
                raise RuntimeError("network down")

            code = fsi.run(home.root, "2024-01-08", loader=boom, strict=True)
            self.assertEqual(2, code)
        finally:
            home.cleanup()

    def test_degraded_keeps_previous_cache(self):
        home = TempAgentHome()
        try:
            # first run: ok via offline fixture
            self.assertEqual(0, fsi.run(home.root, "2024-01-08", offline_fixture=str(FIXTURE_DIR)))

            def boom(_index):
                raise RuntimeError("second run down")

            code = fsi.run(home.root, "2024-01-09", loader=boom)
            self.assertEqual(0, code)
            payload = json.loads((home.root / "db" / "style_index_history" / "csi300.json").read_text(encoding="utf-8"))
            self.assertEqual("degraded", payload["status"])
            self.assertGreater(len(payload["items"]), 0)
        finally:
            home.cleanup()


if __name__ == "__main__":
    unittest.main()
