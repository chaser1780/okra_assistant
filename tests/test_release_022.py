"""Regression scenarios for the desktop risk and observation boundary."""
import json
import os
import tomllib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / part) for part in ("scripts", "app", "tests")]

from helpers import TempAgentHome
from action_debate_graph import call_debate_llm_node
from build_decision_shadow import quant_side
from common import load_json, load_strategy
from decision_settlement import publish_comparison, settle_due
from performance_metrics import calculate_portfolio_performance
from portfolio_optimizer import _concentration_reasons, _combo_metrics
from promoted_advice_guardrails import build_validated_payload
from quant_decision_rules import DEFAULT_QUANT_CFG
from research_policy import eligible_records, memory_batch_reason
from review_advice import evaluation_return_pct, official_period_return
from signal_samples import build_samples
from trade_constraints import build_trade_constraints

DAY = "2026-03-10"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.home = TempAgentHome()
        self.addCleanup(self.home.cleanup)
        self.root = self.home.root

    def validate(self, action, **overrides):
        funds = [dict(fund_code=f"F{i}", fund_name="Demo", current_value=value, allow_trade=True,
                      role="tactical", style_group=f"theme{i}", management_company=f"manager{i}")
                 for i, value in enumerate([1500, 1500, 1400, 1400, 1200, 1100, 1000, 900])]
        funds[0].update(overrides)
        model = dict(fund_code="F0", action=action, size_tier="medium", evidence_quality="high",
                     confidence=0.95, priority=1, evidence=["ok"])
        return build_validated_payload(self.root, DAY, portfolio={"portfolio_name": "test", "funds": funds},
            strategy=load_strategy(self.root), advice={"schema_version": "simulation_v2", "fund_decisions": [model]},
            llm_raw={"is_mock": False}, committee_bundle={"execution_eligible": True},
            previous_actions={}, basis={"funds": {f["fund_code"]: f["current_value"] for f in funds}})

    def test_release_version_matches_all_packaging_inputs(self):
        def toml(name):
            return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))
        version = toml("project.toml")["project"]["version"]
        self.assertEqual(toml("pyproject.toml")["project"]["version"], version)
        self.assertEqual(toml("frontend/src-tauri/Cargo.toml")["package"]["version"], version)
        for manifest, package in (("uv.lock","okra-assistant"), ("frontend/src-tauri/Cargo.lock","okra-workbench")):
            self.assertEqual([p["version"] for p in toml(manifest)["package"] if p["name"] == package], [version])
        for name in ("frontend/package.json","frontend/package-lock.json","frontend/src-tauri/tauri.conf.json"):
            self.assertEqual(load_json(ROOT / name)["version"],version)

    def test_live_quant_evidence_requires_matching_run(self):
        from quant_decision_rules import read_quant_evidence
        path = self.home.write_json("db/quant_metrics/test.json", {"status":"ok", "report_date":DAY, "run_id":"a"})
        with patch.dict(os.environ, {"OKRA_ANALYSIS_RUN_ID":"b"}):
            self.assertFalse(read_quant_evidence(path, DAY))
        with patch.dict(os.environ, {"OKRA_ANALYSIS_RUN_ID":"a"}):
            self.assertTrue(read_quant_evidence(path, DAY))
            self.assertFalse(read_quant_evidence(path, "2026-03-11"))

    def test_same_day_is_one_observation_date_for_live_inference(self):
        from build_signal_stats import group_stats
        row = dict(base_date=DAY, evaluation_date="2026-03-11", hit=True, prob=None,
                   excess_return_pct=-3.0, source_ref="validated:test")
        grouped = group_stats({"direction":"bearish"}, [row] * 30, {"min_samples":20,"n_bins":5}, [])
        self.assertEqual((grouped["n"], grouped["n_dates"], grouped["status"]), (30,1,"insufficient"))
        self.assertEqual(grouped["avg_excess_pct"],3.0)
        self.assertIsNone(grouped["bootstrap_ci_excess"])

    def test_zero_and_partial_sellable(self):
        self.assertEqual(self.validate("reduce", locked_amount=1500)["tactical_actions"], [])
        self.assertEqual(self.validate("reduce", locked_amount=1400)["tactical_actions"][0]["validated_amount"], 100)

    def test_permissions_and_product_status(self):
        for action in ("add", "reduce", "switch_out"):
            self.assertFalse(self.validate(action, allow_trade=False)["tactical_actions"])
        self.assertFalse(self.validate("reduce", redeem_status="暂停赎回")["tactical_actions"])

    def test_top3_first_crossing(self):
        result = self.validate("add")
        self.assertFalse(result["tactical_actions"])
        self.assertIn("top3_fund_limit", result["optimization_summary"]["rejection_reason_counts"])

    def test_new_cap_and_external_investment_denominator(self):
        metrics = _combo_metrics((dict(action="add", amount=375, fund_code="A"),),
            current_bucket_values={}, current_theme_values={}, current_company_values={},
            current_fund_values={"A": 1500}, total_value=10000, external_flows=True)
        self.assertAlmostEqual(metrics["fund_pct"]["A"], 1875 / 10375 * 100, places=2)
        reasons = _concentration_reasons(selected=({"action": "add"},),
            current_theme_pct={"growth_cluster": 29, "global_growth": 15},
            new_theme_pct={"growth_cluster": 31, "global_growth": 15},
            current_company_pct={"C": 24}, new_company_pct={"C": 26},
            current_fund_pct={}, new_fund_pct={}, max_single_theme_family_pct=30,
            max_high_volatility_theme_pct=45, top3_fund_limit_pct=45, max_single_company_pct=25)
        self.assertEqual(len(reasons), 3)

    def test_simulation_is_not_unsettled_forever(self):
        trade = dict(fund_code="S", operation_type="sell", trade_date=DAY, amount=100, status="simulated")
        with patch("trade_constraints.iter_actual_trade_items", return_value=[trade]):
            self.assertEqual(build_trade_constraints(self.root, {"funds": [{"fund_code":"S"}]}, DAY)["S"]["delayed_sell_proceeds"], 0)

    def test_cashflow_ledger(self):
        opening = {"date":"2025-01-01", "total_value":1000, "external_flows_by_date":{"2025-01-01":1000},
                   "external_cashflow_timing":"end"}
        closing = {**opening, "date":"2026-01-01"}
        result = calculate_portfolio_performance([opening, closing])
        self.assertEqual(result["mwr"]["returnPct"], 0)
        closing.update(total_value=1200, external_flows_by_date={"2025-01-02":100, "2026-01-01":100})
        result = calculate_portfolio_performance([opening, closing])
        self.assertTrue(result["approximate"])
        self.assertEqual(result["cashflowCount"], 2)
        self.assertEqual(result["twr"]["returnPct"], 0)
        self.assertEqual(result["cashflowAdjustedDrawdown"]["maxPct"], 0)
        self.assertEqual(result["mwr"]["periodReturnPct"], 0)

    def test_review_missing_and_t0(self):
        self.assertEqual(evaluation_return_pct(5, 2, None), (None, "pending_nav"))
        self.assertEqual(evaluation_return_pct(0, 2, 0), (None, "observation_only"))
        self.assertIsNone(official_period_return([{"date":DAY,"nav":1}], DAY, "2026-03-11")[0])

    def test_quant_sells_and_negative_alpha(self):
        manager = {"confidence":"high","n_observations":900,"alpha_annual":-0.03}
        for score, size in [(40,"small"), (30,"medium"), (10,"large")]:
            q = quant_side({"quant_score":score},manager,DEFAULT_QUANT_CFG)
            self.assertEqual((q["direction"], q["size_tier"]),("reduce",size))
        self.assertEqual(quant_side({"quant_score":90},manager,DEFAULT_QUANT_CFG)["size_tier"],"small")

    def test_research_memory_gate(self):
        meta = {"trigger":"backfill","analysis_quality":"after_close","started_at_shanghai":DAY}
        self.assertEqual(memory_batch_reason(self.root, DAY, meta),"historical_research")
        meta.update(trigger="auto")
        run = dict(report_date=DAY, generated_at=DAY, production_eligible=True, is_mock=False, status="ok",
                   replay_snapshot_capture={"status":"failed"})
        self.home.write_json(f"db/phase8/promoted_runs/{DAY}.json",run)
        self.assertEqual(memory_batch_reason(self.root, DAY, meta),"snapshot_unavailable")
        records = [{"source":"llm_long_memory_analysis","valid_from":DAY,"status":"strategic"},
                   {"valid_until":"2026-01-01"},{"valid_from":"2026-04-01"},{"status":"permanent"}]
        self.assertEqual(eligible_records(self.root,records,DAY),[records[-1]])

    def write_pair(self):
        self.home.write_json("config/benchmark_mappings.json",{"fund_benchmarks":{"F":{"benchmark_key":"IDX"}}})
        self.home.write_json("config/portfolio_definition.json",{"funds":[{"fund_code":"F","role":"tactical","allow_trade":True}]})
        self.home.write_json(f"db/decision_shadow/{DAY}.json",dict(status="ok",run_id="r",report_date=DAY,
            funds={"F":{"legacy":{"direction":"hold","source":"daily_scores"},
                        "quant_v2":{"direction":"reduce","size_tier":"medium","available":True}}}))
        self.home.write_json(f"db/validated_advice/{DAY}.json",dict(report_date=DAY, analysis_run_id="r",
            execution_eligible=True, tactical_actions=[dict(fund_code="F",validated_action="add",
            model_action="hold",basis_position_value=500, size_tier="small",validated_amount=50)]))
        return dict(status="ok",report_date=DAY,is_mock=False,production_eligible=True,run_id="r",
                    generated_at=DAY+"T14:50:00+08:00",published_at=DAY+"T15:05:00+08:00",
                    replay_snapshot_capture={"status":"captured","snapshot_id":"abc","contamination_finding_count":0})

    def test_comparison_requires_same_run(self):
        run = self.write_pair()
        self.assertEqual(publish_comparison(self.root,DAY,{**run,"run_id":"stale"}),"unmatched_run")
        self.assertEqual(publish_comparison(self.root,DAY,{**run,"is_mock":True}),"unmatched_run")
        self.assertFalse((self.root/"db/decision_cohorts").exists())

    def test_unverified_publication_cannot_enter_live_research(self):
        from research_policy import verified_publication
        run = self.write_pair()
        advice = load_json(self.root/f"db/validated_advice/{DAY}.json")
        meta = dict(trigger="auto", analysis_quality="after_close", started_at_shanghai=DAY, analysis_run_id="r")
        path = f"db/phase8/promoted_runs/{DAY}.json"
        self.home.write_json(path, run)
        self.assertEqual(memory_batch_reason(self.root, DAY, meta), "")
        for bad in ("", DAY+"T15:01:00", DAY+"T10:00:00+08:00", DAY+"T18:00:00Z"):
            self.assertIsNone(verified_publication(DAY, {**run, "published_at":bad}, advice))
        self.home.write_json(path, {**run, "run_id":""})
        self.assertEqual(memory_batch_reason(self.root, DAY, meta), "unverified_decision")
        run["replay_snapshot_capture"]["contamination_finding_count"] = 1
        self.home.write_json(path, run)
        self.assertEqual(memory_batch_reason(self.root, DAY, meta), "snapshot_unverified")

    def test_replaced_advice_cannot_settle_an_older_cohort(self):
        from decision_settlement import current_cohort
        run = self.write_pair()
        run["comparison_status"] = publish_comparison(self.root, DAY, run)
        self.home.write_json(f"db/phase8/promoted_runs/{DAY}.json", run)
        self.assertTrue(current_cohort(self.root, DAY))
        self.home.write_json(f"db/validated_advice/{DAY}.json", {"analysis_run_id":"other"})
        self.assertFalse(current_cohort(self.root, DAY))
        self.assertEqual(settle_due(self.root, "2026-03-13")["pending_nav"], 0)

    def test_holdings_never_confirm_a_missing_fit_or_an_old_run(self):
        from build_holdings_pit import rbsa_consistency
        def check(style):
            self.home.write_json(f"db/style_exposure/{DAY}.json",
                                 dict(status="ok", report_date=DAY, run_id="r", funds={"F":style}))
            return rbsa_consistency(self.root, DAY, "F", {})["status"]
        with patch.dict(os.environ, {"OKRA_ANALYSIS_RUN_ID":"next"}):
            self.assertEqual(check({"dominant_style":"value"}), "unknown")
        with patch.dict(os.environ, {"OKRA_ANALYSIS_RUN_ID":"r"}):
            self.assertEqual(check({"dominant_style":None, "fit_status":"insufficient_fit"}), "unknown")
            self.assertEqual(check({"dominant_style":"value", "fit_status":"ok"}), "consistent")

    def test_opposite_sides_share_the_effective_window_and_catch_up(self):
        run = self.write_pair()
        run["comparison_status"] = publish_comparison(self.root,DAY,run)
        self.assertEqual(run["comparison_status"],"validated")
        self.home.write_json(f"db/phase8/promoted_runs/{DAY}.json",run)
        entry = load_json(self.root/f"db/decision_shadow/{DAY}.json")["funds"]["F"]
        self.assertEqual(entry["legacy"]["direction"],"add")
        self.assertFalse(entry["agree"])
        end = "2026-03-12"
        self.assertEqual(settle_due(self.root,end)["pending_nav"],1)
        for path,nav in [("fund_nav_history/F",1.1),("benchmark_history/IDX",1.05)]:
            self.home.write_json(f"db/{path}.json",{"items":[{"date":DAY,"nav":2},
                {"date":"2026-03-11","nav":1},{"date":end,"nav":nav}]})
        self.assertEqual(settle_due(self.root,"2026-03-13")["scored"],1)
        self.assertEqual(settle_due(self.root,"2026-03-13")["scored"],0)
        self.assertFalse(build_samples(self.root, report_date="2026-03-11"))
        self.assertFalse(build_samples(self.root, report_date=end))  # NAV was only observed on March 13.
        samples = build_samples(self.root, report_date="2026-03-13")
        self.assertEqual([(r["rule_set"],r["hit"],r["excess_return_pct"]) for r in samples],
                         [("legacy",True,5),("quant_v2",False,5)])
        from build_signal_stats import build_report
        self.assertEqual(len(build_report(self.root,"2026-03-13")["bright_line"]["groups"]),2)
        from build_ablation_report import build_ablation
        self.assertEqual(build_ablation(self.root,"2026-03-13")["pairwise"]["L3_vs_L0"]["n_pairs"],1)

    def test_late_advice_waits_for_exact_nav_and_never_uses_review_day_change(self):
        from run_daily_pipeline import due_review_jobs
        run = self.write_pair()
        self.home.write_json(f"db/phase8/promoted_runs/{DAY}.json",run)
        self.home.write_json("config/watchlist.json",{"funds":[{"code":"F","benchmark":"display_name"}]})
        self.home.write_json("db/portfolio_state/current.json",{"funds":[{"fund_code":"F","current_value":500}]})
        def due():
            return [r for r in due_review_jobs(self.root,"2026-03-13") if r["horizon"] == 1]
        def review():
            self.home.run_script("review_advice.py","--base-date",DAY,"--review-date","2026-03-13","--horizon","1")
            return load_json(self.root/f"db/review_results/{DAY}_T1.json")
        self.assertTrue(due())
        self.assertEqual(review()["settlement_status"],"pending_nav")
        self.assertTrue(due())
        for path, value in [("fund_nav_history/F",1.1),("benchmark_history/IDX",1.05)]:
            self.home.write_json(f"db/{path}.json",{"items":[{"date":"2026-03-11","nav":1},
                {"date":"2026-03-12","nav":value},{"date":"2026-03-13","nav":4}]})
        result = review()
        self.assertTrue(result["learning_eligible"])
        self.assertEqual(result["items"][0]["excess_return_vs_benchmark_pct"],5)
        self.assertEqual(result["items"][0]["review_period_end_date"],"2026-03-12")
        self.assertFalse(due())

    def test_holdings_status_cutoff_and_published_manager(self):
        self.home.write_json("db/fund_nav_history/F0.json",{"items":[
            {"date":DAY,"redeem_status":"暂停赎回"},
            {"date":"2026-03-11","redeem_status":"开放赎回"}]})
        self.assertFalse(self.validate("reduce")["tactical_actions"])
        self.home.write_json(f"raw/fund_profiles/{DAY}.json",{"items":[{"fund_code":"F0","management_company":"manager1"}]})
        self.assertIn("single_management_company_limit:manager1",self.validate("add")["optimization_summary"]["rejection_reason_counts"])

    def test_llm_only_retries_broken_batch(self):
        calls = []
        def fake(home, prompt, request, **kwargs):
            data = json.loads(request)
            calls.append(data["required_ticket_ids"])
            self.assertTrue(data["items"][0]["quant_signals"])
            if len(calls)==2:
                raise RuntimeError("Expecting delimiter")
            return {"response_json":{"items":[{"ticket_id":k,"non_executable":True} for k in calls[-1]]}}
        items=[{"ticket_id":str(i),"quant_signals":[{"item_id":"score","value":{"quant_score":55}}]} for i in range(19)]
        with patch("action_debate_graph.call_json_agent",side_effect=fake):
            result=call_debate_llm_node(SimpleNamespace(report_date=DAY),
                 {"debate_mode":"llm","agent_home":self.root},"action_former",items)
        self.assertEqual(len(result),19)
        self.assertEqual(list(map(len,calls)),[9,9,9,1])
        self.assertEqual(calls[1],calls[2])
