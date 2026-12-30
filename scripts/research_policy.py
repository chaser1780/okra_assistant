"""Shared point-in-time gates for live research and LLM memory."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from common import SHANGHAI_TZ, load_json_if_exists, validated_advice_path


def verified_publication(day: str, run: dict, advice: dict) -> datetime | None:
    """Require a single, dated live decision before settling, resuming or learning."""
    if (not run.get("run_id") or run.get("status") != "ok" or run.get("is_mock") is not False
            or run.get("production_eligible") is not True or run.get("report_date") != day
            or advice.get("execution_eligible") is not True or advice.get("advice_is_mock")
            or advice.get("analysis_run_id") != run["run_id"] or advice.get("report_date") != day):
        return None
    try:
        start = datetime.fromisoformat(run["generated_at"])
        end = datetime.fromisoformat(run["published_at"])
        if start.tzinfo is None or end.tzinfo is None or end < start:
            return None
        published = end.astimezone(SHANGHAI_TZ)
        if start.astimezone(SHANGHAI_TZ).date() == published.date() and published.date().isoformat() == day:
            return published
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return None


def clean_snapshot(run: dict) -> bool:
    snapshot = run.get("replay_snapshot_capture") or {}
    return bool(snapshot.get("status") == "captured" and snapshot.get("snapshot_id")
                and snapshot.get("contamination_finding_count") == 0)


def memory_batch_reason(home: Path, day: str, meta: dict) -> str:
    if meta.get("trigger") == "backfill" or str(meta.get("started_at_shanghai") or "")[:10] != day:
        return "historical_research"
    if meta.get("analysis_quality") != "after_close":
        return "not_after_close"
    if meta.get("mock"):
        return "mock_research"
    run = load_json_if_exists(home / "db" / "phase8" / "promoted_runs" / f"{day}.json")
    snapshot = run.get("replay_snapshot_capture") or {}
    if snapshot.get("status") != "captured" or not snapshot.get("snapshot_id"):
        return "snapshot_unavailable"
    if not clean_snapshot(run):
        return "snapshot_unverified"
    advice = load_json_if_exists(validated_advice_path(home, day))
    if run.get("run_id") != meta.get("analysis_run_id") or not verified_publication(day, run, advice):
        return "unverified_decision"
    return ""


def visible_memory(record: dict, day: str) -> bool:
    """Filter on read. Do not rewrite old records or alter the audit trail."""
    meta = record.get("metadata") or {}
    if record.get("status") in {"archived", "rejected"} or meta.get("formalInfluence") is False:
        return False
    start, end = str(record.get("valid_from") or "")[:10], str(record.get("valid_until") or "")[:10]
    try:
        if (start and date.fromisoformat(start) > date.fromisoformat(day)) or (
                end and date.fromisoformat(end) < date.fromisoformat(day)):
            return False
    except ValueError:
        return False
    if record.get("source") == "llm_long_memory_analysis":
        if record.get("status") == "candidate" or meta.get("mock"):
            return False
        # A historical observation written later cannot prove what was known then.
        source_day = str(meta.get("report_date") or start)[:10]
        # An explicitly approved user policy applies prospectively from its approval date.
        if record.get("status") == "permanent" and record.get("approved_by"):
            approved = str(record.get("approved_at") or "")[:10]
            return bool(approved and approved <= day)
        if not source_day or source_day > day or str(record.get("created_at") or "")[:10] > source_day:
            return False
    return True


def eligible_records(home: Path, records: list, day: str) -> list:
    cache = {}
    result = []
    for record in records:
        if not isinstance(record, dict) or not visible_memory(record, day):
            continue
        if record.get("domain") == "execution" or (record.get("metadata") or {}).get("learning_scope") == "execution_only":
            continue
        if record.get("source") == "llm_long_memory_analysis":
            approved = str(record.get("approved_at") or "")[:10]
            if record.get("status") == "permanent" and record.get("approved_by") and approved and approved <= day:
                result.append(record)
                continue
            source = str((record.get("metadata") or {}).get("report_date") or record.get("valid_from"))[:10]
            try:
                date.fromisoformat(source)
            except ValueError:
                continue
            if source not in cache:
                run = load_json_if_exists(home / "db" / "phase8" / "promoted_runs" / f"{source}.json")
                advice = load_json_if_exists(validated_advice_path(home, source))
                cache[source] = run.get("run_id") if clean_snapshot(run) and verified_publication(source, run, advice) else None
            if not cache[source] or cache[source] != record.get("source_analysis_run_id"):
                continue
        result.append(record)
    return result
