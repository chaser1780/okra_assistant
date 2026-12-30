"""R7 持仓 point-in-time 分析（WP-C CLI）。

产物：db/holdings_pit/<report_date>.json。

严格 PIT：只消费 fetch_fund_holdings.holdings_as_of(record, report_date) 返回的、
disclose_date <= report_date 的最新一期报告；披露日晚于 report_date 的报告绝不进入计算。

每只 watchlist 基金输出：行业集中度（HHI，按 stock.industry 聚合，无行业字段时按个股权重）、
前十大重仓合计权重、与当日 RBSA 风格暴露（db/style_exposure）的一致性判断。
"""
from __future__ import annotations

import argparse
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from quant_decision_rules import read_quant_evidence
from common import (
    dump_json,
    ensure_layout,
    fund_holdings_path,
    holdings_pit_path,
    load_json_if_exists,
    load_watchlist,
    resolve_agent_home,
    resolve_date,
    style_exposure_path,
    timestamp_now,
)


def _weight(value: Any) -> float:
    try:
        w = float(value)
    except (TypeError, ValueError):
        return 0.0
    return w if w == w and w > 0.0 else 0.0


def analyze_report(report: dict[str, Any]) -> dict[str, Any]:
    holdings = [item for item in (report.get("holdings", []) or []) if isinstance(item, dict)]
    weights = [(str(item.get("stock_code") or item.get("code") or ""), _weight(item.get("weight_pct")), str(item.get("industry") or "")) for item in holdings]
    top10 = sum(w for _, w, _ in sorted(weights, key=lambda row: row[1], reverse=True)[:10])
    industry_weights: dict[str, float] = defaultdict(float)
    stock_weight_sum = 0.0
    for code, w, industry in weights:
        stock_weight_sum += w
        industry_weights[industry or f"__stock:{code}"] += w
    hhi = round(sum((w / 100.0) ** 2 for w in industry_weights.values()), 4)
    return {
        "stock_count": len(weights),
        "stock_weight_sum": round(stock_weight_sum, 2),
        "top10_weight": round(top10, 2),
        "concentration_hhi": hhi,
        "industry_count": sum(1 for key in industry_weights if not key.startswith("__stock:")),
    }


def rbsa_consistency(agent_home: Path, report_date: str, fund_code: str, concentration: dict[str, Any]) -> dict[str, Any]:
    """与当日 RBSA 风格暴露的一致性（轻量、确定性）。

    style_exposure 或该基金条目缺失 -> status="unknown"。
    有 RBSA 暴露但基金披露行业权重集中于单一行业（HHI>=0.25）且 RBSA 暴露分散 -> "mixed"；
    否则 "consistent"（仅作备注级判断，不影响档位）。
    """
    exposure = read_quant_evidence(style_exposure_path(agent_home, report_date), report_date)
    if not isinstance(exposure, dict) or str(exposure.get("status", "") or "") not in {"ok", "degraded"}:
        return {"status": "unknown", "dominant_style": None, "note": "style_exposure_missing"}
    fund_entry = (exposure.get("funds", {}) or {}).get(fund_code)
    if not isinstance(fund_entry, dict):
        return {"status": "unknown", "dominant_style": None, "note": "style_exposure_fund_missing"}
    dominant = fund_entry.get("dominant_style")
    if not dominant or fund_entry.get("fit_status", "ok") != "ok":
        return {"status": "unknown", "dominant_style": None, "note": "insufficient_fit"}
    hhi = float(concentration.get("concentration_hhi", 0.0) or 0.0)
    status = "mixed" if hhi >= 0.25 and dominant else "consistent"
    return {"status": status, "dominant_style": dominant, "note": f"hhi={hhi:.2f}"}


def build_holdings_pit(agent_home: Path, report_date: str) -> dict[str, Any]:
    watchlist = load_watchlist(agent_home)
    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "holdings_pit",
        "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": "ok",
        "warnings": [],
        "funds": {},
    }
    try:
        from fetch_fund_holdings import holdings_as_of
    except Exception as exc:
        payload["status"] = "unavailable"
        payload["warnings"].append(f"fetch_fund_holdings_unavailable:{type(exc).__name__}")
        return payload

    for fund in watchlist.get("funds", []) or []:
        code = str(fund.get("code", "") or "")
        if not code:
            continue
        record = load_json_if_exists(fund_holdings_path(agent_home, code))
        if not isinstance(record, dict):
            payload["warnings"].append(f"holdings_missing:{code}")
            continue
        report = holdings_as_of(record, report_date)
        if report is None:
            payload["warnings"].append(f"no_disclosed_report:{code}")
            continue
        concentration = analyze_report(report)
        payload["funds"][code] = {
            "fund_name": fund.get("name", ""),
            "report_period": report.get("report_period", ""),
            "report_date": report.get("report_date", ""),
            "report_disclose_date": report.get("disclose_date", ""),
            "disclose_date_source": report.get("disclose_date_source", ""),
            **concentration,
            "rbsa_consistency": rbsa_consistency(agent_home, report_date, code, concentration),
        }
    if not payload["funds"]:
        payload["status"] = "degraded"
        payload["warnings"].append("no_holdings_pit_computed")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="R7: point-in-time holdings concentration and RBSA consistency.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when no fund holdings could be analyzed.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    payload = build_holdings_pit(agent_home, report_date)
    output_path = dump_json(holdings_pit_path(agent_home, report_date), payload)
    print(output_path)
    if args.strict and payload["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
