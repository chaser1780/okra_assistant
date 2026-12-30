"""signal_memory.py — R10 结构化"判断-结果"记忆（WP-D，契约 §3）。

在 ``db/signal_memory/signal_outcomes.sqlite`` 维护一张结构化信号结果表，
供 referee 节点注入统计先验（"历史上该类信号 T+5 命中率 x%、平均超额 y%"）。

硬约束（契约 §0 / §3）：
- 只允许使用 sqlite3 标准库，**不得 import numpy/scipy**；本模块必须保持轻量，
  会在 referee 热路径被调用。
- 数据库文件不存在时 ``signal_priors_for`` 返回 None，**且绝不创建文件**。
- 绝不写入 ``db/long_memory/``。
- rule_set ∈ {"legacy", "quant_v2", "llm_layer"}。

表结构（schema 超集：契约 §3 列出的字段全部保留，另加 evaluation_date 用于
as_of 无前视过滤，created_at 用于排障）：

    signal_outcomes(
        fund_code TEXT, category TEXT, direction TEXT,
        confidence_tier TEXT, size_tier TEXT, horizon TEXT,
        base_date TEXT, evaluation_date TEXT,
        excess_return_pct REAL, hit INTEGER,
        rule_set TEXT, source_ref TEXT, created_at TEXT,
        PRIMARY KEY (rule_set, fund_code, horizon, base_date, source_ref)
    )
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

DB_DIR_NAME = "signal_memory"
DB_FILE_NAME = "signal_outcomes.sqlite"

RULE_SETS = ("legacy", "quant_v2", "llm_layer")
DEFAULT_HORIZON = "T+5"
DEFAULT_MIN_SAMPLES = 20

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS signal_outcomes (
    rule_set TEXT NOT NULL,
    fund_code TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT '',
    confidence_tier TEXT NOT NULL DEFAULT '',
    size_tier TEXT NOT NULL DEFAULT '',
    horizon TEXT NOT NULL,
    base_date TEXT NOT NULL,
    evaluation_date TEXT NOT NULL,
    excess_return_pct REAL,
    hit INTEGER,
    source_ref TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (rule_set, fund_code, horizon, base_date, source_ref)
)
"""

_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_signal_outcomes_lookup
ON signal_outcomes (fund_code, direction, category, horizon, evaluation_date)
"""


def signal_memory_db_path(agent_home: str | Path) -> Path:
    return Path(agent_home) / "db" / DB_DIR_NAME / DB_FILE_NAME


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect_writable(agent_home: str | Path) -> sqlite3.Connection:
    """打开（必要时创建）可写连接。仅 sync 侧使用；查询侧只读打开。"""
    path = signal_memory_db_path(agent_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(_SCHEMA_SQL)
    conn.execute(_INDEX_SQL)
    conn.commit()


def upsert_rows(conn: sqlite3.Connection, rows: Iterable[dict[str, Any]]) -> int:
    """幂等写入：按主键 INSERT OR REPLACE，重复跑 sync 不会重复计数。"""
    count = 0
    created_at = _utc_now_iso()
    payloads = []
    for row in rows:
        rule_set = str(row.get("rule_set") or "")
        if rule_set not in RULE_SETS:
            continue
        fund_code = str(row.get("fund_code") or "").strip()
        horizon = str(row.get("horizon") or "").strip()
        base_date = str(row.get("base_date") or "").strip()
        source_ref = str(row.get("source_ref") or "").strip()
        if not fund_code or not horizon or not base_date or not source_ref:
            continue
        hit = row.get("hit")
        hit_value = None if hit is None else (1 if bool(hit) else 0)
        excess = row.get("excess_return_pct")
        payloads.append(
            (
                rule_set,
                fund_code,
                str(row.get("category") or ""),
                str(row.get("direction") or ""),
                str(row.get("confidence_tier") or ""),
                str(row.get("size_tier") or ""),
                horizon,
                base_date,
                str(row.get("evaluation_date") or base_date),
                float(excess) if excess is not None else None,
                hit_value,
                source_ref,
                created_at,
            )
        )
    conn.executemany(
        """
        INSERT OR REPLACE INTO signal_outcomes (
            rule_set, fund_code, category, direction, confidence_tier, size_tier,
            horizon, base_date, evaluation_date, excess_return_pct, hit, source_ref, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        payloads,
    )
    conn.commit()
    count = len(payloads)
    return count


def sync_rows(agent_home: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    """一键建表 + 幂等写入，返回写入行数。"""
    conn = connect_writable(agent_home)
    try:
        ensure_schema(conn)
        return upsert_rows(conn, rows)
    finally:
        conn.close()


def signal_priors_for(
    agent_home: str | Path,
    fund_code: str,
    category: str = "",
    direction: str = "",
    as_of: str = "",
    *,
    horizon: str = DEFAULT_HORIZON,
    min_samples: int = DEFAULT_MIN_SAMPLES,
) -> dict[str, Any] | None:
    """返回同类信号的历史 T+5 先验（只读、无前视、绝不建库）。

    "同类"按 (category, direction) 聚合（referee 注入的是类别先验）；
    fund_code 仅作为上下文回显。数据库文件不存在 → 返回 None（不创建任何文件）。
    只用 evaluation_date <= as_of 的已结算样本；as_of 为空则不做日期过滤。
    n < min_samples 时返回 ``insufficient=True`` 的 dict（仍给出数值），
    供调用方决定如何使用。
    """
    path = signal_memory_db_path(agent_home)
    if not path.exists():
        return None
    code = str(fund_code or "").strip()
    if not code:
        return None
    where = ["horizon = ?"]
    params: list[Any] = [str(horizon)]
    category = str(category or "").strip()
    direction = str(direction or "").strip()
    if category:
        where.append("category = ?")
        params.append(category)
    if direction:
        where.append("direction = ?")
        params.append(direction)
    as_of = str(as_of or "").strip()
    if as_of:
        where.append("evaluation_date <= ?")
        params.append(as_of)
    sql = (
        "SELECT COUNT(*), AVG(hit), AVG(excess_return_pct) FROM signal_outcomes WHERE "
        + " AND ".join(where)
    )
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        cursor = conn.execute(sql, params)
        row = cursor.fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    n, hit_avg, excess_avg = row if row else (0, None, None)
    n = int(n or 0)
    result: dict[str, Any] = {
        "fund_code": code,
        "category": category,
        "direction": direction,
        "horizon": str(horizon),
        "as_of": as_of,
        "n": n,
        "hit_rate": float(hit_avg) if hit_avg is not None else None,
        "avg_excess_pct": float(excess_avg) if excess_avg is not None else None,
        "min_samples": int(min_samples),
        "insufficient": n < int(min_samples),
    }
    return result
