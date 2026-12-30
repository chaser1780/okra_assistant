"""§6 暗线：季度 horizon 长期判断 ticket（WP-C CLI）。

产物：db/long_horizon_judgments/<report_date>.json，与明线 action_tickets 完全分离。
非执行性产物（non_executable=True），只做季度级长期判断，供 WP-E 前端"长期观点"面板展示。

输入（全部 point-in-time，缺失只记 warning，不报错）：
- db/quant_metrics/<date>.json 的 quant_score（R1）
- db/manager_ability/<date>.json 的 confidence（R6）
- db/holdings_pit/<date>.json 的集中度（R7）

档位（与决策 shadow 的 small/medium/large/none 无关；这里是长期观点标签）：
  quant_score>=accumulate_min -> accumulate；>=hold_min -> hold；>=reduce_min -> reduce；否则 avoid。
  R6 confidence=unavailable 时封顶 hold（不外发 accumulate/avoid 极端观点）。
"""
from __future__ import annotations

import os

import argparse
from pathlib import Path
from typing import Any

from common import (
    dump_json,
    ensure_layout,
    holdings_pit_path,
    load_json_if_exists,
    load_watchlist,
    long_horizon_judgments_path,
    manager_ability_path,
    quant_metrics_path,
    resolve_agent_home,
    resolve_date,
    timestamp_now,
)
from quant_decision_rules import read_quant_evidence
from quant_decision_rules import load_quant_config


def _quarter_of(report_date: str) -> str:
    try:
        year, month = int(report_date[:4]), int(report_date[5:7])
    except ValueError:
        return ""
    return f"{year}Q{(month - 1) // 3 + 1}"


def build_judgments(agent_home: Path, report_date: str) -> dict[str, Any]:
    cfg = load_quant_config(agent_home)
    decision_cfg = cfg["decision"]
    accumulate_min = float(decision_cfg.get("long_horizon_accumulate_min", 75.0))
    hold_min = float(decision_cfg.get("long_horizon_hold_min", 55.0))
    reduce_min = float(decision_cfg.get("long_horizon_reduce_min", 45.0))

    metrics = read_quant_evidence(quant_metrics_path(agent_home, report_date), report_date)
    ability = read_quant_evidence(manager_ability_path(agent_home, report_date), report_date)
    holdings = read_quant_evidence(holdings_pit_path(agent_home, report_date), report_date)
    metrics_funds = (metrics.get("funds", {}) or {}) if isinstance(metrics, dict) else {}
    ability_funds = (ability.get("funds", {}) or {}) if isinstance(ability, dict) else {}
    holdings_funds = (holdings.get("funds", {}) or {}) if isinstance(holdings, dict) else {}

    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "long_horizon_judgments",
        "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
        "horizon": "quarter",
        "quarter": _quarter_of(report_date),
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": "ok",
        "warnings": [],
        "non_executable": True,
        "write_scope": "dark_line",
        "judgments": {},
    }
    for fund in load_watchlist(agent_home).get("funds", []) or []:
        code = str(fund.get("code", "") or "")
        if not code:
            continue
        notes: list[str] = []
        entry = metrics_funds.get(code) or {}
        score = entry.get("quant_score")
        try:
            score_value = float(score) if score is not None else None
        except (TypeError, ValueError):
            score_value = None
        ability_entry = ability_funds.get(code) or {}
        confidence = str(ability_entry.get("confidence", "unavailable") or "unavailable").lower()
        if confidence not in {"high", "medium", "low", "unavailable"}:
            confidence = "unavailable"
        if score_value is None:
            verdict = "hold"
            notes.append("quant_score_unavailable")
        elif score_value >= accumulate_min:
            verdict = "accumulate"
        elif score_value >= hold_min:
            verdict = "hold"
        elif score_value >= reduce_min:
            verdict = "reduce"
        else:
            verdict = "avoid"
        # R6 封顶：无经理能力证据时不外发极端观点。
        if confidence == "unavailable" and verdict in {"accumulate", "avoid"}:
            notes.append(f"r6_unavailable_capped_from_{verdict}")
            verdict = "hold"
        holding = holdings_funds.get(code) or {}
        concentration = float(holding.get("concentration_hhi", 0.0) or 0.0) if isinstance(holding, dict) else 0.0
        if concentration >= 0.3:
            notes.append(f"concentrated_hhi={concentration:.2f}")
        uncertainty = "low" if confidence == "high" else ("medium" if confidence == "medium" else "high")
        payload["judgments"][code] = {
            "fund_name": fund.get("name", ""),
            "category": fund.get("category", "unknown"),
            "verdict": verdict,
            "quant_score": score_value,
            "confidence": confidence,
            "uncertainty": uncertainty,
            "concentration_hhi": round(concentration, 4) if holding else None,
            "notes": notes,
        }
    if not payload["judgments"]:
        payload["status"] = "degraded"
        payload["warnings"].append("no_judgments_computed")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Build quarterly dark-line long-horizon judgment tickets.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when judgments are degraded.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    payload = build_judgments(agent_home, report_date)
    output_path = dump_json(long_horizon_judgments_path(agent_home, report_date), payload)
    print(output_path)
    if args.strict and payload["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
