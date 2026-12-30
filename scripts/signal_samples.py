"""signal_samples.py — R2/R10 统一"信号样本"重建层（WP-D 内部共享）。

把三类历史产物转成统一的已结算信号样本，供 build_signal_stats /
build_ablation_report / sync_signal_memory 共用：

0. 0.2.2 正式运行只读取同轮 decision_cohorts 和 signal_settlements，不按方向筛选。
1. ``db/action_tickets/<date>.json`` —— 历史离线 fixture 使用的票据代理，不能用于正式消融。
2. ``db/decision_shadow/<date>.json`` —— legacy 与 quant_v2 两套影子档位（契约 §3）。
3. 样本结算一律复用 ``db/outcome_events`` 中已 scored 的事件：
   按 (fund_code, base_date, horizon) 对齐，不重新计算净值收益，
   从而保证"同一套 outcome 标签"（T+1/T+5、基准超额、hit 定义见
   evaluate_action_ticket_outcomes.py 的 relative_learning_signal）。

无前视纪律：只采用 scoring_status == "scored" 且 evaluation_date <= report_date 的事件。

纯标准库实现，不 import numpy/scipy。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from common import load_json_if_exists

HORIZONS = ("T+1", "T+5", "T+20")

BULLISH_VERBS = {"add", "scheduled_dca", "switch_in"}
BEARISH_VERBS = {"reduce", "switch_out"}
HOLD_VERBS = {"hold"}

_SHADOW_BULLISH = {"add", "switch_in", "buy", "long", "up", "positive", "bullish"}
_SHADOW_BEARISH = {"reduce", "switch_out", "sell", "short", "down", "negative", "bearish"}
_SHADOW_HOLD = {"hold", "none", "observe", "avoid", "neutral", ""}

DEFAULT_TIER_PROB_MAP = {"small": 0.55, "medium": 0.65, "large": 0.75, "none": 0.5}


def direction_from_verb(action_verb: str) -> str:
    verb = str(action_verb or "").strip().lower()
    if verb in BULLISH_VERBS:
        return "bullish"
    if verb in BEARISH_VERBS:
        return "bearish"
    return "hold"


def direction_from_shadow(raw: str) -> str:
    value = str(raw or "").strip().lower()
    if value in _SHADOW_BULLISH:
        return "bullish"
    if value in _SHADOW_BEARISH:
        return "bearish"
    return "hold"


def hit_for(direction: str, excess: float | None, actual: float | None) -> tuple[bool | None, str]:
    """方向感知命中：与 relative_learning_signal 口径一致（减仓方向取反）。

    返回 (hit, basis)。excess 优先；excess 缺失时退化为 no-trade 基准（actual）。
    两者都没有时返回 (None, "missing")。
    """
    if direction == "bullish":
        if excess is not None:
            return excess > 0.0, "benchmark_excess"
        if actual is not None:
            return actual > 0.0, "no_trade"
        return None, "missing"
    if direction == "bearish":
        if excess is not None:
            return excess < 0.0, "benchmark_excess"
        if actual is not None:
            return actual < 0.0, "no_trade"
        return None, "missing"
    # hold：持有底仓/空仓观望，上涨视为"拿对了"（hold_existing_position_positive）。
    if excess is not None:
        return excess > 0.0, "benchmark_excess"
    if actual is not None:
        return actual > 0.0, "no_trade"
    return None, "missing"


def confidence_tier_from_value(confidence: float | None, *, low_below: float = 0.6, high_at: float = 0.75) -> str:
    if confidence is None:
        return "unknown"
    if confidence < low_below:
        return "low"
    if confidence >= high_at:
        return "high"
    return "medium"


def prob_from_confidence(
    confidence: float | None,
    size_tier: str = "",
    tier_prob_map: dict[str, float] | None = None,
) -> float | None:
    """置信度 → 概率映射：ticket 自带 confidence 时直接用作概率；否则按档位映射。"""
    if confidence is not None and 0.0 < confidence <= 1.0:
        return float(confidence)
    mapping = tier_prob_map or DEFAULT_TIER_PROB_MAP
    tier = str(size_tier or "").strip().lower()
    value = mapping.get(tier)
    return float(value) if value is not None else None


def list_dates_in_dir(directory: Path) -> list[str]:
    if not directory.exists():
        return []
    dates = []
    for path in sorted(directory.glob("*.json")):
        stem = path.stem
        # outcome 文件名形如 2026-05-21__T+5.json
        stem = stem.split("__", 1)[0]
        if len(stem) == 10 and stem[4] == "-" and stem[7] == "-":
            dates.append(stem)
    return sorted(set(dates))


def outcome_events_dir(agent_home: Path) -> Path:
    return agent_home / "db" / "outcome_events"


def decision_shadow_dir(agent_home: Path) -> Path:
    return agent_home / "db" / "decision_shadow"


def long_horizon_dir(agent_home: Path) -> Path:
    return agent_home / "db" / "long_horizon_judgments"


def load_outcome_index(agent_home: Path, *, report_date: str, horizons: tuple[str, ...] = HORIZONS) -> dict[tuple[str, str, str, str], dict[str, Any]]:
    """已结算事件索引：key=(base_date, horizon, fund_code, action_verb) → event dict。

    只保留 scoring_status == "scored" 且 evaluation_date <= report_date 的事件（无前视）。
    同一 key 多条（理论上不该发生）时取 evaluation_date 最新者。
    """
    index: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    base_dir = outcome_events_dir(agent_home)
    for horizon in horizons:
        safe_horizon = str(horizon).replace("/", "_").replace("\\", "_").replace(":", "_")
        for path in sorted(base_dir.glob(f"*__{safe_horizon}.json")):
            payload = load_json_if_exists(path)
            for event in payload.get("events", []) or []:
                if not isinstance(event, dict):
                    continue
                if event.get("scoring_status") != "scored":
                    continue
                eval_date = str(event.get("evaluation_date") or "")
                used = str((event.get("official_nav_end") or {}).get("evaluation_date_used") or "")
                if not eval_date or max(eval_date, used) > report_date:
                    continue
                base_date = str(event.get("base_date") or "")
                if not base_date or eval_date < base_date:
                    continue
                eval_date = max(eval_date, used)
                event = {**event, "evaluation_date": eval_date}
                code = str(event.get("fund_code") or "")
                verb = str(event.get("action_verb") or "")
                key = (base_date, str(horizon), code, verb)
                existing = index.get(key)
                if existing is None or eval_date >= str(existing.get("evaluation_date") or ""):
                    index[key] = event
    return index


def _safe_float(value: Any) -> float | None:
    try:
        if value in (None, "", "--"):
            return None
        parsed = float(value)
        return parsed if parsed == parsed and parsed not in (float("inf"), float("-inf")) else None
    except (TypeError, ValueError):
        return None


def matched_samples(home, report_date, horizons, start_date):
    """Only a realized, identical NAV interval can support a paired live comparison."""
    from decision_settlement import current_cohort
    rows = []
    directory = home / "db" / "signal_settlements"
    for day in list_dates_in_dir(directory):
        if day < start_date or day >= report_date:
            continue
        cohort = current_cohort(home, day)
        result = load_json_if_exists(directory / f"{day}.json")
        if not cohort or result.get("run_id") != cohort["run_id"]:
            continue
        for event in result["events"].values():
            code = event["fund_code"]
            if (event["status"] != "scored" or event["horizon"] not in horizons
                    or not day <= event["effective_date"] < event["evaluation_date"] <= report_date
                    or event["known_on"] > report_date):
                continue
            pair = cohort["funds"][code]
            for rule in ("legacy", "quant_v2"):
                block = pair[rule]
                direction = direction_from_shadow(block["direction"])
                hit, baseline = hit_for(direction, event["excess_return_pct"], event["actual_return_pct"])
                confidence = block.get("confidence")
                tier = confidence if confidence in ("high", "medium", "low") else confidence_tier_from_value(_safe_float(confidence))
                rows.append({**event, "base_date": day, "direction": direction,
                             "rule_set": rule, "line": "bright", "category": pair["category"],
                             "confidence_tier": tier, "size_tier": block["size_tier"],
                             "score": _safe_float(block.get("quant_score")), "prob": None,
                             "hit": hit if direction != "hold" else None, "baseline_basis": baseline,
                             "learning_eligible": cohort.get("learning_eligible") is True,
                             "source_ref": f"validated:{day}:{code}:{rule}:{cohort['run_id']}"})
    return rows


def build_samples(
    agent_home: Path,
    *,
    report_date: str,
    horizons: tuple[str, ...] = HORIZONS,
    start_date: str = "",
    tier_prob_map: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """重建全部三类 rule_set 的已结算信号样本。

    返回样本列表（未做 min_samples 分组过滤，分组在调用方完成）：
    {rule_set, fund_code, category, direction, confidence_tier, size_tier, horizon,
     line, base_date, evaluation_date, excess_return_pct, actual_return_pct,
     prob, hit, score, source_ref, baseline_basis}
    """
    import os
    if ((agent_home / "db" / "decision_cohorts").exists() or os.environ.get("OKRA_ANALYSIS_RUN_ID")
            or (agent_home / "db" / "phase8" / "promoted_runs").exists()):
        return matched_samples(agent_home, report_date, horizons, start_date)
    outcome_index = load_outcome_index(agent_home, report_date=report_date, horizons=horizons)
    samples: list[dict[str, Any]] = []

    # Compatibility only for offline, pre-migration fixture/replay directories.
    # ---------- 1) llm_layer：历史 tickets ----------
    tickets_dir = agent_home / "db" / "action_tickets"
    for base_date in list_dates_in_dir(tickets_dir):
        if base_date > report_date or (start_date and base_date < start_date):
            continue
        ticket_payload = load_json_if_exists(tickets_dir / f"{base_date}.json")
        for ticket_index, ticket in enumerate(ticket_payload.get("tickets", []) or []):
            if not isinstance(ticket, dict):
                continue
            code = str(ticket.get("fund_code") or "")
            if not code:
                continue
            verb = str(ticket.get("action_verb") or "")
            direction = direction_from_verb(verb)
            category = str(ticket.get("category") or "").strip() or "unknown"
            confidence = _safe_float(ticket.get("confidence"))
            size_tier = _size_tier_from_ticket(ticket)
            for horizon in horizons:
                event = outcome_index.get((base_date, horizon, code, verb))
                if event is None:
                    continue
                excess = _safe_float(event.get("excess_return_pct"))
                actual = _safe_float(event.get("actual_return_pct"))
                hit, basis = hit_for(direction, excess, actual)
                if hit is None:
                    continue
                samples.append(
                    {
                        "rule_set": "llm_layer",
                        "fund_code": code,
                        "category": category,
                        "direction": direction,
                        "confidence_tier": confidence_tier_from_value(confidence),
                        "size_tier": size_tier,
                        "horizon": horizon,
                        "line": "bright",
                        "base_date": base_date,
                        "evaluation_date": str(event.get("evaluation_date") or base_date),
                        "excess_return_pct": excess,
                        "actual_return_pct": actual,
                        "prob": prob_from_confidence(confidence, size_tier, tier_prob_map),
                        "hit": hit,
                        "score": confidence,
                        "source_ref": f"ticket:{base_date}:{code}:{verb}:{ticket_index + 1:03d}",
                        "baseline_basis": basis,
                    }
                )

    # ---------- 2) legacy / quant_v2：decision_shadow ----------
    shadow_dir = decision_shadow_dir(agent_home)
    for base_date in list_dates_in_dir(shadow_dir):
        if base_date > report_date or (start_date and base_date < start_date):
            continue
        shadow = load_json_if_exists(shadow_dir / f"{base_date}.json")
        if str(shadow.get("status") or "") not in ("ok", "", "shadow_only"):
            continue
        funds = shadow.get("funds", []) or []
        if isinstance(funds, dict):
            funds = [dict(item, fund_code=code) for code, item in funds.items() if isinstance(item, dict)]
        for item in funds:
            if not isinstance(item, dict):
                continue
            code = str(item.get("fund_code") or item.get("code") or "")
            if not code:
                continue
            category = str(item.get("category") or "").strip() or "unknown"
            for rule_set, block_key in (("legacy", "legacy"), ("quant_v2", "quant_v2")):
                block = item.get(block_key)
                if (not isinstance(block, dict) or block.get("available") is False
                        or block.get("direction") in (None, "", "unknown")):
                    continue
                direction = direction_from_shadow(block.get("direction"))
                size_tier = str(block.get("size_tier") or "").strip().lower() or "unknown"
                confidence = _safe_float(block.get("confidence"))
                tier = str(block.get("confidence") or "")
                if tier not in {"low", "medium", "high"}:
                    tier = confidence_tier_from_value(confidence)
                score = _safe_float(block.get("quant_score")) if rule_set == "quant_v2" else _safe_float(block.get("score"))
                for horizon in horizons:
                    event = outcome_index.get((base_date, horizon, code, _shadow_direction_to_verb(direction)))
                    if event is None:
                        continue
                    excess = _safe_float(event.get("excess_return_pct"))
                    actual = _safe_float(event.get("actual_return_pct"))
                    hit, basis = hit_for(direction, excess, actual)
                    if hit is None:
                        continue
                    samples.append(
                        {
                            "rule_set": rule_set,
                            "fund_code": code,
                            "category": category,
                            "direction": direction,
                            "confidence_tier": tier,
                            "size_tier": size_tier,
                            "horizon": horizon,
                            "line": "bright",
                            "base_date": base_date,
                            "evaluation_date": str(event.get("evaluation_date") or base_date),
                            "excess_return_pct": excess,
                            "actual_return_pct": actual,
                            "prob": prob_from_confidence(confidence, size_tier, tier_prob_map),
                            "hit": hit,
                            "score": score if score is not None else confidence,
                            "source_ref": f"shadow:{base_date}:{code}:{rule_set}",
                            "baseline_basis": basis,
                        }
                    )

    return samples


def _shadow_direction_to_verb(direction: str) -> str:
    if direction == "bullish":
        return "add"
    if direction == "bearish":
        return "reduce"
    return "hold"


def _size_tier_from_ticket(ticket: dict[str, Any]) -> str:
    size_bucket = str(ticket.get("size_bucket") or "").strip().lower()
    if size_bucket in {"small", "medium", "large", "none"}:
        return size_bucket
    percent = _safe_float(ticket.get("percent_of_position"))
    if percent is not None:
        if percent <= 0.001:
            return "none"
        if percent <= 0.15:
            return "small"
        if percent <= 0.35:
            return "medium"
        return "large"
    return "unknown"


def build_dark_samples(agent_home: Path, *, report_date: str, horizons: tuple[str, ...] = ("quarter",)) -> list[dict[str, Any]]:
    """§6 暗线：db/long_horizon_judgments（WP-C 产出，horizon=quarter）。

    暗线样本不足时调用方如实标注；这里只做搬运与无前视过滤。
    """
    del horizons  # 暗线固定季度 horizon；保留参数仅为接口对称。
    dark: list[dict[str, Any]] = []
    base_dir = long_horizon_dir(agent_home)
    for base_date in list_dates_in_dir(base_dir):
        if base_date > report_date:
            continue
        payload = load_json_if_exists(base_dir / f"{base_date}.json")
        for item in payload.get("judgments", []) or payload.get("items", []) or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("fund_code") or "")
            if not code:
                continue
            long_view = str(item.get("long_view") or "").strip().lower()
            direction = {"positive": "bullish", "negative": "bearish"}.get(long_view, "hold")
            excess = _safe_float(item.get("excess_return_pct"))
            hit, basis = hit_for(direction, excess, _safe_float(item.get("actual_return_pct")))
            settled = str(item.get("evaluation_date") or "")
            if (hit is None or not base_date <= settled <= report_date
                    or item.get("scoring_status", "scored") != "scored"):
                continue
            dark.append(
                {
                    "rule_set": str(item.get("rule_set") or "llm_layer"),
                    "fund_code": code,
                    "category": str(item.get("category") or "unknown"),
                    "direction": direction,
                    "confidence_tier": str(item.get("confidence_tier") or "unknown"),
                    "size_tier": "n_a",
                    "horizon": "quarter",
                    "line": "dark",
                    "base_date": base_date,
                    "evaluation_date": str(item.get("evaluation_date") or ""),
                    "excess_return_pct": excess,
                    "actual_return_pct": _safe_float(item.get("actual_return_pct")),
                    "prob": None,
                    "hit": hit,
                    "score": None,
                    "source_ref": f"long_view:{base_date}:{code}",
                    "baseline_basis": basis,
                }
            )
    return dark
