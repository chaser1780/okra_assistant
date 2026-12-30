# OKRA Documentation Index

This index describes the current React + Tauri workbench and canonical
today-analysis code path. Older Qt/PySide PRDs, handoff notes, completed
improvement lists, obsolete screenshot baselines, and superseded RAG task-split
notes were removed from the working documentation set; use git history if those
past artifacts are needed.

## Current Entrypoints

- [0.2.2 可信研究与风控实施方案](0.2.2-可信研究与风控实施方案.md) covers the release baseline, change sequence, tests, rollback and research limits.

- `README.md`: project overview, canonical product loops, active CLI/API/UI entrypoints.
- `project.toml`: project metadata and current desktop/API/today-analysis/long-memory entrypoints.
- `docs/modern_workbench.md`: current React + Tauri workbench, local API surface, runtime behavior.
- `docs/cloud_migration_plan.md`: two-phase cloud migration plan, Tauri local/remote mode, Oracle VM + Cloudflare Access/Tunnel, and R2/D1 evolution checklist.
- `config/retention.toml`: retention policy for rebuildable runtime artifacts.
- `scripts/cleanup_retention.py`: dry-run-first cleanup planner; use explicit apply commands only after reviewing the generated plan.
- `docs/refactor_runs/2026-05-agent-memory-refactor/hard_constraints_inventory.md`: live input to `scripts/build_hard_constraint_catalog.py`; the completed 2026-05 agent-memory refactor planning/execution records were pruned and remain in git history.

## Current Design Docs

- `docs/okra_unified_rag_architecture.md`: unified vector RAG architecture for Copilot Q&A and future today-analysis retrieval.
- `docs/基金分析升级优化方案.md`: finance-core upgrade design (R1–R10, LLM-vs-quant ablation, light/dark line split), with implementation-status writeback per recommendation, and §7 go-live/switch instructions.
- `docs/cloud_migration_plan.md`: current cloud-backend upgrade guide and TODO list.
- `docs/rag_evaluation.md`: offline RAG evaluation set contract consumed by `scripts/rag_eval.py`.

## Quantitative Upgrade Entrypoints (WP-A through WP-E)

- Switch: `config/simulation.toml` `[decision_rules].mode` (`legacy` default; `quant_v2` to enable; `OKRA_QUANT_DISABLE=1` to force legacy).
- New CLIs: `build_quant_metrics.py`, `style_analysis.py`, `manager_ability.py`, `build_holdings_pit.py`, `build_decision_shadow.py`, `build_long_horizon_judgments.py`, `build_signal_stats.py`, `sync_signal_memory.py`, `build_ablation_report.py`.
- New artifacts: `db/quant_metrics/`, `db/style_exposure/`, `db/manager_ability/`, `db/holdings_pit/`, `db/decision_shadow/`, `db/long_horizon_judgments/`, `db/factor_series/`, `db/style_index_history/`, `db/signal_memory/signal_outcomes.sqlite`.
- Config: `config/quant.toml`; nightly quant segment appended to `scripts/run_daily_pipeline.py`; frontend ShadowReviewPage / FundDetail quant block / Today mode badge; backend routes under `/api/quant/*`.
- 2026-10-31: static allocation targets (`[allocation.targets]`) and the rebalance band were retired per user decision; bucket labels and concentration risk limits are retained; the daily quant segment incrementally refreshes `db/fund_nav_history/` and `db/benchmark_history/` (manual: `sync_history_store.py --incremental`); mode stays `legacy` for a 2–3 month shadow observation — re-evaluation criteria are in plan doc §7.2.

## Data Retention

Permanent state must be preserved:

- `db/long_memory/`
- `db/execution_sync/`
- `db/portfolio_state/`
- `db/validated_advice/`
- `db/decision_ledger/`
- `db/decision_latest/`
- `db/decisions/`

Rebuildable or archivable material is managed by retention rules:

- `raw/news/`
- `db/news_query_plans/`
- `db/llm_context/`
- `db/evidence_index/`
- `db/daily_workspace/`
- expired `logs/`, `cache/`, and `temp/`

Preview cleanup first:

```powershell
python -B -X utf8 scripts\cleanup_retention.py --dry-run --assert-protected --report
```

## References

- `references/scoring_rules.md`
- `references/source_priority.md`

## Recommended Reading Order

1. `README.md`
2. `docs/modern_workbench.md`
3. `docs/cloud_migration_plan.md`
4. `docs/okra_unified_rag_architecture.md`
5. `docs/refactor_runs/2026-05-agent-memory-refactor/hard_constraints_inventory.md` (live hard-constraint inventory input)
