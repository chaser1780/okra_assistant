"""Freeze matched live decisions and settle them from official NAV, independent of direction."""
from __future__ import annotations

import argparse
from pathlib import Path

from common import (TradingCalendarUnavailableError, add_trading_days,
                    benchmark_history_path, decision_shadow_path, dump_json, fund_nav_history_path,
                    load_benchmark_mappings, load_json_if_exists, load_review_config, resolve_agent_home,
                    resolve_date, timestamp_now, validated_advice_path)
from fund_returns import interval_return
from research_policy import clean_snapshot, verified_publication
from trade_lifecycle import effective_trade_date, fund_lifecycle_overrides


def _side(action):
    return "reduce" if action in ("reduce", "switch_out") else "add" if action in ("add", "switch_in") else "hold"


def publish_comparison(home: Path, day: str, run: dict) -> str:
    """Join the already-frozen shadow to *this* run, never to yesterday's or a score proxy."""
    path = decision_shadow_path(home, day)
    shadow = load_json_if_exists(path)
    validated = load_json_if_exists(validated_advice_path(home, day))
    run_id = run.get("run_id")
    published = verified_publication(day, run, validated)
    if (not published or shadow.get("run_id") != run_id or shadow.get("report_date") != day
            or shadow.get("status") != "ok"):
        return "unmatched_run"
    mappings = load_benchmark_mappings(home).get("fund_benchmarks", {})
    actions = {a["fund_code"]: a for section in ("hold_actions", "tactical_actions", "dca_actions")
               for a in validated.get(section, [])}
    mode = validated.get("decision_rule_mode") or "legacy"
    cohort = {}
    for code, entry in shadow["funds"].items():
        action = actions.get(code) or {}
        verb = action.get("validated_action")
        quant = entry.get("quant_v2") or {}
        official = {"direction": verb or "unknown", "size_tier": action.get("size_tier", "none"),
                    "confidence": action.get("confidence"), "source": "validated_advice"}
        entry["legacy"] = official if mode == "legacy" else {"source": "not_observed"}
        entry["official"] = official
        reason = ""
        if not verb:
            reason = "missing_validated"
        elif verb == "scheduled_dca":
            reason = "scheduled_dca"
        elif mode != "legacy":
            reason = "legacy_not_observed"
        elif quant.get("available") is not True or quant.get("direction") not in {"add", "reduce", "hold"}:
            reason = "quant_unavailable"
        elif quant.get("direction") != "hold" and quant.get("size_tier") not in {"small", "medium", "large"}:
            reason = "zero_size"
        fund = fund_lifecycle_overrides(home, code)
        if not reason and (fund.get("allow_trade") is False or fund.get("role", "tactical") != "tactical"
                           or float(action.get("basis_position_value") or 0) <= 0):
            reason = "outside_universe"
        entry.update(comparable=not reason, comparison_reason=reason,
                     agree=None if reason else _side(verb) == _side(quant.get("direction")))
        if reason:
            continue
        mapping = mappings.get(code) or {}
        cohort[code] = {
            "category": entry.get("category", "unknown"), "legacy": official, "quant_v2": quant,
            "basis": action["basis_position_value"], "amount": action.get("validated_amount", 0),
            "cutoff": fund.get("cutoff_time") or "15:00",
            "benchmark_key": mapping.get("benchmark_key") or mapping.get("proxy_symbol") or "",
        }
    snapshot = run.get("replay_snapshot_capture") or {}
    frozen = {"schema": "matched_decisions.v1", "report_date": day, "run_id": run_id,
              "published_at": published.isoformat(), "funds": cohort,
              "snapshot_id": snapshot.get("snapshot_id"),
              "learning_eligible": clean_snapshot(run)}
    shadow.update(comparison_stage="validated", matched_count=len(cohort), published_at=published.isoformat())
    dump_json(home / "db" / "decision_cohorts" / f"{day}.json", frozen)
    dump_json(path, shadow)
    return "validated"


def current_cohort(home, day):
    cohort = load_json_if_exists(home / "db" / "decision_cohorts" / f"{day}.json")
    status = load_json_if_exists(home / "db" / "phase8" / "promoted_runs" / f"{day}.json")
    advice = load_json_if_exists(validated_advice_path(home, day))
    published = verified_publication(day, status, advice)
    if (not published or cohort.get("schema") != "matched_decisions.v1"
            or cohort.get("report_date") != day or cohort.get("published_at") != published.isoformat()
            or status["run_id"] != cohort.get("run_id") or status.get("comparison_status") != "validated"):
        return {}
    snapshot = status.get("replay_snapshot_capture") or {}
    if not clean_snapshot(status) or snapshot.get("snapshot_id") != cohort.get("snapshot_id"):
        cohort["learning_eligible"] = False
    return cohort


def settle_due(home: Path, as_of: str) -> dict:
    """Revisit all due, incomplete windows. Never roll the interval to a later price."""
    horizons = sorted({int(n) for n in load_review_config(home).get("review", {}).get("horizons", [1, 5, 20]) if int(n) > 0})
    counts = {"scored": 0, "pending_nav": 0, "calendar_unavailable": 0, "pending_benchmark": 0}
    cache = {}
    def history(path):
        if path not in cache:
            cache[path] = load_json_if_exists(path).get("items", [])
        return cache[path]
    for path in sorted((home / "db" / "decision_cohorts").glob("????-??-??.json")):
        day = path.stem
        if day >= as_of:
            continue
        cohort = current_cohort(home, day)
        if not cohort:
            continue
        target = home / "db" / "signal_settlements" / path.name
        previous = load_json_if_exists(target)
        if previous.get("as_of", "") > as_of:
            continue
        events = dict(previous.get("events") or {}) if previous.get("run_id") == cohort["run_id"] else {}
        for code, fund in cohort["funds"].items():
            for horizon in horizons:
                key = f"{code}:T+{horizon}"
                if events.get(key, {}).get("status") == "scored":
                    continue
                try:
                    start = effective_trade_date(day, cohort["published_at"][11:16],
                                                 cutoff_time=fund["cutoff"], agent_home=home)
                    end = add_trading_days(home, start, horizon)
                except TradingCalendarUnavailableError:
                    counts["calendar_unavailable"] += 1
                    continue
                if end > as_of:
                    continue
                actual = interval_return(history(fund_nav_history_path(home, code)), start, end)
                bm = fund.get("benchmark_key")
                benchmark = interval_return(history(benchmark_history_path(home, bm)), start, end) if bm else None
                status = "pending_nav" if actual is None else "pending_benchmark" if benchmark is None else "scored"
                counts[status] += 1
                events[key] = {"status": status, "fund_code": code, "horizon": f"T+{horizon}",
                               "effective_date": start, "evaluation_date": end, "known_on": as_of,
                               "actual_return_pct": actual, "benchmark_return_pct": benchmark,
                               "excess_return_pct": round(actual - benchmark, 4) if status == "scored" else None}
        if previous.get("events") != events or previous.get("run_id") != cohort["run_id"]:
            dump_json(target, {"run_id": cohort["run_id"], "as_of": as_of, "events": events})
    return counts


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-home")
    parser.add_argument("--date")
    args = parser.parse_args()
    home, day = resolve_agent_home(args.agent_home), resolve_date(args.date)
    counts = settle_due(home, day)
    dump_json(home / "db" / "settlement_status" / f"{day}.json",
              {"generated_at": timestamp_now(), "as_of": day, **counts})
    print(counts)


if __name__ == "__main__":
    main()
