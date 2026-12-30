"""quant_metrics.py — R1 风险调整收益指标库（WP-A，契约 §2）。

只依赖 numpy（延迟导入）；不读写文件。输入可用 Python list 或 numpy array。
样本不足 / 奇异输入一律抛 ValueError（中文），不静默返回错误数值。

参考文献：
- Sharpe (1966) Mutual Fund Performance, J. Business — Sharpe ratio.
- Sortino & Price (1994) Performance Measurement in a Downside Risk Framework.
- Frino et al. / 晨星口径 — 上行/下行捕获率 (up/down capture).
- 协方差回归口径 alpha/beta: CAPM, Jensen (1968).
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from quant_runtime import require_quant


def _to_array(values: Iterable[float]) -> Any:
    np, _ = require_quant()
    arr = np.asarray(list(values), dtype=float)
    return arr


def _clean(values: Iterable[float]) -> Any:
    """去除 NaN/inf，长度不足抛 ValueError。"""
    np, _ = require_quant()
    arr = _to_array(values)
    arr = arr[np.isfinite(arr)]
    return arr


def daily_returns(navs: Iterable[float]) -> list[float]:
    """由净值序列计算简单日收益 r_t = nav_t/nav_{t-1} - 1。

    相邻净值非正或缺失时跳过该点（返回列表比输入短 1）。
    """
    np, _ = require_quant()
    arr = _to_array(navs)
    out: list[float] = []
    prev = None
    for v in arr:
        if not np.isfinite(v):
            prev = None
            continue
        if prev is not None and prev > 0:
            r = v / prev - 1.0
            if np.isfinite(r):
                out.append(float(r))
        prev = float(v)
    return out


def annualized_return(returns: Iterable[float], periods: int = 252) -> float:
    """年化几何收益：∏(1+r)^(periods/n) - 1。"""
    arr = _clean(returns)
    if len(arr) < 2:
        raise ValueError(f"样本不足：年化收益至少需要 2 个收益观测，当前 {len(arr)}")
    np, _ = require_quant()
    growth = float(np.prod(1.0 + arr))
    if growth <= 0:
        raise ValueError("净值在样本内跌破 0，无法计算年化收益")
    return growth ** (periods / len(arr)) - 1.0


def annualized_vol(returns: Iterable[float], periods: int = 252) -> float:
    """年化波动：样本标准差（ddof=1）× √periods。"""
    arr = _clean(returns)
    if len(arr) < 2:
        raise ValueError(f"样本不足：年化波动至少需要 2 个收益观测，当前 {len(arr)}")
    np, _ = require_quant()
    return float(np.std(arr, ddof=1) * np.sqrt(periods))


def _daily_rf(rf: float, periods: int) -> float:
    """年化 rf 折算为日频（几何复利）。"""
    return (1.0 + max(rf, -0.9999)) ** (1.0 / periods) - 1.0


def sharpe(returns: Iterable[float], rf: float = 0.0, periods: int = 252) -> float:
    """Sharpe = mean(r - r_f_d) / std(r - r_f_d) × √periods（年化）。

    常数收益序列 σ=0 时：超额>0 → inf，超额=0 → 0.0，超额<0 → -inf。
    """
    arr = _clean(returns)
    if len(arr) < 2:
        raise ValueError(f"样本不足：Sharpe 至少需要 2 个收益观测，当前 {len(arr)}")
    np, _ = require_quant()
    rfd = _daily_rf(rf, periods)
    excess = arr - rfd
    sd = float(np.std(excess, ddof=1))
    mu = float(np.mean(excess))
    if sd == 0.0:
        if mu > 0:
            return float("inf")
        if mu < 0:
            return float("-inf")
        return 0.0
    return mu / sd * np.sqrt(periods)


def sortino(returns: Iterable[float], rf: float = 0.0, periods: int = 252) -> float:
    """Sortino = mean(r - r_f_d) / √(mean(min(r - r_f_d, 0)²)) × √periods。"""
    arr = _clean(returns)
    if len(arr) < 2:
        raise ValueError(f"样本不足：Sortino 至少需要 2 个收益观测，当前 {len(arr)}")
    np, _ = require_quant()
    rfd = _daily_rf(rf, periods)
    excess = arr - rfd
    downside = np.minimum(excess, 0.0)
    dd_var = float(np.mean(downside ** 2))
    mu = float(np.mean(excess))
    if dd_var == 0.0:
        if mu > 0:
            return float("inf")
        if mu < 0:
            return float("-inf")
        return 0.0
    return mu / np.sqrt(dd_var) * np.sqrt(periods)


def max_drawdown(navs: Iterable[float]) -> dict:
    """最大回撤。返回 {max_dd(正数比例), peak_nav, trough_nav, peak_idx, trough_idx}。"""
    np, _ = require_quant()
    arr = _to_array(navs)
    if len(arr) < 2:
        raise ValueError(f"样本不足：最大回撤至少需要 2 个净值点，当前 {len(arr)}")
    running_max = np.maximum.accumulate(arr)
    dd = arr / running_max - 1.0
    trough_idx = int(np.argmin(dd))
    peak_idx = int(np.argmax(arr[: trough_idx + 1]))
    return {
        "max_dd": float(-dd[trough_idx]),
        "peak_nav": float(arr[peak_idx]),
        "trough_nav": float(arr[trough_idx]),
        "peak_idx": peak_idx,
        "trough_idx": trough_idx,
    }


def alpha_beta(
    fund_ret: Iterable[float], bench_ret: Iterable[float], periods: int = 252
) -> dict:
    """单因子（市场）回归：r_fund = α + β·r_bench + ε。

    返回 {beta, alpha_daily, alpha_annual, r2, n}。样本不足抛 ValueError。
    """
    np, _ = require_quant()
    f = _to_array(fund_ret)
    b = _to_array(bench_ret)
    if len(f) != len(b):
        raise ValueError(
            f"基金与基准收益长度不一致：{len(f)} vs {len(b)}"
        )
    mask = np.isfinite(f) & np.isfinite(b)
    f, b = f[mask], b[mask]
    if len(f) < 3:
        raise ValueError(f"样本不足：alpha_beta 至少需要 3 个配对观测，当前 {len(f)}")
    var_b = float(np.var(b, ddof=1))
    if var_b == 0.0:
        raise ValueError("基准收益方差为 0，回归奇异，无法估计 beta")
    beta = float(np.cov(f, b, ddof=1)[0, 1] / var_b)
    alpha_d = float(np.mean(f) - beta * np.mean(b))
    resid = f - (alpha_d + beta * b)
    ss_res = float(np.sum(resid ** 2))
    ss_tot = float(np.sum((f - np.mean(f)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    alpha_annual = (1.0 + alpha_d) ** periods - 1.0
    return {
        "beta": beta,
        "alpha_daily": alpha_d,
        "alpha_annual": float(alpha_annual),
        "r2": float(r2),
        "n": int(len(f)),
    }


def _excess_series(fund_ret: Iterable[float], bench_ret: Iterable[float]) -> Any:
    np, _ = require_quant()
    f = _to_array(fund_ret)
    b = _to_array(bench_ret)
    if len(f) != len(b):
        raise ValueError(f"基金与基准收益长度不一致：{len(f)} vs {len(b)}")
    mask = np.isfinite(f) & np.isfinite(b)
    return f[mask] - b[mask]


def tracking_error(
    fund_ret: Iterable[float], bench_ret: Iterable[float], periods: int = 252
) -> float:
    """年化跟踪误差：std(r_fund - r_bench) × √periods。"""
    np, _ = require_quant()
    ex = _excess_series(fund_ret, bench_ret)
    if len(ex) < 2:
        raise ValueError(f"样本不足：跟踪误差至少需要 2 个配对观测，当前 {len(ex)}")
    return float(np.std(ex, ddof=1) * np.sqrt(periods))


def information_ratio(
    fund_ret: Iterable[float], bench_ret: Iterable[float], periods: int = 252
) -> float:
    """信息比率：mean(r_fund - r_bench) / std(r_fund - r_bench) × √periods。"""
    np, _ = require_quant()
    ex = _excess_series(fund_ret, bench_ret)
    if len(ex) < 2:
        raise ValueError(f"样本不足：信息比率至少需要 2 个配对观测，当前 {len(ex)}")
    sd = float(np.std(ex, ddof=1))
    if sd <= 1e-12:
        return 0.0
    return float(np.mean(ex) / sd * np.sqrt(periods))


def capture_ratios(
    fund_ret: Iterable[float], bench_ret: Iterable[float]
) -> dict:
    """上行/下行捕获率。

    up = 基准上涨日基金平均收益 / 基准平均收益；down 同理（均为正百分数口径）。
    某侧样本为空或基准均值为 0 时对应侧为 None（不静默给 0）。
    """
    np, _ = require_quant()
    f = _to_array(fund_ret)
    b = _to_array(bench_ret)
    if len(f) != len(b):
        raise ValueError(f"基金与基准收益长度不一致：{len(f)} vs {len(b)}")
    mask = np.isfinite(f) & np.isfinite(b)
    f, b = f[mask], b[mask]
    up_m = b > 0
    dn_m = b < 0
    up = None
    down = None
    if up_m.sum() > 0:
        bm = float(np.mean(b[up_m]))
        if bm != 0.0:
            up = float(np.mean(f[up_m]) / bm)
    if dn_m.sum() > 0:
        bm = float(np.mean(b[dn_m]))
        if bm != 0.0:
            down = float(np.mean(f[dn_m]) / bm)
    return {"up": up, "down": down, "n_up": int(up_m.sum()), "n_down": int(dn_m.sum())}


def calmar(navs: Iterable[float], periods: int = 252) -> float:
    """Calmar = 年化收益 / |最大回撤|。"""
    arr = _clean(navs)
    if len(arr) < 2:
        raise ValueError(f"样本不足：Calmar 至少需要 2 个净值点，当前 {len(arr)}")
    rets = arr[1:] / arr[:-1] - 1.0
    ad = annualized_return(rets, periods)
    mdd = max_drawdown(arr)["max_dd"]
    if mdd == 0.0:
        raise ValueError("最大回撤为 0，无法计算 Calmar")
    return float(ad / mdd)


def _align_items(
    items: Sequence[dict], as_of: str
) -> list[dict]:
    """按日期过滤 date <= as_of 并按日期升序返回。items 形如 [{date, nav}]。"""
    rows = [it for it in items if str(it.get("date", "")) <= str(as_of)]
    rows = [it for it in rows if it.get("nav") is not None]
    rows.sort(key=lambda it: str(it["date"]))
    return rows


def fund_risk_profile(
    nav_items: Sequence[dict],
    bench_items: Sequence[dict] | None,
    as_of: str,
    windows: tuple[int, ...] = (63, 126, 252),
    periods: int = 252,
    rf: float = 0.0,
) -> dict:
    """R1 风险画像（严格只用 date <= as_of 的数据）。

    nav_items / bench_items: [{date: "YYYY-MM-DD", nav: float}]，按日期对齐。
    返回 {as_of, n_nav, windows: {w: {...metrics}}, overall: {...}}。
    数据不足的窗口在其 dict 中标 status="insufficient" 而非省略。
    """
    np, _ = require_quant()
    rows = _align_items(nav_items, as_of)
    navs = [float(it["nav"]) for it in rows]
    dates = [str(it["date"]) for it in rows]
    out: dict = {
        "as_of": str(as_of),
        "n_nav": len(navs),
        "windows": {},
        "overall": {},
        "warnings": [],
    }
    if len(navs) < 3:
        out["warnings"].append("净值点不足 3 个，无法计算风险画像")
        return out
    nav_arr = np.asarray(navs, dtype=float)

    def _slice_profile(nav_window: list[float], bench_window: list[float] | None) -> dict:
        nav_arr = np.asarray(nav_window, dtype=float)
        rets = nav_arr[1:] / nav_arr[:-1] - 1.0
        prof: dict = {"status": "ok", "n": int(len(rets))}
        prof["annualized_return"] = annualized_return(rets, periods)
        prof["annualized_vol"] = annualized_vol(rets, periods)
        prof["sharpe"] = sharpe(rets, rf=rf, periods=periods)
        prof["max_drawdown"] = max_drawdown(nav_window)["max_dd"]
        if bench_window is not None and len(bench_window) >= 3:
            b_arr = np.asarray(bench_window, dtype=float)
            brets = b_arr[1:] / b_arr[:-1] - 1.0
            n = min(len(rets), len(brets))
            f_r = rets[-n:]
            b_r = brets[-n:]
            try:
                ab = alpha_beta(f_r, b_r, periods)
                prof["beta"] = ab["beta"]
                prof["alpha_annual"] = ab["alpha_annual"]
                prof["alpha_r2"] = ab["r2"]
            except ValueError as exc:
                out["warnings"].append(str(exc))
            prof["tracking_error"] = tracking_error(f_r, b_r, periods)
            prof["information_ratio"] = information_ratio(f_r, b_r, periods)
            cap = capture_ratios(f_r, b_r)
            prof["up_capture"] = cap["up"]
            prof["down_capture"] = cap["down"]
        return prof

    bench_map: dict[str, float] = {}
    if bench_items:
        for bit in _align_items(bench_items, as_of):
            try:
                bench_map[str(bit["date"])] = float(bit["nav"])
            except (TypeError, ValueError):
                continue
    bench_aligned = [bench_map.get(d) for d in dates]

    for w in windows:
        if len(nav_arr) < w + 1:
            out["windows"][str(w)] = {
                "status": "insufficient",
                "need": w + 1,
                "have": len(nav_arr),
            }
            continue
        nav_w = nav_arr[-w - 1:]
        bench_w: list[float] | None = None
        if bench_items:
            b_slice = [b for b in bench_aligned[-w - 1:] if b is not None]
            # 仅当该窗口内基准与基金点数匹配时才参与相对指标
            if len(b_slice) == len(nav_w):
                bench_w = b_slice
        out["windows"][str(w)] = _slice_profile(list(nav_w), bench_w)

    out["overall"] = _slice_profile(list(nav_arr), None)
    return out


def peer_percentile(values: dict) -> dict:
    """同类分位：每个 code 的值在样本中的升序百分位（0~1，越大越好）。

    公式：rank_asc / (n - 1)，n=1 时返回 0.5。
    """
    if not values:
        return {}
    np, _ = require_quant()
    items = [(k, float(v)) for k, v in values.items() if v is not None and np.isfinite(v)]
    if not items:
        return {k: None for k in values}
    keys = [k for k, _ in items]
    arr = np.asarray([v for _, v in items])
    n = len(arr)
    if n == 1:
        return {keys[0]: 0.5}
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n)
    # Ties must not reward whichever fund happened to come last in the watchlist.
    ordered = arr[order]
    ranks[order] = (np.searchsorted(ordered, ordered, side="left")
                    + np.searchsorted(ordered, ordered, side="right") - 1) / 2.0
    pct = ranks / (n - 1)
    return {k: float(p) for k, p in zip(keys, pct)}
