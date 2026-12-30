from __future__ import annotations

import argparse
from collections import defaultdict

from common import (
    dump_json,
    ensure_layout,
    load_json,
    load_settings,
    load_watchlist,
    news_path,
    quote_path,
    resolve_agent_home,
    resolve_date,
    score_path,
    timestamp_now,
)


def clamp(value: float, lower: float = 0.0, upper: float = 100.0) -> float:
    return max(lower, min(upper, value))


def choose_action(score: float) -> str:
    if score >= 70:
        return "add"
    if score >= 55:
        return "observe"
    if score >= 40:
        return "reduce"
    return "avoid"


def item_impact(item: dict) -> str:
    if item.get("impact"):
        return str(item.get("impact", "neutral"))
    sentiment = float(item.get("sentiment_score", 0.0) or 0.0)
    if sentiment >= 0.2:
        return "positive"
    if sentiment <= -0.2:
        return "negative"
    return "neutral"


def item_news_score(item: dict, impact_weights: dict) -> float:
    impact = item_impact(item)
    base = float(impact_weights.get(impact, 0.0) or 0.0)
    if str(item.get("source_role", "") or "") == "sentiment_news":
        virality = float(item.get("virality_score", 0.0) or 0.0)
        sentiment = float(item.get("sentiment_score", 0.0) or 0.0)
        # Keep the fallback scorer lightweight: sentiment can tilt the score, but should not dominate price data.
        base += sentiment * 4.0
        base += virality * max(0.0, sentiment) * 2.0
    return round(base, 2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Combine quotes and news into daily fund scores.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    settings = load_settings(agent_home)
    watchlist = load_watchlist(agent_home)
    report_date = resolve_date(args.date)

    quotes_payload = load_json(quote_path(agent_home, report_date))
    news_payload = load_json(news_path(agent_home, report_date))
    quotes_by_code = {item["code"]: item for item in quotes_payload["funds"]}
    news_by_code: dict[str, list[dict]] = defaultdict(list)
    for item in news_payload["items"]:
        news_by_code[item["code"]].append(item)

    scoring = settings["scoring"]
    impact_weights = scoring["impact_weights"]
    top_news = settings["report"]["top_news_per_fund"]
    conservative_mode = settings["advice"]["risk_profile"] == "conservative"

    funds: list[dict] = []
    for fund in watchlist["funds"]:
        code = fund["code"]
        quote = quotes_by_code.get(code)
        if not quote:
            continue

        related_news = news_by_code.get(code, [])[:top_news]
        day_change = quote.get("day_change_pct")
        month_change = quote.get("month_change_pct")
        has_market_input = day_change not in (None, "") or month_change not in (None, "")
        performance_score = 50.0
        if day_change not in (None, ""):
            performance_score += float(day_change) * scoring["day_change_weight"]
        if month_change not in (None, ""):
            performance_score += float(month_change) * scoring["month_change_weight"]

        news_score = sum(item_news_score(item, impact_weights) for item in related_news)
        volatility_penalty = 0.0
        if conservative_mode and fund.get("risk_level") == "high":
            volatility_penalty = scoring["high_volatility_penalty"]

        has_research_input = has_market_input or bool(related_news)
        total_score = round(clamp(performance_score + news_score - volatility_penalty), 1) if has_research_input else None

        reasons = []
        if day_change not in (None, ""):
            reasons.append(f"日涨跌 {day_change}%")
        else:
            reasons.append("日涨跌缺少可用净值")
        if month_change not in (None, ""):
            reasons.append(f"近一月 {month_change}%")
        else:
            reasons.append("近一月涨跌缺少可用净值")
        reasons.append(f"相关新闻 {len(related_news)} 条")
        risk_flags: list[str] = []
        if day_change not in (None, "") and float(day_change) <= scoring["drawdown_alert_pct"]:
            risk_flags.append("当日跌幅触发预警阈值")
        if any(item_impact(item) == "negative" for item in related_news):
            risk_flags.append("出现负面新闻")
        if any(str(item.get("source_role", "") or "") == "sentiment_news" and float(item.get("virality_score", 0.0) or 0.0) >= 0.7 for item in related_news):
            risk_flags.append("出现高热度情绪样本")
        if fund.get("risk_level") == "high":
            risk_flags.append("基金自身波动级别较高")
        if not related_news:
            risk_flags.append("缺少相关新闻样本")

        confidence = 0.55
        if related_news:
            confidence += 0.2
        if fund.get("benchmark"):
            confidence += 0.1

        funds.append(
            {
                "code": code,
                "name": fund["name"],
                "category": fund.get("category", "unknown"),
                "score": total_score,
                "score_status": "available" if day_change not in (None, "") and month_change not in (None, "") else "partial" if has_research_input else "unavailable",
                "action": None,
                "decision_eligible": False,
                "confidence": round(min(confidence, 0.95), 2) if total_score is not None else 0.0,
                "reasons": reasons,
                "risk_flags": risk_flags,
                "news_count": len(related_news),
                "news_breakdown": [
                    {
                        "title": item.get("title", ""),
                        "impact": item_impact(item),
                        "source_role": item.get("source_role", ""),
                        "provider": item.get("provider", ""),
                        "score": item_news_score(item, impact_weights),
                    }
                    for item in related_news
                ],
                "quote": quote,
            }
        )

    payload = {
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "risk_profile": settings["advice"]["risk_profile"],
        "funds": funds,
    }
    output_path = dump_json(score_path(agent_home, report_date), payload)
    print(output_path)


if __name__ == "__main__":
    main()
