from __future__ import annotations

import argparse
import os
from stage_runner import run_stage
import uuid
import sys
import threading
import time
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

from research_policy import verified_publication
from common import TradingCalendarUnavailableError, review_result_path, load_json_if_exists, actual_trade_dir, add_trading_days, dump_json, load_json, load_llm_config, load_review_config, project_relative_path, resolve_agent_home, resolve_date, timestamp_now
from common import (
    committee_advice_path,
    committee_decision_bundle_path,
    evidence_index_path,
    estimated_nav_path,
    fund_profile_path,
    intraday_proxy_path,
    learning_report_path,
    legacy_portfolio_path,
    llm_advice_path,
    llm_context_path,
    long_memory_export_path,
    news_path,
    portfolio_state_current_path,
    portfolio_report_path,
    quote_path,
    recommendation_delta_path,
    report_path,
    score_path,
    source_health_path,
    evaluation_snapshot_path,
    validated_advice_path,
)
from preflight_check import perform_preflight
from rag_config import rag_agent_shadow_settings
from run_manifest_utils import begin_step, finalize_manifest, finish_step, new_run_manifest, write_manifest

SCRIPT_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class PipelineStep:
    script_name: str
    outputs: tuple = field(default_factory=tuple)
    inputs: tuple = field(default_factory=tuple)
    can_resume: bool = True
    stale_policy: str = "outputs_newer_than_inputs"

    def output_paths(self, agent_home: Path, report_date: str) -> list[Path]:
        return [builder(agent_home, report_date) for builder in self.outputs]

    def input_paths(self, agent_home: Path, report_date: str) -> list[Path]:
        return [builder(agent_home, report_date) for builder in self.inputs]

    def is_fresh(self, agent_home: Path, report_date: str, extra_args: list[str] | None = None) -> bool:
        if not self.can_resume:
            return False
        outputs = self.output_paths(agent_home, report_date)
        if not outputs or any(not path.exists() for path in outputs):
            return False
        inputs = [path for path in self.input_paths(agent_home, report_date) if path.exists()]
        if not inputs:
            return True
        oldest_output_mtime = min(path.stat().st_mtime for path in outputs)
        newest_input_mtime = max(path.stat().st_mtime for path in inputs)
        return oldest_output_mtime >= newest_input_mtime


def _dated_path(builder):
    return lambda agent_home, report_date: builder(agent_home, report_date)


def _fixed_path(builder):
    return lambda agent_home, report_date: builder(agent_home)


def _config_path(name: str):
    return lambda agent_home, report_date: agent_home / "config" / name


def _project_path(*parts: str):
    return lambda agent_home, report_date: SCRIPT_DIR.parent.joinpath(*parts)


def _promoted_run_status_path(agent_home: Path, report_date: str) -> Path:
    return agent_home / "db" / "phase8" / "promoted_runs" / f"{report_date}.json"


def _promoted_run_matches_request(agent_home: Path, report_date: str, extra_args: list[str] | None) -> bool:
    status_path = _promoted_run_status_path(agent_home, report_date)
    try:
        status = load_json(status_path)
        expected_mock = "--llm-mock" in (extra_args or [])
        expected_model = str(load_llm_config(agent_home).get("model", "") or "")
    except Exception:
        return False
    return bool(
        status.get("status") == "ok"
        and (not os.environ.get("OKRA_ANALYSIS_RUN_ID") or status.get("run_id") == os.environ["OKRA_ANALYSIS_RUN_ID"])
        and status.get("report_date") == report_date
        and status.get("summary", {}).get("promoted_run_passed") is True
        and status.get("is_mock") is expected_mock
        and status.get("debate_mode") == ("deterministic" if expected_mock else "llm")
        and status.get("llm_model") == expected_model
        and status.get("production_eligible") is (not expected_mock)
    )


STEP_OUTPUT_CHECKS = {
    "fetch_fund_quotes.py": PipelineStep("fetch_fund_quotes.py", outputs=(_dated_path(quote_path),)),
    "fetch_fund_news.py": PipelineStep("fetch_fund_news.py", outputs=(_dated_path(news_path),)),
    "fetch_fund_profiles.py": PipelineStep("fetch_fund_profiles.py", outputs=(_dated_path(fund_profile_path),)),
    "score_funds.py": PipelineStep(
        "score_funds.py",
        outputs=(_dated_path(score_path),),
        inputs=(_dated_path(quote_path), _dated_path(news_path)),
    ),
    "fetch_intraday_proxies.py": PipelineStep("fetch_intraday_proxies.py", outputs=(_dated_path(intraday_proxy_path),)),
    "fetch_realtime_estimate.py": PipelineStep(
        "fetch_realtime_estimate.py",
        outputs=(_dated_path(estimated_nav_path),),
        inputs=(_dated_path(quote_path),),
    ),
    "build_llm_context.py": PipelineStep(
        "build_llm_context.py",
        outputs=(_dated_path(llm_context_path),),
        inputs=(
            _dated_path(quote_path),
            _dated_path(news_path),
            _dated_path(fund_profile_path),
            _dated_path(intraday_proxy_path),
            _dated_path(estimated_nav_path),
            _fixed_path(portfolio_state_current_path),
            _fixed_path(legacy_portfolio_path),
            _fixed_path(long_memory_export_path),
        ),
    ),
    "build_evidence_index.py": PipelineStep(
        "build_evidence_index.py",
        outputs=(_dated_path(evidence_index_path),),
        inputs=(_dated_path(llm_context_path),),
    ),
    "build_source_health_snapshot.py": PipelineStep(
        "build_source_health_snapshot.py",
        outputs=(_dated_path(source_health_path),),
        inputs=(_dated_path(llm_context_path), _dated_path(quote_path), _dated_path(news_path), _dated_path(intraday_proxy_path), _dated_path(estimated_nav_path)),
    ),
    "run_learning_cycle.py": PipelineStep(
        "run_learning_cycle.py",
        outputs=(_dated_path(learning_report_path),),
        inputs=(_dated_path(validated_advice_path),),
    ),
    "run_promoted_advice_chain.py": PipelineStep(
        "run_promoted_advice_chain.py",
        outputs=(
            _dated_path(llm_advice_path),
            _dated_path(committee_advice_path),
            _dated_path(committee_decision_bundle_path),
            _dated_path(validated_advice_path),
            _promoted_run_status_path,
        ),
        inputs=(
            _dated_path(llm_context_path),
            _dated_path(score_path),
            _fixed_path(portfolio_state_current_path),
            _fixed_path(legacy_portfolio_path),
            _fixed_path(long_memory_export_path),
            _config_path("strategy.toml"),
            _config_path("quant.toml"),
            _config_path("simulation.toml"),
            _config_path("llm.toml"),
            _project_path("scripts", "run_promoted_advice_chain.py"),
            _project_path("scripts", "build_layered_seed.py"),
            _project_path("scripts", "build_action_ticket_shadow.py"),
            _project_path("scripts", "build_layered_retrieval_pack.py"),
            _project_path("scripts", "action_debate_graph.py"),
            _project_path("scripts", "build_official_advice_compat_preview.py"),
            _project_path("scripts", "promoted_advice_guardrails.py"),
        ),
    ),
    "build_recommendation_delta.py": PipelineStep(
        "build_recommendation_delta.py",
        outputs=(_dated_path(recommendation_delta_path),),
        inputs=(_dated_path(validated_advice_path),),
    ),
    "build_evaluation_snapshot.py": PipelineStep(
        "build_evaluation_snapshot.py",
        outputs=(_dated_path(evaluation_snapshot_path),),
        inputs=(_dated_path(validated_advice_path),),
    ),
    "build_daily_report.py": PipelineStep(
        "build_daily_report.py",
        outputs=(_dated_path(report_path),),
        inputs=(_dated_path(validated_advice_path), _dated_path(llm_context_path)),
    ),
    "build_portfolio_report.py": PipelineStep(
        "build_portfolio_report.py",
        outputs=(_dated_path(portfolio_report_path),),
        inputs=(_dated_path(validated_advice_path), _fixed_path(portfolio_state_current_path), _fixed_path(legacy_portfolio_path)),
    ),
    "snapshot_run.py": PipelineStep("snapshot_run.py", can_resume=False),
    "rag_ingest.py": PipelineStep("rag_ingest.py", can_resume=False),
    "rag_eval.py": PipelineStep("rag_eval.py", can_resume=False),
}


def step_output_exists(agent_home: Path, report_date: str, script_name: str, extra_args: list[str] | None = None) -> bool:
    step = STEP_OUTPUT_CHECKS.get(script_name)
    if not step or not step.is_fresh(agent_home, report_date, extra_args):
        return False
    if script_name == "run_promoted_advice_chain.py":
        return _promoted_run_matches_request(agent_home, report_date, extra_args)
    return True


def run_step(
    script_name: str,
    agent_home: Path,
    report_date: str,
    demo: bool,
    extra_args: list[str] | None = None,
    step_label: str | None = None,
    record_step=None,
) -> float:
    started_at = time.perf_counter()
    label = step_label or script_name.replace(".py", "")
    if record_step is not None:
        record_step("start", script_name, label)
    print(f">>> START {label}", flush=True)
    command = [sys.executable, "-B", "-X", "utf8", str(SCRIPT_DIR / script_name)]
    if extra_args and any(flag in extra_args for flag in ("--base-date", "--review-date")):
        command.extend(["--agent-home", str(agent_home)])
    else:
        command.extend(["--agent-home", str(agent_home), "--date", report_date])
    if demo:
        command.append("--demo")
    if extra_args:
        command.extend(extra_args)
    try:
        completed = run_stage(command, agent_home, script_name)
        if completed.stdout:
            print(completed.stdout.rstrip(), flush=True)
        if completed.stderr:
            print(completed.stderr.rstrip(), file=sys.stderr, flush=True)
        if completed.returncode != 0:
            error_payload = {
                "schema_version": "step_error.v1",
                "run_id": os.environ.get("OKRA_ANALYSIS_RUN_ID", ""),
                "report_date": report_date,
                "generated_at": timestamp_now(),
                "step_name": script_name,
                "display_name": label,
                "returncode": completed.returncode,
                "command": command,
                "stdout": completed.stdout,
                "stderr": completed.stderr,
            }
            error_path = dump_json(
                agent_home / "db" / "daily_workspace" / report_date / "step_errors" / f"{Path(script_name).stem}.json",
                error_payload,
            )
            detail = (completed.stderr or completed.stdout or f"exit status {completed.returncode}").strip()
            raise RuntimeError(
                f"{script_name} failed with exit status {completed.returncode}: {detail[:4000]} "
                f"[error_artifact={project_relative_path(agent_home, error_path)}]"
            )
    except Exception as exc:
        elapsed = time.perf_counter() - started_at
        if record_step is not None:
            record_step("finish", script_name, label, elapsed, "failed", str(exc))
        raise
    elapsed = time.perf_counter() - started_at
    print(f">>> DONE {label} ({elapsed:.1f}s)", flush=True)
    if record_step is not None:
        record_step("finish", script_name, label, elapsed, "ok", "")
    return elapsed


def run_parallel_steps(step_specs: list[dict], resume_existing: bool = False, record_step=None) -> dict[str, float]:
    results: dict[str, float] = {}
    errors: list[tuple[str, Exception]] = []
    with ThreadPoolExecutor(max_workers=len(step_specs)) as executor:
        futures = {
            executor.submit(
                maybe_run_step,
                spec["script_name"],
                spec["agent_home"],
                spec["report_date"],
                spec.get("demo", False),
                extra_args=spec.get("extra_args"),
                step_label=spec.get("step_label"),
                resume_existing=resume_existing,
                record_step=record_step,
            ): spec["script_name"]
            for spec in step_specs
        }
        for future in as_completed(futures):
            script_name = futures[future]
            try:
                results[script_name] = future.result()
            except Exception as exc:
                errors.append((script_name, exc))
    if errors:
        first_name, first_error = errors[0]
        raise RuntimeError(f"Parallel step failed: {first_name}: {first_error}") from first_error
    return results


def maybe_run_step(
    script_name: str,
    agent_home: Path,
    report_date: str,
    demo: bool,
    *,
    extra_args: list[str] | None = None,
    step_label: str | None = None,
    resume_existing: bool = False,
    record_step=None,
) -> float:
    if resume_existing and step_output_exists(agent_home, report_date, script_name, extra_args):
        label = step_label or script_name.replace(".py", "")
        print(f">>> SKIP {label} (resume_existing)", flush=True)
        if record_step is not None:
            record_step("finish", script_name, label, 0.0, "skipped", "")
        return 0.0
    return run_step(script_name, agent_home, report_date, demo, extra_args, step_label, record_step=record_step)


def _rag_shadow_enabled(agent_home: Path, cli_enabled: bool = False) -> bool:
    settings = rag_agent_shadow_settings(agent_home)
    return bool(cli_enabled or settings.get("enabled", False))


def run_rag_shadow(agent_home: Path, report_date: str, *, strict: bool = False, record_step=None) -> dict[str, float]:
    settings = rag_agent_shadow_settings(agent_home)
    timings: dict[str, float] = {}
    failures: list[str] = []

    def run_optional(script_name: str, extra_args: list[str], label: str) -> None:
        try:
            timings[script_name] = run_step(
                script_name,
                agent_home,
                report_date,
                False,
                extra_args=extra_args,
                step_label=label,
                record_step=record_step,
            )
        except Exception as exc:
            message = f"{script_name}: {exc}"
            failures.append(message)
            print(f">>> RAG_SHADOW_DEGRADED {message}", flush=True)

    run_optional("rag_ingest.py", ["--write", "--all"], "rag_shadow_ingest")
    if settings.get("compare_legacy", True):
        eval_args = ["--compare-legacy"]
        if not settings.get("write_trace", True):
            eval_args.append("--no-trace")
        run_optional("rag_eval.py", eval_args, "rag_shadow_eval")

    if failures and strict:
        raise RuntimeError("; ".join(failures))
    if failures:
        timings["rag_shadow_degraded"] = 0.0
    return timings


def _quant_step_available(script_name: str) -> bool:
    return (SCRIPT_DIR / script_name).exists()


def _write_quant_unavailable(agent_home: Path, report_date: str, kind: str, path_fn) -> None:
    """OKRA_QUANT_DISABLE=1：为 quant 产物写 unavailable 占位，供下游识别"未启用"。"""
    from common import decision_shadow_path as _shadow_path
    from common import dump_json as _dump
    from common import holdings_pit_path as _holdings_path
    from common import long_horizon_judgments_path as _horizon_path
    from common import manager_ability_path as _ability_path
    from common import quant_metrics_path as _metrics_path
    from common import style_exposure_path as _style_path

    writers = {
        "quant_metrics": _metrics_path,
        "style_exposure": _style_path,
        "manager_ability": _ability_path,
        "holdings_pit": _holdings_path,
        "decision_shadow": _shadow_path,
        "long_horizon_judgments": _horizon_path,
    }
    fn = writers.get(kind, path_fn)
    if fn is None:
        return
    payload = {
        "schema_version": "quant.v1",
        "kind": kind,
        "report_date": report_date,
        "generated_at": timestamp_now(),
        "status": "unavailable",
        "warnings": ["OKRA_QUANT_DISABLE=1"],
        "funds": {},
    }
    _dump(fn(agent_home, report_date), payload)


def run_quant_pipeline(agent_home: Path, report_date: str, record_step=None) -> dict[str, float]:
    """可选 quant 阶段（契约 §7）：任何一步失败只记 warning，绝不阻断 today_analysis。

    阶段顺序：
      A. 取数（与 quotes 并行后跑）：先增量刷新官方净值/基准历史（仅追加新日期，失败只降级），
         再 fetch_style_indices -> fetch_factor_series；fetch_fund_holdings 并行。
      B. 证据产物（score_funds 之后、promoted chain 之前）：build_quant_metrics / style_analysis /
         manager_ability / build_holdings_pit -> build_decision_shadow / build_long_horizon_judgments。
      脚本不存在（尚未安装）时静默跳过；OKRA_QUANT_DISABLE=1 时写 unavailable 占位并跳过执行。
    """
    timings: dict[str, float] = {}
    disabled = os.environ.get("OKRA_QUANT_DISABLE", "") == "1"
    if disabled:
        for kind in (
            "quant_metrics",
            "style_exposure",
            "manager_ability",
            "holdings_pit",
            "decision_shadow",
            "long_horizon_judgments",
        ):
            _write_quant_unavailable(agent_home, report_date, kind, None)
        print(">>> QUANT_DISABLED OKRA_QUANT_DISABLE=1 (wrote unavailable markers)", flush=True)
        return timings

    def run_optional(script_name: str, extra_args: list[str] | None = None, label: str | None = None) -> None:
        if not _quant_step_available(script_name):
            print(f">>> QUANT_SKIP {script_name} (not installed)", flush=True)
            return
        try:
            timings[script_name] = run_step(
                script_name,
                agent_home,
                report_date,
                False,
                extra_args=extra_args,
                step_label=label,
                record_step=record_step,
            )
        except Exception as exc:
            print(f">>> QUANT_DEGRADED {script_name}: {exc}", flush=True)

    # A. 数据取数（WP-B）：先增量补齐官方净值/基准历史，再 style_indices -> factor_series；holdings 独立并行。
    run_optional("fetch_fund_nav_history.py", extra_args=["--incremental"], label="quant_fetch_fund_nav_incremental")
    run_optional("fetch_benchmark_history.py", extra_args=["--incremental"], label="quant_fetch_benchmark_incremental")
    run_optional("fetch_style_indices.py", label="quant_fetch_style_indices")
    run_optional("fetch_factor_series.py", label="quant_fetch_factor_series")
    run_optional("fetch_fund_holdings.py", label="quant_fetch_fund_holdings")
    return timings


def run_quant_evidence(agent_home: Path, report_date: str, record_step=None) -> dict[str, float]:
    """B 段：quant 证据产物 + shadow（必须在 run_promoted_advice_chain 之前完成）。"""
    timings: dict[str, float] = {}
    disabled = os.environ.get("OKRA_QUANT_DISABLE", "") == "1"
    if disabled:
        return timings

    def run_optional(script_name: str, extra_args: list[str] | None = None, label: str | None = None) -> None:
        if not _quant_step_available(script_name):
            print(f">>> QUANT_SKIP {script_name} (not installed)", flush=True)
            return
        try:
            timings[script_name] = run_step(
                script_name,
                agent_home,
                report_date,
                False,
                extra_args=extra_args,
                step_label=label,
                record_step=record_step,
            )
        except Exception as exc:
            print(f">>> QUANT_DEGRADED {script_name}: {exc}", flush=True)

    run_optional("build_quant_metrics.py", label="quant_build_metrics")
    run_optional("style_analysis.py", label="quant_style_analysis")
    run_optional("manager_ability.py", label="quant_manager_ability")
    run_optional("build_holdings_pit.py", label="quant_holdings_pit")
    run_optional("build_decision_shadow.py", label="quant_decision_shadow")
    run_optional("build_long_horizon_judgments.py", label="quant_long_horizon_judgments")
    return timings


def run_nightly_quant(agent_home: Path, report_date: str, record_step=None) -> dict[str, float]:
    """夜间 quant 学习步骤（WP-D）：build_signal_stats / sync_signal_memory / build_ablation_report。"""
    timings: dict[str, float] = {}
    if os.environ.get("OKRA_QUANT_DISABLE", "") == "1":
        return timings
    if not load_review_config(agent_home).get("review", {}).get("enabled", True):
        return timings
    # Do not publish downstream statistics from an incomplete settlement pass.
    timings["decision_settlement.py"] = run_step("decision_settlement.py", agent_home, report_date, False,
                                                 step_label="settle_due_signals", record_step=record_step)
    for script_name, label in (
        ("build_signal_stats.py", "nightly_signal_stats"),
        ("sync_signal_memory.py", "nightly_sync_signal_memory"),
        ("build_ablation_report.py", "nightly_ablation_report"),
    ):
        if not _quant_step_available(script_name):
            print(f">>> QUANT_SKIP {script_name} (not installed)", flush=True)
            continue
        try:
            timings[script_name] = run_step(script_name, agent_home, report_date, False, step_label=label, record_step=record_step)
        except Exception as exc:
            print(f">>> QUANT_DEGRADED {script_name}: {exc}", flush=True)
    return timings


def run_intraday(
    agent_home: Path,
    report_date: str,
    demo: bool,
    llm_mock: bool,
    resume_existing: bool,
    record_step=None,
    rag_shadow: bool = False,
    rag_strict: bool = False,
) -> dict[str, float]:
    timings: dict[str, float] = {}
    timings.update(
        run_parallel_steps(
            [
                {"script_name": "fetch_fund_quotes.py", "agent_home": agent_home, "report_date": report_date, "demo": demo},
                {"script_name": "fetch_fund_news.py", "agent_home": agent_home, "report_date": report_date, "demo": demo},
                {"script_name": "fetch_fund_profiles.py", "agent_home": agent_home, "report_date": report_date, "demo": False},
            ],
            resume_existing=resume_existing,
            record_step=record_step,
        )
    )
    # quant 数据取数（可选、失败不阻断）。
    timings.update(run_quant_pipeline(agent_home, report_date, record_step=record_step))
    if not demo and not llm_mock and (agent_home / "db" / "decision_cohorts").is_dir():
        try:
            timings.update(run_nightly_quant(agent_home, report_date, record_step=record_step))
        except Exception as exc:
            print(f">>> QUANT_DEGRADED settlement: {exc}", flush=True)
    timings.update(
        run_parallel_steps(
            [
                {"script_name": "score_funds.py", "agent_home": agent_home, "report_date": report_date, "demo": False},
                {"script_name": "fetch_intraday_proxies.py", "agent_home": agent_home, "report_date": report_date, "demo": demo},
                {"script_name": "fetch_realtime_estimate.py", "agent_home": agent_home, "report_date": report_date, "demo": False},
            ],
            resume_existing=resume_existing,
            record_step=record_step,
        )
    )
    # quant 证据产物 + shadow：必须在 run_promoted_advice_chain 之前完成（契约 §7）。
    timings.update(run_quant_evidence(agent_home, report_date, record_step=record_step))
    timings["build_llm_context.py"] = maybe_run_step(
        "build_llm_context.py",
        agent_home,
        report_date,
        False,
        extra_args=["--mode", "intraday"],
        resume_existing=resume_existing,
        record_step=record_step,
    )
    timings["build_evidence_index.py"] = maybe_run_step(
        "build_evidence_index.py",
        agent_home,
        report_date,
        False,
        resume_existing=resume_existing,
        record_step=record_step,
    )
    timings["build_source_health_snapshot.py"] = maybe_run_step(
        "build_source_health_snapshot.py",
        agent_home,
        report_date,
        False,
        resume_existing=resume_existing,
        record_step=record_step,
    )
    timings["run_promoted_advice_chain.py"] = maybe_run_step(
        "run_promoted_advice_chain.py",
        agent_home,
        report_date,
        False,
        extra_args=["--llm-mock"] if llm_mock else None,
        resume_existing=resume_existing,
        record_step=record_step,
    )
    timings["build_recommendation_delta.py"] = maybe_run_step("build_recommendation_delta.py", agent_home, report_date, False, resume_existing=resume_existing, record_step=record_step)
    timings["build_evaluation_snapshot.py"] = maybe_run_step("build_evaluation_snapshot.py", agent_home, report_date, False, resume_existing=resume_existing, record_step=record_step)
    timings["build_daily_report.py"] = maybe_run_step("build_daily_report.py", agent_home, report_date, False, resume_existing=resume_existing, record_step=record_step)
    timings["build_portfolio_report.py"] = maybe_run_step("build_portfolio_report.py", agent_home, report_date, False, resume_existing=resume_existing, record_step=record_step)
    if _rag_shadow_enabled(agent_home, rag_shadow):
        timings.update(run_rag_shadow(agent_home, report_date, strict=rag_strict, record_step=record_step))
    timings["snapshot_run.py"] = run_step("snapshot_run.py", agent_home, report_date, False, record_step=record_step)
    return timings


def add_business_days(base_date: str, offset: int, *, agent_home: Path | None = None) -> str:
    if agent_home is not None:
        return add_trading_days(agent_home, base_date, offset)
    current = datetime.strptime(base_date, "%Y-%m-%d").date()
    remaining = int(offset)
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current.isoformat()


def due_review_jobs(agent_home: Path, review_date: str) -> list[dict]:
    review_config = load_review_config(agent_home)
    if not review_config.get("review", {}).get("enabled", True):
        return []

    configured = sorted({int(value) for value in review_config.get("review", {}).get("horizons", [])})
    horizons = [0] + [value for value in configured if value > 0]
    candidate_dates: set[str] = set()
    validated_dir = agent_home / "db" / "validated_advice"
    trade_dir = actual_trade_dir(agent_home)
    if validated_dir.exists():
        for path in sorted(validated_dir.glob("*.json")):
            base_date = path.stem
            if len(base_date) == 10:
                candidate_dates.add(base_date)
    if trade_dir.exists():
        for path in sorted(trade_dir.glob("*.json")):
            base_date = path.stem
            if len(base_date) == 10:
                candidate_dates.add(base_date)
    if not candidate_dates:
        return []

    jobs: list[dict] = []
    for base_date in sorted(candidate_dates):
        advice_path = validated_dir / f"{base_date}.json"
        has_advice = advice_path.exists()
        run = load_json_if_exists(_promoted_run_status_path(agent_home, base_date))
        advice = load_json_if_exists(advice_path) if has_advice else {}
        versioned = bool(run.get("run_id") or advice.get("analysis_run_id"))
        if versioned:
            has_advice = bool(verified_publication(base_date, run, advice))
        has_execution = (trade_dir / f"{base_date}.json").exists()
        for horizon in horizons:
            if base_date > review_date:
                continue
            try:
                due_date = add_business_days(base_date, horizon, agent_home=agent_home)
            except TradingCalendarUnavailableError:
                continue
            if due_date > review_date:
                continue
            advice_due = has_advice and due_date == review_date
            execution_due = has_execution and due_date == review_date
            if versioned and has_advice and horizon > 0:
                existing = load_json_if_exists(review_result_path(agent_home, base_date, horizon))
                advice_due = (existing.get("analysis_run_id") != run["run_id"]
                              or existing.get("settlement_status") != "settled")
            if not (advice_due or execution_due):
                continue
            jobs.append(
                {
                    "base_date": base_date,
                    "review_date": review_date,
                    "horizon": horizon,
                    "label": f"review_{base_date}_T{horizon}",
                    "has_advice": advice_due,
                    "has_execution": execution_due,
                }
            )
    jobs.sort(key=lambda item: (item["horizon"], item["base_date"]))
    return jobs


def run_nightly(agent_home: Path, report_date: str, demo: bool, resume_existing: bool = False, record_step=None) -> dict[str, float]:
    timings: dict[str, float] = {}
    timings.update(
        run_parallel_steps(
            [
                {"script_name": "fetch_fund_quotes.py", "agent_home": agent_home, "report_date": report_date, "demo": demo},
                {"script_name": "fetch_fund_news.py", "agent_home": agent_home, "report_date": report_date, "demo": demo},
                {"script_name": "fetch_fund_profiles.py", "agent_home": agent_home, "report_date": report_date},
            ],
            resume_existing=resume_existing,
            record_step=record_step,
        )
    )
    timings["revalue_portfolio_official_nav.py"] = run_step("revalue_portfolio_official_nav.py", agent_home, report_date, False, record_step=record_step)
    if not demo and os.environ.get("OKRA_QUANT_DISABLE") != "1":
        for name in ("fetch_fund_nav_history.py", "fetch_benchmark_history.py"):
            timings[name] = run_step(name, agent_home, report_date, False, extra_args=["--incremental"], record_step=record_step)
        timings.update(run_nightly_quant(agent_home, report_date, record_step=record_step))
    timings["run_learning_cycle.py"] = maybe_run_step(
        "run_learning_cycle.py",
        agent_home,
        report_date,
        False,
        resume_existing=resume_existing,
        record_step=record_step,
    )
    timings["build_evaluation_snapshot.py"] = maybe_run_step(
        "build_evaluation_snapshot.py",
        agent_home,
        report_date,
        False,
        resume_existing=resume_existing,
        record_step=record_step,
    )
    return timings


def print_timing_summary(mode: str, timings: dict[str, float]) -> None:
    total = sum(timings.values())
    print(f">>> SUMMARY {mode} total={total:.1f}s", flush=True)
    for name, seconds in sorted(timings.items(), key=lambda item: item[1], reverse=True):
        print(f">>> TIMING {name.replace('.py', '')} {seconds:.1f}s", flush=True)


def main() -> None:
    os.environ.setdefault("OKRA_ANALYSIS_RUN_ID", uuid.uuid4().hex)
    parser = argparse.ArgumentParser(description="Run the full daily fund pipeline.")
    parser.add_argument("--agent-home", help="Override FUND_AGENT_HOME.")
    parser.add_argument("--date", help="Report date in YYYY-MM-DD format.")
    parser.add_argument("--mode", default="intraday", choices=["intraday", "nightly"])
    parser.add_argument("--phase", choices=["intraday", "nightly", "realtime", "memory"], help="Compatibility phase alias.")
    parser.add_argument("--demo", action="store_true", help="Run the pipeline with deterministic mock data.")
    parser.add_argument("--llm-mock", action="store_true", help="Run the LLM stage in mock mode without calling the remote API.")
    parser.add_argument("--resume-existing", action="store_true", help="Resume from existing step outputs where safe.")
    parser.add_argument("--rag-shadow", action="store_true", help="Run optional RAG shadow ingest/eval without changing final advice.")
    parser.add_argument("--rag-strict", action="store_true", help="Fail the pipeline if RAG shadow ingest/eval fails.")
    args = parser.parse_args()

    agent_home = resolve_agent_home(args.agent_home)
    report_date = resolve_date(args.date)
    selected_mode = args.phase or args.mode
    if selected_mode in {"realtime", "memory"}:
        raise RuntimeError(f"Phase '{selected_mode}' is not handled by run_daily_pipeline.py. Use run_realtime_monitor.py or run_long_memory_analysis.py.")
    pipeline_started = time.perf_counter()
    manifest = new_run_manifest(agent_home, "daily_pipeline", selected_mode, report_date)
    manifest_lock = threading.Lock()

    def record_step(event: str, step_name: str, display_name: str, seconds: float = 0.0, status: str = "ok", error: str = "") -> None:
        with manifest_lock:
            if event == "start":
                begin_step(manifest, step_name, display_name)
            else:
                finish_step(
                    manifest,
                    step_name,
                    seconds,
                    status=status,
                    error=error or None,
                    extra={"display_name": display_name},
                )
            write_manifest(agent_home, manifest)

    write_manifest(agent_home, manifest)
    print(f">>> PIPELINE_START mode={selected_mode} date={report_date}", flush=True)

    try:
        preflight = perform_preflight(
            agent_home,
            selected_mode,
            probe_llm=bool(selected_mode == "intraday" and not args.demo and not args.llm_mock),
        )
        manifest["preflight_status"] = preflight["status"]
        manifest["preflight_output_path"] = preflight["output_path"]
        write_manifest(agent_home, manifest)
        if preflight["status"] == "failed":
            raise RuntimeError("Preflight failed. See db/preflight/latest.json for details.")
        if selected_mode == "intraday":
            timings = run_intraday(
                agent_home,
                report_date,
                args.demo,
                args.llm_mock,
                args.resume_existing,
                record_step=record_step,
                rag_shadow=bool(args.rag_shadow),
                rag_strict=bool(args.rag_strict),
            )
        else:
            timings = run_nightly(agent_home, report_date, args.demo, args.resume_existing, record_step=record_step)
        finalize_manifest(
            manifest,
            True,
            extra={
                "total_seconds": round(time.perf_counter() - pipeline_started, 3),
                "demo": bool(args.demo),
                "llm_mock": bool(args.llm_mock),
                "resume_existing": bool(args.resume_existing),
                "preflight_status": manifest.get("preflight_status", ""),
            },
        )
        write_manifest(agent_home, manifest)
    except Exception as exc:
        finalize_manifest(
            manifest,
            False,
            errors=[{"error": str(exc)}],
            extra={
                "total_seconds": round(time.perf_counter() - pipeline_started, 3),
                "demo": bool(args.demo),
                "llm_mock": bool(args.llm_mock),
                "resume_existing": bool(args.resume_existing),
                "preflight_status": manifest.get("preflight_status", ""),
            },
        )
        write_manifest(agent_home, manifest)
        raise

    print_timing_summary(selected_mode, timings)
    print(f">>> PIPELINE_DONE mode={selected_mode} total={(time.perf_counter() - pipeline_started):.1f}s", flush=True)


if __name__ == "__main__":
    main()
