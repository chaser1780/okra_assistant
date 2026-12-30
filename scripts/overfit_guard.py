"""overfit_guard.py — R9 过拟合防护（WP-A）。

- Deflated Sharpe Ratio: Bailey & López de Prado (2014), J. Portfolio Mgmt.
- Probability of Backtest Overfitting (CSCV): Bailey, Borwein, López de Prado
  & Zhu (2017), J. Computational Finance.
- 台账 record_trial / ledger_summary 是本 WP-A 中唯一允许文件 I/O 的函数，
  追加写入 <agent_home>/db/overfit_ledger/ledger.jsonl。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from typing import Any, Iterable

from quant_runtime import require_quant

EULER_GAMMA = 0.5772156649015329


def deflated_sharpe_ratio(
    sr: float,
    n_trials: int,
    n_obs: int,
    skew: float,
    kurt: float,
    sr_var_trials: float,
) -> dict:
    """DSR / PSR。

    sr: 已实现的（如年化口径一致的）Sharpe；n_trials: 尝试的策略数；
    n_obs: 单策略观测数；skew/kurt: 收益序列偏度与超额峰度（kurt 为
    Fisher 口径，正态=0）；sr_var_trials: 各试验 Sharpe 的方差。

    返回 {dsr, psr, sr0}。n_trials<=1 时 sr0=0，dsr==psr。
    """
    np, scipy = require_quant()
    if n_obs < 3:
        raise ValueError(f"样本不足：DSR 至少需要 3 个观测，当前 {n_obs}")
    if n_trials < 1:
        raise ValueError("n_trials 必须 >= 1")
    if sr_var_trials < 0:
        raise ValueError("sr_var_trials 不能为负")

    if n_trials <= 1:
        sr0 = 0.0
    else:
        n = float(n_trials)
        z1 = scipy.stats.norm.ppf(1.0 - 1.0 / n)
        z2 = scipy.stats.norm.ppf(1.0 - 1.0 / n ** 2)
        sr0 = float(np.sqrt(sr_var_trials) * ((1.0 - EULER_GAMMA) * z1 + EULER_GAMMA * z2))

    adj = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr ** 2
    if adj <= 0:
        raise ValueError(f"调整项 1−skew·SR+(kurt−1)/4·SR²={adj} <= 0，无法计算 DSR")
    denom = np.sqrt(adj / (n_obs - 1))
    psr = float(scipy.stats.norm.cdf((sr - 0.0) / denom))
    dsr = float(scipy.stats.norm.cdf((sr - sr0) / denom))
    return {"dsr": dsr, "psr": psr, "sr0": float(sr0)}


def _sharpe_row(returns_block: Any) -> Any:
    """对每个策略（行）计算块内 Sharpe（mean/std，ddof=1；std=0 给 0）。"""
    np, _ = require_quant()
    mu = returns_block.mean(axis=1)
    sd = returns_block.std(axis=1, ddof=1)
    sd = np.where(sd == 0, np.nan, sd)
    return mu / sd


def probability_of_backtest_overfitting(
    perf_matrix: Iterable[Iterable[float]], n_splits: int = 8
) -> dict:
    """CSCV 版本 PBO。

    perf_matrix: 行=策略，列=时序收益（N×T）。把列均分为 n_splits 组，
    枚举 S/2 组训练 / S/2 组测试组合：训练段选 Sharpe 最高策略，看其在测试段
    全部策略中的相对排名 w∈(0,1]，logit=ln(w/(1−w))。
    返回 {pbo, logits, n_strategies, n_obs}。pbo = logits<0 的比例。
    """
    np, _ = require_quant()
    M = np.asarray(list(perf_matrix), dtype=float)
    if M.ndim != 2:
        raise ValueError("perf_matrix 必须是二维矩阵（策略×观测）")
    N, T = M.shape
    if N < 3 or T < n_splits * 2:
        raise ValueError(f"样本不足：需要至少 3 个策略、{n_splits * 2} 个观测")
    if n_splits % 2 != 0 or n_splits < 2:
        raise ValueError("n_splits 必须是 >=2 的偶数")
    S = n_splits
    edges = np.linspace(0, T, S + 1).astype(int)
    blocks = [M[:, edges[i]: edges[i + 1]] for i in range(S)]
    half = S // 2
    logits: list[float] = []
    for train_idx in combinations(range(S), half):
        test_idx = tuple(i for i in range(S) if i not in train_idx)
        train = np.concatenate([blocks[i] for i in train_idx], axis=1)
        test = np.concatenate([blocks[i] for i in test_idx], axis=1)
        sr_tr = _sharpe_row(train)
        if not np.any(np.isfinite(sr_tr)):
            continue
        winner = int(np.nanargmax(sr_tr))
        sr_te = _sharpe_row(test)
        finite = np.isfinite(sr_te)
        rank = (sr_te[finite] < sr_te[winner]).sum()
        denom = finite.sum()
        w = (rank + 0.5) / denom  # 相对排名 w∈(0,1)
        logits.append(float(np.log(w / (1.0 - w))))
    if not logits:
        raise ValueError("CSCV 未能产生任何有效组合（全常数序列？）")
    logits_arr = np.asarray(logits)
    pbo = float(np.mean(logits_arr < 0))
    return {"pbo": pbo, "logits": [float(x) for x in logits_arr],
            "n_strategies": int(N), "n_obs": int(T)}


# ---------------------------------------------------------------- 台账（唯一文件 I/O）

def _ledger_path(agent_home: str | os.PathLike) -> Path:
    return Path(agent_home) / "db" / "overfit_ledger" / "ledger.jsonl"


def record_trial(agent_home: str | os.PathLike, experiment: str, variant: str, metrics: dict) -> Path:
    """追加一条试验记录到 ledger.jsonl，返回写入路径。"""
    path = _ledger_path(agent_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "experiment": str(experiment),
        "variant": str(variant),
        "metrics": dict(metrics),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def ledger_summary(agent_home: str | os.PathLike, experiment: str | None = None) -> dict:
    """读取台账。experiment 为 None 时返回全部；否则只返回该实验的记录。"""
    path = _ledger_path(agent_home)
    records: list[dict] = []
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if experiment is None or rec.get("experiment") == experiment:
                    records.append(rec)
    return {"path": str(path), "experiment": experiment, "records": records, "n": len(records)}
