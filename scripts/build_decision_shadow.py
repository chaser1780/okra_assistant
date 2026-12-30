"""新旧规则并行 shadow（WP-C CLI；契约 §5）。

产物：db/decision_shadow/<report_date>.json。

对 watchlist 每只基金同时给出：
- legacy：当日正式链路旧规则档位。读取优先级（按运行时点）：
  1) 自动管道先保持 pending_validation，正式链完成后按运行号回填；单独 CLI 的回退值仅供定位，不参与比较。
  2) db/validated_advice/<date>.json（已校验建议）；
  3) db/action_tickets/<date>.json（链路内部已生成 ticket）；
  4) db/daily_scores/<date>.json（正常时点：score_funds 已跑、链路未跑）——
     score>=70 -> add/medium；>=55 -> observe/none；>=40 -> reduce/small；否则 avoid/none。
- quant_v2：R1 quant_score + R6 置信度门控决定方向与档位（small/medium/large/none，比例不动），
  叠加 R4 BL 隐含方向阈值与 R8 vol_target_scale（portfolio_models 未就绪时 scale=1.0 并标注）。

档位规则（config/quant.toml [decision] / [r6_confidence]）：
  加仓强度取原分，减仓强度取 small_min + reduce_score - score，均按相同区间分档。
  再按 R6 置信度封顶（high=large / medium=medium / low=small / unavailable=none）。
"""
from __future__ import annotations

import argparse
import os
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from build_action_ticket_shadow import action_ticket_path
from common import (
    decision_shadow_path,
    dump_json,
    ensure_layout,
    load_json_if_exists,
    load_portfolio,
    portfolio_state_snapshot_path,
    shanghai_now,
    load_strategy,
    load_watchlist,
    manager_ability_path,
    quant_metrics_path,
    resolve_agent_home,
    resolve_date,
    score_path,
    timestamp_now,
    validated_advice_path,
)
from quant_decision_rules import read_quant_evidence
from quant_decision_rules import load_decision_mode, load_quant_config, notch_down
from fund_returns import wealth_series

_TIER_RANK = {"none": 0, "small": 1, "medium": 2, "large": 3}
_CONFIDENCE_SCORE = {"high": 0.9, "medium": 0.75, "low": 0.6, "unavailable": 0.5}
_VIEW_CONFIDENCE = {"high": 0.9, "medium": 0.7, "low": 0.4, "unavailable": 0.25}


def _aligned_fund_returns(agent_home: Path, codes: list[str], report_date: str, lookback: int):
    """按 date<=report_date 严格 PIT 截断，取最近 lookback+1 个共同交易日。

    收益使用分红再投资序列。
    返回 (codes_ok, rows[T×N])；样本不足/资产不足返回 None。
    """
    series: dict[str, dict[str, float]] = {}
    for code in codes:
        data = load_json_if_exists(agent_home / "db" / "fund_nav_history" / f"{code}.json")
        if not isinstance(data, dict):
            continue
        values, _ = wealth_series(data.get("items"), report_date)
        nav_map = {item["date"]: item["nav"] for item in values}
        if len(nav_map) >= 2:
            series[code] = nav_map
    if len(series) < 2:
        return None
    codes_ok = list(series.keys())
    common = sorted(set.intersection(*[set(m) for m in series.values()]))
    common = common[-(int(lookback) + 1):]
    rows: list[list[float]] = []
    for i in range(1, len(common)):
        prev, cur = common[i - 1], common[i]
        rows.append([series[c][cur] / series[c][prev] - 1.0 for c in codes_ok])
    if not rows:
        return None
    return codes_ok, rows


def portfolio_at_date(home: Path, day: str) -> tuple[dict, str]:
    today = shanghai_now().date().isoformat()
    try:
        if day == today:
            portfolio, basis = load_portfolio(home), "current_portfolio_weights"
        elif day < today:
            portfolio = load_json_if_exists(portfolio_state_snapshot_path(home, day))
            basis = "dated_snapshot"
        else:
            return {}, "future_report_date"
        if not portfolio or not portfolio.get("funds"):
            return {}, "missing_portfolio_snapshot"
        meta = portfolio.get("state_metadata") or {}
        dates = (portfolio.get("as_of_date"), meta.get("as_of_date"), meta.get("event_date"))
        if any(str(d)[:10] > day for d in dates if d):
            return {}, "future_portfolio_date"
        if meta.get("updated_at"):
            updated = datetime.fromisoformat(meta["updated_at"])
            zone = timezone(timedelta(hours=8))
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=zone)
            if updated.astimezone(zone).date().isoformat() > day:
                return {}, "future_portfolio_update"
        for fund in portfolio["funds"]:
            value = float(fund.get("current_value") or 0)
            if not math.isfinite(value) or value < 0:
                return {}, "invalid_portfolio_value"
        return portfolio, basis
    except (AttributeError, OSError, ValueError, TypeError):
        return {}, "invalid_portfolio_snapshot"


def portfolio_r4_r8(
    agent_home: Path,
    cfg: dict[str, Any],
    fund_meta: dict[str, dict[str, Any]],
    report_date: str,
    *,
    portfolio: dict,
    weights_basis: str,
) -> dict[str, Any]:
    """R4 协方差/BL/HRP/MV 与 R8 波动率目标，每天与旧规则一起写入 shadow。

    - 先验权重：报告日组合在参与基金内的归一化比例。缺失时跳过组合调档。
    - views：quant_v2 方向（add/reduce）× view_return_daily；view 置信度来自 R6 confidence。
    - implied_direction：BL 权重相对当前权重的差距超过再平衡带 → add/reduce 建议。
    - R8：当前权重组合的历史收益 → vol_target_scale（cap 0.5–1.5）。
    样本不足或 numpy/scipy 不可用 → status=degraded 并写原因，不影响基金逐条条目。
    """
    r4_cfg = cfg.get("r4_allocation", {})
    lookback = int(r4_cfg.get("lookback", 252))
    min_obs = int(r4_cfg.get("min_obs", 60))
    band = float(r4_cfg.get("rebalance_band_pct", 5.0))
    view_ret = float(r4_cfg.get("view_return_daily", 0.001))

    def degraded(reason: str) -> dict[str, Any]:
        return {
            "status": "degraded",
            "reason": reason,
            "method": "ledoit_wolf_hrp_bl_mv",
        }

    codes = list(fund_meta.keys())
    try:
        aligned = _aligned_fund_returns(agent_home, codes, report_date, lookback)
    except Exception as exc:  # 数据异常不得炸掉 shadow
        out = degraded(f"nav_series_error:{type(exc).__name__}")
        out["r8_vol_target"] = {"status": "degraded", "scale": 1.0, "note": reason_only(out)}
        return out
    if aligned is None:
        out = degraded(f"insufficient_history:need_assets>=2_and_returns>={min_obs}")
        out["r8_vol_target"] = {"status": "degraded", "scale": 1.0, "note": out["reason"]}
        return out
    codes_ok, rows = aligned
    if len(rows) < min_obs:
        out = degraded(f"insufficient_history:n_returns={len(rows)}<{min_obs}")
        out["r8_vol_target"] = {"status": "degraded", "scale": 1.0, "note": out["reason"]}
        return out

    try:
        from portfolio_models import (
            black_litterman,
            hrp_weights,
            ledoit_wolf_shrinkage,
            mean_variance_weights,
            vol_target_scale,
        )
        shrink = ledoit_wolf_shrinkage(rows)
        cov = shrink["cov"]
    except Exception as exc:
        out = degraded(f"quant_models_unavailable:{type(exc).__name__}")
        out["r8_vol_target"] = {"status": "degraded", "scale": 1.0, "note": out["reason"]}
        return out

    if not portfolio:
        return degraded(weights_basis)
    value_by_code: dict[str, float] = {}
    for fund in portfolio.get("funds", []) or []:
        code = str(fund.get("fund_code", "") or "")
        if code in codes_ok:
            value_by_code[code] = float(fund.get("current_value", 0.0) or 0.0)
    if sum(value_by_code.values()) > 0:
        current_w = {c: value_by_code.get(c, 0.0) / sum(value_by_code.values()) for c in codes_ok}
    else:
        return degraded("no_matched_portfolio_weights")

    # views：quant_v2 方向 × view_ret；confidence 来自 R6。
    P, Q, C = [], [], []
    for i, code in enumerate(codes_ok):
        meta = fund_meta.get(code, {})
        direction = str(meta.get("quant_direction", "hold") or "hold")
        if direction not in {"add", "reduce"}:
            continue
        row = [0.0] * len(codes_ok)
        row[i] = 1.0
        P.append(row)
        Q.append(view_ret if direction == "add" else -view_ret)
        C.append(_VIEW_CONFIDENCE.get(str(meta.get("r6_confidence", "unavailable")), 0.25))
    notes: list[str] = []
    try:
        bl = black_litterman(
            [current_w[c] for c in codes_ok], cov, P or None, Q or None, C or None,
        )
        bl_w = {c: max(0.0, float(w)) for c, w in zip(codes_ok, bl["weights"])}
        bl_total = sum(bl_w.values()) or 1.0
        bl_w = {c: w / bl_total for c, w in bl_w.items()}
        hrp = hrp_weights(cov, labels=codes_ok)["weights"]
        mv = mean_variance_weights(bl["posterior_returns"], cov)
        mv_w = {c: float(w) for c, w in zip(codes_ok, mv["weights"])}
        mv_total = sum(mv_w.values()) or 1.0
        mv_w = {c: w / mv_total for c, w in mv_w.items()}
    except Exception as exc:
        # 协方差奇异（如资产完全相关）时 BL/MV 求逆失败：HRP 不需求逆仍可用。
        notes.append(f"bl_mv_degraded:{type(exc).__name__}")
        try:
            hrp = hrp_weights(cov, labels=codes_ok)["weights"]
        except Exception:
            out = degraded(f"weight_model_error:{type(exc).__name__}")
            out["r8_vol_target"] = {"status": "degraded", "scale": 1.0, "note": out["reason"]}
            return out
        bl_w = dict(current_w)
        mv_w = dict(hrp)

    # implied_direction：BL 权重 - 当前权重（pct 点）超过 R4 自身阈值 → 加减建议。
    # 该阈值只用于量化模型对比，不是已舍弃的旧静态再平衡带。
    implied: dict[str, str] = {}
    for c in codes_ok:
        gap = (bl_w[c] - current_w[c]) * 100.0
        if gap > band:
            implied[c] = "add"
        elif gap < -band:
            implied[c] = "reduce"
        else:
            implied[c] = "hold"

    # R8：当前权重组合历史收益 → 年化波动 → scale（cap 0.5–1.5）。
    funds_out: dict[str, Any] = {}
    for c in codes_ok:
        funds_out[c] = {
            "current_weight": round(current_w[c], 4),
            "static_target": None,
            "hrp_weight": round(hrp.get(c, 0.0), 4),
            "bl_weight": round(bl_w[c], 4),
            "mv_weight": round(mv_w[c], 4),
            "implied_direction": implied[c],
        }
    r8: dict[str, Any]
    try:
        port_rets = [
            sum(current_w[c] * row[i] for i, c in enumerate(codes_ok))
            for row in rows
        ]
        r8r = vol_target_scale(port_rets, float(cfg["vol_target"].get("target_vol", 0.18)))
        r8 = {
            "status": "ok",
            "realized_vol": round(float(r8r["realized_vol"]), 4),
            "target_vol": float(r8r["target_vol"]),
            "scale": round(float(r8r["scale"]), 3),
            "n_used": int(r8r["n_used"]),
            "weights_basis": weights_basis,
        }
    except Exception as exc:
        r8 = {"status": "degraded", "scale": 1.0, "note": f"vol_target_error:{type(exc).__name__}"}

    return {
        "status": "ok",
        "method": "ledoit_wolf_shrinkage+hrp+bl+mv",
        "shrinkage": round(float(shrink["shrinkage"]), 4),
        "n_returns": len(rows),
        "prior_weights": weights_basis,
        "band_pct": band,
        "notes": notes,
        "funds": funds_out,
        "r8_vol_target": r8,
    }


def reason_only(block: dict[str, Any]) -> str:
    return str(block.get("reason", ""))


def _legacy_from_validated(validated: dict[str, Any], fund_code: str) -> dict[str, Any] | None:
    for section in ("tactical_actions", "hold_actions", "dca_actions"):
        for item in validated.get(section, []) or []:
            if str(item.get("fund_code", "") or "") != fund_code:
                continue
            action = str(item.get("validated_action") or "hold")
            tier = str(item.get("size_tier", "none") or "none")
            if tier not in _TIER_RANK:
                tier = "none"
            return {"direction": action, "size_tier": tier, "source": "validated_advice"}
    return None


def _legacy_from_tickets(tickets_payload: dict[str, Any], fund_code: str) -> dict[str, Any] | None:
    for ticket in tickets_payload.get("tickets", []) or []:
        if str(ticket.get("fund_code", "") or "") != fund_code:
            continue
        action = str(ticket.get("action_verb", "hold") or "hold")
        amount = float(ticket.get("validated_amount", 0.0) or 0.0)
        tier = "none"
        if action in {"add", "reduce", "switch_out", "switch_in"} and amount > 0:
            tier = "small"
        return {"direction": action, "size_tier": tier, "source": "action_tickets"}
    return None


def _legacy_from_scores(scores_payload: dict[str, Any], fund_code: str) -> dict[str, Any] | None:
    for item in scores_payload.get("funds", []) or []:
        if str(item.get("code", "") or "") != fund_code:
            continue
        score = item.get("score")
        if score is None:
            return {"direction": "hold", "size_tier": "none", "source": "daily_scores", "score": None}
        score = float(score)
        if score >= 70:
            return {"direction": "add", "size_tier": "medium", "source": "daily_scores", "score": score}
        if score >= 55:
            return {"direction": "observe", "size_tier": "none", "source": "daily_scores", "score": score}
        if score >= 40:
            return {"direction": "reduce", "size_tier": "small", "source": "daily_scores", "score": score}
        return {"direction": "avoid", "size_tier": "none", "source": "daily_scores", "score": score}
    return None


def legacy_side(agent_home: Path, report_date: str, fund_code: str) -> dict[str, Any]:
    validated = load_json_if_exists(validated_advice_path(agent_home, report_date))
    if isinstance(validated, dict):
        result = _legacy_from_validated(validated, fund_code)
        if result is not None:
            return result
    tickets_payload = load_json_if_exists(action_ticket_path(agent_home, report_date))
    if isinstance(tickets_payload, dict):
        result = _legacy_from_tickets(tickets_payload, fund_code)
        if result is not None:
            return result
    scores_payload = load_json_if_exists(score_path(agent_home, report_date))
    if isinstance(scores_payload, dict):
        result = _legacy_from_scores(scores_payload, fund_code)
        if result is not None:
            return result
    return {"direction": "unknown", "size_tier": "none", "source": "missing"}


def _r6_confidence(manager_entry: dict[str, Any] | None) -> tuple[str, str]:
    """返回 (confidence_label, reason)。manager_ability 缺失 -> unavailable。"""
    if not isinstance(manager_entry, dict):
        return "unavailable", "manager_ability_missing"
    confidence = str(manager_entry.get("confidence", "unavailable") or "unavailable").strip().lower()
    if confidence not in {"high", "medium", "low", "unavailable"}:
        confidence = "unavailable"
    try:
        n = int(manager_entry.get("n_observations", 0) or 0)
    except (TypeError, ValueError):
        n = 0
    if confidence == "high" and n <= 0:
        return "unavailable", "manager_ability_n_missing"
    return confidence, "ok"


def quant_side(
    fund_entry: dict[str, Any] | None,
    manager_entry: dict[str, Any] | None,
    cfg: dict[str, Any],
    r4_implied: str | None = None,
    r8_scale: float | None = None,
) -> dict[str, Any]:
    decision_cfg = cfg["decision"]
    r6_cfg = cfg["r6_confidence"]
    score = None
    if isinstance(fund_entry, dict):
        try:
            score = float(fund_entry.get("quant_score")) if fund_entry.get("quant_score") is not None else None
        except (TypeError, ValueError):
            score = None
    if score is None:
        return {
            "direction": "hold",
            "size_tier": "none",
            "quant_score": None,
            "confidence": "unavailable",
            "confidence_score": 0.5,
            "available": False,
            "reasons": ["quant_score_unavailable"],
        }
    reasons: list[str] = [f"quant_score={score:.1f}"]
    if score >= float(decision_cfg["add_score"]):
        direction = "add"
    elif score <= float(decision_cfg["reduce_score"]):
        direction = "reduce"
    else:
        direction = "hold"
    # Measure bearish strength below the sell threshold, using the existing tier spacing.
    strength = (float(decision_cfg["small_min"]) + float(decision_cfg["reduce_score"]) - score
                if direction == "reduce" else score)
    if strength >= float(decision_cfg["large_min"]):
        tier = "large"
    elif strength >= float(decision_cfg["medium_min"]):
        tier = "medium"
    elif strength >= float(decision_cfg["small_min"]):
        tier = "small"
    else:
        tier = "none"
    if direction == "hold":
        tier = "none"
    confidence, confidence_reason = _r6_confidence(manager_entry)
    if direction == "add" and manager_entry and float(manager_entry.get("alpha_annual") or 0) < 0:
        confidence, confidence_reason = "low", "negative_alpha_no_buy_upgrade"
    reasons.append(f"r6_confidence={confidence}({confidence_reason})")
    ceiling = str(r6_cfg.get(confidence, "none") or "none")
    if _TIER_RANK.get(tier, 0) > _TIER_RANK.get(ceiling, 0):
        reasons.append(f"r6_ceiling_capped:{ceiling}")
        tier = ceiling
    # R4 约束：BL 隐含方向与 quant_v2 方向相反（quant 加仓但模型建议减仓）→ 降一档。
    if direction == "add" and r4_implied == "reduce":
        reasons.append("r4_implied_direction_conflict:notch_down")
        tier = notch_down(tier)
    # R8 约束：高波动期 scale<0.8 时加仓档位降一档（large→medium、medium→small）；减仓不受影响。
    if direction == "add" and r8_scale is not None and r8_scale < 0.8:
        reasons.append(f"r8_vol_target_scale={r8_scale:.2f}_below_0.8_notch_down")
        tier = notch_down(tier)
    if direction == "hold" and tier != "none":
        tier = "none"
    return {
        "direction": direction,
        "size_tier": tier,
        "quant_score": score,
        "confidence": confidence,
        "confidence_score": _CONFIDENCE_SCORE.get(confidence, 0.5),
        "available": True,
        "reasons": reasons,
    }


def portfolio_block(portfolio: dict, cfg: dict[str, Any]) -> dict[str, Any]:
    """当前分桶结构（参考信息）+ R4/R8 模型块（ledoit_wolf/HRP/BL/MV/vol_target）。

    静态配置目标已于 2026-10-31 舍弃：不再输出 target_pct/gap_pct。
    """
    totals: dict[str, float] = {}
    total_value = 0.0
    for fund in portfolio.get("funds", []) or []:
        value = float(fund.get("current_value", 0.0) or 0.0)
        total_value += value
        bucket = str(fund.get("strategy_bucket", "") or "unknown")
        totals[bucket] = totals.get(bucket, 0.0) + value
    current_pct = {bucket: round(value / total_value * 100.0, 2) for bucket, value in totals.items()} if total_value else {}
    return {
        "r4_allocation": {
            "current_pct": current_pct,
            "method": "current_bucket_structure",
            "static_targets_retired": True,
        },
        "r8_vol_target": {
            "target_vol": cfg["vol_target"].get("target_vol", 0.18),
            "scale": 1.0,
            "status": "degraded",
            "note": "pending_portfolio_models",
        },
    }


def build_decision_shadow(agent_home: Path, report_date: str) -> dict[str, Any]:
    cfg = load_quant_config(agent_home)
    active_mode = load_decision_mode(agent_home)
    watchlist = load_watchlist(agent_home)
    quant_metrics = read_quant_evidence(quant_metrics_path(agent_home, report_date), report_date)
    manager_ability = read_quant_evidence(manager_ability_path(agent_home, report_date), report_date)
    metrics_funds = (quant_metrics.get("funds", {}) or {}) if isinstance(quant_metrics, dict) else {}
    ability_funds = (manager_ability.get("funds", {}) or {}) if isinstance(manager_ability, dict) else {}

    # 第一遍：legacy 与 quant 方向（不含 R4/R8 降档约束）。
    raw: dict[str, dict[str, Any]] = {}
    fund_meta: dict[str, dict[str, Any]] = {}
    for fund in watchlist.get("funds", []) or []:
        code = str(fund.get("code", "") or "")
        if not code:
            continue
        legacy = ({"direction": "unknown", "size_tier": "none", "source": "pending_validation"}
                  if os.environ.get("OKRA_ANALYSIS_RUN_ID") else legacy_side(agent_home, report_date, code))
        quant = quant_side(metrics_funds.get(code), ability_funds.get(code), cfg)
        raw[code] = {"fund": fund, "legacy": legacy, "quant": quant}
        confidence = str(quant.get("confidence", "unavailable"))
        fund_meta[code] = {"quant_direction": quant.get("direction", "hold"), "r6_confidence": confidence}

    # R4/R8：每天与旧规则一起计算；失败降级，不影响基金逐条条目。
    portfolio, basis = portfolio_at_date(agent_home, report_date)
    static = portfolio_block(portfolio, cfg)
    r4r8 = portfolio_r4_r8(agent_home, cfg, fund_meta, report_date, portfolio=portfolio, weights_basis=basis)
    r4_block = static["r4_allocation"]
    r4_block["model"] = {
        "weights_basis": basis,
        "view_return_daily": float(cfg.get("r4_allocation", {}).get("view_return_daily", 0.001)),
        "status": r4r8.get("status", "degraded"),
        "method": r4r8.get("method"),
        "funds": r4r8.get("funds", {}),
        "shrinkage": r4r8.get("shrinkage"),
        "n_returns": r4r8.get("n_returns"),
        "band_pct": r4r8.get("band_pct"),
        "reason": r4r8.get("reason"),
    }
    r8_block = r4r8.get("r8_vol_target") or static["r8_vol_target"]
    if r4r8.get("reason"):
        r8_block["note"] = r4r8["reason"]
    implied_by_code = {c: f.get("implied_direction") for c, f in (r4r8.get("funds") or {}).items()}
    r8_scale = float(r8_block["scale"]) if str(r8_block.get("status")) == "ok" else None

    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "decision_shadow",
        "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
        "comparison_stage": "pending_validation",
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": "ok",
        "active_mode": active_mode,
        "warnings": [] if portfolio else [basis],
        "portfolio": {"r4_allocation": r4_block, "r8_vol_target": r8_block},
        "funds": {},
    }
    if not isinstance(quant_metrics, dict) or str(quant_metrics.get("status", "") or "") != "ok":
        payload["warnings"].append("quant_metrics_unavailable:quant_side_degraded")
        payload["status"] = "degraded"

    # 第二遍：把 R4/R8 约束应用到 quant_v2 档位。
    for code, entry in raw.items():
        fund = entry["fund"]
        quant = entry["quant"]
        if quant.get("available"):
            quant = quant_side(
                metrics_funds.get(code),
                ability_funds.get(code),
                cfg,
                r4_implied=implied_by_code.get(code),
                r8_scale=r8_scale,
            )
        legacy = entry["legacy"]
        payload["funds"][code] = {
            "fund_name": fund.get("name", ""),
            "category": fund.get("category", "unknown"),
            "legacy": legacy,
            "quant_v2": quant,
            "agree": None,
            "comparable": False,
            "comparison_reason": "pending_validation",
            "status": "ok" if quant.get("available") else "unavailable",
        }
    if not payload["funds"]:
        payload["status"] = "degraded"
        payload["warnings"].append("no_watchlist_funds")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Build legacy vs quant_v2 decision shadow for the report date.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when shadow is degraded.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    payload = build_decision_shadow(agent_home, report_date)
    output_path = dump_json(decision_shadow_path(agent_home, report_date), payload)
    print(output_path)
    if args.strict and payload["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
