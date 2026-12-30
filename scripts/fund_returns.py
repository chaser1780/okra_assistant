"""Chain-linked fund wealth index. Keep account valuation on unadjusted NAV."""
from __future__ import annotations

import math
from collections import Counter
from datetime import date


def _positive(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if not isinstance(value, bool) and math.isfinite(number) and number > 0 else None


def wealth_series(items, cutoff: str) -> tuple[list[dict], dict]:
    """Infer cash distributions from changes in cumulative minus unit NAV.

    Use unadjusted changes when distributions cannot be reconstructed. Never
    splice cumulative and unit values into the same price series.
    """
    by_day = {}
    for row in items or ():
        if not isinstance(row, dict):
            continue
        day = str(row.get("date") or "")[:10]
        if day > cutoff:
            continue
        try:
            date.fromisoformat(day)
        except ValueError:
            continue
        by_day[day] = row
    rows, counts = [], Counter()
    previous = previous_cash = None
    wealth = 1.0
    for day, row in sorted(by_day.items()):
        nav = _positive(row.get("nav")) or _positive(row.get("close"))
        if nav is None:
            counts["invalid"] += 1
            continue
        cumulative = _positive(row.get("cumulative_nav"))
        cash = cumulative - nav if cumulative is not None and cumulative >= nav else None
        if previous is None:
            wealth = nav
        else:
            distribution = 0.0
            if cash is not None and previous_cash is not None and cash >= previous_cash - 1e-8:
                distribution = max(0.0, cash - previous_cash)
                if distribution > 1e-8:
                    counts["distributions"] += 1
                counts["adjusted"] += 1
            else:
                counts["unadjusted"] += 1
            wealth *= (nav + distribution) / previous
        rows.append({"date": day, "nav": wealth})
        previous, previous_cash = nav, cash
    return rows, {
        "method": "cash_reinvested_v1",
        "adjusted_periods": counts["adjusted"],
        "unadjusted_periods": counts["unadjusted"],
        "invalid_rows": counts["invalid"],
        "distribution_periods": counts["distributions"],
    }


def daily_returns(history: dict, cutoff: str) -> dict[str, float]:
    rows, _ = wealth_series(history.get("items"), cutoff)
    return {b["date"]: b["nav"] / a["nav"] - 1.0 for a, b in zip(rows, rows[1:])}


def interval_return(items, start: str, end: str, *, digits: int = 4) -> float | None:
    if not start or not end or end < start:
        return None
    rows, meta = wealth_series(
        (row for row in items if isinstance(row, dict) and str(row.get("date", "")) >= start), end
    )
    if not rows or rows[0]["date"] != start or rows[-1]["date"] != end or meta["invalid_rows"]:
        return None
    return round((rows[-1]["nav"] / rows[0]["nav"] - 1.0) * 100.0, digits)
