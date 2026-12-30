"""隔离测试（WP-C 验收）：正式链路模块在 numpy/scipy 被屏蔽时仍可 import 并运行。"""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

BLOCK_NUMPY_CODE = """
import sys
sys.path.insert(0, r'{scripts}')
sys.modules['numpy'] = None
sys.modules['scipy'] = None
sys.modules['scipy.optimize'] = None
sys.modules['scipy.stats'] = None
import promoted_advice_guardrails
import build_layered_retrieval_pack
import action_debate_graph
import run_daily_pipeline
import today_orchestrator
print('IMPORT_OK')
""".format(scripts=str(SCRIPTS).replace("\\", "/"))


class TestOfficialChainIsolation(unittest.TestCase):
    def test_imports_with_numpy_blocked(self):
        completed = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", BLOCK_NUMPY_CODE],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr[-2000:])
        self.assertIn("IMPORT_OK", completed.stdout)

    def test_disable_env_modes_are_legacy(self):
        import os
        import sys as _sys

        _sys.path.insert(0, str(SCRIPTS))
        from quant_decision_rules import load_decision_mode

        old = os.environ.get("OKRA_QUANT_DISABLE")
        os.environ["OKRA_QUANT_DISABLE"] = "1"
        try:
            self.assertEqual(load_decision_mode(Path(__file__).resolve().parents[1]), "legacy")
        finally:
            if old is None:
                os.environ.pop("OKRA_QUANT_DISABLE", None)
            else:
                os.environ["OKRA_QUANT_DISABLE"] = old


if __name__ == "__main__":
    unittest.main()
