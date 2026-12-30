"""manager_ability.py — R6 基金经理能力核心算法（WP-A 实现核心函数；CLI 由 WP-C 追加）。

- Carhart (1997) 四因子：r_e = α + Σ β_k·f_k + ε，OLS（numpy lstsq），t 值。
- Treynor & Mazuy (1966)：r_e = α + β·r_m + γ·r_m² + ε（市场时机二次项）。
- Henriksson & Merton (1981)：r_e = α + β·r_m + γ·max(r_m,0) + ε（择时看跌期权）。

本文件只包含核心算法函数，不读写文件、不访问 db。
CLI（main、db 读写）由 WP-C 在本文件内追加；此处保留 main() 占位。
"""

from __future__ import annotations

import os

from typing import Any, Iterable

from quant_runtime import require_quant


def _ols(y: Any, X: Any, col_names: list[str]) -> dict:
    """带截距的 OLS。X 不含截距列；返回 {coefs, t_stats, r2, n}。"""
    np, _ = require_quant()
    n, k = X.shape
    Xd = np.column_stack([np.ones(n), X])
    beta, *_ = np.linalg.lstsq(Xd, y, rcond=None)
    resid = y - Xd @ beta
    dof = n - Xd.shape[1]
    if dof <= 0:
        raise ValueError(f"自由度不足：n={n}，参数数={Xd.shape[1]}")
    sigma2 = float(resid @ resid / dof)
    cov_beta = sigma2 * np.linalg.inv(Xd.T @ Xd)
    se = np.sqrt(np.diag(cov_beta))
    t_stats = beta / se
    ss_res = float(resid @ resid)
    ss_tot = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    names = ["intercept"] + list(col_names)
    return {
        "coefs": {nm: float(b) for nm, b in zip(names, beta)},
        "t_stats": {nm: float(t) for nm, t in zip(names, t_stats)},
        "r2": float(r2),
        "n": int(n),
    }


def _align_series(y: Iterable[float], factor_dict: dict) -> tuple[Any, list[str]]:
    np, _ = require_quant()
    yi = np.asarray(list(y), dtype=float)
    names = list(factor_dict.keys())
    mat = np.column_stack([np.asarray(list(factor_dict[nm]), dtype=float) for nm in names])
    if mat.shape[0] != yi.shape[0]:
        raise ValueError(f"基金超额序列长度 {yi.shape[0]} 与因子长度 {mat.shape[0]} 不一致")
    mask = np.isfinite(yi) & np.all(np.isfinite(mat), axis=1)
    return yi[mask], mat[mask], names


def carhart_regression(fund_excess: Iterable[float], factors: dict) -> dict:
    """Carhart 多因子回归（因子集由调用方定义，典型为 MKT/SMB/HML/MOM）。

    返回 {alpha_annual, alpha_t, betas: {name: beta}, beta_t: {...}, r2, n}。
    alpha_annual = (1 + α_daily)^252 − 1。
    """
    np, _ = require_quant()
    y, X, names = _align_series(fund_excess, factors)
    if y.shape[0] < len(names) + 3:
        raise ValueError(
            f"样本不足：Carhart 至少需要 {len(names) + 3} 个有效观测，当前 {y.shape[0]}"
        )
    res = _ols(y, X, names)
    alpha_d = res["coefs"]["intercept"]
    return {
        "alpha_annual": float((1.0 + alpha_d) ** 252 - 1.0),
        "alpha_daily": alpha_d,
        "alpha_t": res["t_stats"]["intercept"],
        "betas": {nm: res["coefs"][nm] for nm in names},
        "beta_t": {nm: res["t_stats"][nm] for nm in names},
        "r2": res["r2"],
        "n": res["n"],
    }


def treynor_mazuy(fund_excess: Iterable[float], mkt_excess: Iterable[float]) -> dict:
    """TM 模型：r_e = α + β·r_m + γ·r_m²。返回 {gamma, gamma_t, beta, alpha_annual, r2, n}。"""
    np, _ = require_quant()
    y, m, _ = _align_series(fund_excess, {"mkt": mkt_excess})
    X = np.column_stack([m, m ** 2])
    if y.shape[0] < 5:
        raise ValueError(f"样本不足：TM 至少需要 5 个有效观测，当前 {y.shape[0]}")
    res = _ols(y, X, ["beta", "gamma"])
    alpha_d = res["coefs"]["intercept"]
    return {
        "gamma": res["coefs"]["gamma"],
        "gamma_t": res["t_stats"]["gamma"],
        "beta": res["coefs"]["beta"],
        "alpha_annual": float((1.0 + alpha_d) ** 252 - 1.0),
        "r2": res["r2"],
        "n": res["n"],
    }


def henriksson_merton(fund_excess: Iterable[float], mkt_excess: Iterable[float]) -> dict:
    """HM 模型：r_e = α + β·r_m + γ·max(r_m, 0)。返回 {gamma, gamma_t, beta, alpha_annual, r2, n}。"""
    np, _ = require_quant()
    y, m, _ = _align_series(fund_excess, {"mkt": mkt_excess})
    X = np.column_stack([m, np.maximum(m, 0.0)])
    if y.shape[0] < 5:
        raise ValueError(f"样本不足：HM 至少需要 5 个有效观测，当前 {y.shape[0]}")
    res = _ols(y, X, ["beta", "gamma"])
    alpha_d = res["coefs"]["intercept"]
    return {
        "gamma": res["coefs"]["gamma"],
        "gamma_t": res["t_stats"]["gamma"],
        "beta": res["coefs"]["beta"],
        "alpha_annual": float((1.0 + alpha_d) ** 252 - 1.0),
        "r2": res["r2"],
        "n": res["n"],
    }


def ability_confidence(n: int, t: float) -> str:
    """经理能力结论置信度档位。

    规则：n<750（约 3 年日观测）一律不超过 medium；
    否则 |t|≥2 → high，|t|≥1.5 → medium，否则 low。
    """
    t_abs = abs(float(t))
    if n >= 750 and t_abs >= 2.0:
        return "high"
    if t_abs >= 1.5:
        return "medium"
    return "low"


def main() -> None:  # pragma: no cover — WP-C 在此实现 CLI
    """Carhart/TM/HM 经理能力 CLI：--agent-home / --date / --force。

    季度门控：db/manager_ability/<date>.json 已存在且 quarter 与报告日期所属季度一致时
    直接复用，除非 --force。
    """
    import argparse
    from pathlib import Path

    from common import (
        dump_json,
        ensure_layout,
        factor_series_path,
        fund_nav_history_path,
        load_json_if_exists,
        load_watchlist,
        manager_ability_path,
        resolve_agent_home,
        resolve_date,
        timestamp_now,
    )
    from quant_decision_rules import load_quant_config

    def _quarter_of(report_date: str) -> str:
        year, month = int(report_date[:4]), int(report_date[5:7])
        return f"{year}Q{(month - 1) // 3 + 1}"

    parser = argparse.ArgumentParser(description="R6: Carhart-style manager ability regression per fund.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--force", action="store_true", help="Recompute even when a quarterly artifact already exists.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    quarter = _quarter_of(report_date)

    output_path = manager_ability_path(agent_home, report_date)
    existing = load_json_if_exists(output_path)
    if (
        not args.force
        and isinstance(existing, dict)
        and existing.get("quarter") == quarter
        and existing.get("run_id", "") == os.environ.get("OKRA_ANALYSIS_RUN_ID", "")
        and str(existing.get("status", "") or "") == "ok"
    ):
        existing["reused"] = True
        existing["reused_reason"] = f"quarter_gate:{quarter}"
        dump_json(output_path, existing)
        print(output_path)
        return

    cfg = load_quant_config(agent_home)
    rf_daily = float(cfg["factor_construction"].get("risk_free_annual", 0.018)) / 252.0
    payload: dict[str, object] = {
        "schema_version": "quant.v1",
        "kind": "manager_ability",
        "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
        "report_date": report_date,
        "quarter": quarter,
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
        dump_json(output_path, payload)
        print(output_path)
        return

    factors: dict[str, dict[str, float]] = {}
    for name in ("MKT", "SMB", "HML", "MOM"):
        history = load_json_if_exists(factor_series_path(agent_home, name))
        series: dict[str, float] = {}
        if isinstance(history, dict):
            for it in history.get("items") or []:
                if not isinstance(it, dict):
                    continue
                date = str(it.get("date", "") or "")[:10]
                ret = it.get("ret")
                if not date or date > report_date or ret is None:
                    continue
                try:
                    series[date] = float(ret)
                except (TypeError, ValueError):
                    continue
        factors[name] = series
        if not series:
            payload["warnings"].append(f"factor_missing:{name}")

    for fund in load_watchlist(agent_home).get("funds", []) or []:
        code = str(fund.get("code", "") or "")
        if not code:
            continue
        nav_history = load_json_if_exists(fund_nav_history_path(agent_home, code))
        if not isinstance(nav_history, dict):
            payload["warnings"].append(f"nav_history_missing:{code}")
            continue
        from fund_returns import daily_returns
        ret_by_date = daily_returns(nav_history, report_date)
        common = sorted(set(ret_by_date) & set.intersection(*(set(s) for s in factors.values())) if all(factors.values()) else [])
        tenure = str(fund.get("manager_start_date") or "")
        if tenure:
            common = [d for d in common if d > tenure]
        model_cfg = cfg.get("factor_model", {})
        common = common[-int(model_cfg.get("lookback", 252)):]
        if len(common) < int(model_cfg.get("min_obs", 120)):
            payload["warnings"].append(f"insufficient_factor_dates:{code}")
            continue
        fund_excess = [ret_by_date[d] - rf_daily for d in common]
        factor_dict = {name: [series[d] for d in common] for name, series in factors.items()}
        try:
            result = carhart_regression(fund_excess, factor_dict)
            tm = treynor_mazuy(fund_excess, factor_dict["MKT"])
            hm = henriksson_merton(fund_excess, factor_dict["MKT"])
        except (ValueError, RuntimeError) as exc:
            payload["warnings"].append(f"ability_regression_failed:{code}:{type(exc).__name__}:{exc}")
            continue
        confidence = ability_confidence(int(result["n"]), float(result["alpha_t"]))
        payload["funds"][code] = {
            "fund_name": fund.get("name", ""),
            "confidence": confidence,
            "n_observations": int(result["n"]),
            "attribution_scope": "manager_tenure" if tenure else "fund_history",
            "window_start": common[0],
            "window_end": common[-1],
            "alpha_sign": "negative" if result["alpha_annual"] < 0 else "nonnegative",
            "alpha_annual": result["alpha_annual"],
            "alpha_t": result["alpha_t"],
            "betas": result["betas"],
            "r2": result["r2"],
            "timing_tm_gamma": tm["gamma"],
            "timing_tm_t": tm["gamma_t"],
            "timing_hm_gamma": hm["gamma"],
            "timing_hm_t": hm["gamma_t"],
        }
    if not payload["funds"]:
        payload["status"] = "degraded"
        payload["warnings"].append("no_manager_ability_computed")
    dump_json(output_path, payload)
    print(output_path)


if __name__ == "__main__":  # pragma: no cover
    main()
