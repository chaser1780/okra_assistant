"""build_signal_stats.py — R2 跨样本统计与置信度校准（WP-D）。

按 direction × confidence_tier × size_tier × category × horizon 分组统计：
命中率、平均超额、IR、n、bootstrap CI、Brier、ECE 与校准分箱。

数据来源（全部复用已结算产物，不重新算净值）：
- db/action_tickets（llm_layer）、db/decision_shadow（legacy / quant_v2 shadow）；
- 样本结算标签复用 db/outcome_events 的 scored 事件（T+1/T+5、基准超额、hit
  口径与 evaluate_action_ticket_outcomes.py 一致）。

无前视：只使用 scoring_status == "scored" 且 evaluation_date <= report_date 的样本。
长期性原则：明线统计只评估交易信号（短期档位），不对基金长期价值下结论；
暗线（db/long_horizon_judgments，季度 horizon）单独分区统计。

降级：numpy/scipy 不可用（或 OKRA_QUANT_DISABLE=1）时写 status=unavailable
产物并退出 0，不阻断每日主链路。

用法：
    python build_signal_stats.py --agent-home <dir> --date YYYY-MM-DD [--strict]
"""

from __future__ import annotations

import argparse
import math
import sys
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any

from common import (
    dump_json,
    load_json_if_exists,
    resolve_agent_home,
    resolve_date,
    timestamp_now,
)
from quant_runtime import quant_available, unavailable_payload
from signal_samples import build_dark_samples, build_samples, DEFAULT_TIER_PROB_MAP

DEFAULT_MIN_SAMPLES = 20
DEFAULT_N_BINS = 10
REPORT_KIND = "signal_stats"


def load_evaluation_config(agent_home: Path) -> dict[str, Any]:
    """读取 config/quant.toml [evaluation]；缺失用代码内默认值。"""
    cfg: dict[str, Any] = {
        "min_samples": DEFAULT_MIN_SAMPLES,
        "n_bins": DEFAULT_N_BINS,
        "tier_prob_map": dict(DEFAULT_TIER_PROB_MAP),
        "confidence_tier_low_below": 0.6,
        "confidence_tier_high_at": 0.75,
        "bootstrap_n_boot": 2000,
    }
    path = agent_home / "config" / "quant.toml"
    if not path.exists():
        return cfg
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return cfg
    section = payload.get("evaluation") if isinstance(payload, dict) else None
    if not isinstance(section, dict):
        return cfg
    for key in ("min_samples", "n_bins", "bootstrap_n_boot"):
        value = section.get(key)
        if isinstance(value, (int, float)) and value >= 1:
            cfg[key] = int(value)
    for key in ("confidence_tier_low_below", "confidence_tier_high_at"):
        value = section.get(key)
        if isinstance(value, (int, float)):
            cfg[key] = float(value)
    tier_map = section.get("tier_prob_map")
    if isinstance(tier_map, dict):
        cleaned = {str(k): float(v) for k, v in tier_map.items() if isinstance(v, (int, float))}
        if cleaned:
            cfg["tier_prob_map"] = cleaned
    return cfg


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _std(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    avg = sum(values) / len(values)
    var = sum((v - avg) ** 2 for v in values) / (len(values) - 1)
    return math.sqrt(var) if var >= 0 else None


def walk_forward(rows: list[dict], minimum: int, bins: int) -> dict:
    """Predict with the expanding group hit rate, strictly before decision day."""
    from quant_stats import brier_score, expected_calibration_error

    def known_on(row):
        return max(row["evaluation_date"], row.get("known_on", ""))
    matured = sorted(rows, key=known_on)
    seen = hits = 0
    trained_days, evaluated_days = set(), set()
    preds, actual = [], []
    for row in sorted(rows, key=lambda r: r["base_date"]):
        while seen < len(matured) and known_on(matured[seen]) < row["base_date"]:
            hits += int(matured[seen]["hit"])
            trained_days.add(matured[seen]["base_date"])
            seen += 1
        if len(trained_days) >= minimum:
            evaluated_days.add(row["base_date"])
            preds.append(hits / seen)
            actual.append(int(row["hit"]))
    result = {"n": len(preds), "status": "insufficient", "method": "prior_settled_group_rate"}
    result["n_dates"] = len(evaluated_days)
    if len(evaluated_days) >= minimum:
        result.update(status="ok", brier=brier_score(preds, actual),
                      ece=expected_calibration_error(preds, actual, n_bins=bins)["ece"])
    return result


def group_stats(group_key: dict[str, Any], rows: list[dict[str, Any]], cfg: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    n = len(rows)
    n_dates = len({row["base_date"] for row in rows})
    paired = any(row.get("source_ref", "").startswith("validated:") for row in rows)
    sufficient = (n_dates if paired else n) >= cfg["min_samples"]
    result: dict[str, Any] = {
        **group_key,
        "n": n,
        "n_dates": n_dates,
        "status": "ok" if sufficient else "insufficient",
    }
    if n == 0:
        return result
    hits = [1.0 if row["hit"] else 0.0 for row in rows]
    sign = -1 if group_key.get("direction") == "bearish" else 1
    excesses = [sign * row["excess_return_pct"] for row in rows if row["excess_return_pct"] is not None]
    result["excess_basis"] = "directional_before_cost"
    probs = [(row["prob"], 1.0 if row["hit"] else 0.0) for row in rows if row["prob"] is not None]

    hit_rate = _mean(hits)
    result["hit_rate"] = hit_rate
    result["avg_excess_pct"] = _mean(excesses)
    result["n_excess"] = len(excesses)
    result["bootstrap_ci_excess"] = None
    result["probability_basis"] = "uncalibrated_score_diagnostic_only"
    result["walk_forward"] = walk_forward(rows, cfg["min_samples"], cfg["n_bins"])
    std_excess = _std(excesses)
    result["ir"] = (result["avg_excess_pct"] / std_excess) if (std_excess not in (None, 0.0)) else None

    if not sufficient:
        result["note"] = f"{n} 条样本覆盖 {n_dates} 个决策日，未达到 min_samples {cfg['min_samples']}，只列点估计"
        return result

    # —— 以下重统计量走 WP-A quant_stats（numpy/scipy 延迟导入）——
    try:
        import quant_stats  # 延迟导入：缺模块时降级而非崩溃
        by_date = defaultdict(list)
        for row in rows:
            if row["excess_return_pct"] is not None:
                by_date[row["base_date"]].append(sign * row["excess_return_pct"])
        result["n_excess_dates"] = len(by_date)
        result["ci_basis"] = "equal_weight_decision_dates"
        if len(by_date) >= max(2, cfg["min_samples"]):
            result["bootstrap_ci_excess"] = quant_stats.bootstrap_ci(
                [_mean(v) for v in by_date.values()], stat="mean", n_boot=cfg["bootstrap_n_boot"], seed=0
            )
    except Exception as exc:  # ImportError / ValueError / QuantUnavailable
        warnings.append(f"bootstrap_ci 不可用：{type(exc).__name__}: {exc}")
        result["bootstrap_ci_excess"] = None

    if len(probs) >= cfg["min_samples"]:
        p_list = [item[0] for item in probs]
        o_list = [item[1] for item in probs]
        try:
            import quant_stats
            result["brier"] = quant_stats.brier_score(p_list, o_list)
            result["ece"] = quant_stats.expected_calibration_error(p_list, o_list, n_bins=cfg["n_bins"])["ece"]
            result["calibration"] = quant_stats.expected_calibration_error(p_list, o_list, n_bins=cfg["n_bins"])
            result["calibration_n"] = len(probs)
        except Exception as exc:
            warnings.append(f"校准统计不可用：{type(exc).__name__}: {exc}")
            result["brier"] = None
            result["ece"] = None
    else:
        result["brier"] = None
        result["ece"] = None
        result["calibration"] = {"ece": None, "bins": []}
        result["calibration_n"] = 0
    return result


def build_report(agent_home: Path, report_date: str, *, start_date: str = "") -> dict[str, Any]:
    warnings: list[str] = []
    cfg = load_evaluation_config(agent_home)

    if not quant_available():
        payload = unavailable_payload(REPORT_KIND, report_date, "numpy/scipy 未安装或 OKRA_QUANT_DISABLE=1，跨样本统计不可用")
        payload["warnings"] = [payload["reason"]]
        return payload

    samples = build_samples(agent_home, report_date=report_date, start_date=start_date, tier_prob_map=cfg["tier_prob_map"])
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in samples:
        if row.get("hit") is None:
            continue
        key = (
            row["rule_set"],
            row["direction"],
            row["confidence_tier"],
            row["size_tier"],
            row["category"],
            row["horizon"],
            row["baseline_basis"],
        )
        groups[key].append(row)

    group_rows = []
    for key in sorted(groups):
        rule_set, direction, confidence_tier, size_tier, category, horizon, baseline = key
        group_rows.append(
            group_stats(
                {
                    "rule_set": rule_set,
                    "direction": direction,
                    "confidence_tier": confidence_tier,
                    "size_tier": size_tier,
                    "category": category,
                    "horizon": horizon,
                    "baseline_basis": baseline,
                },
                groups[key],
                cfg,
                warnings,
            )
        )

    by_rule: dict[str, Any] = {}
    for rule_set in ("legacy", "quant_v2", "llm_layer"):
        rows = [r for r in samples if r["rule_set"] == rule_set]
        by_rule[rule_set] = {
            "n_scored_signals": sum(r.get("hit") is not None for r in rows),
            "n_dates": len({r["base_date"] for r in rows if r.get("hit") is not None}),
            "n_observations": len(rows),
            "n_by_horizon": {h: sum(1 for r in rows if r["horizon"] == h) for h in ("T+1", "T+5", "T+20")},
            "n_directional": sum(1 for r in rows if r["direction"] in ("bullish", "bearish")),
        }

    dark_rows = build_dark_samples(agent_home, report_date=report_date)
    dark_groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for row in dark_rows:
        dark_groups[(row["rule_set"], row["direction"], row["category"])].append(row)
    dark_group_list = []
    for key in sorted(dark_groups):
        rule_set, direction, category = key
        dark_group_list.append(
            group_stats(
                {"rule_set": rule_set, "direction": direction, "category": category, "horizon": "quarter", "line": "dark"},
                dark_groups[key],
                cfg,
                warnings,
            )
        )

    return {
        "schema_version": "quant.v1",
        "kind": REPORT_KIND,
        "report_date": report_date,
        "status": "ok",
        "generated_at": timestamp_now(),
        "warnings": warnings,
        "config": {
            "min_samples": cfg["min_samples"],
            "n_bins": cfg["n_bins"],
            "probability_mapping": (
                "原始 Brier 和 ECE 仅诊断置信分或档位映射。walk_forward 只用决策日前已结算的同组历史命中率。"
            ),
            "confidence_tier_bounds": {
                "low_below": cfg["confidence_tier_low_below"],
                "high_at": cfg["confidence_tier_high_at"],
            },
            "lookahead_policy": "只使用已结算样本，同轮对照还要求实际取得日期 known_on 不晚于统计日",
            "long_term_principle": "明线只评估短期交易信号命中率，不据此评价基金长期价值",
        },
        "sample_window": {"start_date": start_date or "all_available", "report_date": report_date},
        "bright_line": {"by_rule_set": by_rule, "groups": group_rows},
        "dark_line": {
            "note": "暗线为季度 horizon 长期判断（db/long_horizon_judgments），样本量天然偏小，不足时如实标注",
            "groups": dark_group_list,
        },
    }


def write_report(agent_home: Path, report_date: str, *, start_date: str = "") -> Path:
    payload = build_report(agent_home, report_date, start_date=start_date)
    path = agent_home / "db" / "signal_stats" / f"{report_date}.json"
    dump_json(path, payload)
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build cross-sample signal stats and calibration report.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", required=True, help="Report date YYYY-MM-DD; only settled samples up to this date are used.")
    parser.add_argument("--start-date", default="", help="Optional walk-forward inclusive start date YYYY-MM-DD.")
    parser.add_argument("--strict", action="store_true", help="Return non-zero on degraded products (default: always exit 0).")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date)
    path = write_report(agent_home, report_date, start_date=args.start_date)
    payload = load_json_if_exists(path)
    print(f"signal_stats: status={payload.get('status')} -> {path}")


if __name__ == "__main__":
    main()
