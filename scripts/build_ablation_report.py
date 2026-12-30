"""build_ablation_report.py — §5/R3 消融评估 + R9 过拟合台账（WP-D）。

在历史产物上重建 L0–L4 层级（离线、不改主链路）：

- L0 纯量化基线：db/decision_shadow 的 quant_v2 影子档位。
- L1 = L0 + news/sentiment 调制：用当日 db/daily_scores 中该基金 news_breakdown
  的 score 合计，对 quant_score 做确定性重放调制（阈值与 score_funds 一致）。
- L2 = L1 + bull/bear 辩论：辩论后方向取自 db/action_debates 的裁判/提案；
  历史产物里拿不到分层状态时如实标 unavailable（需前向积累）。
- L3 = L2 + referee 与硬护栏：即 db/action_tickets 最终正式 ticket（llm_layer）。
- L4 = L3 + R10 先验：先验注入前后的差异无法从历史产物分离，标"需前向积累"。

每层输出：命中率、IC（T+1/T+5 衰减）、两种超额口径（no-trade 与基准超额）、
Brier/ECE、相对相邻层配对检验、成本敏感性（db/model_runs，拿不到标 unknown）、
判定结论（方案 §5 第 6 条）。每次运行经 overfit_guard.record_trial 记台账；
DSR/PBO 样本不足时标 insufficient。支持 --walk-forward-start。

降级：numpy/scipy 不可用时写 unavailable 产物并退出 0。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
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
from signal_samples import (
    build_samples,
    direction_from_shadow,
    hit_for,
    list_dates_in_dir,
)

REPORT_KIND = "ablation"
EXPERIMENT = "ablation_llm_vs_quant_v1"

DEFAULT_NEWS_DOWNGRADE = -8.0
DEFAULT_NEWS_UPGRADE = 6.0
SCORE_ADD_THRESHOLD = 70.0
SCORE_REDUCE_THRESHOLD = 40.0


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _safe_float(value: Any) -> float | None:
    try:
        if value in (None, "", "--"):
            return None
        parsed = float(value)
        return parsed if parsed == parsed and math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


# ---------------------------------------------------------------- 样本重建


def news_sum_by_code(agent_home: Path, base_date: str) -> dict[str, float]:
    payload = load_json_if_exists(agent_home / "db" / "daily_scores" / f"{base_date}.json")
    out: dict[str, float] = {}
    for item in payload.get("funds", []) or []:
        code = str(item.get("code") or "")
        if not code:
            continue
        total = 0.0
        for breakdown in item.get("news_breakdown", []) or []:
            score = _safe_float(breakdown.get("score"))
            if score is not None:
                total += score
        out[code] = round(total, 2)
    return out


def replay_l1(l0_samples: list[dict[str, Any]], agent_home: Path) -> tuple[list[dict[str, Any]], str]:
    """L1 = L0 叠加 news 调制的确定性重放。无 quant_score 时只做负面降级。"""
    rebuilt: list[dict[str, Any]] = []
    used_dates = set()
    for sample in l0_samples:
        base_date = sample["base_date"]
        news = news_sum_by_code(agent_home, base_date).get(sample["fund_code"])
        if news is None:
            continue
        used_dates.add(base_date)
        score = sample.get("score")
        if score is not None:
            l1_score = _clamp(float(score) + news)
            if l1_score >= SCORE_ADD_THRESHOLD:
                direction = "bullish"
            elif l1_score <= SCORE_REDUCE_THRESHOLD:
                direction = "bearish"
            else:
                direction = "hold"
        else:
            direction = sample["direction"]
            if direction == "bullish" and news <= DEFAULT_NEWS_DOWNGRADE:
                direction = "hold"
        excess = sample["excess_return_pct"]
        actual = sample["actual_return_pct"]
        hit, basis = hit_for(direction, excess, actual)
        if hit is None:
            continue
        rebuilt.append({**sample, "direction": direction, "hit": hit, "score": l1_score if score is not None else None, "source_ref": f"l1_replay:{sample['source_ref']}", "baseline_basis": basis})
    return rebuilt, f"replayed_on_dates={sorted(used_dates)}"


def _collect_verbs(node_outputs: dict[str, Any]) -> list[str]:
    verbs: list[str] = []
    stack = list(node_outputs.items()) if isinstance(node_outputs, dict) else []
    seen = 0
    while stack and seen < 200:
        seen += 1
        key, value = stack.pop(0)
        if isinstance(value, dict):
            stack.extend(value.items())
            continue
        if not isinstance(value, str):
            continue
        text = value.strip().lower()
        if text in {"add", "reduce", "hold", "switch_in", "switch_out", "observe", "avoid"}:
            verbs.append(text)
    return verbs


def debate_direction_map(agent_home: Path, base_date: str) -> tuple[dict[str, str], bool]:
    """从 db/action_debates/<date>.json 提取每只基金辩论后的方向。

    返回 {fund_code: direction}, parsed_any。历史结构不含分层状态时 parsed_any=False。
    """
    payload = load_json_if_exists(agent_home / "db" / "action_debates" / f"{base_date}.json")
    mapping: dict[str, str] = {}
    for debate in payload.get("debates", []) or []:
        if not isinstance(debate, dict):
            continue
        target = debate.get("target") or {}
        code = str(target.get("fund_code") or "")
        if not code:
            continue
        node_outputs = debate.get("node_outputs") or {}
        if not isinstance(node_outputs, dict):
            continue
        # 裁判/行动形成节点的提案优先于 bull/bear 各自立场。
        preferred = (
            node_outputs.get("debate_referee")
            or node_outputs.get("action_former")
            or node_outputs.get("referee_verdict")
            or {}
        )
        candidates = _collect_verbs(preferred if isinstance(preferred, dict) else {})
        if not candidates:
            candidates = _collect_verbs(node_outputs)
        if candidates:
            mapping[code] = direction_from_shadow(candidates[-1])
    return mapping, bool(mapping)


def replay_l2(l1_samples: list[dict[str, Any]], agent_home: Path) -> tuple[list[dict[str, Any]], str]:
    rebuilt: list[dict[str, Any]] = []
    any_parsed = False
    for sample in l1_samples:
        mapping, parsed = debate_direction_map(agent_home, sample["base_date"])
        any_parsed = any_parsed or parsed
        direction = mapping.get(sample["fund_code"], sample["direction"])
        excess = sample["excess_return_pct"]
        actual = sample["actual_return_pct"]
        hit, basis = hit_for(direction, excess, actual)
        if hit is None:
            continue
        rebuilt.append({**sample, "direction": direction, "hit": hit, "source_ref": f"l2_debate:{sample['source_ref']}", "baseline_basis": basis})
    return rebuilt, "debate_state_parsed" if any_parsed else "debate_layer_state_unavailable"


# ---------------------------------------------------------------- 指标


def layer_metrics(rows: list[dict[str, Any]], *, min_samples: int, warnings: list[str]) -> dict[str, Any]:
    n = len(rows)
    n_dates = len({r["base_date"] for r in rows})
    out: dict[str, Any] = {"n": n, "n_dates": n_dates, "status": "ok" if n_dates >= min_samples else "insufficient"}
    if n == 0:
        out["hit_rate"] = None
        return out
    hits = [1.0 if r["hit"] else 0.0 for r in rows if r.get("hit") is not None]
    excess = [direction_adjusted(r) for r in rows if r["excess_return_pct"] is not None]
    actuals = [{"bullish": 1, "bearish": -1, "hold": 0}[r["direction"]] * r["actual_return_pct"]
               for r in rows if r["actual_return_pct"] is not None]
    out["basis"] = "directional_signal_before_cost_not_portfolio_pnl"
    out["hit_rate"] = _mean(hits)
    out["avg_excess_vs_benchmark_pct"] = _mean(excess)
    out["avg_excess_no_trade_pct"] = _mean(actuals)
    out["n_by_horizon"] = {h: sum(1 for r in rows if r["horizon"] == h) for h in ("T+1", "T+5", "T+20")}
    out["horizons_with_data"] = sorted({r["horizon"] for r in rows})

    # IC：score 与未来超额的 Spearman 秩相关（T+1/T+5 衰减）
    ic_block: dict[str, Any] = {}
    try:
        import quant_stats
        for horizon in ("T+1", "T+5", "T+20"):
            paired = [
                (float(r["score"]), float(r["excess_return_pct"]))
                for r in rows
                if horizon == r["horizon"] and r["score"] is not None and r["excess_return_pct"] is not None
            ]
            if len(paired) >= 2:
                ic_block[horizon] = {
                    "ic": quant_stats.spearman_ic([p[0] for p in paired], [p[1] for p in paired]),
                    "n": len(paired),
                }
            else:
                ic_block[horizon] = {"ic": None, "n": len(paired)}
        out["ic"] = ic_block
    except Exception as exc:
        warnings.append(f"IC 不可用：{type(exc).__name__}: {exc}")
        out["ic"] = {h: {"ic": None, "n": 0} for h in ("T+1", "T+5", "T+20")}

    # Brier / ECE
    probs = [(r["prob"], 1.0 if r["hit"] else 0.0) for r in rows if r["prob"] is not None]
    if len(probs) >= min_samples:
        try:
            import quant_stats
            out["brier"] = quant_stats.brier_score([p[0] for p in probs], [p[1] for p in probs])
            out["ece"] = quant_stats.expected_calibration_error([p[0] for p in probs], [p[1] for p in probs])["ece"]
        except Exception as exc:
            warnings.append(f"消融校准不可用：{type(exc).__name__}: {exc}")
            out["brier"] = None
            out["ece"] = None
    else:
        out["brier"] = None
        out["ece"] = None
    return out


def direction_adjusted(row: dict) -> float:
    sign = {"bullish": 1, "bearish": -1, "hold": 0}[row["direction"]]
    return sign * float(row["excess_return_pct"])


def paired_compare(lhs: list[dict[str, Any]], rhs: list[dict[str, Any]], *, warnings: list[str]) -> dict[str, Any]:
    """同一 (fund, base_date, horizon) 配对的超额差检验。"""
    index = {(r["fund_code"], r["base_date"], r["horizon"]): r for r in lhs}
    by_day: dict[str, list[float]] = {}
    for row in rhs:
        other = index.get((row["fund_code"], row["base_date"], row["horizon"]))
        if other is None or other["excess_return_pct"] is None or row["excess_return_pct"] is None:
            continue
        by_day.setdefault(row["base_date"], []).append(direction_adjusted(row) - direction_adjusted(other))
    diffs = [sum(day) / len(day) for day in by_day.values()]
    result: dict[str, Any] = {"n_pairs": sum(map(len, by_day.values())), "n_dates": len(diffs),
                              "basis": "daily_directional_excess_signal_not_portfolio_return"}
    if len(diffs) < 2:
        result["paired_diff_test"] = None
        return result
    try:
        import quant_stats
        result["paired_diff_test"] = quant_stats.paired_diff_test(diffs, [0.0] * len(diffs))
    except Exception as exc:
        warnings.append(f"配对检验不可用：{type(exc).__name__}: {exc}")
        result["paired_diff_test"] = None
    return result


def cost_summary(agent_home: Path, start_date: str, end_date: str) -> dict[str, Any]:
    """db/model_runs/<date>/*.json 汇总 token/调用次数；拿不到标 unknown。"""
    base = agent_home / "db" / "model_runs"
    if not base.exists():
        return {"status": "unknown", "reason": "db/model_runs 不存在"}
    calls = 0
    tokens_in = 0
    tokens_out = 0
    for day_dir in sorted(base.glob("*/")):
        day = day_dir.name
        if start_date and day < start_date:
            continue
        if day > end_date:
            continue
        for path in day_dir.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            calls += 1
            tokens_in += int(payload.get("inputTokenCount") or 0)
            tokens_out += int(payload.get("outputTokenCount") or 0)
    if calls == 0:
        return {"status": "unknown", "reason": "窗口内无 model_runs 记录"}
    return {
        "status": "ok",
        "llm_calls": calls,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "window": {"start": start_date or "all", "end": end_date},
    }


# ---------------------------------------------------------------- 主流程


def build_ablation(agent_home: Path, report_date: str, *, walk_forward_start: str = "", min_samples: int = 20) -> dict[str, Any]:
    warnings: list[str] = []
    if not quant_available():
        payload = unavailable_payload(REPORT_KIND, report_date, "numpy/scipy 未安装或 OKRA_QUANT_DISABLE=1，消融评估不可用")
        payload["warnings"] = [payload["reason"]]
        return payload

    samples = build_samples(agent_home, report_date=report_date, start_date=walk_forward_start)
    l0 = [r for r in samples if r["rule_set"] == "quant_v2"]
    l3 = [r for r in samples if r["rule_set"] == "llm_layer" or
          (r["rule_set"] == "legacy" and r.get("source_ref", "").startswith("validated:"))]

    layers: dict[str, Any] = {}

    layers["L0"] = {
        "description": "纯量化基线：quant_v2 影子档位（db/decision_shadow）",
        "reconstruction": {"method": "decision_shadow.quant_v2", "available": bool(l0)},
        "metrics": layer_metrics(l0, min_samples=min_samples, warnings=warnings),
    }

    l1, l1_note = replay_l1(l0, agent_home)
    layers["L1"] = {
        "description": "L0 + news/sentiment 情绪特征调制",
        "reconstruction": {"method": "quant_score + daily_scores.news_breakdown 确定性重放", "note": l1_note, "available": bool(l1)},
        "metrics": layer_metrics(l1, min_samples=min_samples, warnings=warnings),
    }

    l2, l2_note = replay_l2(l1, agent_home)
    l2_available = l2_note == "debate_state_parsed" and bool(l2)
    layers["L2"] = {
        "description": "L1 + bull/bear 辩论",
        "reconstruction": {
            "method": "在 L1 重放样本上叠加 db/action_debates 裁判方向",
            "note": l2_note,
            "available": l2_available,
            "note_extra": "历史产物未持久化辩论前/后分层状态时该层 unavailable，需前向积累",
        },
        "metrics": layer_metrics(l2, min_samples=min_samples, warnings=warnings) if l2_available else {"n": 0, "status": "unavailable"},
    }

    layers["L3"] = {
        "description": "L2 + referee 裁决与硬护栏收紧（最终正式 ticket）",
        "reconstruction": {"method": "同轮校验建议" if any(r.get("source_ref", "").startswith("validated:") for r in l3) else "历史票据代理（未验证）", "available": bool(l3)},
        "metrics": layer_metrics(l3, min_samples=min_samples, warnings=warnings),
    }

    layers["L4"] = {
        "description": "L3 + R10 结构化记忆先验",
        "reconstruction": {"method": "unavailable", "note": "先验注入前后差异无法从历史产物分离，需前向积累", "available": False},
        "metrics": {"n": 0, "status": "unavailable", "note": "需前向积累"},
    }

    # —— 相邻层配对检验 ——
    comparisons: dict[str, Any] = {}
    for name, upper, lower in (("L3_vs_L1", l3, l1), ("L3_vs_L0", l3, l0), ("L2_vs_L1", l2 if l2_available else [], l1)):
        comparisons[name] = paired_compare(lower, upper, warnings=warnings)

    # T+5 专项：判定辩论增益（方案 §5 第 6 条）
    l1_t5 = [r for r in l1 if r["horizon"] == "T+5"]
    l3_t5 = [r for r in l3 if r["horizon"] == "T+5"]
    l1_metrics = layer_metrics(l1_t5, min_samples=min_samples, warnings=warnings)
    l3_metrics = layer_metrics(l3_t5, min_samples=min_samples, warnings=warnings)
    t5_pair = paired_compare(l1_t5, l3_t5, warnings=warnings)
    verdict = "样本不足"
    if t5_pair["n_dates"] >= min_samples and t5_pair.get("paired_diff_test"):
        p_value = t5_pair["paired_diff_test"].get("p_value")
        mean_diff = t5_pair["paired_diff_test"].get("mean_diff")
        if p_value is not None and p_value < 0.05 and (mean_diff or 0) > 0:
            verdict = "T+5 方向评分日均差为正，重叠窗口与多重检验尚待验证"
        else:
            verdict = "T+5 暂无充分的正向增益证据"

    cost = cost_summary(agent_home, walk_forward_start, report_date)
    cost_per_bp: dict[str, Any] = {"llm_layer": "unknown"}
    if cost.get("status") == "ok" and (l3_metrics.get("avg_excess_vs_benchmark_pct") or 0) > 0:
        excess_bp = abs(float(l3_metrics["avg_excess_vs_benchmark_pct"])) * 100.0
        if excess_bp > 0:
            cost_per_bp = {
                "llm_layer": {
                    "tokens_per_100bp_excess": round(cost["input_tokens"] + cost["output_tokens"], 1) / excess_bp * 100.0,
                    "calls_per_100bp_excess": round(cost["llm_calls"] / excess_bp * 100.0, 2),
                }
            }

    # —— R9 过拟合台账：record_trial + DSR/PBO ——
    ledger: dict[str, Any] = {"status": "not_recorded", "trials": []}
    dsr: dict[str, Any] = {"status": "insufficient"}
    try:
        import overfit_guard
        for layer_name, block in layers.items():
            metrics = dict(block.get("metrics") or {})
            overfit_guard.record_trial(agent_home, EXPERIMENT, layer_name, metrics)
            ledger["trials"].append({"layer": layer_name, "recorded": True})
        ledger["status"] = "recorded"
        ledger["ledger_path"] = "db/overfit_ledger/ledger.jsonl"
        # DSR/PBO 需要分层收益矩阵；历史样本不足且无 per-fold 收益 → 标 insufficient。
        dsr = {"status": "insufficient", "reason": "缺乏分层逐期收益矩阵与尝试变体数，需前向积累"}
    except ImportError:
        ledger["status"] = "unavailable"
        ledger["reason"] = "overfit_guard 模块暂未就绪，台账未写入"
        warnings.append(ledger["reason"])
    except Exception as exc:  # 台账失败不得阻断报告
        ledger["status"] = "error"
        ledger["reason"] = f"{type(exc).__name__}: {exc}"
        warnings.append(ledger["reason"])

    return {
        "schema_version": "quant.v1",
        "kind": REPORT_KIND,
        "report_date": report_date,
        "status": "ok",
        "generated_at": timestamp_now(),
        "warnings": warnings,
        "sample_window": {"walk_forward_start": walk_forward_start or "all_available", "report_date": report_date},
        "layers": layers,
        "pairwise": comparisons,
        "t5_verdict": {
            "rule": "§5.6：L3 相对 L1 的 T+5 超额配对 p<0.05 且均值差>0 → 显著；n 不足 → 样本不足",
            "l1_t5": l1_metrics,
            "l3_t5": l3_metrics,
            "pair": t5_pair,
            "verdict": verdict,
        },
        "cost": {"model_runs": cost, "cost_per_bp_excess": cost_per_bp},
        "overfit_guard": {"experiment": EXPERIMENT, "ledger": ledger, "dsr_pbo": dsr},
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build L0-L4 ablation report (LLM vs quant baseline).")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", required=True, help="Report date YYYY-MM-DD.")
    parser.add_argument("--walk-forward-start", default="", help="Optional inclusive start date YYYY-MM-DD (walk-forward).")
    parser.add_argument("--min-samples", type=int, default=20, help="Minimum samples per group (default 20).")
    parser.add_argument("--strict", action="store_true", help="Return non-zero on degraded products.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date)
    payload = build_ablation(agent_home, report_date, walk_forward_start=args.walk_forward_start, min_samples=args.min_samples)
    path = agent_home / "db" / "ablation" / f"{report_date}.json"
    dump_json(path, payload)
    print(f"ablation: status={payload.get('status')} verdict={payload.get('t5_verdict', {}).get('verdict', '')} -> {path}")


if __name__ == "__main__":
    main()
