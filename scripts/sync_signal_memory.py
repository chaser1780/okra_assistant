"""sync_signal_memory.py — R10 结构化判断-结果记忆增量同步（WP-D）。

读取 db/outcome_events（经 signal_samples 统一重建）、db/action_tickets、
db/decision_shadow，把已结算信号幂等写入
``db/signal_memory/signal_outcomes.sqlite``（rule_set = legacy / quant_v2 / llm_layer）。

幂等：主键 (rule_set, fund_code, horizon, base_date, source_ref)，重复执行不重复计数。
不依赖 numpy；不调用 LLM；不联网。

用法：
    python sync_signal_memory.py --agent-home <dir> [--date YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from common import dump_json, load_json_if_exists, resolve_agent_home, resolve_date, timestamp_now
from signal_memory import signal_memory_db_path, sync_rows
from signal_samples import build_samples


def run_sync(agent_home: Path, *, report_date: str) -> dict:
    samples = build_samples(agent_home, report_date=report_date)
    rows = []
    for sample in samples:
        if sample.get("hit") is None or sample.get("learning_eligible") is False:
            continue
        rows.append(
            {
                "rule_set": sample["rule_set"],
                "fund_code": sample["fund_code"],
                "category": sample["category"],
                "direction": sample["direction"],
                "confidence_tier": sample["confidence_tier"],
                "size_tier": sample["size_tier"],
                "horizon": sample["horizon"],
                "base_date": sample["base_date"],
                "evaluation_date": max(sample["evaluation_date"], sample.get("known_on", "")),
                "excess_return_pct": sample["excess_return_pct"],
                "hit": sample["hit"],
                "source_ref": sample["source_ref"],
            }
        )
    written = sync_rows(agent_home, rows)
    by_rule: dict[str, int] = {}
    for row in rows:
        by_rule[row["rule_set"]] = by_rule.get(row["rule_set"], 0) + 1
    return {
        "schema_version": "quant.v1",
        "kind": "signal_memory_sync",
        "report_date": report_date,
        "status": "ok",
        "generated_at": timestamp_now(),
        "db_path": signal_memory_db_path(agent_home).as_posix(),
        "candidate_rows": len(rows),
        "upserted_rows": written,
        "by_rule_set": by_rule,
        "warnings": [],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Sync structured signal outcomes into signal_memory sqlite.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", default="", help="Report date YYYY-MM-DD (default today); evaluation cutoff.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date or None)
    result = run_sync(agent_home, report_date=report_date)
    db_path = Path(result["db_path"])
    dump_json(db_path.with_suffix(".sync_report.json"), result)
    print(
        f"signal_memory sync: upserted {result['upserted_rows']} rows "
        f"(candidates={result['candidate_rows']}) -> {result['db_path']}"
    )


if __name__ == "__main__":
    sys.exit(main())  # type: ignore[func-returns-value]
