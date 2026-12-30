"""决策规则并行开关与 quant_v2 档位调和（WP-C，契约 §5）。

本模块是官方链路**唯一切换点**的支撑库：
- ``decision_rule_mode`` 读 ``config/simulation.toml [decision_rules].mode``，默认 legacy；
- ``OKRA_QUANT_DISABLE=1`` 时无论配置如何都按 legacy 处理（正式链路照常）；
- quant_v2 模式下，用 ``db/decision_shadow/<date>.json`` 的 quant_v2 档位替换旧档位；
  shadow 缺失 / 状态非 ok / 单基金条目缺失时回退 legacy 并记录 fallback 原因；
- 方向冲突（旧规则可执行方向 vs quant_v2 方向一买一卖）保守降为 hold/none。

严格约束：本模块**不 import numpy/scipy**，且 mode=legacy 时不改变官方产物任何字节。
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

# 档位顺序（大小用于降一档），与 simulation_policy.SIZE_TIERS 对齐。
_TIER_RANK = {"none": 0, "small": 1, "medium": 2, "large": 3}
_TIERS = {"small", "medium", "large", "none"}

# 旧规则里“买向”/“卖向”方向。
_BULLISH = {"add"}
_BEARISH = {"reduce", "switch_out"}
_EXECUTABLE = {"add", "reduce", "switch_out"}

DEFAULT_QUANT_CFG: dict[str, Any] = {
    "windows": {"returns_periods": 252, "profiles": [63, 126, 252], "style_rolling": 63},
    "factor_construction": {"risk_free_annual": 0.018, "mom_lookback": 252, "mom_skip": 21},
    "quant_score": {
        "base": 50.0,
        "sharpe_weight": 20.0,
        "peer_percentile_weight": 15.0,
        "max_drawdown_penalty": 10.0,
        "min_peer_sample": 3,
    },
    "decision": {"add_score": 65.0, "reduce_score": 40.0, "large_min": 80.0, "medium_min": 68.0, "small_min": 58.0},
    "r6_confidence": {"high": "large", "medium": "medium", "low": "small", "unavailable": "none", "min_n": 750},
    "r4_allocation": {"tau": 0.05, "risk_aversion": 2.5, "rebalance_band_pct": 5.0},
    "vol_target": {"target_vol": 0.18, "lookback": 63, "scale_floor": 0.5, "scale_cap": 1.5},
    "min_samples": {"nav_points": 60, "benchmark_points": 60, "holdings_reports": 1},
}


def quant_disabled() -> bool:
    return str(os.environ.get("OKRA_QUANT_DISABLE", "") or "").strip() == "1"


def _deep_merge(default: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(default)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_quant_config(agent_home: str | Path) -> dict[str, Any]:
    path = Path(agent_home) / "config" / "quant.toml"
    if not path.exists():
        return _deep_merge(DEFAULT_QUANT_CFG, {})
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return _deep_merge(DEFAULT_QUANT_CFG, {})
    return _deep_merge(DEFAULT_QUANT_CFG, payload if isinstance(payload, dict) else {})


def load_decision_mode(agent_home: str | Path) -> str:
    """返回 "legacy" 或 "quant_v2"。OKRA_QUANT_DISABLE=1 强制 legacy。"""
    if quant_disabled():
        return "legacy"
    path = Path(agent_home) / "config" / "simulation.toml"
    mode = "legacy"
    if path.exists():
        try:
            payload = tomllib.loads(path.read_text(encoding="utf-8"))
            section = payload.get("decision_rules") if isinstance(payload, dict) else None
            if isinstance(section, dict):
                mode = str(section.get("mode", "legacy") or "legacy").strip().lower()
        except (OSError, tomllib.TOMLDecodeError):
            mode = "legacy"
    return mode if mode in {"legacy", "quant_v2"} else "legacy"


def read_quant_evidence(path: Path, report_date: str) -> dict[str, Any]:
    """Standalone research can read older snapshots, live stages must agree on run ID."""
    from common import load_json_if_exists
    try:
        payload = load_json_if_exists(path)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("report_date", report_date) != report_date:
        return {}
    run_id = os.environ.get("OKRA_ANALYSIS_RUN_ID")
    if run_id and (payload.get("run_id") != run_id or payload.get("report_date") != report_date):
        return {}
    if payload.get("status", "ok") not in {"ok", "degraded"}:
        return {}
    return payload


def load_decision_shadow(agent_home: str | Path, report_date: str) -> dict[str, Any] | None:
    """读取 db/decision_shadow/<date>.json；不存在/损坏/状态非 ok 返回 None。"""
    from common import decision_shadow_path

    payload = read_quant_evidence(decision_shadow_path(Path(agent_home), report_date), report_date)
    if str(payload.get("status", "") or "") != "ok":
        return None
    funds = payload.get("funds")
    if not isinstance(funds, dict) or not funds:
        return None
    return payload


def normalize_tier(raw: Any) -> str:
    tier = str(raw or "none").strip().lower()
    return tier if tier in _TIERS else "none"


def notch_down(tier: str) -> str:
    tier = normalize_tier(tier)
    rank = max(0, _TIER_RANK.get(tier, 0) - 1)
    return {v: k for k, v in _TIER_RANK.items()}[rank]


def _side(direction: str) -> str:
    if direction in _BULLISH:
        return "bullish"
    if direction in _BEARISH:
        return "bearish"
    return "flat"


def reconcile_model_decision(
    model: dict[str, Any],
    shadow_entry: dict[str, Any],
    *,
    quant_cfg: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """把 quant_v2 shadow 条目调和进旧规则 model dict。

    返回 (new_model, override_meta)。
    - shadow 条目缺失/status 非 ok -> (原 model 拷贝, None)；
    - legacy 方向不可执行（hold/watch）-> 不发起新方向，override_meta=None（保守：
      quant_v2 不绕过旧辩论/护栏链路新建交易）；
    - 方向冲突（一买一卖）-> 降 hold/none；
    - 同向 -> 采用 shadow 的 direction/size_tier/confidence，evidence_quality 跟随置信度。
    """
    legacy_action = str(model.get("action", "hold") or "hold").strip().lower()
    legacy_tier = normalize_tier(model.get("size_tier"))

    if not isinstance(shadow_entry, dict):
        return dict(model), None

    shadow = shadow_entry.get("quant_v2") if isinstance(shadow_entry.get("quant_v2"), dict) else shadow_entry
    direction = str(shadow.get("direction", "hold") or "hold").strip().lower()
    tier = normalize_tier(shadow.get("size_tier"))
    confidence = str(shadow.get("confidence", "unavailable") or "unavailable").strip().lower()
    if confidence not in {"high", "medium", "low", "unavailable"}:
        confidence = "unavailable"

    # 语义区分：quant 没有数据（available=False）≠ quant 判 hold/none。
    # 无数据时严格回退 legacy 档位与金额，不做任何替换。
    if not bool(shadow.get("available", True)):
        return dict(model), None

    if legacy_action not in _EXECUTABLE:
        # 旧规则本就 hold/watch：quant_v2 不新增可执行方向。
        return dict(model), None

    legacy_side = _side(legacy_action)
    quant_side = _side(direction)
    conflict = legacy_side != quant_side and legacy_side != "flat" and quant_side != "flat"

    new_model = dict(model)
    meta: dict[str, Any] = {
        "legacy_action": legacy_action,
        "legacy_size_tier": legacy_tier,
        "quant_direction": direction,
        "quant_size_tier": tier,
        "quant_confidence": confidence,
        "quant_score": shadow.get("quant_score"),
    }

    if conflict:
        # 方向冲突：保守降为 hold/none（金额 = 0）。
        new_model["action"] = "hold"
        new_model["size_tier"] = "none"
        new_model["evidence_quality"] = "unavailable"
        new_model["confidence"] = 0.0
        new_model["requested_amount"] = 0.0
        new_model["suggest_amount"] = 0.0
        meta.update({"outcome": "conflict_hold", "applied_action": "hold", "applied_size_tier": "none"})
        return new_model, meta

    if tier == "none" or direction == "hold":
        # quant_v2 判定无边际：旧方向改为 none（hold）。
        new_model["size_tier"] = "none"
        new_model["requested_amount"] = 0.0
        new_model["suggest_amount"] = 0.0
        meta.update({"outcome": "quant_none", "applied_action": new_model["action"], "applied_size_tier": "none"})
        return new_model, meta

    # 同向：保留 legacy 可执行方向（add/reduce/switch_out），档位换成 quant_v2。
    new_model["size_tier"] = tier
    new_model["evidence_quality"] = confidence
    try:
        new_model["confidence"] = round(float(shadow.get("confidence_score", {"high": 0.9, "medium": 0.75, "low": 0.6, "unavailable": 0.5}.get(confidence, 0.5))), 2)
    except (TypeError, ValueError):
        new_model["confidence"] = 0.5
    meta.update({"outcome": "applied", "applied_action": legacy_action, "applied_size_tier": tier})
    return new_model, meta
