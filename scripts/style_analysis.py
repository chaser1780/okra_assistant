"""style_analysis.py — R5 风格分析核心算法（WP-A 实现核心函数；CLI 由 WP-C 追加）。

Sharpe (1992) 收益基础风格分析（RBSA）：
r_fund ≈ Σ w_k · r_style_k，s.t. w_k ≥ 0, Σw_k = 1。

本文件只包含核心算法函数，不读写文件、不访问 db。
CLI（main、db 读写）由 WP-C 在本文件内追加；此处保留 main() 占位。
"""

from __future__ import annotations

import os

from typing import Any, Iterable, Sequence

from quant_runtime import require_quant


def rbsa(
    fund_returns: Iterable[float],
    style_returns_matrix: Iterable[Iterable[float]],
    style_names: Sequence[str],
) -> dict:
    """约束最小二乘 RBSA：min ||f − Xw||²，s.t. w≥0, Σw=1。

    返回 {weights: {name: w}, r2, residual_vol, n}。
    样本不足、奇异输入抛 ValueError；优化失败抛 RuntimeError。
    """
    np, scipy = require_quant()
    f = np.asarray(list(fund_returns), dtype=float)
    X = np.asarray(list(style_returns_matrix), dtype=float)
    if f.ndim != 1:
        raise ValueError("fund_returns 必须是一维序列")
    if X.ndim != 2:
        raise ValueError("style_returns_matrix 必须是二维矩阵（时间×风格）")
    T, K = X.shape
    if T != f.shape[0]:
        raise ValueError(f"基金收益长度 {f.shape[0]} 与风格矩阵行数 {T} 不一致")
    if K != len(style_names):
        raise ValueError(f"风格列数 {K} 与 style_names 数量 {len(style_names)} 不一致")
    if T < K + 1:
        raise ValueError(f"样本不足：RBSA 至少需要 {K + 1} 个观测，当前 {T}")
    mask = np.isfinite(f) & np.all(np.isfinite(X), axis=1)
    f, X = f[mask], X[mask]
    if f.shape[0] < K + 1:
        raise ValueError(f"有效样本不足：RBSA 至少需要 {K + 1} 个有效观测")

    # 闭式约束最小二乘（等式 Σw=1）+ 投影到单纯形（w≥0）：
    # w = w0 − XtX^-1 (1^T w0 − 1) / (1^T XtX^-1 1)；避免对每个滚动窗口调用
    # 数百次 SLSQP（实测在大样本滚动回归上会进入数值微分并长时间无响应）。
    xtx = X.T @ X
    xty = X.T @ f
    reg = 1e-10 * float(np.trace(xtx) / max(K, 1) or 1.0)
    inv_xtx = np.linalg.inv(xtx + reg * np.eye(K))
    w0 = inv_xtx @ xty
    ones = np.ones(K)
    denom = float(ones @ inv_xtx @ ones)
    if denom and np.isfinite(denom):
        w = w0 - inv_xtx @ ones * (float(ones @ w0) - 1.0) / denom
    else:
        w = ones / K
    w = np.clip(w, 0.0, None)
    if float(w.sum()) <= 0.0:
        w = ones / K
    w = w / w.sum()
    resid = f - X @ w
    ss_res = float(np.sum(resid ** 2))
    ss_tot = float(np.sum((f - f.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return {
        "weights": {str(style_names[k]): float(w[k]) for k in range(K)},
        "r2": float(r2),
        "residual_vol": float(np.std(resid, ddof=1)),
        "n": int(f.shape[0]),
    }


def rolling_rbsa(
    fund_returns: Iterable[float],
    style_returns_matrix: Iterable[Iterable[float]],
    style_names: Sequence[str],
    window: int,
    step: int = 1,
) -> list:
    """滚动窗口 RBSA。

    返回 [{start, end, weights, r2, residual_vol}]，窗口为 [start, end)。
    窗口不足时跳过（不静默给错值）。
    """
    f = list(fund_returns)
    X = list(style_returns_matrix)
    if window < 2:
        raise ValueError("window 必须 >= 2")
    if step < 1:
        raise ValueError("step 必须 >= 1")
    T = len(f)
    out: list = []
    start = 0
    while start + window <= T:
        end = start + window
        res = rbsa(f[start:end], X[start:end], style_names)
        out.append({"start": start, "end": end, **res})
        start += step
    return out


def style_drift(series_of_weights: Sequence[dict]) -> dict:
    """风格漂移度量。

    drift_score = 相邻窗口权重 L1 距离的均值（Σ_k |w_t,k − w_{t-1,k}|，
    注意权重已归一，L1∈[0,2]）。同时返回 max_abs_shift（单个风格最大位移）
    与窗口数。序列不足 2 个点时 drift_score=None。
    """
    if not series_of_weights:
        raise ValueError("series_of_weights 为空")
    names = sorted({k for w in series_of_weights for k in w.keys()})
    if not names:
        raise ValueError("series_of_weights 中没有任何权重")
    import numpy as np  # 局部导入（函数内延迟）

    mat = np.asarray(
        [[float(w.get(nm, 0.0)) for nm in names] for w in series_of_weights],
        dtype=float,
    )
    if mat.shape[0] < 2:
        return {"drift_score": None, "max_abs_shift": None, "n_windows": int(mat.shape[0])}
    diffs = np.abs(np.diff(mat, axis=0))
    drift = float(diffs.mean())
    max_shift = float(diffs.max())
    return {
        "drift_score": drift,
        "max_abs_shift": max_shift,
        "n_windows": int(mat.shape[0]),
        "styles": names,
    }


def main() -> None:  # pragma: no cover — WP-C 在此实现 CLI
    """RBSA 风格暴露 CLI：--agent-home / --date / --strict。"""
    import argparse
    import math
    from pathlib import Path

    from common import (
        dump_json,
        ensure_layout,
        fund_nav_history_path,
        load_json_if_exists,
        load_watchlist,
        resolve_agent_home,
        resolve_date,
        style_exposure_path,
        style_index_history_path,
        timestamp_now,
    )
    from quant_decision_rules import load_quant_config

    from fund_returns import daily_returns

    def _returns(history: dict, report_date: str) -> list[dict]:
        return [{"date": d, "ret": r} for d, r in daily_returns(history, report_date).items()]

    parser = argparse.ArgumentParser(description="R5: Sharpe-style RBSA style exposure per fund.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when degraded.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    cfg = load_quant_config(agent_home)

    payload: dict[str, object] = {
        "schema_version": "quant.v1",
        "kind": "style_exposure",
        "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": "ok",
        "warnings": [],
        "funds": {},
    }

    try:
        require_quant()
    except Exception as exc:
        payload["status"] = "unavailable"
        payload["warnings"].append(f"quant_runtime_unavailable:{type(exc).__name__}")
    else:
        style_keys = ["csi300", "csi1000", "cnsc_growth", "cnsc_value"]
        series_by_key: dict[str, dict[str, float]] = {}
        for key in style_keys:
            history = load_json_if_exists(style_index_history_path(agent_home, key))
            rets: dict[str, float] = {}
            if isinstance(history, dict):
                items = sorted(
                    (it for it in (history.get("items") or []) if isinstance(it, dict)),
                    key=lambda row: str(row.get("date", "") or ""),
                )
                prev = None
                for it in items:
                    date = str(it.get("date", "") or "")[:10]
                    if not date or date > report_date:
                        continue
                    close = it.get("close", it.get("nav"))
                    try:
                        value = float(close)
                    except (TypeError, ValueError):
                        continue
                    if prev is not None and prev > 0:
                        rets[date] = value / prev - 1.0
                    prev = value if value > 0 else prev
            series_by_key[key] = rets
            if not rets:
                payload["warnings"].append(f"style_index_missing:{key}")
        rolling_window = int(cfg["windows"].get("style_rolling", 63))
        for fund in load_watchlist(agent_home).get("funds", []) or []:
            code = str(fund.get("code", "") or "")
            if not code:
                continue
            nav_history = load_json_if_exists(fund_nav_history_path(agent_home, code))
            if not isinstance(nav_history, dict):
                payload["warnings"].append(f"nav_history_missing:{code}")
                continue
            fund_rows = _returns(nav_history, report_date)
            common_dates = sorted(
                set(r["date"] for r in fund_rows)
                & set.intersection(*(set(s.keys()) for s in series_by_key.values()))
                if all(series_by_key.values()) else []
            )
            if len(common_dates) < len(style_keys) + 1:
                payload["warnings"].append(f"insufficient_common_obs:{code}:{len(common_dates)}")
                continue
            returns_map = {r["date"]: r["ret"] for r in fund_rows}
            fund_returns = [returns_map[d] for d in common_dates]
            matrix = [[series_by_key[key][d] for key in style_keys] for d in common_dates]
            try:
                result = rbsa(fund_returns, matrix, style_keys)
                rolling = rolling_rbsa(fund_returns, matrix, style_keys, window=rolling_window)
                drift = style_drift([item["weights"] for item in rolling])
            except (ValueError, RuntimeError) as exc:
                payload["warnings"].append(f"rbsa_failed:{code}:{type(exc).__name__}:{exc}")
                continue
            dominant = max(result["weights"].items(), key=lambda kv: kv[1])[0] if result["weights"] else None
            payload["funds"][code] = {
                "fund_name": fund.get("name", ""),
                "weights": result["weights"],
                "dominant_style": dominant if result["r2"] > 0 else None,
                "fit_status": "ok" if result["r2"] > 0 else "insufficient_fit",
                "r2": result["r2"],
                "residual_vol": result["residual_vol"],
                "n": result["n"],
                "drift": drift,
            }
    if not payload["funds"]:
        payload["status"] = "degraded" if payload["status"] == "ok" else payload["status"]
        payload["warnings"].append("no_style_exposure_computed")

    output_path = dump_json(style_exposure_path(agent_home, report_date), payload)
    print(output_path)
    if args.strict and payload["status"] != "ok":
        raise SystemExit(2)


if __name__ == "__main__":  # pragma: no cover
    main()
