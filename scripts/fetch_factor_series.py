"""Construct daily factor series (MKT/SMB/HML/MOM) from style index history.

This script is offline-only: it reads ``db/style_index_history/<key>.json``
produced by ``fetch_style_indices.py`` and writes one JSON per factor under
``db/factor_series/<name>.json`` (schema_version="quant.v1").

Factor definitions (approximations for the A-share market):
- MKT  : r_csi300 - rf_daily, where rf_daily = risk_free_annual / 252.
- SMB  : r_csi1000 - r_csi300  (small minus large, size spread).
- HML  : r_cnsc_value - r_cnsc_growth (large-cap value minus large-cap growth).
- MOM  : time-series momentum approximation (Moskowitz/Ooi/Pedersen style):
         sign(cumulative csi300 return over [t-lookback, t-skip]) * r_csi300(t).
         No cross-sectional long-short momentum index is available from the
         default index list, so this is documented as an approximation.

Failure modes: if an input series is missing/empty the factor is written with
status="unavailable" (or "degraded" when a stale product exists). Exit code 0
unless --strict. No numpy/scipy here by design.
"""
from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path
from typing import Any

from common import (
    dump_json,
    ensure_layout,
    factor_series_path,
    load_json_if_exists,
    resolve_agent_home,
    resolve_date,
    style_index_history_path,
    timestamp_now,
)

TRADING_DAYS_PER_YEAR = 252
DEFAULT_RISK_FREE_ANNUAL = 0.018
DEFAULT_MOM_LOOKBACK = 252
DEFAULT_MOM_SKIP = 21

FACTOR_DEFS: dict[str, dict[str, Any]] = {
    "MKT": {"inputs": ["csi300"], "construction": "r_csi300 - rf_daily, rf_daily=risk_free_annual/252"},
    "SMB": {"inputs": ["csi1000", "csi300"], "construction": "r_csi1000 - r_csi300 (small minus large size spread)"},
    "HML": {"inputs": ["cnsc_value", "cnsc_growth"], "construction": "r_cnsc_value - r_cnsc_growth (value minus growth)"},
    "MOM": {
        "inputs": ["csi300"],
        "construction": "sign(cumulative csi300 return over past [lookback, skip] window) * r_csi300(t); time-series momentum approximation (no cross-sectional momentum index in default list)",
    },
}


def load_factor_config(agent_home: Path) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "risk_free_annual": DEFAULT_RISK_FREE_ANNUAL,
        "mom_lookback": DEFAULT_MOM_LOOKBACK,
        "mom_skip": DEFAULT_MOM_SKIP,
    }
    path = agent_home / "config" / "quant.toml"
    if not path.exists():
        return cfg
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return cfg
    section = payload.get("factor_construction") if isinstance(payload, dict) else None
    if not isinstance(section, dict):
        return cfg
    for key in cfg:
        value = section.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cfg[key] = float(value) if isinstance(value, float) or key == "risk_free_annual" else int(value)
    return cfg


def load_index_series(agent_home: Path, key: str) -> list[dict[str, Any]]:
    path = style_index_history_path(agent_home, key)
    payload = load_json_if_exists(path)
    items = payload.get("items") if isinstance(payload, dict) else None
    return list(items or [])


def daily_returns(items: list[dict[str, Any]]) -> list[dict[str, float]]:
    """[{date, close}] -> [{date, ret}] with ret = close(t)/close(t-1) - 1."""
    rows = sorted(items, key=lambda row: str(row.get("date", "")))
    out: list[dict[str, float]] = []
    prev_close: float | None = None
    for row in rows:
        try:
            close = float(row.get("close"))
        except (TypeError, ValueError):
            continue
        date_text = str(row.get("date", ""))
        if not date_text:
            continue
        if prev_close:
            out.append({"date": date_text, "ret": round(close / prev_close - 1.0, 8)})
        prev_close = close
    return out


def index_by_date(series: list[dict[str, float]]) -> dict[str, float]:
    return {str(row["date"]): float(row["ret"]) for row in series}


def common_dates(series_map: dict[str, dict[str, float]]) -> list[str]:
    if not series_map:
        return []
    sets = [set(mapping.keys()) for mapping in series_map.values() if mapping]
    if not sets:
        return []
    shared = set.intersection(*sets)
    return sorted(shared)


def build_mkt(market: list[dict[str, float]], rf_daily: float) -> list[dict[str, float]]:
    return [{"date": row["date"], "ret": round(float(row["ret"]) - rf_daily, 8)} for row in market]


def build_spread(long_series: list[dict[str, float]], short_series: list[dict[str, float]]) -> list[dict[str, float]]:
    long_map = index_by_date(long_series)
    short_map = index_by_date(short_series)
    dates = sorted(set(long_map) & set(short_map))
    return [{"date": date, "ret": round(long_map[date] - short_map[date], 8)} for date in dates]


def build_mom(market: list[dict[str, float]], lookback: int, skip: int) -> list[dict[str, float]]:
    """TSMOM approximation: sign of trailing 12-1m cumulative return * today's return."""
    out: list[dict[str, float]] = []
    for i, row in enumerate(market):
        # window ending at i-skip, spanning lookback days of returns
        end = i - skip
        start = end - lookback
        if end < 0 or start < 0:
            continue
        cumulative = 1.0
        for j in range(start, end + 1):
            cumulative *= 1.0 + float(market[j]["ret"])
        signal = 1.0 if cumulative - 1.0 > 0 else -1.0
        out.append({"date": row["date"], "ret": round(signal * float(row["ret"]), 8)})
    return out


def factor_payload(
    name: str,
    report_date: str,
    *,
    status: str,
    items: list[dict[str, float]],
    meta: dict[str, Any],
    warnings: list[str] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": "quant.v1",
        "kind": "factor_series",
        "name": name,
        "provider": "derived_from_style_index_history",
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": status,
        "warnings": list(warnings or []),
        "meta": meta,
        "items": items,
    }
    if reason:
        payload["reason"] = reason
    return payload


def compute_factor(
    name: str,
    agent_home: Path,
    report_date: str,
    cfg: dict[str, Any],
) -> tuple[Path, dict[str, Any]]:
    target = factor_series_path(agent_home, name)
    old = load_json_if_exists(target)
    old_items = old.get("items") if isinstance(old, dict) else None
    defn = FACTOR_DEFS[name]
    meta: dict[str, Any] = {
        "construction": defn["construction"],
        "inputs": defn["inputs"],
        "risk_free_annual": cfg["risk_free_annual"],
        "risk_free_daily": round(cfg["risk_free_annual"] / TRADING_DAYS_PER_YEAR, 8),
        "mom_lookback": cfg["mom_lookback"],
        "mom_skip": cfg["mom_skip"],
    }
    try:
        series_map = {key: daily_returns(load_index_series(agent_home, key)) for key in defn["inputs"]}
        missing = [key for key, series in series_map.items() if not series]
        if missing:
            raise RuntimeError(f"missing empty index series: {', '.join(missing)}")
        if name == "MKT":
            items = build_mkt(series_map["csi300"], meta["risk_free_daily"])
        elif name == "SMB":
            items = build_spread(series_map["csi1000"], series_map["csi300"])
        elif name == "HML":
            items = build_spread(series_map["cnsc_value"], series_map["cnsc_growth"])
        elif name == "MOM":
            items = build_mom(series_map["csi300"], int(cfg["mom_lookback"]), int(cfg["mom_skip"]))
        else:  # pragma: no cover - defensive
            raise RuntimeError(f"unknown factor {name}")
        if not items:
            raise RuntimeError("factor series produced no items")
        payload = factor_payload(name, report_date, status="ok", items=items, meta=meta)
    except Exception as exc:  # noqa: BLE001 - degrade deliberately
        if old_items:
            payload = factor_payload(
                name, report_date, status="degraded", items=old_items, meta=meta,
                warnings=[f"rebuild_failed_using_cache: {exc}"], reason=str(exc),
            )
        else:
            payload = factor_payload(
                name, report_date, status="unavailable", items=[], meta=meta,
                warnings=[f"build_failed_no_cache: {exc}"], reason=str(exc),
            )
    dump_json(target, payload)
    return target, payload


def run(
    agent_home: Path,
    report_date: str,
    *,
    strict: bool = False,
    factor_names: list[str] | None = None,
) -> int:
    ensure_layout(agent_home)
    cfg = load_factor_config(agent_home)
    names = factor_names or list(FACTOR_DEFS.keys())
    failures: list[str] = []
    for name in names:
        if name not in FACTOR_DEFS:
            failures.append(f"{name}: unknown factor")
            continue
        _, payload = compute_factor(name, agent_home, report_date, cfg)
        if payload["status"] != "ok":
            failures.append(f"{name}: {payload.get('reason', payload['status'])}")
    if failures and strict:
        print(f"[fetch_factor_series] strict mode, {len(failures)} factor(s) not ok: {failures}", file=sys.stderr)
        return 2
    if failures:
        print(f"[fetch_factor_series] degraded, {len(failures)} factor(s) not ok (exit 0): {failures}")
    else:
        print(f"[fetch_factor_series] ok, {len(names)} factor(s) written")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Construct daily factor series from style index history.")
    parser.add_argument("--agent-home")
    parser.add_argument("--date")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--factors", nargs="*", help="Subset of factors to build (default: all).")
    args = parser.parse_args()
    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date)
    raise SystemExit(run(agent_home, report_date, strict=args.strict, factor_names=args.factors))


if __name__ == "__main__":
    main()
