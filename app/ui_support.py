from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from ui_tasks import (
    build_daily_first_open_command,
    build_long_memory_approval_command,
    build_pipeline_command,
    build_portfolio_sync_apply_command,
    build_portfolio_sync_preview_command,
    build_preflight_command,
    build_python_script_command,
    build_realtime_command,
    build_replay_command,
    build_runtime_env,
    desktop_log_path,
    latest_nightly_target_date,
    pending_nightly_catchup_dates,
    should_autorun_intraday_on_boot,
    should_refresh_realtime_on_boot,
    should_resume_intraday,
)

try:
    from common import actual_trade_dir, legacy_portfolio_path, load_actual_trade_payload, long_memory_export_path, long_memory_pending_export_path, portfolio_state_current_path
except ModuleNotFoundError:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from common import actual_trade_dir, legacy_portfolio_path, load_actual_trade_payload, long_memory_export_path, long_memory_pending_export_path, portfolio_state_current_path


MOJIBAKE = set("?\ufffd")
COMMON = set("基金收益建议组合持仓实时详情智能体复盘夜间设置数据金额买卖现金回写估值策略研究市场风格主题新闻置信度风险")


def text_score(text: str) -> int:
    readable = sum(ch.isascii() or "\u4e00" <= ch <= "\u9fff" or ch in "，。；：！？（）《》【】、“”‘’—·+-/% " for ch in text)
    return readable + 2 * sum(ch in COMMON for ch in text) - 2 * sum(ch in MOJIBAKE for ch in text)


def fix_text(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text
    text = text.replace("\ufeff", "")
    for _ in range(2):
        try:
            candidate = text.encode("gb18030").decode("utf-8")
        except UnicodeError:
            break
        if candidate == text or text_score(candidate) < text_score(text):
            break
        text = candidate
    return text


def fix_value(value):
    if isinstance(value, str):
        return fix_text(value)
    if isinstance(value, list):
        return [fix_value(x) for x in value]
    if isinstance(value, dict):
        return {fix_value(k) if isinstance(k, str) else k: fix_value(v) for k, v in value.items()}
    return value


def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return fix_value(json.loads(path.read_text(encoding="utf-8", errors="replace")))
    except Exception:
        return default


def read_text(path: Path) -> str:
    return fix_text(path.read_text(encoding="utf-8", errors="replace")) if path.exists() else ""


def read_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    import tomllib

    return fix_value(tomllib.loads(path.read_text(encoding="utf-8")))


def normalize_failed_agents(items) -> list[dict]:
    normalized: list[dict] = []
    for item in items or []:
        if isinstance(item, dict):
            normalized.append(
                {
                    "agent_name": fix_text(str(item.get("agent_name", "")).strip()),
                    "error": fix_text(str(item.get("error", "")).strip()),
                }
            )
        elif item:
            normalized.append({"agent_name": fix_text(str(item).strip()), "error": ""})
    return [item for item in normalized if item.get("agent_name") or item.get("error")]


def apply_execution_status(validated: dict, execution_status: dict) -> dict:
    payload = fix_value(json.loads(json.dumps(validated, ensure_ascii=False))) if validated else {}
    status_by_id = {
        item.get("suggestion_id"): item
        for item in (execution_status.get("items", []) or [])
        if item.get("suggestion_id")
    }
    for section in ("tactical_actions", "dca_actions", "hold_actions"):
        updated_items = []
        for item in payload.get(section, []) or []:
            match = status_by_id.get(item.get("suggestion_id"))
            enriched = dict(item)
            if match:
                executed_amount = float(match.get("trade_amount", item.get("executed_amount", 0.0)) or 0.0)
                validated_amount = float(item.get("validated_amount", 0.0) or 0.0)
                if validated_amount > 0 and 0 < executed_amount < validated_amount:
                    status = "partial"
                elif validated_amount > 0 and executed_amount >= validated_amount:
                    status = "executed"
                else:
                    status = match.get("status", item.get("execution_status", "pending"))
                enriched["execution_status"] = status
                enriched["executed_amount"] = executed_amount
                enriched["linked_trade_date"] = match.get("linked_trade_date", "")
                enriched["trade_action"] = match.get("trade_action", "")
            updated_items.append(enriched)
        payload[section] = updated_items
    return payload


def latest_manifest(home: Path, pipeline_name: str, report_date: str, mode: str | None = None) -> dict:
    run_dir = home / "db" / "run_manifests" / report_date
    if not run_dir.exists():
        return {}
    candidates: list[tuple[float, dict]] = []
    for path in run_dir.glob(f"{pipeline_name}_*.json"):
        payload = read_json(path, {})
        if mode and payload.get("mode") != mode:
            continue
        candidates.append((path.stat().st_mtime, {**payload, "_manifest_path": str(path)}))
    if not candidates:
        return {}
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def latest_available_dated_payload(home: Path, relative_dir: str, report_date: str, default):
    primary = home / relative_dir / f"{report_date}.json"
    if primary.exists():
        return report_date, read_json(primary, default)
    base_dir = home / relative_dir
    if not base_dir.exists():
        return report_date, default
    candidates = sorted(
        [
            path
            for path in base_dir.glob("*.json")
            if len(path.stem) >= 10 and path.stem[:10].count("-") == 2
        ],
        key=lambda item: item.stem,
        reverse=True,
    )
    for path in candidates:
        payload = read_json(path, default)
        if payload:
            return path.stem[:10], payload
    return report_date, default


def latest_available_payload_on_or_before(home: Path, relative_dir: str, report_date: str, default):
    primary = home / relative_dir / f"{report_date}.json"
    if primary.exists():
        return report_date, read_json(primary, default)
    base_dir = home / relative_dir
    if not base_dir.exists():
        return report_date, default
    candidates = sorted(
        [
            path
            for path in base_dir.glob("*.json")
            if len(path.stem) >= 10 and path.stem[:10].count("-") == 2 and path.stem[:10] <= report_date
        ],
        key=lambda item: item.stem,
        reverse=True,
    )
    for path in candidates:
        payload = read_json(path, default)
        if payload:
            return path.stem[:10], payload
    return report_date, default


def load_portfolio_for_date(home: Path, report_date: str, today: str) -> tuple[str, dict]:
    if report_date == today:
        current = read_json(portfolio_state_current_path(home), read_json(legacy_portfolio_path(home), {}))
        if current:
            payload = dict(current)
            payload["_source_kind"] = "current" if portfolio_state_current_path(home).exists() else "legacy_bootstrap"
            payload["_source_date"] = fix_text(str(payload.get("as_of_date", "") or today))
            return payload["_source_date"], payload

    snapshot_date, snapshot = latest_available_payload_on_or_before(home, "db/portfolio_state/snapshots", report_date, {})
    if snapshot:
        payload = dict(snapshot)
        payload["_source_kind"] = "snapshot"
        payload["_source_date"] = snapshot_date
        return snapshot_date, payload

    current = read_json(portfolio_state_current_path(home), read_json(legacy_portfolio_path(home), {}))
    if current:
        payload = dict(current)
        payload["_source_kind"] = "current" if portfolio_state_current_path(home).exists() else "legacy_bootstrap"
        payload["_source_date"] = fix_text(str(payload.get("as_of_date", "") or today))
        return payload["_source_date"], payload

    return report_date, {}


def collect_dates(home: Path) -> list[str]:
    values = set()
    for pattern in ("db/validated_advice/*.json", "db/realtime_monitor/*.json", "db/review_results/*.json", "db/daily_workspace/*/memory_cycle.json"):
        for item in home.glob(pattern):
            stem = item.stem if item.is_file() else item.name
            if len(stem) >= 10 and stem[:10].count("-") == 2:
                values.add(stem[:10])
    trade_base = actual_trade_dir(home)
    if trade_base.exists():
        for item in trade_base.glob("*.json"):
            stem = item.stem
            if len(stem) >= 10 and stem[:10].count("-") == 2:
                values.add(stem[:10])
    return sorted(values, reverse=True)


def load_review_results_for_date(home: Path, review_date: str) -> list[dict]:
    values = []
    for review_dir in (home / "db" / "review_results", home / "db" / "execution_reviews"):
        if not review_dir.exists():
            continue
        for path in sorted(review_dir.glob("*.json")):
            payload = read_json(path, {})
            if payload.get("review_date") == review_date:
                values.append(payload)
    values.sort(key=lambda item: (item.get("source", "advice"), int(item.get("horizon", 0)), item.get("base_date", "")))
    return values


def collect_replay_experiment_summaries(home: Path, limit: int = 8) -> list[dict]:
    base = home / "db" / "replay_experiments"
    if not base.exists():
        return []
    items: list[dict] = []
    for path in sorted(base.glob("*/summary.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        payload = read_json(path, {})
        if not payload:
            continue
        differences = []
        for daily in payload.get("daily_results", []) or []:
            for item in ((daily.get("counterfactual", {}) or {}).get("item_deltas", []) or []):
                if not item.get("changed"):
                    continue
                differences.append(
                    {
                        "report_date": daily.get("report_date", ""),
                        "fund_code": item.get("fund_code", ""),
                        "existing_action": item.get("existing_action", ""),
                        "replay_action": item.get("replay_action", ""),
                        "existing_edge": item.get("existing_edge", 0.0),
                        "replay_edge": item.get("replay_edge", 0.0),
                        "edge_delta": item.get("edge_delta", 0.0),
                        "diagnostic_label": item.get("diagnostic_label", ""),
                        "existing_outcome": item.get("existing_outcome", ""),
                        "replay_outcome": item.get("replay_outcome", ""),
                    }
                )
        differences.sort(key=lambda item: (-abs(float(item.get("edge_delta", 0.0) or 0.0)), item.get("report_date", ""), item.get("fund_code", "")))
        learning_impacts = list(payload.get("learning_impacts", []) or [])
        items.append(
            {
                "experiment_id": payload.get("experiment_id", path.parent.name),
                "mode": payload.get("mode", ""),
                "generated_at": payload.get("generated_at", ""),
                "summary_path": str(path),
                "start_date": payload.get("start_date", ""),
                "end_date": payload.get("end_date", ""),
                "changed_days": (payload.get("aggregate", {}) or {}).get("changed_days", 0),
                "total_tactical_actions": (payload.get("aggregate", {}) or {}).get("total_tactical_actions", 0),
                "total_gross_trade": (payload.get("aggregate", {}) or {}).get("total_gross_trade", 0.0),
                "applied_to_learning": bool((payload.get("learning_update", {}) or {}).get("applied", False)),
                "edge_delta_total": (payload.get("aggregate", {}) or {}).get("edge_delta_total", 0.0),
                "improved_items": (payload.get("aggregate", {}) or {}).get("improved_items", 0),
                "worsened_items": (payload.get("aggregate", {}) or {}).get("worsened_items", 0),
                "learning_impacts": learning_impacts[:12],
                "top_differences": differences[:20],
                "difference_count": len(differences),
            }
        )
        if len(items) >= limit:
            break
    return items


def today_str() -> str:
    return date.today().isoformat()


def load_state(home: Path, selected: str | None = None) -> dict:
    # Root-containment guard: `selected` is interpolated into many db/report paths.
    # Reject anything that is not a real YYYY-MM-DD date here as well as in the
    # HTTP layer, so "..", encoded traversal or free text can never escape home.
    if selected is not None:
        try:
            from datetime import date as _date
            selected = _date.fromisoformat(str(selected)).isoformat()
        except ValueError as exc:
            raise ValueError(f"selected date must be a real YYYY-MM-DD date, got {selected!r}") from exc
    dates = collect_dates(home)
    today = today_str()
    dates = sorted(set(dates + [today]), reverse=True)
    selected = selected or today
    if selected not in dates:
        dates = sorted(set(dates + [selected]), reverse=True)
    portfolio_date, portfolio = load_portfolio_for_date(home, selected, today)
    execution_status = read_json(home / "db" / "execution_status" / f"{selected}.json", {"items": []})
    validated = apply_execution_status(read_json(home / "db" / "validated_advice" / f"{selected}.json", {}), execution_status)
    realtime_date, realtime_payload = latest_available_payload_on_or_before(home, "db/realtime_monitor", selected, {})
    live_realtime_date, live_realtime_payload = latest_available_dated_payload(home, "db/realtime_monitor", today, {})
    selected_intraday_manifest = latest_manifest(home, "daily_pipeline", selected, mode="intraday")
    selected_nightly_manifest = latest_manifest(home, "daily_pipeline", selected, mode="nightly")
    selected_realtime_manifest = latest_manifest(home, "realtime_monitor", selected, mode="realtime")
    long_memory_export = read_json(long_memory_export_path(home), {"items": []}) if long_memory_export_path(home).exists() else {"items": []}
    long_memory_pending = read_json(long_memory_pending_export_path(home), {"items": []}) if long_memory_pending_export_path(home).exists() else {"items": []}
    return {
        "selected_date": selected,
        "dates": dates,
        "project": read_toml(home / "project.toml"),
        "strategy": read_toml(home / "config" / "strategy.toml"),
        "watchlist": read_json(home / "config" / "watchlist.json", {"funds": []}),
        "portfolio": portfolio,
        "portfolio_date": portfolio_date,
        "llm_context": read_json(home / "db" / "llm_context" / f"{selected}.json", {}),
        "committee_advice": read_json(home / "db" / "committee_advice" / f"{selected}.json", {}),
        "validated": validated,
        "realtime": realtime_payload,
        "realtime_date": realtime_date,
        "live_realtime": live_realtime_payload,
        "live_realtime_date": live_realtime_date,
        "aggregate": read_json(home / "db" / "agent_outputs" / selected / "aggregate.json", {}),
        "llm_raw": read_json(home / "db" / "llm_raw" / f"{selected}.json", {}),
        "review_result": read_json(home / "db" / "review_results" / f"{selected}_T0.json", {}),
        "review_results_for_date": load_review_results_for_date(home, selected),
        "review_memory": read_json(long_memory_export_path(home), {"items": []}) if long_memory_export_path(home).exists() else {},
        "memory_ledger": read_json(home / "db" / "long_memory" / "portfolio" / "learning_ledger.json", {"rules": [], "events": [], "summary": {}}),
        "long_memory": long_memory_export,
        "long_memory_pending": long_memory_pending,
        "long_memory_market": read_json(home / "db" / "long_memory" / "market" / "regime_memory.json", {"items": []}),
        "long_memory_execution": read_json(home / "db" / "long_memory" / "execution" / "rules.json", {"items": []}),
        "today_analysis_decision": read_json(home / "db" / "daily_workspace" / selected / "today_decision.json", {}),
        "today_analysis": read_json(home / "db" / "daily_workspace" / selected / "today_analysis.json", {}),
        "today_analysis_meta": read_json(home / "db" / "daily_workspace" / selected / "today_analysis_meta.json", {}),
        "today_analysis_memory_cycle": read_json(home / "db" / "daily_workspace" / selected / "memory_cycle.json", {}),
        "daily_first_open": read_json(home / "db" / "daily_workspace" / selected / "today_decision.json", {}),
        "daily_first_open_analysis": read_json(home / "db" / "daily_workspace" / selected / "today_analysis.json", {}),
        "daily_first_open_updates": read_json(home / "db" / "daily_workspace" / selected / "today_analysis_meta.json", {}),
        "daily_first_open_brief": read_text(home / "db" / "daily_workspace" / selected / "daily_brief.md"),
        "learning_cycle": read_json(
            home / "db" / "daily_workspace" / selected / "memory_cycle.json",
            read_json(home / "db" / "long_memory" / "cycles" / "completed" / f"{selected}.learning.json", {}),
        ),
        "review_report": read_text(home / "reports" / "daily" / f"{selected}_review.md"),
        "learning_report": read_text(home / "reports" / "daily" / f"{selected}_learning.md"),
        "portfolio_report": read_text(home / "reports" / "daily" / f"{selected}_portfolio.md"),
        "recommendation_delta": read_json(home / "db" / "recommendation_delta" / f"{selected}.json", {"items": []}),
        "source_health": read_json(home / "db" / "source_health" / f"{selected}.json", {"items": []}),
        "evaluation_snapshot": read_json(home / "db" / "evaluation_snapshots" / f"{selected}.json", {}),
        "execution_sync_trade_log": load_actual_trade_payload(home, selected),
        "replay_experiments": collect_replay_experiment_summaries(home),
        "execution_status": execution_status,
        "llm_config": read_toml(home / "config" / "llm.toml"),
        "preflight": read_json(home / "db" / "preflight" / "latest.json", {}),
        "intraday_manifest": selected_intraday_manifest,
        "nightly_manifest": selected_nightly_manifest,
        "realtime_manifest": selected_realtime_manifest,
        "today_intraday_manifest": latest_manifest(home, "daily_pipeline", today, mode="intraday"),
        "today_nightly_manifest": latest_manifest(home, "daily_pipeline", today, mode="nightly"),
        "today_realtime_manifest": latest_manifest(home, "realtime_monitor", today, mode="realtime"),
    }


def previous_date(dates: list[str], selected_date: str) -> str | None:
    later = sorted(set(dates), reverse=True)
    if selected_date not in later:
        return later[0] if later else None
    index = later.index(selected_date)
    if index + 1 < len(later):
        return later[index + 1]
    return None


def load_validated_for_date(home: Path, report_date: str | None) -> dict:
    if not report_date:
        return {}
    return read_json(home / "db" / "validated_advice" / f"{report_date}.json", {})


def build_action_change_lines(current_validated: dict, previous_validated: dict, previous_date_text: str | None) -> list[str]:
    if not previous_validated:
        return ["- 暂无上一期建议可比较。"]

    def index_actions(payload: dict) -> dict[str, dict]:
        return {
            item.get("fund_code"): item
            for section in ("tactical_actions", "dca_actions", "hold_actions")
            for item in payload.get(section, []) or []
            if item.get("fund_code")
        }

    current_map = index_actions(current_validated)
    previous_map = index_actions(previous_validated)
    lines: list[str] = []
    for fund_code in sorted(set(current_map) | set(previous_map)):
        current = current_map.get(fund_code)
        previous = previous_map.get(fund_code)
        if current and not previous:
            lines.append(f"- {current.get('fund_name')}：本期新增 `{current.get('validated_action')}` {money(current.get('validated_amount', 0))}")
            continue
        if previous and not current:
            lines.append(f"- {previous.get('fund_name')}：相比 {previous_date_text} 已不在本期建议中")
            continue
        if not current or not previous:
            continue
        if current.get("validated_action") != previous.get("validated_action") or float(current.get("validated_amount", 0)) != float(previous.get("validated_amount", 0)):
            lines.append(
                f"- {current.get('fund_name')}：{previous.get('validated_action')} {money(previous.get('validated_amount', 0))}"
                f" → {current.get('validated_action')} {money(current.get('validated_amount', 0))}"
            )
    return lines or [f"- 相比 {previous_date_text}，动作结构没有明显变化。"]


def build_dashboard_alerts(state: dict) -> list[str]:
    alerts: list[str] = []
    selected_date = state.get("selected_date", today_str())
    today = today_str()
    if selected_date == today and not state.get("validated"):
        alerts.append("今日分析尚未生成。")
    failed_agents = normalize_failed_agents(state.get("aggregate", {}).get("failed_agents", []))
    if failed_agents:
        names = ", ".join(item.get("agent_name", "") for item in failed_agents if item.get("agent_name"))
        alerts.append(f"存在失败智能体：{names}。")
        if state.get("aggregate", {}).get("degraded_ok"):
            alerts.append("本次研究在非核心智能体失败后以降级模式继续生成结果。")
    preflight = state.get("preflight", {}) or {}
    if preflight.get("status") == "failed":
        alerts.append("最近一次 preflight 检查失败，请先查看 Settings 页的健康检查结果。")
    elif preflight.get("status") == "warning":
        alerts.append("最近一次 preflight 检查存在警告，建议先查看 Settings 页。")
    realtime = state.get("realtime") or {}
    if realtime:
        stale_count = sum(1 for item in realtime.get("items", []) if item.get("stale"))
        if stale_count > 0:
            alerts.append(f"实时收益中有 {stale_count} 只基金估值跨日或陈旧。")
    llm_raw = state.get("llm_raw", {}) or {}
    if llm_raw.get("mode") == "committee_fallback":
        alerts.append("本次最终建议由 committee fallback 合成，不是最终汇总模型的完整直出。")
    valuation = read_json(state.get("home") / "db" / "portfolio_valuation" / f"{selected_date}.json", {}) if state.get("home") else {}
    delayed_codes = valuation.get("stale_fund_codes", []) if valuation else []
    if delayed_codes:
        alerts.append(f"官方净值仍有滞后基金：{', '.join(delayed_codes[:5])}{'...' if len(delayed_codes) > 5 else ''}")
    intraday_manifest = state.get("intraday_manifest", {}) or {}
    if selected_date == today and intraday_manifest.get("status") == "failed":
        latest_error = (intraday_manifest.get("errors") or [{}])[-1].get("error", "未知错误")
        alerts.append(f"最近一次今日分析链路失败：{fix_text(str(latest_error))[:120]}")
    return alerts


def money(v) -> str:
    try:
        return f"{float(v):,.2f} 元"
    except Exception:
        return "—"


def num(v, digits=4) -> str:
    try:
        return f"{float(v):.{digits}f}"
    except Exception:
        return "—"


def format_timestamp(value) -> str:
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if not value:
        return "—"
    return str(value)


def file_mtime_text(path: Path) -> str:
    if not path.exists():
        return "—"
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def build_auto_realtime_status_text(last_generated_at: str, next_run_at: datetime | None, busy: bool) -> str:
    parts = ["自动刷新：启动即刷新，应用开启期间每 5 分钟刷新一次。"]
    if last_generated_at:
        parts.append(f"最近成功刷新：{last_generated_at}")
    if next_run_at is not None:
        parts.append(f"下次计划刷新：{format_timestamp(next_run_at)}")
    if busy:
        parts.append("当前有其他任务运行，自动刷新会等待空闲后重试。")
    return " | ".join(parts)














def build_dashboard_text(
    summary: dict,
    validated: dict,
    portfolio: dict,
    portfolio_report: str,
    exposure: dict | None = None,
    change_lines: list[str] | None = None,
    alerts: list[str] | None = None,
    plain_lines: list[str] | None = None,
) -> str:
    today = today_str()
    do_now = [
        f"{item.get('fund_name')}：{item.get('validated_action')} {money(item.get('validated_amount', 0))}"
        for section in ("tactical_actions", "dca_actions")
        for item in validated.get(section, []) or []
        if item.get("validated_action") not in {"hold"}
    ] or ["暂无需要立刻执行的动作"]
    wait_items = [
        f"{item.get('fund_name')}：{item.get('thesis', '继续观察')}"
        for item in validated.get("hold_actions", []) or []
        if item.get("agent_support")
    ] or ["暂无需要特别等待观察的动作"]
    avoid_items = alerts or ["暂无额外高优先风险提醒。"]
    failed_names = ", ".join(summary.get("failed_agent_names", []))
    failed = f"\n失败智能体：{failed_names}" if failed_names else ""
    advice_mode = summary.get("advice_mode", "") or "unknown"
    advice_note = "（fallback）" if summary.get("advice_is_fallback") else ("（mock）" if summary.get("advice_is_mock") else "")
    degraded = "（降级继续）" if summary.get("aggregate_degraded_ok") else ""
    stale_note = ""
    if validated.get("market_view"):
        stale_note = f"市场摘要：{validated.get('market_view', {}).get('summary', '暂无')}"
    text = (
        f"当前查看日期：{summary['selected_date']}\n"
        f"今天：{today}\n"
        f"实时刷新/今日分析/长期记忆默认运行日期：{today}\n"
        f"组合估值日期：{portfolio.get('as_of_date', '暂无')}\n"
        f"当前界面持仓快照：{summary.get('portfolio_date', '暂无')}\n"
        f"组合重估生成时间：{portfolio.get('last_valuation_generated_at', '暂无')}\n"
        f"组合：{summary['portfolio_name'] or '暂无'}\n"
        f"市场状态：{validated.get('market_view', {}).get('regime', '暂无')}\n"
        f"智能体状态：{'全部正常' if summary['all_agents_ok'] else '存在失败'}{degraded}{failed}\n"
        f"运行前自检：{summary.get('preflight_status', '') or '暂无'}\n"
        f"建议生成模式：{advice_mode}{advice_note}\n"
        f"决策来源：{summary.get('decision_source', '') or '暂无'}\n"
        f"最终模型通道：{summary['transport_name'] or '暂无'}\n"
        f"可信度横幅：官方净值日期 {portfolio.get('as_of_date', '暂无')} | fallback={'是' if summary.get('advice_is_fallback') else '否'} | 失败智能体数={len(summary.get('failed_agent_names', []))}\n\n"
        f"{stale_note}\n\n"
        f"今天要做：\n" + "\n".join(f"- {x}" for x in do_now)
    )
    text += "\n\n今天可以等：\n" + "\n".join(f"- {line}" for line in wait_items[:8])
    text += "\n\n今天不建议做：\n" + "\n".join(f"- {line}" for line in avoid_items[:8])
    if plain_lines:
        text += "\n\n今天最重要的三件事：\n" + "\n".join(f"- {line}" for line in plain_lines)
    if change_lines:
        text += "\n\n与上一期相比：\n" + "\n".join(change_lines)
    delta_payload = summary.get("recommendation_delta", {}) if isinstance(summary, dict) else {}
    if isinstance(delta_payload, dict) and delta_payload.get("items"):
        text += "\n\n今日关键变化：\n" + "\n".join(
            f"- {item.get('fund_name', item.get('fund_code', ''))} | {item.get('reason_category', '')} | {item.get('delta_reason', '')}"
            for item in delta_payload.get("items", [])[:5]
        )
    if exposure:
        text += (
            f"\n\n组合暴露：\n"
            f"- 最大风格：{exposure['largest_style_group']['name']} {exposure['largest_style_group']['weight_pct']}%\n"
            f"- 前三风格集中度：{exposure['concentration_metrics']['top3_style_weight_pct']}%\n"
            f"- 海外权益占比：{exposure['concentration_metrics']['overseas_weight_pct']}%\n"
            f"- 防守缓冲占比：{exposure['concentration_metrics']['defensive_buffer_weight_pct']}%"
        )
        if exposure.get("alerts"):
            text += "\n" + "\n".join(f"- 暴露提醒：{item}" for item in exposure["alerts"])
    if portfolio_report:
        text += f"\n\n组合报告：\n{portfolio_report}"
    return text


def build_realtime_summary_text(realtime: dict) -> str:
    totals = realtime.get("totals", {})
    return (
        f"快照日期：{realtime.get('report_date', '暂无')}\n"
        f"实际生成时间：{realtime.get('generated_at', '暂无')}\n"
        f"行情时间（对应报告日）：{realtime.get('market_timestamp', '暂无')}\n"
        f"组合实时收益：{money(totals.get('estimated_intraday_pnl_amount', 0))}\n"
        f"组合估算市值：{money(totals.get('estimated_position_value', 0))}\n"
        f"组合估算总盈亏：{money(totals.get('estimated_total_pnl_amount', 0))}"
    )
















def build_learning_summary_text(selected_date: str, cycle: dict, ledger: dict, replay_experiments: list[dict], memory: dict) -> str:
    ledger_summary = ledger.get("summary", {}) or {}
    lines = [
        f"学习日期：{selected_date}",
        f"学习批次：{cycle.get('batch_count', 0)}",
        f"建议层批次：{cycle.get('advice_batch_count', 0)}",
        f"执行层批次：{cycle.get('execution_batch_count', 0)}",
        f"supportive：{cycle.get('summary', {}).get('supportive', 0)}",
        f"adverse：{cycle.get('summary', {}).get('adverse', 0)}",
        f"missed_upside：{cycle.get('summary', {}).get('missed_upside', 0)}",
        "",
        "记忆分层：",
        f"- candidate：{ledger_summary.get('candidate', 0)}",
        f"- strategic：{ledger_summary.get('strategic', 0)}",
        f"- permanent：{ledger_summary.get('permanent', 0)}",
        f"- core_permanent：{ledger_summary.get('core_permanent', 0)}",
        "",
        f"核心永久记忆命中池：{len(memory.get('core_permanent_memory', []) or [])}",
        f"永久记忆命中池：{len(memory.get('permanent_memory', []) or [])}",
        f"战略记忆命中池：{len(memory.get('strategic_memory', []) or [])}",
    ]
    headline = fix_text(str(cycle.get("headline", "") or "").strip())
    if headline:
        lines.extend(["", "今晚结论：", headline])
    promotions = cycle.get("promotion_events", []) or []
    if promotions:
        lines.extend(["", "阶段变化："])
        lines.extend(
            f"- {item.get('rule_id', '')}：{item.get('from_stage', '')} -> {item.get('to_stage', '')} | {item.get('reason', '')}"
            for item in promotions[:8]
        )
    diagnostics = cycle.get("diagnostic_summary", {}) or {}
    if diagnostics:
        lines.extend(["", "高频诊断："])
        lines.extend(f"- {label}={count}" for label, count in sorted(diagnostics.items(), key=lambda item: (-item[1], item[0]))[:8])
    if replay_experiments:
        lines.extend(["", "最近 Replay："])
        lines.extend(
            f"- {item.get('experiment_id', '')} | {item.get('mode', '')} | changed_days={item.get('changed_days', 0)} | "
            f"edge_delta={item.get('edge_delta_total', 0.0)} | applied={'yes' if item.get('applied_to_learning') else 'no'}"
            for item in replay_experiments[:5]
        )
    return "\n".join(lines)






def build_learning_detail_fallback(selected_date: str, cycle: dict, ledger: dict, review_batches: list[dict]) -> str:
    lines = [f"学习日期：{selected_date}", ""]
    if cycle:
        lines.append(f"headline：{cycle.get('headline', '')}")
        lines.append("")
    core_rules = [item for item in (ledger.get("rules", []) or []) if item.get("stage") == "core_permanent" and item.get("status") == "active"]
    permanent_rules = [item for item in (ledger.get("rules", []) or []) if item.get("stage") == "permanent" and item.get("status") == "active"]
    strategic_rules = [item for item in (ledger.get("rules", []) or []) if item.get("stage") == "strategic" and item.get("status") == "active"]
    lines.append("== Core Permanent ==")
    if core_rules:
        lines.extend(f"- {item.get('title', '')} | support={item.get('support_score', 0)} | confidence={item.get('confidence', 0)} | {item.get('text', '')}" for item in core_rules[:12])
    else:
        lines.append("- 暂无")
    lines.extend(["", "== Permanent =="])
    if permanent_rules:
        lines.extend(f"- {item.get('title', '')} | support={item.get('support_score', 0)} | contradiction={item.get('contradiction_score', 0)} | {item.get('text', '')}" for item in permanent_rules[:12])
    else:
        lines.append("- 暂无")
    lines.extend(["", "== Strategic =="])
    if strategic_rules:
        lines.extend(f"- {item.get('title', '')} | support={item.get('support_score', 0)} | contradiction={item.get('contradiction_score', 0)} | {item.get('text', '')}" for item in strategic_rules[:12])
    else:
        lines.append("- 暂无")
    if cycle.get("latest_replay_experiments"):
        lines.extend(["", "== Replay Lab =="])
        lines.extend(
            f"- {item.get('experiment_id', '')} | changed_days={item.get('changed_days', 0)} | edge_delta={item.get('edge_delta_total', 0.0)}"
            for item in cycle.get("latest_replay_experiments", [])[:6]
        )
    lines.extend(["", "== Tonight Batches =="])
    if review_batches:
        lines.extend(
            f"- {batch.get('source', 'advice')} | base={batch.get('base_date', '')} | horizon=T{batch.get('horizon', 0)} | primary={batch.get('primary_diagnostic', '')}"
            for batch in review_batches
        )
    else:
        lines.append("- 暂无")
    return "\n".join(lines)


def build_replay_differences_text(experiment: dict) -> str:
    if not experiment:
        return "- No replay experiment selected."
    lines = [
        f"experiment_id: {experiment.get('experiment_id', '')}",
        f"mode: {experiment.get('mode', '')}",
        f"range: {experiment.get('start_date', '')} -> {experiment.get('end_date', '')}",
        f"changed_days: {experiment.get('changed_days', 0)}",
        f"difference_count: {experiment.get('difference_count', 0)}",
        f"edge_delta_total: {experiment.get('edge_delta_total', 0.0)}",
        f"applied_to_learning: {'yes' if experiment.get('applied_to_learning') else 'no'}",
        "",
        "Top differences:",
    ]
    differences = experiment.get("top_differences", []) or []
    if differences:
        for item in differences[:12]:
            lines.append(
                f"- {item.get('report_date', '')} | {item.get('fund_code', '')} | "
                f"{item.get('existing_action', '')} -> {item.get('replay_action', '')} | "
                f"edge {item.get('existing_edge', 0.0)} -> {item.get('replay_edge', 0.0)} | "
                f"delta={item.get('edge_delta', 0.0)} | diagnostic={item.get('diagnostic_label', '')}"
            )
    else:
        lines.append("- No changed item deltas in this experiment.")
    return "\n".join(lines)


def build_replay_rule_impact_text(experiment: dict) -> str:
    if not experiment:
        return "- No replay experiment selected."
    lines = [
        f"experiment_id: {experiment.get('experiment_id', '')}",
        f"improved_items: {experiment.get('improved_items', 0)}",
        f"worsened_items: {experiment.get('worsened_items', 0)}",
        "",
        "Learning impacts:",
    ]
    impacts = experiment.get("learning_impacts", []) or []
    if impacts:
        for item in impacts[:12]:
            fund_codes = ", ".join(item.get("fund_codes", []) or [])
            lines.append(
                f"- {item.get('rule_label', '')} | support={item.get('support_count', 0)} | "
                f"contradiction={item.get('contradiction_count', 0)} | "
                f"changed={item.get('changed_item_count', 0)} | edge_delta={item.get('total_edge_delta', 0.0)} | "
                f"funds={fund_codes or '--'}"
            )
    else:
        lines.append("- No rule impacts were derived from this replay.")
    return "\n".join(lines)
