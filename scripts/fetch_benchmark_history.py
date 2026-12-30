from __future__ import annotations

import argparse
import json
import time
from datetime import datetime

import requests

from common import benchmark_history_path, dump_json, ensure_layout, load_benchmark_mappings, load_json_if_exists, resolve_agent_home, timestamp_now
from provider_adapters import build_provider_result

EASTMONEY_NAV_API = "https://api.fund.eastmoney.com/f10/lsjz"
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0 Safari/537.36",
    "Referer": "https://fundf10.eastmoney.com/",
}
PAGE_SIZE = 20
MAX_PAGES_FULL = 500
MAX_PAGES_INCREMENTAL = 60


def get_json_with_retry(code: str, page_index: int, max_attempts: int = 4) -> dict:
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.get(
                EASTMONEY_NAV_API,
                params={"fundCode": code, "pageIndex": page_index, "pageSize": PAGE_SIZE, "startDate": "", "endDate": ""},
                timeout=20,
                headers=DEFAULT_HEADERS,
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise RuntimeError(f"unexpected payload type: {type(payload).__name__}")
            return payload
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts:
                break
            time.sleep(2.0 * attempt)
    raise RuntimeError(f"Failed to fetch benchmark history for {code}: {last_error}")


def fetch_nav_history(symbol: str, known_dates: set[str] | None = None) -> dict:
    code = (symbol or "").strip().lower()
    if code.startswith(("sh", "sz")):
        code = code[2:]
    incremental = bool(known_dates)
    max_pages = MAX_PAGES_INCREMENTAL if incremental else MAX_PAGES_FULL
    rows: list[dict] = []
    seen_dates: set[str] = set()
    for page_index in range(1, max_pages + 1):
        payload = get_json_with_retry(code, page_index)
        data = payload.get("Data", {})
        if not isinstance(data, dict):
            raise RuntimeError(f"unexpected Data type: {type(data).__name__}")
        page_rows = list(data.get("LSJZList", []) or [])
        if not page_rows:
            break
        new_rows = []
        for row in page_rows:
            row_date = str(row.get("FSRQ", "")).strip()
            if row_date and row_date not in seen_dates:
                seen_dates.add(row_date)
                if not incremental or row_date not in known_dates:
                    new_rows.append(row)
        rows.extend(new_rows)
        if incremental and len(new_rows) < len(page_rows):
            break
    if not rows:
        if incremental:
            return {}
        raise RuntimeError("empty benchmark nav history")

    rows.sort(key=lambda item: datetime.strptime(item.get("FSRQ", "1900-01-01"), "%Y-%m-%d"))
    items = []
    for row in rows:
        items.append(
            {
                "date": row.get("FSRQ", ""),
                "nav": float(row.get("DWJZ", 0) or 0),
                "cumulative_nav": float(row.get("LJJZ", 0) or 0),
                "change_pct": float(row.get("JZZZL", 0) or 0),
                "purchase_status": row.get("SGZT", ""),
                "redeem_status": row.get("SHZT", ""),
            }
        )
    return {"items": items}


def process_one(agent_home, benchmark_key: str, benchmark_name: str, symbol: str, *, incremental: bool = False) -> str:
    target = benchmark_history_path(agent_home, benchmark_key)
    code = (symbol or "").strip().lower()
    if code.startswith(("sh", "sz")):
        code = code[2:]
    known: set[str] = set()
    existing: list[dict] = []
    if incremental:
        stored = load_json_if_exists(target)
        if isinstance(stored, dict):
            existing = list(stored.get("items", []) or [])
            known = {str(item.get("date", ""))[:10] for item in existing if item.get("date")}
    fetched = fetch_nav_history(symbol, known_dates=known if incremental else None)
    merged_items: list[dict] = existing
    if fetched.get("items"):
        by_date = {str(item.get("date", ""))[:10]: item for item in merged_items}
        for item in fetched["items"]:
            date_text = str(item.get("date", "")).strip()
            if date_text:
                by_date[date_text] = item
        merged_items = [by_date[key] for key in sorted(by_date)]
    payload = {
        "symbol": symbol,
        "name": code,
        "provider": "eastmoney_nav_api",
        "generated_at": timestamp_now(),
        "first_date": merged_items[0]["date"] if merged_items else "",
        "last_date": merged_items[-1]["date"] if merged_items else "",
        "item_count": len(merged_items),
        "items": merged_items,
    }
    payload["benchmark_key"] = benchmark_key
    payload["benchmark_name"] = benchmark_name
    payload = build_provider_result(payload, provider_name="eastmoney_nav_api")
    return str(dump_json(target, payload))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch full benchmark history using Eastmoney fund NAV history API.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--only", nargs="*", help="Restrict to specific benchmark keys.")
    parser.add_argument("--incremental", action="store_true", help="Only append dates newer than the stored cache.")
    parser.add_argument("--date", help="Accepted for daily-pipeline compatibility; not used by this fetcher.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    mappings = load_benchmark_mappings(agent_home).get("fund_benchmarks", {}) or {}
    seen: dict[str, tuple[str, str]] = {}
    for item in mappings.values():
        symbol = str(item.get("benchmark_symbol", "") or "").strip()
        key = str(item.get("benchmark_key", "") or "").strip()
        if not symbol or not key:
            continue
        seen[key] = (str(item.get("benchmark_name", key)), symbol)
    selected = set(args.only or [])
    outputs: list[str] = []
    failures: list[str] = []
    for key, (name, symbol) in seen.items():
        if selected and key not in selected:
            continue
        try:
            outputs.append(process_one(agent_home, key, name, symbol, incremental=args.incremental))
        except Exception as exc:
            failures.append(f"{key}: {exc}")
        time.sleep(0.4)
    for path in sorted(outputs):
        print(path)
    if failures:
        print(json.dumps({"failed": failures}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
