from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import quant_runtime  # noqa: E402
from quant_runtime import (  # noqa: E402
    QuantUnavailableError,
    quant_available,
    require_quant,
    unavailable_payload,
)


class QuantRuntimeTests(unittest.TestCase):
    def tearDown(self):
        quant_runtime._CACHE.clear()

    def test_available_by_default(self):
        self.assertTrue(quant_available())

    def test_disabled_via_env_forces_unavailable(self):
        with patch.dict(os.environ, {"OKRA_QUANT_DISABLE": "1"}):
            quant_runtime._CACHE.clear()
            self.assertFalse(quant_available())
            with self.assertRaises(QuantUnavailableError):
                require_quant()

    def test_modules_still_import_when_disabled(self):
        # 模块顶层不 import numpy：禁用时仍可 import（只是函数调用会抛）
        for mod in ("quant_metrics", "quant_stats", "portfolio_models",
                    "style_analysis", "manager_ability", "overfit_guard"):
            __import__(mod)

    def test_unavailable_payload_shape(self):
        p = unavailable_payload("quant_metrics", "2026-10-30", "numpy/scipy 未安装")
        self.assertEqual(p["schema_version"], "quant.v1")
        self.assertEqual(p["kind"], "quant_metrics")
        self.assertEqual(p["status"], "unavailable")
        self.assertEqual(p["reason"], "numpy/scipy 未安装")
        self.assertIn("generated_at", p)


if __name__ == "__main__":
    unittest.main()
