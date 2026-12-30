"""Fetch daily closes for style / size / bond / money-market indices.

Outputs one JSON per index under ``db/style_index_history/<key>.json`` following
the shared quant contract (schema_version="quant.v1"). The default index list
lives in code; ``config/quant.toml`` can override it via ``[style_indices]``.

Network failures degrade gracefully: an existing cache is kept and marked
``status="degraded"``; without cache a minimal ``status="unavailable"`` product
is written. The process exits 0 unless ``--strict`` is given.

All network access goes through an injectable ``load_raw`` callable so tests
can mock it or point ``--offline-fixture <dir>`` at local fixtures.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import tomllib
from pathlib import Path
from typing import Any, Callable

import requests

from common import (
    dump_json,
    ensure_layout,
    load_json_if_exists,
    resolve_agent_home,
    resolve_date,
    style_index_history_path,
    timestamp_now,
)

EASTMONEY_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}

# secid = "<market>.<code>" where market=1 (SH) / 0 (SZ).
# Codes are eastmoney push2his secids; see report for sources.
DEFAULT_INDICES: list[dict[str, str]] = [
    {"key": "csi300", "name": "沪深300", "secid": "1.000300", "group": "size"},
    {"key": "csi500", "name": "中证500", "secid": "1.000905", "group": "size"},
    {"key": "csi1000", "name": "中证1000", "secid": "1.000852", "group": "size"},
    {"key": "cnsc_growth", "name": "国证大盘成长", "secid": "0.399372", "group": "style"},
    {"key": "cnsc_value", "name": "国证大盘价值", "secid": "0.399373", "group": "style"},
    {"key": "cnsc_small_growth", "name": "国证小盘成长", "secid": "0.399376", "group": "style"},
    {"key": "cnsc_small_value", "name": "国证小盘价值", "secid": "0.399377", "group": "style"},
    {"key": "bond_treasury", "name": "上证国债指数", "secid": "1.000012", "group": "bond"},
]

RawLoader = Callable[[dict[str, str]], dict[str, Any]]


def default_indices() -> list[dict[str, str]]:
    return [dict(item) for item in DEFAULT_INDICES]


def load_quant_toml_indices(agent_home: Path) -> list[dict[str, str]] | None:
    """Read optional ``config/quant.toml`` [style_indices] override.

    Supports:
        [style_indices]
        items = [
          {key = "csi300", name = "沪深300", secid = "1.000300", group = "size"},
        ]
    Returns None when the file or section is absent.
    """
    path = agent_home / "config" / "quant.toml"
    if not path.exists():
        return None
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    section = payload.get("style_indices") if isinstance(payload, dict) else None
    if not isinstance(section, dict):
        return None
    raw_items = section.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return None
    items: list[dict[str, str]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or "").strip()
        secid = str(raw.get("secid") or "").strip()
        if not key or not secid:
            continue
        items.append(
            {
                "key": key,
                "name": str(raw.get("name") or key),
                "secid": secid,
                "group": str(raw.get("group") or ""),
            }
        )
    return items or None


def resolve_indices(agent_home: Path) -> list[dict[str, str]]:
    overrides = load_quant_toml_indices(agent_home)
    return overrides if overrides else default_indices()


def parse_klines(raw: dict[str, Any]) -> list[dict[str, float]]:
    """Extract [{date, close}] from an eastmoney kline response."""
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        raise ValueError("eastmoney kline response missing 'data'")
    rows = data.get("klines")
    if not isinstance(rows, list) or not rows:
        raise ValueError("eastmoney kline response has empty 'klines'")
    items: list[dict[str, float]] = []
    for row in rows:
        parts = str(row).split(",")
        if len(parts) < 3:
            continue
        date_text = parts[0].strip()
        if len(date_text) != 10:
            continue
        try:
            close = float(parts[2])
        except (TypeError, ValueError):
            continue
        items.append({"date": date_text, "close": round(close, 4)})
    if not items:
        raise ValueError("no parseable kline rows")
    items.sort(key=lambda item: item["date"])
    return items


def merge_items(old_items: list[dict[str, Any]], new_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_date: dict[str, float] = {}
    for row in list(old_items or []) + list(new_items or []):
        date_text = str(row.get("date") or "")
        try:
            close = float(row.get("close"))
        except (TypeError, ValueError):
            continue
        if date_text:
            by_date[date_text] = close
    return [{"date": date, "close": round(by_date[date], 4)} for date in sorted(by_date)]


def http_loader(timeout_seconds: int = 20, max_attempts: int = 3) -> RawLoader:
    session = requests.Session()
    session.trust_env = False
    session.headers.update(DEFAULT_HEADERS)

    def _load(index: dict[str, str]) -> dict[str, Any]:
        last_error: Exception | None = None
        params = {
            "secid": index["secid"],
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57",
            "klt": "101",
            "fqt": "0",
            "beg": "0",
            "end": "20500101",
            "lmt": "1000000",
        }
        for attempt in range(1, max_attempts + 1):
            try:
                response = session.get(EASTMONEY_KLINE_URL, params=params, timeout=timeout_seconds)
                response.raise_for_status()
                return response.json()
            except Exception as exc:  # noqa: BLE001 - degrade below
                last_error = exc
                if attempt == max_attempts:
                    break
                time.sleep(1.2 * attempt)
        raise RuntimeError(f"kline fetch failed for {index['key']} ({index['secid']}): {last_error}")

    return _load


def offline_loader(fixture_dir: Path) -> RawLoader:
    def _load(index: dict[str, str]) -> dict[str, Any]:
        path = fixture_dir / f"{index['key']}.json"
        if not path.exists():
            raise FileNotFoundError(f"fixture missing: {path.name}")
        return json.loads(path.read_text(encoding="utf-8"))

    return _load


def build_payload(
    index: dict[str, str],
    report_date: str,
    *,
    status: str,
    items: list[dict[str, Any]],
    warnings: list[str] | None = None,
    provider: str = "eastmoney_kline",
    reason: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "style_index_history",
        "key": index["key"],
        "name": index["name"],
        "group": index.get("group", ""),
        "provider": provider,
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": status,
        "warnings": list(warnings or []),
        "items": items,
    }
    if reason:
        payload["reason"] = reason
    return payload


def fetch_one_index(
    agent_home: Path,
    index: dict[str, str],
    report_date: str,
    loader: RawLoader,
) -> tuple[Path, dict[str, Any]]:
    target = style_index_history_path(agent_home, index["key"])
    old = load_json_if_exists(target)
    old_items = old.get("items") if isinstance(old, dict) else None
    try:
        raw = loader(index)
        new_items = parse_klines(raw)
        merged = merge_items(old_items or [], new_items)
        payload = build_payload(index, report_date, status="ok", items=merged)
    except Exception as exc:  # noqa: BLE001 - degrade deliberately
        if old_items:
            payload = build_payload(
                index,
                report_date,
                status="degraded",
                items=old_items,
                warnings=[f"refresh_failed_using_cache: {exc}"],
                reason=str(exc),
            )
        else:
            payload = build_payload(
                index,
                report_date,
                status="unavailable",
                items=[],
                warnings=[f"fetch_failed_no_cache: {exc}"],
                reason=str(exc),
            )
    dump_json(target, payload)
    return target, payload


def run(
    agent_home: Path,
    report_date: str,
    *,
    offline_fixture: str | None = None,
    strict: bool = False,
    timeout_seconds: int = 20,
    loader: RawLoader | None = None,
) -> int:
    ensure_layout(agent_home)
    indices = resolve_indices(agent_home)
    if loader is None:
        if offline_fixture:
            loader = offline_loader(Path(offline_fixture))
        else:
            loader = http_loader(timeout_seconds=timeout_seconds)

    failures: list[str] = []
    for index in indices:
        _, payload = fetch_one_index(agent_home, index, report_date, loader)
        if payload["status"] != "ok":
            failures.append(f"{index['key']}: {payload.get('reason', payload['status'])}")

    if failures and strict:
        print(f"[fetch_style_indices] strict mode, {len(failures)} index(es) not ok: {failures}", file=sys.stderr)
        return 2
    if failures:
        print(f"[fetch_style_indices] degraded, {len(failures)} index(es) not ok (exit 0): {failures}")
    else:
        print(f"[fetch_style_indices] ok, {len(indices)} index(es) refreshed")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch style/size/bond/money index daily closes.")
    parser.add_argument("--agent-home")
    parser.add_argument("--date")
    parser.add_argument("--offline-fixture", help="Read raw kline responses from this directory instead of network.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when any index is not ok.")
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date)
    raise SystemExit(run(
        agent_home,
        report_date,
        offline_fixture=args.offline_fixture,
        strict=args.strict,
        timeout_seconds=args.timeout,
    ))


if __name__ == "__main__":
    main()
