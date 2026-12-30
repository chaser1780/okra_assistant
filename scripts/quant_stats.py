"""quant_stats.py — R2/§5 跨样本统计与校准（WP-A，契约 §2）。

只依赖 numpy/scipy（延迟导入）；不读写文件。
样本不足、常数输入等情况抛 ValueError（中文）或返回带 warnings 的 dict，不静默。

参考文献：
- Brier (1950) Verification of Forecasts Expressed in Terms of Probability.
- Naeini et al. (2015) Obtaining Well Calibrated Probability Estimators (ECE).
- scipy.stats.spearmanr — Spearman 秩相关（IC 标准口径）。
- Efron & Tibshirani (1993) An Introduction to the Bootstrap.
- 配对样本 t 检验：paired t-test（Student 1908 口径）。
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from quant_runtime import require_quant


def _clean_pair(x: Iterable[float], y: Iterable[float]):
    np, _ = require_quant()
    xa = np.asarray(list(x), dtype=float)
    ya = np.asarray(list(y), dtype=float)
    if xa.shape != ya.shape:
        raise ValueError(f"两组数据长度不一致：{xa.shape} vs {ya.shape}")
    mask = np.isfinite(xa) & np.isfinite(ya)
    return xa[mask], ya[mask]


def hit_rate(values: Iterable[float], threshold: float = 0.0) -> float:
    """命中率：values 中严格大于 threshold 的比例。"""
    np, _ = require_quant()
    arr = np.asarray(list(values), dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) == 0:
        raise ValueError("样本不足：hit_rate 需要至少 1 个有效观测")
    return float(np.mean(arr > threshold))


def spearman_ic(x: Iterable[float], y: Iterable[float]) -> float:
    """Spearman 秩相关（IC）。与 scipy.stats.spearmanr 一致；常数列返回 NaN。"""
    np, scipy = require_quant()
    xa, ya = _clean_pair(x, y)
    if len(xa) < 2:
        raise ValueError(f"样本不足：Spearman IC 至少需要 2 个配对观测，当前 {len(xa)}")
    if float(np.std(xa)) == 0.0 or float(np.std(ya)) == 0.0:
        return float("nan")
    rho, _ = scipy.stats.spearmanr(xa, ya)
    return float(rho)


def ic_series_summary(ics: Iterable[float]) -> dict:
    """IC 序列汇总：{mean, std, icir, t_stat, n}。

    icir = mean(IC)/std(IC)；t_stat = icir·√n。n<2 时 std/icir/t 为 None。
    """
    np, _ = require_quant()
    arr = np.asarray(list(ics), dtype=float)
    arr = arr[np.isfinite(arr)]
    n = int(len(arr))
    if n == 0:
        raise ValueError("样本不足：IC 序列为空")
    mean = float(np.mean(arr))
    out: dict = {"mean": mean, "std": None, "icir": None, "t_stat": None, "n": n}
    if n >= 2:
        std = float(np.std(arr, ddof=1))
        out["std"] = std
        if std > 0:
            out["icir"] = mean / std
            out["t_stat"] = mean / std * np.sqrt(n)
    return out


def brier_score(probs: Iterable[float], outcomes: Iterable[float]) -> float:
    """Brier = mean((p - outcome)²)，outcome ∈ {0,1}。"""
    np, _ = require_quant()
    probs_arr, out_arr = _clean_pair(probs, outcomes)
    if len(probs_arr) == 0:
        raise ValueError("样本不足：Brier 分数为空")
    return float(np.mean((probs_arr - out_arr) ** 2))


def expected_calibration_error(
    probs: Iterable[float], outcomes: Iterable[float], n_bins: int = 10
) -> dict:
    """ECE（等宽分箱于 [0,1]）。

    返回 {ece, bins: [{lo, hi, mean_p, hit_rate, n}]}。
    空箱跳过；总样本为 0 时抛 ValueError。
    """
    np, _ = require_quant()
    probs_arr, out_arr = _clean_pair(probs, outcomes)
    n = int(len(probs_arr))
    if n == 0:
        raise ValueError("样本不足：校准数据为空")
    if n_bins < 1:
        raise ValueError("n_bins 必须 >= 1")
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    bins: list[dict] = []
    for i in range(n_bins):
        lo, hi = float(edges[i]), float(edges[i + 1])
        if i == n_bins - 1:
            mask = (probs_arr >= lo) & (probs_arr <= hi)
        else:
            mask = (probs_arr >= lo) & (probs_arr < hi)
        cnt = int(mask.sum())
        if cnt == 0:
            continue
        mean_p = float(np.mean(probs_arr[mask]))
        hit = float(np.mean(out_arr[mask]))
        bins.append(
            {"lo": lo, "hi": hi, "mean_p": mean_p, "hit_rate": hit, "n": cnt}
        )
        ece += (cnt / n) * abs(mean_p - hit)
    return {"ece": float(ece), "bins": bins, "n": n}


def bootstrap_ci(
    values: Iterable[float],
    stat: str = "mean",
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 0,
) -> dict:
    """bootstrap 百分位置信区间。

    stat ∈ {"mean", "std"}。返回 {estimate, lo, hi, n}。
    """
    np, _ = require_quant()
    arr = np.asarray(list(values), dtype=float)
    arr = arr[np.isfinite(arr)]
    n = int(len(arr))
    if n == 0:
        raise ValueError("样本不足：bootstrap 数据为空")
    if stat not in ("mean", "std"):
        raise ValueError(f"不支持的统计量：{stat}")
    rng = np.random.default_rng(seed)
    est = float(np.mean(arr) if stat == "mean" else np.std(arr, ddof=1))
    idx = rng.integers(0, n, size=(int(n_boot), n))
    samp = arr[idx]
    boot = np.mean(samp, axis=1) if stat == "mean" else np.std(samp, axis=1, ddof=1)
    lo = float(np.percentile(boot, 100 * alpha / 2))
    hi = float(np.percentile(boot, 100 * (1 - alpha / 2)))
    return {"estimate": est, "lo": lo, "hi": hi, "n": n, "stat": stat}


def paired_diff_test(a: Iterable[float], b: Iterable[float]) -> dict:
    """配对差值检验：{mean_diff, t_stat, p_value, n}（双侧 p，t 分布，n-1 自由度）。"""
    np, scipy = require_quant()
    xa, xb = _clean_pair(a, b)
    n = int(len(xa))
    if n < 2:
        raise ValueError(f"样本不足：配对检验至少需要 2 个配对观测，当前 {n}")
    d = xa - xb
    mean_d = float(np.mean(d))
    sd = float(np.std(d, ddof=1))
    if sd == 0.0:
        return {"mean_diff": mean_d, "t_stat": 0.0 if mean_d == 0 else float("inf"),
                "p_value": 1.0 if mean_d == 0 else 0.0, "n": n}
    t = mean_d / (sd / np.sqrt(n))
    p = float(2.0 * scipy.stats.t.sf(abs(t), df=n - 1))
    return {
        "mean_diff": mean_d,
        "t_stat": float(t),
        "p_value": p,
        "n": n,
    }
