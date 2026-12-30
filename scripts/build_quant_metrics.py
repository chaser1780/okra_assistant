"""R1 风险画像 + 同类分位 + quant_score（WP-C CLI）。

产物：db/quant_metrics/<report_date>.json（schema_version="quant.v1"）。

硬约束：
- 严格 point-in-time：净值/基准只取 date <= report_date 的样本；
- 同类按 watchlist category 分组；基准用 config/benchmark_mappings.json + db/benchmark_history；
- numpy/scipy 不可用（OKRA_QUANT_DISABLE=1 或环境无包）时写 status="unavailable" 产物，退出码 0；
- 不 import numpy 于模块顶层；核心计算延迟导入 quant_metrics。
"""
from __future__ import annotations

import os

import argparse
import math
from pathlib import Path
from typing import Any

from common import (
    benchmark_history_path,
    dump_json,
    ensure_layout,
    fund_nav_history_path,
    load_benchmark_mappings,
    load_json_if_exists,
    load_watchlist,
    quant_metrics_path,
    resolve_agent_home,
    resolve_date,
    timestamp_now,
)
from fund_returns import wealth_series
from quant_decision_rules import load_quant_config


def _quant_score(risk_profile: dict[str, Any], peer_pct: float | None, cfg: dict[str, Any]) -> tuple[float | None, list[str]]:
    """确定性 quant_score(0-100)：base + sharpe 贡献 + 同类分位贡献 - 回撤惩罚。"""
    notes: list[str] = []
    overall = risk_profile.get("overall", {}) if isinstance(risk_profile, dict) else {}
    sharpe = overall.get("sharpe", overall.get("sharpe_ratio"))
    max_dd = overall.get("max_drawdown")
    try:
        sharpe_value = float(sharpe) if sharpe is not None else None
    except (TypeError, ValueError):
        sharpe_value = None
    if sharpe_value is None or not math.isfinite(sharpe_value):
        notes.append("sharpe_unavailable")
        return None, notes
    qs = cfg["quant_score"]
    score = float(qs["base"])
    # tanh 把 sharpe 压到 [-1,1]，再乘权重。
    score += float(qs["sharpe_weight"]) * math.tanh(sharpe_value)
    if peer_pct is not None:
        try:
            score += float(qs["peer_percentile_weight"]) * (float(peer_pct) - 0.5) * 2.0
        except (TypeError, ValueError):
            pass
    else:
        notes.append("peer_percentile_unavailable")
    try:
        dd = float(max_dd) if max_dd is not None else 0.0
    except (TypeError, ValueError):
        dd = 0.0
    # max_dd 为正数比例（如 0.3 = 30% 回撤），直接乘惩罚权重。
    score -= float(qs["max_drawdown_penalty"]) * max(0.0, dd)
    score = max(0.0, min(100.0, round(score, 1)))
    return score, notes


def build_quant_metrics(agent_home: Path, report_date: str) -> dict[str, Any]:
    cfg = load_quant_config(agent_home)
    watchlist = load_watchlist(agent_home)
    mappings = load_benchmark_mappings(agent_home).get("fund_benchmarks", {}) or {}
    funds: list[dict[str, Any]] = list(watchlist.get("funds", []) or [])
    windows = tuple(int(w) for w in (cfg["windows"].get("profiles") or [63, 126, 252]))
    periods = int(cfg["windows"].get("returns_periods", 252))
    window = int(cfg["windows"].get("score_window", 252))
    windows = tuple(sorted(set(windows) | {window}))
    rf = float(cfg["factor_construction"].get("risk_free_annual", 0.018))

    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "quant_metrics",
        "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": "ok",
        "warnings": [],
        "funds": {},
        "peers": {},
    }

    try:
        from quant_metrics import fund_risk_profile, peer_percentile
        from quant_runtime import require_quant
        require_quant()
    except Exception as exc:  # numpy 不可用 / 模块缺失：写 unavailable 产物
        payload["status"] = "unavailable"
        payload["warnings"].append(f"quant_runtime_unavailable:{type(exc).__name__}:{exc}")
        return payload

    # 第一遍：收集每只基金的风险画像与 sharpe（同类分位需要全样本）。
    profiles: dict[str, dict[str, Any]] = {}
    peer_values: dict[str, dict[str, float]] = {}
    for fund in funds:
        code = str(fund.get("code", "") or "")
        if not code:
            continue
        history = load_json_if_exists(fund_nav_history_path(agent_home, code))
        if not isinstance(history, dict):
            payload["warnings"].append(f"nav_history_missing:{code}")
            continue
        nav_rows, return_basis = wealth_series(history.get("items"), report_date)
        bench_basis = None
        bench_key = str((mappings.get(code, {}) or {}).get("benchmark_key", "") or "")
        bench_rows: list[dict[str, Any]] = []
        if bench_key:
            bench_history = load_json_if_exists(benchmark_history_path(agent_home, bench_key))
            if isinstance(bench_history, dict):
                bench_rows, bench_basis = wealth_series(bench_history.get("items"), report_date)
            else:
                payload["warnings"].append(f"benchmark_history_missing:{code}:{bench_key}")
        try:
            profile = fund_risk_profile(nav_rows, bench_rows or None, report_date, windows=windows, periods=periods, rf=rf)
        except Exception as exc:
            payload["warnings"].append(f"risk_profile_failed:{code}:{type(exc).__name__}")
            continue
        profiles[code] = {
            "fund_name": fund.get("name", ""),
            "category": fund.get("category", "unknown"),
            "benchmark_key": bench_key,
            "benchmark_type": (mappings.get(code) or {}).get("benchmark_type", "unknown"),
            "benchmark_return_basis": bench_basis,
            "return_basis": return_basis,
            "n_nav": len(nav_rows),
            "risk_profile": profile,
        }
        overall = profile["windows"].get(str(window)) or {}
        profiles[code]["score_window"] = window
        profiles[code]["risk_free_annual"] = rf
        sharpe = overall.get("sharpe", overall.get("sharpe_ratio"))
        if sharpe is not None and math.isfinite(float(sharpe)):
            peer_values.setdefault(str(fund.get("category", "unknown") or "unknown"), {})[code] = float(sharpe)

    # 第二遍：同类分位 + quant_score。
    min_peer = int(cfg["quant_score"].get("min_peer_sample", 3))
    peers_out: dict[str, Any] = {}
    for category, values in peer_values.items():
        if len(values) < min_peer:
            peers_out[category] = {"sample_count": len(values), "percentile": {}, "note": "below_min_peer_sample"}
            continue
        try:
            pct = peer_percentile(values)
        except Exception:
            pct = {}
        peers_out[category] = {"sample_count": len(values), "percentile": pct, "note": ""}
    payload["peers"] = peers_out

    for code, entry in profiles.items():
        category = entry["category"]
        pct_map = (peers_out.get(category, {}) or {}).get("percentile", {}) or {}
        peer_pct = pct_map.get(code)
        window_profile = entry["risk_profile"]["windows"].get(str(window)) or {}
        score, notes = _quant_score({"overall": window_profile}, peer_pct, cfg)
        entry["peer_percentile"] = peer_pct
        entry["quant_score"] = score
        entry["notes"] = notes
        payload["funds"][code] = entry

    if not payload["funds"]:
        payload["status"] = "degraded"
        payload["warnings"].append("no_fund_metrics_computed")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="R1: build risk profile, peer percentile and quant_score for watchlist funds.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when any fund metric is missing.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    payload = build_quant_metrics(agent_home, report_date)
    output_path = dump_json(quant_metrics_path(agent_home, report_date), payload)
    print(output_path)
    if args.strict and payload["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
