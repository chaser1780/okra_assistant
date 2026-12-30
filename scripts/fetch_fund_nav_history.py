from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from threading import local

import requests

from common import dump_json, ensure_layout, fund_nav_history_path, load_json_if_exists, load_watchlist, resolve_agent_home, timestamp_now
from provider_adapters import build_provider_result

EASTMONEY_NAV_API = "https://api.fund.eastmoney.com/f10/lsjz"
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0 Safari/537.36",
    "Referer": "https://fundf10.eastmoney.com/",
}
_SESSION_LOCAL = local()
PAGE_SIZE = 20
# lsjz pages are newest-first; once a page contains an already-stored date the
# remaining pages are entirely overlap, so incremental sync can stop there.
MAX_PAGES_FULL = 500
MAX_PAGES_INCREMENTAL = 60


def safe_float(value):
    try:
        if value in (None, "", "--"):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def get_session() -> requests.Session:
    session = getattr(_SESSION_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.trust_env = False
        session.headers.update(DEFAULT_HEADERS)
        _SESSION_LOCAL.session = session
    return session


def get_json_with_retry(session: requests.Session, params: dict, max_attempts: int = 3) -> dict:
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            response = session.get(EASTMONEY_NAV_API, params=params, timeout=20)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            last_error = exc
            if attempt == max_attempts:
                break
            time.sleep(1.5 * attempt)
    raise RuntimeError(f"Failed to fetch fund nav history: {last_error}")


def fetch_all_rows(session: requests.Session, fund_code: str, known_dates: set[str] | None = None) -> list[dict]:
    """Fetch official NAV rows, newest-first.

    With ``known_dates`` the run is incremental: paging stops at the first page
    that contributes no new date. Without it the full history is downloaded.
    """
    incremental = bool(known_dates)
    max_pages = MAX_PAGES_INCREMENTAL if incremental else MAX_PAGES_FULL
    rows: list[dict] = []
    seen_dates: set[str] = set()
    for page_index in range(1, max_pages + 1):
        payload = get_json_with_retry(
            session,
            {
                "fundCode": fund_code,
                "pageIndex": page_index,
                "pageSize": PAGE_SIZE,
                "startDate": "",
                "endDate": "",
            },
        )
        data = payload.get("Data", {}) or {}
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
    rows.sort(key=lambda item: datetime.strptime(item.get("FSRQ", "1900-01-01"), "%Y-%m-%d"))
    return rows


def row_to_item(row: dict) -> dict:
    return {
        "date": row.get("FSRQ", ""),
        "nav": safe_float(row.get("DWJZ")),
        "cumulative_nav": safe_float(row.get("LJJZ")),
        "day_change_pct": safe_float(row.get("JZZZL")),
        "purchase_status": row.get("SGZT", ""),
        "redeem_status": row.get("SHZT", ""),
    }


def build_history_payload(fund: dict, rows: list[dict] | None = None, *, merged_items: list[dict] | None = None) -> dict:
    session = get_session()
    if merged_items is None:
        merged_items = [row_to_item(row) for row in (rows or [])]
    valid_dates = [item["date"] for item in merged_items if item.get("date")]
    return {
        "fund_code": fund["code"],
        "fund_name": fund["name"],
        "category": fund.get("category", "unknown"),
        "benchmark": fund.get("benchmark", ""),
        "provider": "eastmoney_nav_api",
        "generated_at": timestamp_now(),
        "first_date": valid_dates[0] if valid_dates else "",
        "last_date": valid_dates[-1] if valid_dates else "",
        "item_count": len(merged_items),
        "items": merged_items,
    }


def process_one(agent_home, fund: dict, incremental: bool = False) -> str:
    session = get_session()
    target = fund_nav_history_path(agent_home, fund["code"])
    known: set[str] = set()
    existing: list[dict] = []
    if incremental:
        stored = load_json_if_exists(target)
        if isinstance(stored, dict):
            existing = list(stored.get("items", []) or [])
            known = {str(item.get("date", ""))[:10] for item in existing if item.get("date")}
    new_rows = fetch_all_rows(session, fund["code"], known_dates=known if incremental else None)
    merged_items: list[dict] = existing
    if new_rows:
        by_date = {str(item.get("date", ""))[:10]: item for item in merged_items}
        for row in new_rows:
            date_text = str(row.get("FSRQ", "")).strip()
            if date_text:
                by_date[date_text] = row_to_item(row)
        merged_items = [by_date[key] for key in sorted(by_date)]
    payload = build_history_payload(fund, merged_items=merged_items)
    payload = build_provider_result(payload, provider_name="eastmoney_nav_api")
    return str(dump_json(target, payload))


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch full official NAV history for watchlist funds.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--only", nargs="*", help="Restrict to specific fund codes.")
    parser.add_argument("--incremental", action="store_true", help="Only append dates newer than the stored cache.")
    parser.add_argument("--max-workers", type=int, default=3, help="Concurrent fund fetches (default 3).")
    parser.add_argument("--date", help="Accepted for daily-pipeline compatibility; not used by this fetcher.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    watchlist = load_watchlist(agent_home).get("funds", []) or []
    selected = set(args.only or [])
    funds = [fund for fund in watchlist if not selected or fund.get("code") in selected]

    outputs: list[str] = []
    failures: list[str] = []
    workers = max(1, min(args.max_workers, 6))
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(funds)))) as executor:
        futures = {executor.submit(process_one, agent_home, fund, args.incremental): fund for fund in funds}
        for future in as_completed(futures):
            fund = futures[future]
            try:
                outputs.append(future.result())
            except Exception as exc:  # noqa: BLE001 - report per-fund failures, keep others running
                failures.append(f"{fund.get('code')}: {type(exc).__name__}: {exc}")

    for path in sorted(outputs):
        print(path)
    if failures:
        import json as _json
        print(_json.dumps({"failed": failures}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
