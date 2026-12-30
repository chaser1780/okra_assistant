"""Fetch quarterly/semi/annual fund holdings for watchlist funds.

Data source: Eastmoney fundf10 ``FundArchivesDatas.aspx?type=jjcc`` public page.
Per fund we write ``db/fund_holdings/<code>.json`` following the quant contract:

    {
      "fund_code": ..., "fund_name": ...,
      "reports": [
        {"report_period": "2024Q3", "report_type": "q1|q2|semi|q3|q4|annual",
         "report_date": "2024-09-30",
         "disclose_date": "2024-10-25",
         "disclose_date_source": "api" | "statutory_estimate",
         "calendar_based": true|false,
         "holdings": [{"stock_code","name","weight_pct","industry"}]}
      ]
    }

Disclosure deadlines follow《公开募集证券投资基金信息披露管理办法》:
quarterly reports (Q1-Q4 top-10 holdings) = 15 working days after quarter end;
semi = within 2 months after 6/30 (use 8/31); annual = within 3 months after
12/31 (use 3/31).

``holdings_as_of(record, as_of_date)`` is a pure point-in-time accessor that
returns only the latest report whose disclose_date <= as_of_date (reused by WP-C).

Degradation: per-fund failure keeps the previous cache marked ``degraded``;
without cache a minimal ``unavailable`` product is written. Exit code 0 unless
``--strict``. Network access is injectable and ``--offline-fixture <dir>``
reads local ``<code>_jjcc.html`` files.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import requests
from bs4 import BeautifulSoup

from common import (
    TradingCalendarUnavailableError,
    dump_json,
    ensure_layout,
    fund_holdings_path,
    is_trading_day,
    load_json_if_exists,
    load_watchlist,
    parse_date_text,
    resolve_agent_home,
    resolve_date,
    timestamp_now,
)

EASTMONEY_JJCC_URL = "https://fundf10.eastmoney.com/FundArchivesDatas.aspx"
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0 Safari/537.36",
    "Referer": "https://fundf10.eastmoney.com/",
}

HeadingMatch = re.compile(r"(\d{4})年(?:(\d)季度|中期|年度)")


# ---------------------------------------------------------------------------
# Disclosure-date estimation
# ---------------------------------------------------------------------------


def add_business_days(start: date, n: int, agent_home: Path | None = None) -> tuple[date, bool]:
    """Advance ``n`` business days after ``start`` (exclusive).

    Uses the project trading calendar when it is ready; otherwise falls back to
    Monday-Friday counting. Returns (date, calendar_based).
    """
    current = start + timedelta(days=1)
    remaining = n
    calendar_based = agent_home is not None
    while remaining > 0:
        is_workday = False
        if calendar_based:
            try:
                is_workday = is_trading_day(agent_home, current)
            except TradingCalendarUnavailableError:
                calendar_based = False
        if not calendar_based:
            is_workday = current.weekday() < 5
        if is_workday:
            remaining -= 1
            if remaining == 0:
                break
        current += timedelta(days=1)
    return current, calendar_based


def estimate_disclose_date(report_type: str, report_date: str, agent_home: Path | None = None) -> tuple[str, str, bool]:
    """Return (disclose_date_iso, source, calendar_based)."""
    rd = parse_date_text(report_date)
    if rd is None:
        return "", "statutory_estimate", False
    if report_type in {"q1", "q2", "q3", "q4"}:
        disclosed, calendar_based = add_business_days(rd, 15, agent_home)
        return disclosed.isoformat(), "statutory_estimate", calendar_based
    if report_type == "semi":
        return date(rd.year, 8, 31).isoformat(), "statutory_estimate", False
    if report_type == "annual":
        return date(rd.year + 1, 3, 31).isoformat(), "statutory_estimate", False
    return "", "statutory_estimate", False


# ---------------------------------------------------------------------------
# Eastmoney response parsing
# ---------------------------------------------------------------------------


def extract_content_html(body: str) -> str:
    """Pull the inner HTML out of ``var apidata={ content:"...", ... }``.

    The live endpoint terminates ``content`` with ``,arryear:[...]`` while older
    payloads used ``,records:[...]``; both are accepted.
    """
    match = re.search(r'content\s*:\s*"(.*?)"\s*,\s*(?:records|arryear)\b', body, re.S)
    if not match:
        return body
    raw = match.group(1)
    raw = raw.replace('\\"', '"').replace("\\'", "'").replace("\\/", "/").replace("\\r", " ").replace("\\n", " ")
    raw = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), raw)
    return raw


def _normalize(value: str) -> str:
    return " ".join((value or "").replace("\xa0", " ").split())


# Live jjcc tables carry extra columns (最新价/涨跌幅) before 占净值比例, so the
# weight column is located from the header row; fixed index 4 is the fallback for
# header-less tables such as the legacy fixture layout.
DEFAULT_CODE_COL, DEFAULT_NAME_COL, DEFAULT_WEIGHT_COL = 1, 2, 4


def _table_columns(table: Any) -> tuple[int, int, int]:
    headers = [_normalize(th.get_text("", strip=True)) for th in table.find_all("th")]
    if not headers:
        return DEFAULT_CODE_COL, DEFAULT_NAME_COL, DEFAULT_WEIGHT_COL

    def find(keyword: str, default: int) -> int:
        return next((index for index, text in enumerate(headers) if keyword in text), default)

    return find("股票代码", DEFAULT_CODE_COL), find("股票名称", DEFAULT_NAME_COL), find("占净值比例", DEFAULT_WEIGHT_COL)


def _heading_node(node: Any) -> bool:
    # Only leaf-level heading nodes: container divs also contain the heading text
    # (and later headings), which would bind the wrong table to a period.
    return node.find(["div", "h3", "h4", "table"]) is None


def parse_jjcc_html(html: str) -> list[dict[str, Any]]:
    """Parse eastmoney jjcc content into a list of report dicts (no disclose date)."""
    soup = BeautifulSoup(html, "html.parser")
    collected: dict[str, dict[str, Any]] = {}
    for node in soup.find_all(["div", "span", "h3", "h4"]):
        if not _heading_node(node):
            continue
        text = _normalize(node.get_text(" ", strip=True))
        match = HeadingMatch.search(text)
        if not match:
            continue
        year = int(match.group(1))
        if match.group(2):
            quarter = int(match.group(2))
            if quarter == 1:
                report_type, report_date = "q1", f"{year}-03-31"
            elif quarter == 2:
                # Q2 top-10 holdings come from the Q2 quarterly report (15 working
                # days); the "中期" heading below is the semi-annual full report.
                report_type, report_date = "q2", f"{year}-06-30"
            elif quarter == 3:
                report_type, report_date = "q3", f"{year}-09-30"
            elif quarter == 4:
                # Q4 top-10 holdings are published with the Q4 quarterly report
                # (15 working days), well before the full annual report.
                report_type, report_date = "q4", f"{year}-12-31"
            else:
                continue
        elif "中期" in match.group(0):
            report_type, report_date = "semi", f"{year}-06-30"
        else:
            report_type, report_date = "annual", f"{year}-12-31"

        table = node.find_next("table")
        holdings: list[dict[str, Any]] = []
        if table is not None:
            code_col, name_col, weight_col = _table_columns(table)
            min_cells = max(code_col, name_col, weight_col) + 1
            for row in table.find_all("tr"):
                cells = row.find_all("td")
                if len(cells) < min_cells:
                    continue
                stock_code = _normalize(cells[code_col].get_text("", strip=True))
                stock_name = _normalize(cells[name_col].get_text("", strip=True))
                weight_text = _normalize(cells[weight_col].get_text("", strip=True))
                weight_match = re.search(r"([\d.]+)\s*%", weight_text)
                if not stock_code or not weight_match:
                    continue
                try:
                    weight = float(weight_match.group(1))
                except ValueError:
                    continue
                holdings.append(
                    {"stock_code": stock_code, "name": stock_name, "weight_pct": weight, "industry": ""}
                )
        period_suffix = {"q1": "Q1", "q2": "Q2", "semi": "Q2", "q3": "Q3", "q4": "Q4", "annual": "A"}[report_type]
        collected[report_date] = {
            "report_period": f"{year}{period_suffix}",
            "report_type": report_type,
            "report_date": report_date,
            "holdings": holdings,
        }
    reports = [collected[key] for key in sorted(collected)]
    for report in reports:
        # eastmoney may repeat the same table across adjacent headings; de-dup below happens at merge.
        seen: set[str] = set()
        unique: list[dict[str, Any]] = []
        for item in report["holdings"]:
            if item["stock_code"] in seen:
                continue
            seen.add(item["stock_code"])
            unique.append(item)
        report["holdings"] = unique
    return reports


# ---------------------------------------------------------------------------
# Point-in-time accessor (pure; reused by WP-C)
# ---------------------------------------------------------------------------


def holdings_as_of(record: dict[str, Any] | None, as_of_date: str) -> dict[str, Any] | None:
    """Return the latest report whose disclose_date <= as_of_date, or None."""
    if not isinstance(record, dict):
        return None
    reports = record.get("reports") or []
    eligible = []
    for report in reports:
        disclose = str(report.get("disclose_date") or "")
        if disclose and disclose <= as_of_date:
            eligible.append(report)
    if not eligible:
        return None
    eligible.sort(key=lambda item: (str(item.get("report_date") or ""), str(item.get("report_period") or "")))
    return eligible[-1]


# ---------------------------------------------------------------------------
# Fetch / merge / degrade
# ---------------------------------------------------------------------------


def http_loader(timeout_seconds: int = 20, max_attempts: int = 3) -> Callable[[dict[str, Any]], str]:
    session = requests.Session()
    session.trust_env = False
    session.headers.update(DEFAULT_HEADERS)

    def _load(fund: dict[str, Any]) -> str:
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                response = session.get(
                    EASTMONEY_JJCC_URL,
                    params={"type": "jjcc", "code": fund["code"], "topline": "10", "year": "", "month": ""},
                    timeout=timeout_seconds,
                )
                response.raise_for_status()
                response.encoding = "utf-8"
                return response.text
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt == max_attempts:
                    break
                time.sleep(1.2 * attempt)
        raise RuntimeError(f"jjcc fetch failed for {fund['code']}: {last_error}")

    return _load


def offline_loader(fixture_dir: Path) -> Callable[[dict[str, Any]], str]:
    def _load(fund: dict[str, Any]) -> str:
        path = fixture_dir / f"{fund['code']}_jjcc.html"
        if not path.exists():
            raise FileNotFoundError(f"fixture missing: {path.name}")
        return path.read_text(encoding="utf-8")

    return _load


def merge_reports(old_reports: list[dict[str, Any]], new_reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_period: dict[str, dict[str, Any]] = {}
    for report in list(old_reports or []) + list(new_reports or []):
        period = str(report.get("report_period") or report.get("report_date") or "")
        if not period:
            continue
        by_period[period] = report
    return [by_period[key] for key in sorted(by_period)]


def build_payload(
    fund: dict[str, Any],
    report_date: str,
    *,
    status: str,
    reports: list[dict[str, Any]],
    warnings: list[str] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "fund_holdings",
        "fund_code": fund["code"],
        "fund_name": fund.get("name", ""),
        "provider": "eastmoney_fundf10_jjcc",
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": status,
        "warnings": list(warnings or []),
        "reports": reports,
    }
    if reason:
        payload["reason"] = reason
    return payload


def fetch_one_fund(
    fund: dict[str, Any],
    report_date: str,
    loader: Callable[[dict[str, Any]], str],
    agent_home: Path,
) -> tuple[Path, dict[str, Any]]:
    target = fund_holdings_path(agent_home, fund["code"])
    old = load_json_if_exists(target)
    old_reports = old.get("reports") if isinstance(old, dict) else None
    try:
        body = loader(fund)
        html = extract_content_html(body)
        raw_reports = parse_jjcc_html(html)
        reports: list[dict[str, Any]] = []
        for report in raw_reports:
            disclose_date, source, calendar_based = estimate_disclose_date(
                report["report_type"], report["report_date"], agent_home
            )
            reports.append({**report, "disclose_date": disclose_date, "disclose_date_source": source, "calendar_based": calendar_based})
        merged = merge_reports(old_reports or [], reports)
        payload = build_payload(fund, report_date, status="ok", reports=merged)
    except Exception as exc:  # noqa: BLE001 - degrade deliberately
        if old_reports:
            payload = build_payload(
                fund, report_date, status="degraded", reports=old_reports,
                warnings=[f"refresh_failed_using_cache: {exc}"], reason=str(exc),
            )
        else:
            payload = build_payload(
                fund, report_date, status="unavailable", reports=[],
                warnings=[f"fetch_failed_no_cache: {exc}"], reason=str(exc),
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
    loader: Callable[[dict[str, Any]], str] | None = None,
) -> int:
    ensure_layout(agent_home)
    watchlist = load_watchlist(agent_home)
    funds = watchlist.get("funds", []) or []
    if loader is None:
        loader = offline_loader(Path(offline_fixture)) if offline_fixture else http_loader(timeout_seconds=timeout_seconds)

    failures: list[str] = []
    for fund in funds:
        _, payload = fetch_one_fund(fund, report_date, loader, agent_home)
        if payload["status"] != "ok":
            failures.append(f"{fund['code']}: {payload.get('reason', payload['status'])}")
    if failures and strict:
        print(f"[fetch_fund_holdings] strict mode, {len(failures)} fund(s) not ok: {failures}", file=sys.stderr)
        return 2
    if failures:
        print(f"[fetch_fund_holdings] degraded, {len(failures)} fund(s) not ok (exit 0): {failures}")
    else:
        print(f"[fetch_fund_holdings] ok, {len(funds)} fund(s) processed")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch watchlist fund holdings (quarterly/semi/annual).")
    parser.add_argument("--agent-home")
    parser.add_argument("--date")
    parser.add_argument("--offline-fixture")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()
    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date)
    raise SystemExit(run(
        agent_home, report_date,
        offline_fixture=args.offline_fixture, strict=args.strict, timeout_seconds=args.timeout,
    ))


if __name__ == "__main__":
    main()
