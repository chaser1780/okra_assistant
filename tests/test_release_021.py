import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

from build_signal_stats import walk_forward, build_report
from build_decision_shadow import build_decision_shadow
from fund_returns import wealth_series, interval_return
from helpers import TempAgentHome
from quant_metrics import peer_percentile
from stage_runner import run_stage


class ReleaseTests(unittest.TestCase):
    def test_reinvestment_and_cutoff(self):
        rows = [{"date": "2026-01-01", "nav": 1, "cumulative_nav": 1},
                {"date": "2026-01-02", "nav": .8, "cumulative_nav": 1},
                {"date": "2026-01-03", "nav": .88, "cumulative_nav": 1.08},
                {"date": "2026-01-04", "nav": 100}]
        self.assertEqual(interval_return(rows, "2026-01-01", "2026-01-02"), 0)
        self.assertEqual(interval_return(rows, "2026-01-01", "2026-01-03"), 10)
        self.assertEqual(wealth_series(rows, "2026-01-03")[1]["distribution_periods"], 1)
        rows[1]["nav"] = None
        self.assertIsNone(interval_return(rows, "2026-01-01", "2026-01-03"))

    def test_tied_ranks(self):
        self.assertEqual(peer_percentile({"X": 1, "Y": 1}), {"X": .5, "Y": .5})

    def test_walk_forward_never_trains_on_same_day(self):
        rows = [dict(base_date="01", evaluation_date="02", hit=True),
                dict(base_date="02", evaluation_date="03", hit=False),
                dict(base_date="03", evaluation_date="04", hit=False)]
        result = walk_forward(rows, 1, 5)
        self.assertEqual(result["n"], 1)
        self.assertAlmostEqual(result["brier"], 1)

    def test_real_shadow_format_and_no_benchmark(self):
        home = TempAgentHome()
        self.addCleanup(home.cleanup)
        day = "2026-01-05"
        home.write_json("config/watchlist.json", {"funds": [{"code": "101"}]})
        home.write_text("config/quant.toml", "[evaluation]\nmin_samples=1\n")
        home.write_json(f"db/quant_metrics/{day}.json", {"status": "ok", "funds": {"101": {"quant_score": 85}}})
        shadow = build_decision_shadow(home.root, day)
        home.write_json(f"db/decision_shadow/{day}.json", shadow)
        event = dict(base_date=day, evaluation_date="2026-01-06", fund_code="101",
                     action_verb="add", scoring_status="scored", actual_return_pct=2.0)
        home.write_json(f"db/outcome_events/{day}__T+1.json", {"events": [event]})
        report = build_report(home.root, "2026-01-06")
        group = next(g for g in report["bright_line"]["groups"] if g["rule_set"] == "quant_v2")
        self.assertEqual(group["n_excess"], 0)
        self.assertIsNone(group["bootstrap_ci_excess"])
        event["official_nav_end"] = {"evaluation_date_used": "2026-01-07"}
        home.write_json(f"db/outcome_events/{day}__T+1.json", {"events": [event]})
        self.assertFalse(build_report(home.root, "2026-01-06")["bright_line"]["groups"])

    def test_stage_calls(self):
        with TemporaryDirectory() as tmp:
            for code, expected in (("print('ok')", 0), ("raise SystemExit(3)", 3),
                                   ("import time; time.sleep(30)", 124)):
                result = run_stage([sys.executable, "-c", code], tmp, "probe", run_id="check", timeout=2)
                self.assertEqual(result.returncode, expected)
                if expected == 124:
                    self.assertIn("timed out", result.stderr)
            self.assertEqual(len(list((Path(tmp) / "logs/pipeline/check").glob("*.log"))), 6)

    def test_desktop_auto_updates(self):
        self.assertIn("-AutoRebuildWhenChanged", (ROOT / "app/okra_helper.vbs").read_text())
        self.assertIn("src-tauri\\Cargo.lock", (ROOT / "run_desktop_app.ps1").read_text(encoding="utf-8"))
