from __future__ import annotations

import argparse
from copy import deepcopy

from common import ensure_layout, evaluation_snapshot_path, fund_profile_path, load_json, load_long_memory_compat_view, load_portfolio, load_strategy, long_memory_export_path, portfolio_report_path, recommendation_delta_path, resolve_agent_home, resolve_date, validated_advice_path
from portfolio_exposure import STRATEGY_BUCKET_LABELS, analyze_portfolio_exposure


def money_line(amount: float) -> str:
    return f"{amount:.2f} 元"


def join_or_none(items: list[str]) -> str:
    return "；".join(item for item in items if item) if items else "无"


def render_action_item(item: dict) -> list[str]:
    lines = [f"### {item['fund_name']}"]
    lines.append(f"- 动作：`{item['validated_action']}` {money_line(float(item.get('validated_amount', 0.0)))}")
    lines.append(f"- 模型原建议：`{item.get('model_action', 'hold')}`")
    lines.append(f"- 置信度：{item.get('confidence', 0.0):.2f}")
    lines.append(f"- 策略桶：{STRATEGY_BUCKET_LABELS.get(item.get('strategy_bucket', ''), item.get('strategy_bucket', '未分类'))}")
    if item.get("agent_support"):
        lines.append(f"- 参考智能体：{', '.join(item['agent_support'])}")
    lines.append(f"- 核心判断：{item.get('thesis', '无')}")
    lines.append(f"- 依据：{join_or_none(item.get('evidence', []))}")
    lines.append(f"- 风险：{join_or_none(item.get('risks', []))}")
    lines.append(f"- 规则校验：{join_or_none(item.get('validation_notes', []))}")
    return lines


def render_bucket_summary(exposure: dict) -> list[str]:
    plan = exposure.get("allocation_plan", {})
    checklist = plan.get("bucket_checklist", []) or []
    lines = ["## 当前组合分层"]
    for item in checklist:
        lines.append(f"- {item.get('label', item.get('bucket', '未知'))}：{item.get('detail', '暂无')}")
        guidance = item.get("guidance")
        if guidance:
            lines.append(f"- 配置说明：{guidance}")
    lines.append("- 静态配置目标比例与再平衡带宽已于 2026-10-31 舍弃，分层只展示当前结构。")
    return lines


def render_bucket_actions(exposure: dict) -> list[str]:
    plan = exposure.get("allocation_plan", {})
    lines = ["## 集中度提示"]
    for item in plan.get("rebalance_suggestions", []) or ["当前没有额外再平衡动作。"]:
        lines.append(f"- {item}")
    return lines


def render_bucket_holdings(exposure: dict) -> list[str]:
    members = exposure.get("strategy_bucket_members", {}) or {}
    lines = ["## 按资金层持仓"]
    for bucket in ("core_long_term", "satellite_mid_term", "tactical_short_term", "cash_defense"):
        label = STRATEGY_BUCKET_LABELS.get(bucket, bucket)
        items = members.get(bucket, [])[:6]
        if not items:
            lines.append(f"- {label}：暂无")
            continue
        joined = "；".join(f"{item.get('fund_name', item.get('fund_code', '未知'))} {item.get('weight_pct', 0)}%" for item in items)
        lines.append(f"- {label}：{joined}")
    return lines


def build_markdown(agent_home, portfolio: dict, advice: dict, strategy: dict, report_date: str) -> str:
    exposure = analyze_portfolio_exposure(portfolio, strategy)
    advice_mode = advice.get("advice_mode") or advice.get("source_mode") or "validated"
    cash_hub_available = advice.get("cash_hub_available")
    cash_hub_reference = "未知（未提供）" if cash_hub_available is None else money_line(float(cash_hub_available))
    allocation_plan = exposure.get("allocation_plan", {})
    delta_payload = load_json(recommendation_delta_path(agent_home, report_date)) if recommendation_delta_path(agent_home, report_date).exists() else {"items": []}
    evaluation = load_json(evaluation_snapshot_path(agent_home, report_date)) if evaluation_snapshot_path(agent_home, report_date).exists() else {}
    memory = load_long_memory_compat_view(agent_home)
    long_memory_export = load_json(long_memory_export_path(agent_home)) if long_memory_export_path(agent_home).exists() else {"items": []}
    lines = [
        f"# 组合调仓建议 - {report_date}",
        "",
        f"- 组合名称：{portfolio['portfolio_name']}",
        f"- 生成时间：{advice['generated_at']}",
        f"- 组合估值日期：{portfolio.get('as_of_date', '未知')}",
        f"- 组合重估生成时间：{portfolio.get('last_valuation_generated_at', '未知')}",
        f"- 风险偏好：{advice['risk_profile']}",
        f"- 总交易额度：{money_line(float(advice.get('daily_max_gross_trade_amount', advice['daily_max_trade_amount'])))}",
        f"- 净买入额度：{money_line(float(advice.get('daily_max_net_buy_amount', advice['daily_max_trade_amount'])))}",
        f"- 今日固定定投合计：{money_line(float(advice['fixed_dca_total']))}",
        f"- 资金存储仓可调拨参考：{cash_hub_reference}",
        f"- 建议模式：{advice_mode}",
        f"- 决策来源：{advice.get('decision_source', 'unknown') or 'unknown'}",
        "",
        "## 可信度横幅",
        f"- 建议是否 fallback：{'是' if advice.get('advice_is_fallback') else '否'}",
        f"- 建议是否 mock：{'是' if advice.get('advice_is_mock') else '否'}",
        f"- 失败智能体数：{len(advice.get('failed_agents', []) or [])}",
        "",
        "## 市场判断",
        f"- 市场状态：{advice.get('market_view', {}).get('regime', 'unknown')}",
        f"- 综合结论：{advice.get('market_view', {}).get('summary', '无')}",
    ]
    if portfolio.get("as_of_date") and portfolio.get("as_of_date") != report_date:
        lines.append("- 说明：当前组合市值仍基于最近官方净值口径，日内分析主要参考盘中估值与代理行情。")
    for driver in advice.get("market_view", {}).get("key_drivers", []):
        lines.append(f"- 关键驱动：{driver}")

    lines.extend(
        [
            "",
            "## 组合暴露",
            f"- 最大风格暴露：{exposure['largest_style_group']['name']} {exposure['largest_style_group']['weight_pct']}%",
            f"- 最大主题家族暴露：{exposure['largest_theme_family']['name']} {exposure['largest_theme_family']['weight_pct']}%",
            f"- 最大单基金暴露：{exposure['largest_fund']['name']} {exposure['largest_fund']['weight_pct']}%",
            f"- 前三风格集中度：{exposure['concentration_metrics']['top3_style_weight_pct']}%",
            f"- 前三主题家族集中度：{exposure['concentration_metrics']['top3_family_weight_pct']}%",
            f"- 前三基金集中度：{exposure['concentration_metrics']['top3_fund_weight_pct']}%",
            f"- 海外权益占比：{exposure['concentration_metrics']['overseas_weight_pct']}%",
            f"- QDII 占比：{exposure['concentration_metrics']['qdii_weight_pct']}%",
            f"- 主动权益占比：{exposure['concentration_metrics']['active_equity_weight_pct']}%",
            f"- 指数/ETF 联接占比：{exposure['concentration_metrics']['index_like_weight_pct']}%",
            f"- 高波动主题占比：{exposure['concentration_metrics']['high_volatility_theme_weight_pct']}%",
            f"- 防守缓冲占比：{exposure['concentration_metrics']['defensive_buffer_weight_pct']}%",
            "- 静态配置目标已舍弃，按当前结构与集中度阈值管理。",
        ]
    )
    for alert in exposure.get("alerts", []):
        lines.append(f"- 暴露提醒：{alert}")

    lines.append("")
    lines.extend(render_bucket_summary(exposure))
    lines.append("")
    lines.extend(render_bucket_actions(exposure))
    lines.append("")
    lines.extend(render_bucket_holdings(exposure))

    lines.append("")
    lines.append("## 固定定投")
    for item in advice.get("dca_actions", []):
        lines.append(
            f"- {item['fund_name']}：固定定投 {money_line(float(item['validated_amount']))}。"
            f"{item['thesis']}（{STRATEGY_BUCKET_LABELS.get(item.get('strategy_bucket', ''), item.get('strategy_bucket', '未分类'))}）"
        )

    lines.append("")
    lines.append("## 今日优先执行")
    if not advice.get("tactical_actions"):
        lines.append("- 今日没有通过约束校验的战术动作。")
    for item in advice.get("tactical_actions", []):
        lines.extend(render_action_item(item))
        lines.append(f"- 建议编号：{item.get('suggestion_id', '暂无')}")
        lines.append(f"- 执行状态：{item.get('execution_status', 'pending')}，已执行金额 {money_line(float(item.get('executed_amount', 0.0)))}")
        lines.append("")

    lines.append("## 暂不动作")
    for item in advice.get("hold_actions", []):
        bucket_text = STRATEGY_BUCKET_LABELS.get(item.get("strategy_bucket", ""), item.get("strategy_bucket", "未分类"))
        if item.get("agent_support"):
            lines.append(f"- {item['fund_name']}：{item.get('thesis') or '暂不动作'}（{bucket_text}；参考智能体：{', '.join(item['agent_support'])}）")
        else:
            lines.append(f"- {item['fund_name']}：{item.get('thesis') or '暂不动作'}（{bucket_text}）")

    if advice.get("cross_fund_observations"):
        lines.append("")
        lines.append("## 组合观察")
        for item in advice["cross_fund_observations"]:
            lines.append(f"- {item}")

    lines.append("")
    lines.append("## 变化解释")
    if delta_payload.get("items"):
        for item in delta_payload.get("items", [])[:8]:
            lines.append(
                f"- {item.get('fund_name', item.get('fund_code', ''))}：{item.get('prev_action', 'none')} {money_line(float(item.get('prev_amount', 0.0) or 0.0))}"
                f" -> {item.get('new_action', 'none')} {money_line(float(item.get('new_amount', 0.0) or 0.0))} | {item.get('delta_reason', '')}"
            )
    else:
        lines.append("- 相比上一期，没有明显建议变化。")

    lines.append("")
    lines.append("## 长期记忆影响")
    permanent_items = list(memory.get("permanent_memory", []) or []) or [item for item in long_memory_export.get("items", []) if item.get("status") == "permanent"]
    strategic_items = list(memory.get("strategic_memory", []) or []) or [item for item in long_memory_export.get("items", []) if item.get("status") == "strategic"]
    for item in permanent_items[:6]:
        lines.append(f"- permanent | {item.get('text', '')}")
    for item in strategic_items[:6]:
        lines.append(f"- strategic | {item.get('text', '')}")
    if not (permanent_items or strategic_items):
        lines.append("- 暂无长期记忆命中。")

    if evaluation:
        lines.append("")
        lines.append("## 近期评估")
        baseline = evaluation.get("no_trade_baseline_scorecard", {}) or {}
        lines.append(f"- no-trade 对照：better={baseline.get('better_than_no_trade', 0)} | worse={baseline.get('worse_than_no_trade', 0)} | same={baseline.get('same_as_no_trade', 0)}")
        lines.append(f"- 新闻价值统计：{evaluation.get('news_source_scorecard', {})}")
        lines.append(f"- 情绪价值统计：{evaluation.get('sentiment_usefulness_scorecard', {})}")

    lines.append("")
    lines.append("## 说明")
    lines.append("- 本报告先由多智能体进行研究，再由规则层完成金额与角色约束校验。")
    lines.append("- 若盘中代理并非当日完整交易数据，模型会基于最近交易日与实时估值给出谨慎判断。")
    lines.append("- 组合层新增了长期核心 / 中期卫星 / 短期战术 / 防守现金四层结构，用于帮助控制交易频率和主题拥挤。")
    lines.append("- 本报告仅供研究与执行辅助，不构成个性化投资建议。")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Render the validated LLM portfolio report.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    ensure_layout(agent_home)
    report_date = resolve_date(args.date)
    portfolio = deepcopy(load_portfolio(agent_home))
    strategy = load_strategy(agent_home)
    profile_payload = load_json(fund_profile_path(agent_home, report_date)) if fund_profile_path(agent_home, report_date).exists() else {"items": []}
    profiles = {item["fund_code"]: item for item in profile_payload.get("items", [])}
    for fund in portfolio.get("funds", []):
        if fund.get("fund_code") in profiles:
            fund["fund_profile"] = profiles[fund["fund_code"]]
            fund["management_company"] = profiles[fund["fund_code"]].get("management_company")
            fund["category"] = fund.get("category") or profiles[fund["fund_code"]].get("category")
    advice = load_json(validated_advice_path(agent_home, report_date))

    output_path = portfolio_report_path(agent_home, report_date)
    output_path.write_text(build_markdown(agent_home, portfolio, advice, strategy, report_date), encoding="utf-8")
    print(output_path)


if __name__ == "__main__":
    main()
