"""portfolio_models.py — R4/R8 组合模型库（WP-A，契约 §2）。

只依赖 numpy/scipy（延迟导入）；不读写文件。

参考文献：
- Ledoit & Wolf (2004) A well-conditioned estimator for large-dimensional
  covariance matrices, J. Multivariate Analysis — 常数相关收缩目标。
- Black & Litterman (1992) Global Portfolio Optimization, FAJ.
- López de Prado (2016) Building Diversified Portfolios that Outperform
  Out-of-Sample (HRP), Journal of Portfolio Management.
- Markowitz (1952) 均值-方差；vol target: 风险平价 / 目标波动口径。
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from quant_runtime import require_quant


def _np():
    np, _ = require_quant()
    return np


def portfolio_vol(weights: Iterable[float], cov: Iterable[Iterable[float]]) -> float:
    """组合波动 √(w'Σw)。"""
    np = _np()
    w = np.asarray(list(weights), dtype=float)
    s = np.asarray(list(cov), dtype=float)
    if w.shape[0] != s.shape[0]:
        raise ValueError(f"权重与协方差维度不一致：{w.shape[0]} vs {s.shape[0]}")
    if s.ndim != 2 or s.shape[0] != s.shape[1]:
        raise ValueError("协方差矩阵必须是方阵")
    v = float(w @ s @ w)
    if v < 0:
        raise ValueError("w'Σw 为负，协方差矩阵非半正定")
    return float(np.sqrt(v))


def ledoit_wolf_shrinkage(returns_matrix: Iterable[Iterable[float]]) -> dict:
    """Ledoit-Wolf 2004 常数相关收缩协方差。

    参数 returns_matrix: 行=时间，列=资产（T×N）。
    返回 {cov, shrinkage, n_obs, n_assets}。shrinkage ∈ [0,1]。

    方法：样本协方差 S（1/T），目标 F：对角=S_ii，非对角=ρ̄·s_i·s_j
    （ρ̄ 为平均样本相关系数）。收缩强度 β = clip((π−γ)/(Tπ), 0, 1)，
    其中 π=Σ_{ij} Var(x_ti·x_tj)，γ=||F−S||_F²（常数相关目标下交叉项
    α=π，故闭式为上式）。返回 Σ̂=(1−β)S+βF。
    """
    np = _np()
    X = np.asarray(list(returns_matrix), dtype=float)
    if X.ndim != 2:
        raise ValueError("returns_matrix 必须是二维矩阵（时间×资产）")
    T, N = X.shape
    if T < 3:
        raise ValueError(f"样本不足：Ledoit-Wolf 至少需要 3 行观测，当前 {T}")
    if N < 2:
        raise ValueError(f"至少需要 2 个资产，当前 {N}")
    Xc = X - X.mean(axis=0, keepdims=True)
    S = (Xc.T @ Xc) / T
    s = np.sqrt(np.diag(S))
    if np.any(s <= 0):
        raise ValueError("存在零方差资产，无法计算 Ledoit-Wolf 收缩")
    # 常数相关目标 F
    corr = S / np.outer(s, s)
    rho_bar = (corr.sum() - N) / (N * (N - 1))
    F = rho_bar * np.outer(s, s)
    np.fill_diagonal(F, np.diag(S))
    # π = Σ Var(x_ti x_tj)
    Y = Xc ** 2
    phi = (Y.T @ Y) / T - S ** 2
    pi = float(phi.sum())
    gamma = float(((F - S) ** 2).sum())
    if pi <= 0:
        beta = 0.0
    else:
        beta = float((pi - gamma) / (T * pi))
    beta = min(1.0, max(0.0, beta))
    cov = (1.0 - beta) * S + beta * F
    return {"cov": cov, "shrinkage": beta, "n_obs": int(T), "n_assets": int(N)}


def black_litterman(
    prior_weights: Iterable[float],
    cov: Iterable[Iterable[float]],
    views_P: Sequence[Sequence[float]] | None,
    views_Q: Sequence[float] | None,
    view_confidences: Sequence[float] | None,
    tau: float = 0.05,
    risk_aversion: float = 2.5,
) -> dict:
    """Black-Litterman 后验。

    - 均衡收益 Π = δ Σ w（δ=risk_aversion）。
    - 观点 P·μ=Q；不确定性 Ω_ii = τ·(PΣP')_ii/c_i，c_i∈(0,1]（c 越大越自信）。
    - 无观点（views_P 为空或 None）时后验收益严格等于 Π。
    返回 {posterior_returns, posterior_cov, weights, prior_returns}。
    """
    np = _np()
    w = np.asarray(list(prior_weights), dtype=float)
    S = np.asarray(list(cov), dtype=float)
    N = w.shape[0]
    if S.shape != (N, N):
        raise ValueError(f"协方差维度必须为 {N}×{N}")
    if tau <= 0 or risk_aversion <= 0:
        raise ValueError("tau 与 risk_aversion 必须为正数")

    pi_eq = risk_aversion * S @ w
    no_views = (
        views_P is None
        or len(views_P) == 0
        or views_Q is None
        or len(views_Q) == 0
    )
    if no_views:
        post_mu = pi_eq.copy()
        post_cov = S.copy()
    else:
        P = np.asarray(list(views_P), dtype=float)
        Q = np.asarray(list(views_Q), dtype=float)
        if P.ndim != 2 or P.shape[1] != N:
            raise ValueError(f"views_P 必须是 (k, {N}) 矩阵")
        if Q.shape[0] != P.shape[0]:
            raise ValueError("views_Q 与 views_P 行数不一致")
        if view_confidences is None or len(view_confidences) != P.shape[0]:
            raise ValueError("view_confidences 必须与观点数量一致")
        c = np.asarray(list(view_confidences), dtype=float)
        if np.any(c <= 0) or np.any(c > 1):
            raise ValueError("view_confidences 必须落在 (0,1]")
        diag_pspp = np.diag(P @ S @ P.T)
        if np.any(diag_pspp <= 0):
            raise ValueError("观点方差 PΣP' 非正，无法设定 Ω")
        Omega = np.diag(tau * diag_pspp / c)
        tauS_inv = np.linalg.inv(tau * S)
        M_inv = tauS_inv + P.T @ np.linalg.inv(Omega) @ P
        M = np.linalg.inv(M_inv)
        post_mu = M @ (tauS_inv @ pi_eq + P.T @ np.linalg.inv(Omega) @ Q)
        post_cov = S + M
    # 后验权重（无约束 BL 权重）：w = (δ·Σ̂)^{-1} μ̂
    raw_w = np.linalg.solve(risk_aversion * post_cov, post_mu)
    return {
        "posterior_returns": post_mu,
        "posterior_cov": post_cov,
        "weights": raw_w,
        "prior_returns": pi_eq,
    }


def _ivp_weights(cov: Any) -> Any:
    """逆方差权重。"""
    np = _np()
    ivp = 1.0 / np.diag(cov)
    return ivp / ivp.sum()


def _cluster_var(cov: Any, idx: list[int]) -> float:
    np = _np()
    sub = cov[np.ix_(idx, idx)]
    w = _ivp_weights(sub)
    return float(w @ sub @ w)


def hrp_weights(
    cov: Iterable[Iterable[float]], labels: Sequence[str] | None = None
) -> dict:
    """HRP 层次风险平价权重（López de Prado 2016）。

    流程：距离矩阵 d_ij=√(0.5(1−ρ_ij)) → single-linkage 树 → 准对角化 →
    递归二分（簇内逆方差）。返回 {weights: dict[label→w], order: [labels]}。
    """
    np, scipy = require_quant()
    S = np.asarray(list(cov), dtype=float)
    N = S.shape[0]
    if S.shape != (N, N):
        raise ValueError("协方差必须是方阵")
    if N < 2:
        raise ValueError(f"至少 2 个资产，当前 {N}")
    if labels is None:
        labels = [str(i) for i in range(N)]
    if len(labels) != N:
        raise ValueError(f"labels 长度 {len(labels)} 与资产数 {N} 不一致")
    std = np.sqrt(np.diag(S))
    if np.any(std <= 0):
        raise ValueError("存在零方差资产，HRP 无法计算")
    corr = S / np.outer(std, std)
    dist = np.sqrt(np.clip(0.5 * (1.0 - corr), 0.0, None))
    np.fill_diagonal(dist, 0.0)
    # 准对角化：single linkage
    tri = scipy.spatial.distance.squareform(dist, checks=False)
    link = scipy.cluster.hierarchy.linkage(tri, method="single")
    # 叶子顺序（准对角）
    order = list(scipy.cluster.hierarchy.leaves_list(link))
    # 递归二分
    w = np.ones(N)
    clusters = [order]
    while clusters:
        new_clusters = []
        for cl in clusters:
            if len(cl) <= 1:
                continue
            split = len(cl) // 2
            left, right = cl[:split], cl[split:]
            v_left = _cluster_var(S, left)
            v_right = _cluster_var(S, right)
            alpha = 1.0 - v_left / (v_left + v_right)
            w[left] *= alpha
            w[right] *= 1.0 - alpha
            new_clusters.extend([left, right])
        clusters = new_clusters
    w = w / w.sum()
    return {
        "weights": {str(labels[i]): float(w[i]) for i in range(N)},
        "order": [str(labels[i]) for i in order],
    }


def mean_variance_weights(
    mu: Iterable[float],
    cov: Iterable[Iterable[float]],
    bounds: Sequence[tuple[float, float]] | None = None,
    risk_aversion: float = 1.0,
) -> dict:
    """均值-方差（long-only，Σw=1）：max w'μ − (δ/2) w'Σw。

    bounds: 每个资产的 (lo, hi)，默认 (0, 1)。SLSQP 求解。
    返回 {weights, objective}。优化失败抛 RuntimeError。
    """
    np, scipy = require_quant()
    m = np.asarray(list(mu), dtype=float)
    S = np.asarray(list(cov), dtype=float)
    N = m.shape[0]
    if S.shape != (N, N):
        raise ValueError(f"协方差必须为 {N}×{N}")
    if bounds is None:
        bnds = [(0.0, 1.0)] * N
    else:
        bnds = [(float(lo), float(hi)) for lo, hi in bounds]
        if len(bnds) != N:
            raise ValueError("bounds 数量与资产数不一致")

    def neg_obj(wv: Any) -> float:
        return float(-(wv @ m - 0.5 * risk_aversion * (wv @ S @ wv)))

    x0 = np.ones(N) / N
    cons = ({"type": "eq", "fun": lambda wv: wv.sum() - 1.0},)
    res = scipy.optimize.minimize(
        neg_obj, x0, method="SLSQP", bounds=bnds, constraints=cons,
        options={"maxiter": 500, "ftol": 1e-12},
    )
    if not res.success:
        raise RuntimeError(f"均值-方差优化失败：{res.message}")
    wv = np.clip(res.x, 0.0, None)
    wv = wv / wv.sum()
    return {"weights": wv, "objective": float(res.fun)}


def vol_target_scale(
    port_returns: Iterable[float],
    target_vol: float,
    lookback: int = 63,
    cap: tuple[float, float] = (0.5, 1.5),
    periods: int = 252,
) -> dict:
    """R8 波动率目标缩放。

    realized_vol = 最近 lookback 期年化波动；scale = clip(target/realized, cap)。
    样本不足或 realized=0 时抛 ValueError。
    """
    np = _np()
    arr = np.asarray(list(port_returns), dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 2:
        raise ValueError(f"样本不足：vol target 至少需要 2 个收益观测，当前 {len(arr)}")
    window = arr[-int(lookback):]
    realized = float(np.std(window, ddof=1) * np.sqrt(periods))
    if realized <= 0:
        raise ValueError("实现波动为 0，无法计算波动率目标")
    raw = target_vol / realized
    lo, hi = float(cap[0]), float(cap[1])
    scale = min(hi, max(lo, raw))
    return {
        "realized_vol": realized,
        "target_vol": float(target_vol),
        "raw_scale": float(raw),
        "scale": float(scale),
        "n_used": int(len(window)),
    }
