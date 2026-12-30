from __future__ import annotations

from datetime import datetime
from pathlib import Path

from common import iter_actual_trade_items, fund_nav_history_path, load_json_if_exists


def parse_date(value: str) -> datetime.date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def calendar_day_gap(start: str, end: str) -> int:
    return (parse_date(end) - parse_date(start)).days


def infer_default_min_hold_days(fund: dict) -> int:
    if "min_hold_days" in fund:
        return int(fund.get("min_hold_days", 0) or 0)
    if fund.get("role") == "cash_hub":
        return 7
    return 0


def infer_default_redeem_settlement_days(fund: dict) -> int:
    if "redeem_settlement_days" in fund:
        return int(fund.get("redeem_settlement_days", 0) or 0)
    style = (fund.get("style_group") or "").lower()
    if any(marker in style for marker in ("sp500", "nasdaq", "internet")):
        return 3
    if fund.get("role") == "cash_hub":
        return 1
    return 1


def infer_default_purchase_confirm_days(fund: dict) -> int:
    if "purchase_confirm_days" in fund:
        return int(fund.get("purchase_confirm_days", 1) or 1)
    style = (fund.get("style_group") or "").lower()
    if any(marker in style for marker in ("sp500", "nasdaq", "internet", "qdii")):
        return 2
    return 1


def infer_default_nav_confirm_days(fund: dict) -> int:
    if "nav_confirm_days" in fund:
        return int(fund.get("nav_confirm_days", 1) or 1)
    if fund.get("role") == "cash_hub":
        return 1
    style = (fund.get("style_group") or "").lower()
    if any(marker in style for marker in ("sp500", "nasdaq", "internet", "qdii")):
        return 2
    return 1


def infer_default_conversion_supported(fund: dict) -> bool:
    if "conversion_supported" in fund:
        return bool(fund.get("conversion_supported"))
    return bool(fund.get("allow_trade", False) and fund.get("role") not in {"fixed_hold"})


def infer_default_redeem_fee_rate(fund: dict) -> float:
    if "estimated_redeem_fee_rate" in fund:
        return float(fund.get("estimated_redeem_fee_rate", 0.0) or 0.0)
    if fund.get("role") == "cash_hub":
        return 0.0
    style = (fund.get("style_group") or "").lower()
    if any(marker in style for marker in ("sp500", "nasdaq", "internet", "qdii")):
        return 0.5
    if fund.get("role") == "fixed_hold":
        return 0.1
    return 0.5


def iter_trade_items(agent_home: Path) -> list[dict]:
    items: list[dict] = []
    for item in iter_actual_trade_items(agent_home):
        if item.get("status") in {"failed", "canceled"}:
            continue
        operation = str(item.get("operation_type", "") or "")
        if operation == "convert":
            items.append(
                {
                    "trade_date": item.get("trade_date", ""),
                    "fund_code": item.get("out_fund_code", ""),
                    "action": "switch_out",
                    "amount": float(item.get("out_amount", 0.0) or 0.0),
                }
            )
            items.append(
                {
                    "trade_date": item.get("trade_date", ""),
                    "fund_code": item.get("in_fund_code", ""),
                    "action": "switch_in",
                    "amount": float(item.get("in_amount", 0.0) or 0.0),
                }
            )
            continue
        mapped_action = {
            "buy": "buy",
            "dca": "buy",
            "sell": "sell",
            "convert_in": "switch_in",
            "convert_out": "switch_out",
        }.get(operation, operation)
        items.append(
            {
                "trade_date": item.get("trade_date", ""),
                "fund_code": item.get("fund_code", ""),
                "action": mapped_action,
                "amount": float(item.get("amount", 0.0) or 0.0),
            }
        )
    items.sort(key=lambda item: item["trade_date"])
    return items


def locked_amount_from_recent_trades(agent_home: Path, fund_code: str, report_date: str, min_hold_days: int) -> float:
    if min_hold_days <= 0:
        return 0.0
    recent_buys = 0.0
    recent_sells = 0.0
    for item in iter_trade_items(agent_home):
        if item.get("fund_code") != fund_code:
            continue
        if calendar_day_gap(item["trade_date"], report_date) < 0:
            continue
        if calendar_day_gap(item["trade_date"], report_date) >= min_hold_days:
            continue
        action = item.get("action")
        amount = float(item.get("amount", 0.0) or 0.0)
        if action in {"buy", "switch_in"}:
            recent_buys += amount
        elif action in {"sell", "switch_out"}:
            recent_sells += amount
    return round(max(0.0, recent_buys - recent_sells), 2)


def with_product_status(home: Path, fund: dict, day: str) -> dict:
    """Latest disclosed status through the decision day. Explicit restrictions take priority."""
    history = load_json_if_exists(fund_nav_history_path(home, fund["fund_code"]))
    latest = max((r for r in history.get("items", []) if r.get("date") and r["date"] <= day),
                 key=lambda r: r["date"], default={})
    enriched = dict(fund)
    for field in ("purchase_status", "redeem_status"):
        if latest.get(field) and not enriched.get(field):
            enriched[field] = latest[field]
    return enriched


def trade_block_reason(fund: dict, action: str) -> str:
    if "allow_trade" in fund and fund["allow_trade"] is not True:
        return "trade_disabled"
    buy = action in {"buy", "dca", "scheduled_dca", "add", "switch_in"}
    field = "purchase_status" if buy else "redeem_status"
    state = str(fund.get(field) or "").strip().lower()
    if state in {"closed", "suspended", "blocked", "disabled"} or any(
        marker in state for marker in ("暂停", "封闭", "禁止", "不可", "停止")
    ):
        return field + "_blocked"
    if buy and action in {"scheduled_dca", "dca"} and fund.get("purchase_limit") is not None:
        limit = fund["purchase_limit"]
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not float(fund.get("fixed_daily_buy_amount") or 0) <= limit:
            return "purchase_limit"
    if action == "switch_out" and not infer_default_conversion_supported(fund):
        return "conversion_unsupported"
    return ""


def build_trade_constraints(agent_home: Path, portfolio: dict, report_date: str) -> dict[str, dict]:
    constraints: dict[str, dict] = {}
    for fund in portfolio.get("funds", []):
        min_hold_days = infer_default_min_hold_days(fund)
        settlement_days = infer_default_redeem_settlement_days(fund)
        purchase_confirm_days = infer_default_purchase_confirm_days(fund)
        nav_confirm_days = infer_default_nav_confirm_days(fund)
        conversion_supported = infer_default_conversion_supported(fund)
        redeem_fee_rate = infer_default_redeem_fee_rate(fund)
        current_value = float(fund.get("current_value", 0.0))
        locked_amount = min(current_value, max(
            float(fund.get("locked_amount") or 0.0),
            locked_amount_from_recent_trades(agent_home, fund["fund_code"], report_date, min_hold_days),
        ))
        available_to_sell = round(max(0.0, current_value - locked_amount), 2)
        notes = []
        if locked_amount > 0:
            notes.append(f"最近 {min_hold_days} 天内新买入部分约 {locked_amount:.2f} 元仍处锁定期。")
        if settlement_days > 0:
            notes.append(f"若卖出，预计回款到账时效约 T+{settlement_days}。")
        notes.append(f"预计申购确认时效约 T+{purchase_confirm_days}。")
        notes.append(f"预计净值确认时效约 T+{nav_confirm_days}。")
        notes.append(f"{'支持' if conversion_supported else '不支持'}直接转换。")
        if redeem_fee_rate > 0:
            notes.append(f"估算赎回费率约 {redeem_fee_rate:.2f}%。")
        delayed_sell_proceeds = 0.0
        for trade in iter_actual_trade_items(agent_home):
            if str(trade.get("fund_code", "") or "") != str(fund.get("fund_code", "") or ""):
                continue
            if str(trade.get("operation_type", "") or "") not in {"sell", "convert_out"}:
                continue
            if str(trade.get("trade_date", "") or "") > report_date:
                continue
            status = str(trade.get("status", "") or "").lower()
            if not status:
                continue
            if status in {"settled", "simulated", "canceled", "failed"}:
                continue
            delayed_sell_proceeds += float(trade.get("amount", 0.0) or 0.0)
        constraints[fund["fund_code"]] = {
            "min_hold_days": min_hold_days,
            "redeem_settlement_days": settlement_days,
            "purchase_confirm_days": purchase_confirm_days,
            "nav_confirm_days": nav_confirm_days,
            "conversion_supported": conversion_supported,
            "estimated_redeem_fee_rate": round(redeem_fee_rate, 4),
            "locked_amount": round(locked_amount, 2),
            "available_to_sell": available_to_sell,
            "delayed_sell_proceeds": round(delayed_sell_proceeds, 2),
            "notes": notes,
        }
    return constraints
