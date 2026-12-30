from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.web_api import ContractRequestHandler, OkraWebApi
from helpers import TempAgentHome

FIXTURE_DIR = ROOT / "tests" / "fixtures" / "quant"


def load_real_fixture(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


def write_wp_d_samples(agent: TempAgentHome) -> None:
    """WP-D 真实产物样例（signal_stats / ablation，report_date=2026-03-31）。"""
    agent.write_json("db/signal_stats/2026-03-31.json", load_real_fixture("signal_stats_2026-03-31.json"))
    agent.write_json("db/ablation/2026-03-31.json", load_real_fixture("ablation_2026-03-31.json"))


def write_wp_c_samples(agent: TempAgentHome) -> None:
    """WP-C 真实产物样例（decision_shadow/long_horizon/quant_metrics/style/ability/holdings，2026-10-30）。"""
    agent.write_json("db/decision_shadow/2026-10-30.json", load_real_fixture("decision_shadow_2026-10-30.json"))
    agent.write_json("db/long_horizon_judgments/2026-10-30.json", load_real_fixture("long_horizon_judgments_2026-10-30.json"))
    agent.write_json("db/quant_metrics/2026-10-30.json", load_real_fixture("quant_metrics_2026-10-30.json"))
    agent.write_json("db/style_exposure/2026-10-30.json", load_real_fixture("style_exposure_2026-10-30.json"))
    agent.write_json("db/manager_ability/2026-10-30.json", load_real_fixture("manager_ability_2026-10-30.json"))
    agent.write_json("db/holdings_pit/2026-10-30.json", load_real_fixture("holdings_pit_2026-10-30.json"))


def write_shadow_fixture(agent: TempAgentHome, date: str) -> None:
    agent.write_json(
        f"db/decision_shadow/{date}.json",
        {
            "schema_version": "quant.v1",
            "kind": "decision_shadow",
            "report_date": date,
            "status": "ok",
            "active_mode": "legacy",
            "funds": [
                {
                    "fund_code": "110022",
                    "legacy": {"direction": "hold", "size_tier": "none", "score": 52.0},
                    "quant_v2": {"direction": "buy", "size_tier": "small", "quant_score": 71.0, "confidence": "medium", "reasons": ["低估值"]},
                    "agree": False,
                },
                {
                    "fund_code": "000001",
                    "legacy": {"direction": "buy", "size_tier": "medium", "score": 66.0},
                    "quant_v2": {"direction": "buy", "size_tier": "medium", "quant_score": 68.0, "confidence": "high", "reasons": []},
                    "agree": True,
                },
            ],
            "portfolio_weights": {"static": {"110022": 0.5}, "bl": {"110022": 0.52}, "hrp": {"110022": 0.49}},
            "vol_target_scale": {"realized_vol": 0.18, "scale": 1.0},
        },
    )


def write_fund_fixtures(agent: TempAgentHome, date: str) -> None:
    agent.write_json(
        f"db/quant_metrics/{date}.json",
        {
            "schema_version": "quant.v1",
            "kind": "quant_metrics",
            "report_date": date,
            "status": "ok",
            "funds": [
                {
                    "fund_code": "110022",
                    "quant_score": 71.0,
                    "risk_profile": {"annualized_vol": 0.22, "max_drawdown": -0.31, "sharpe": 0.8},
                }
            ],
        },
    )
    agent.write_json(
        f"db/style_exposure/{date}.json",
        {
            "schema_version": "quant.v1",
            "kind": "style_exposure",
            "report_date": date,
            "status": "ok",
            "funds": [
                {"fund_code": "110022", "weights": {"growth": 0.6, "value": 0.4}, "r2": 0.9, "drift_score": 0.1}
            ],
        },
    )
    agent.write_json(
        f"db/manager_ability/{date}.json",
        {
            "schema_version": "quant.v1",
            "kind": "manager_ability",
            "report_date": date,
            "status": "ok",
            "funds": [
                {"fund_code": "110022", "alpha_annual": 0.03, "alpha_t": 1.1, "confidence": "low", "n": 240}
            ],
        },
    )
    agent.write_json(
        f"db/holdings_pit/{date}.json",
        {
            "schema_version": "quant.v1",
            "kind": "holdings_pit",
            "report_date": date,
            "status": "ok",
            "funds": [
                {
                    "fund_code": "110022",
                    "report_period": "2026Q2",
                    "disclose_date": "2026-07-20",
                    "top10_weight_pct": 0.42,
                    "industry_concentration": "0.18",
                }
            ],
        },
    )


class QuantApiServiceUnitTests(unittest.TestCase):
    def setUp(self):
        self.agent = TempAgentHome()

    def tearDown(self):
        self.agent.cleanup()

    def test_missing_products_return_missing(self):
        api = OkraWebApi(self.agent.root)
        shadow = api.quant_shadow(None)
        self.assertEqual("missing", shadow["status"])
        self.assertIsNone(shadow["report_date"])
        fund = api.quant_fund_detail("110022", None)
        self.assertEqual("missing", fund["status"])
        for slot in ("risk_profile", "style_exposure", "manager_ability", "holdings_pit"):
            self.assertEqual("missing", fund["reports"][slot]["status"])

    def test_latest_date_resolved_when_date_omitted(self):
        write_shadow_fixture(self.agent, "2026-10-28")
        write_shadow_fixture(self.agent, "2026-10-29")
        payload = OkraWebApi(self.agent.root).quant_shadow(None)
        self.assertEqual("ok", payload["status"])
        self.assertEqual("2026-10-29", payload["report_date"])
        self.assertEqual(2, len(payload["funds"]))

    def test_explicit_date_and_invalid_date(self):
        write_shadow_fixture(self.agent, "2026-10-29")
        api = OkraWebApi(self.agent.root)
        payload = api.quant_shadow("2026-10-29")
        self.assertEqual("2026-10-29", payload["report_date"])
        with self.assertRaises(ValueError):
            api.quant_shadow("not-a-date")
        # 请求一个不存在的日期：仍 200 + missing
        missing = api.quant_shadow("2026-01-01")
        self.assertEqual("missing", missing["status"])
        self.assertEqual("2026-01-01", missing["report_date"])

    def test_invalid_json_degrades(self):
        (self.agent.root / "db" / "signal_stats").mkdir(parents=True, exist_ok=True)
        (self.agent.root / "db" / "signal_stats" / "2026-10-29.json").write_text(
            "{ not json", encoding="utf-8"
        )
        payload = OkraWebApi(self.agent.root).quant_signal_stats(None)
        self.assertEqual("invalid_json", payload["status"])

    def test_fund_aggregate_extracts_entries(self):
        write_fund_fixtures(self.agent, "2026-10-29")
        fund = OkraWebApi(self.agent.root).quant_fund_detail("110022", "2026-10-29")
        self.assertEqual("ok", fund["status"])
        self.assertEqual(71.0, fund["reports"]["risk_profile"]["data"]["quant_score"])
        self.assertEqual("low", fund["reports"]["manager_ability"]["data"]["confidence"])
        self.assertEqual("2026-07-20", fund["reports"]["holdings_pit"]["data"]["disclose_date"])
        with self.assertRaises(ValueError):
            OkraWebApi(self.agent.root).quant_fund_detail("abc", None)

    def test_status_reports_mode_and_runtime_probe(self):
        self.agent.write_text(
            "config/simulation.toml",
            '[decision_rules]\nmode = "quant_v2"\n',
        )
        write_shadow_fixture(self.agent, "2026-10-29")
        status = OkraWebApi(self.agent.root).quant_status()
        self.assertEqual("ok", status["status"])
        self.assertEqual("quant_v2", status["decision_rules"]["mode"])
        self.assertEqual("ok", status["products"]["decision_shadow"]["status"])
        self.assertEqual("2026-10-29", status["products"]["decision_shadow"]["latest_date"])
        self.assertEqual("missing", status["products"]["signal_stats"]["status"])
        # 测试环境装有 numpy/scipy；探测只验证键存在且为 bool。
        self.assertIn(status["quant_runtime"]["numpy_available"], (True, False))
        self.assertIn(status["quant_runtime"]["scipy_available"], (True, False))

    def test_status_defaults_legacy_when_config_missing(self):
        status = OkraWebApi(self.agent.root).quant_status()
        self.assertEqual("legacy", status["decision_rules"]["mode"])

    def test_wp_c_decision_shadow_real_sample_shape(self):
        write_wp_c_samples(self.agent)
        payload = OkraWebApi(self.agent.root).quant_shadow("2026-10-30")
        self.assertEqual("ok", payload["status"])
        funds = payload["funds"]
        self.assertEqual(["000001", "110011"], sorted(funds.keys()))
        yifangda = funds["110011"]
        self.assertEqual("add", yifangda["legacy"]["direction"])
        self.assertEqual("daily_scores", yifangda["legacy"]["source"])
        self.assertEqual("none", yifangda["quant_v2"]["size_tier"])
        self.assertEqual("unavailable", yifangda["quant_v2"]["confidence"])
        # WP-C 定稿：quant_v2.available / 条目 status 字段透传
        self.assertTrue(yifangda["quant_v2"]["available"])
        self.assertEqual("ok", yifangda["status"])
        self.assertTrue(yifangda["agree"])
        hua = funds["000001"]
        self.assertFalse(hua["agree"])
        self.assertEqual("current_bucket_structure", payload["portfolio"]["r4_allocation"]["method"])
        self.assertTrue(payload["portfolio"]["r4_allocation"]["static_targets_retired"])
        # WP-C 定稿 R4 model 块：HRP/BL/MV 权重
        model = payload["portfolio"]["r4_allocation"]["model"]
        self.assertEqual("ledoit_wolf_shrinkage+hrp+bl+mv", model["method"])
        self.assertAlmostEqual(0.5156, model["funds"]["110011"]["hrp_weight"], places=4)
        self.assertAlmostEqual(0.4845, model["funds"]["000001"]["bl_weight"], places=4)
        self.assertEqual("hold", model["funds"]["110011"]["implied_direction"])
        # WP-C 定稿 R8：realized_vol / n_used / weights_basis
        r8 = payload["portfolio"]["r8_vol_target"]
        self.assertEqual("ok", r8["status"])
        self.assertEqual(0.0003, r8["realized_vol"])
        self.assertEqual(1.5, r8["scale"])
        self.assertEqual(63, r8["n_used"])
        self.assertEqual("current_portfolio_weights", r8["weights_basis"])

    def test_wp_c_shadow_unavailable_fund_and_degraded_top_level_passthrough(self):
        """WP-C 定稿语义：available=false / status=unavailable 的基金与顶层 degraded 由 API 原样透传。"""
        sample = {
            "schema_version": "quant.v1",
            "kind": "decision_shadow",
            "report_date": "2026-10-30",
            "status": "degraded",
            "active_mode": "quant_v2",
            "portfolio": {"r4_allocation": {}, "r8_vol_target": {}},
            "funds": {
                "110011": {
                    "fund_name": "易方达蓝筹",
                    "legacy": {"direction": "add", "size_tier": "medium", "source": "daily_scores", "score": 75.0},
                    "quant_v2": {"direction": "hold", "size_tier": "none", "quant_score": 70.0,
                                 "confidence": "unavailable", "available": False, "reasons": ["quant_metrics_missing"]},
                    "agree": False,
                    "status": "unavailable"
                }
            }
        }
        self.agent.write_json("db/decision_shadow/2026-10-30.json", sample)
        payload = OkraWebApi(self.agent.root).quant_shadow("2026-10-30")
        self.assertEqual("degraded", payload["status"])
        entry = payload["funds"]["110011"]
        self.assertFalse(entry["quant_v2"]["available"])
        self.assertEqual("unavailable", entry["status"])

    def test_wp_c_long_horizon_real_sample_shape(self):
        write_wp_c_samples(self.agent)
        payload = OkraWebApi(self.agent.root).quant_long_horizon("2026-10-30")
        self.assertEqual("ok", payload["status"])
        self.assertEqual("2026Q4", payload["quarter"])
        judgments = payload["judgments"]
        self.assertEqual(["000001", "110011"], sorted(judgments.keys()))
        self.assertEqual("hold", judgments["110011"]["verdict"])
        self.assertEqual("high", judgments["110011"]["uncertainty"])

    def test_wp_c_fund_aggregate_with_degraded_products(self):
        write_wp_c_samples(self.agent)
        fund = OkraWebApi(self.agent.root).quant_fund_detail("110011", "2026-10-30")
        # quant_metrics ok：R1 真实字段
        r1 = fund["reports"]["risk_profile"]
        self.assertEqual("ok", r1["status"])
        self.assertEqual(70.0, r1["data"]["quant_score"])
        self.assertEqual("csi300", r1["data"]["benchmark_key"])
        # style_exposure / manager_ability 产物 degraded 且 funds 为空 → 子块透传 degraded 状态
        self.assertEqual("degraded", fund["reports"]["style_exposure"]["status"])
        self.assertEqual("degraded", fund["reports"]["manager_ability"]["status"])
        # holdings_pit ok：R7 真实字段
        r7 = fund["reports"]["holdings_pit"]
        self.assertEqual("ok", r7["status"])
        self.assertEqual("2026Q2", r7["data"]["report_period"])
        self.assertEqual("2026-08-31", r7["data"]["report_disclose_date"])
        self.assertEqual(21.8, r7["data"]["top10_weight"])

    def test_wp_d_signal_stats_real_sample_shape(self):
        write_wp_d_samples(self.agent)
        payload = OkraWebApi(self.agent.root).quant_signal_stats("2026-03-31")
        self.assertEqual("ok", payload["status"])
        bright = payload["bright_line"]
        self.assertIn("legacy", bright["by_rule_set"])
        self.assertEqual(12, bright["by_rule_set"]["legacy"]["n_scored_signals"])
        groups = bright["groups"]
        self.assertEqual(8, len(groups))
        first = groups[0]
        self.assertEqual("legacy", first["rule_set"])
        self.assertEqual("insufficient", first["status"])
        self.assertAlmostEqual(-0.5258, first["avg_excess_pct"], places=3)
        self.assertEqual("T+5", first["horizon"])
        # 暗线分组独立（样例为空数组）
        self.assertEqual([], payload["dark_line"]["groups"])

    def test_wp_d_ablation_real_sample_shape(self):
        write_wp_d_samples(self.agent)
        payload = OkraWebApi(self.agent.root).quant_ablation("2026-03-31")
        self.assertEqual("ok", payload["status"])
        layers = payload["layers"]
        self.assertEqual(["L0", "L1", "L2", "L3", "L4"], sorted(layers.keys()))
        l0 = layers["L0"]
        self.assertEqual(24, l0["metrics"]["n"])
        self.assertAlmostEqual(0.3043, l0["metrics"]["ic"]["T+5"]["ic"], places=3)
        l2 = layers["L2"]
        self.assertEqual("unavailable", l2["metrics"]["status"])
        # T+5 判定结论透传
        self.assertIn("辩论增益", payload["t5_verdict"]["verdict"])
        self.assertIn("L3_vs_L1", payload["pairwise"])


class QuantApiHttpTests(unittest.TestCase):
    def setUp(self):
        self.agent = TempAgentHome()

    def tearDown(self):
        self.agent.cleanup()

    def _request_json(self, path: str) -> dict:
        server = ThreadingHTTPServer(("127.0.0.1", 0), ContractRequestHandler)
        ContractRequestHandler.api = OkraWebApi(self.agent.root)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            request = Request(f"http://127.0.0.1:{port}{path}")
            with urlopen(request, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        finally:
            thread.join(timeout=5)
            server.server_close()

    def _request_error(self, path: str) -> HTTPError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), ContractRequestHandler)
        ContractRequestHandler.api = OkraWebApi(self.agent.root)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            request = Request(f"http://127.0.0.1:{port}{path}")
            with self.assertRaises(HTTPError) as ctx:
                urlopen(request, timeout=5)
            return ctx.exception
        finally:
            thread.join(timeout=5)
            server.server_close()

    def test_quant_status_http(self):
        body = self._request_json("/api/quant/status")
        self.assertTrue(body["ok"])
        self.assertEqual("legacy", body["data"]["decision_rules"]["mode"])

    def test_quant_shadow_missing_http(self):
        body = self._request_json("/api/quant/shadow")
        self.assertTrue(body["ok"])
        self.assertEqual("missing", body["data"]["status"])

    def test_quant_shadow_fixture_http(self):
        write_shadow_fixture(self.agent, "2026-10-29")
        body = self._request_json("/api/quant/shadow?date=2026-10-29")
        self.assertTrue(body["ok"])
        self.assertEqual("ok", body["data"]["status"])
        self.assertEqual("2026-10-29", body["meta"]["selected_date"])

    def test_quant_fund_http(self):
        write_fund_fixtures(self.agent, "2026-10-29")
        body = self._request_json("/api/quant/fund/110022?date=2026-10-29")
        self.assertTrue(body["ok"])
        self.assertEqual("ok", body["data"]["status"])

    def test_bad_fund_code_returns_400(self):
        err = self._request_error("/api/quant/fund/123")
        self.assertEqual(400, err.code)

    def test_bad_date_returns_400(self):
        err = self._request_error("/api/quant/shadow?date=2026-13-40")
        self.assertEqual(400, err.code)

    def test_existing_routes_untouched(self):
        body = self._request_json("/api/health")
        self.assertTrue(body["ok"])
        self.assertEqual("okra-assistant", body["data"]["app"])


if __name__ == "__main__":
    unittest.main()
