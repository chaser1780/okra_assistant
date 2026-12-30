import { Scale, ShieldCheck } from "lucide-react";
import type {
  QuantAblationLayer,
  QuantAblationPayload,
  QuantLongHorizonTicket,
  QuantShadowFundEntry,
  QuantSignalGroup,
  QuantSignalStatsPayload
} from "../../lib/types";
import { asNumber, asNullableNumber, fractionPct as pctText, text } from "../../lib/format";
import { sizeTierLabel, valueLabel } from "../../lib/display";
import { Badge, Card, EmptyState, SectionTitle } from "../ui";
import {
  useQuantAblationQuery,
  useQuantLongHorizonQuery,
  useQuantShadowQuery,
  useQuantSignalStatsQuery
} from "../../lib/workbenchQuery";

const MIN_SAMPLES = 20;
const viewTone = (ok: boolean): "success" | "danger" => (ok ? "success" : "danger");

/** *_pct 字段已是百分数，风格权重和波动率使用 fractionPct。 */
function pctUnitText(value: unknown, digits = 2): string {
  const n = asNullableNumber(value);
  return n === null ? "—" : n.toFixed(digits) + "%";
}

function numText(value: unknown, digits = 2): string {
  return asNullableNumber(value)?.toFixed(digits) ?? "—";
}

function SideCell({ direction, tier, score, scoreLabel }: { direction?: string; tier?: string; score?: number; scoreLabel: string }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge tone="neutral">{text(direction, "—")}</Badge>
      <Badge tone="info">{sizeTierLabel(text(tier, "none"))}</Badge>
      <span className="metric-number text-xs text-slate-300">
        {scoreLabel} {typeof score === "number" && Number.isFinite(score) ? score.toFixed(0) : "—"}
      </span>
    </div>
  );
}

function ShadowFundRow({ fundCode, entry }: { fundCode: string; entry: QuantShadowFundEntry }) {
  // WP-C 定稿：available=false 或条目 status=unavailable → 该基金无 quant 数据，行置灰并提示沿用旧规则
  const quantUnavailable = entry.quant_v2?.available === false || entry.status === "unavailable";
  const comparable = !quantUnavailable && entry.comparable === true && typeof entry.agree === "boolean";
  const agree = entry.agree === true;
  const labels: Record<string, string> = {
    daily_scores: "评分推导", action_tickets: "初始票据", pending_validation: "待正式校验",
    validated_advice: "校验建议", scheduled_dca: "固定定投", outside_universe: "非战术持仓",
    quant_unavailable: "量化数据不足", zero_size: "无有效档位", missing_validated: "缺少正式建议",
    legacy_not_observed: "缺少独立旧规则结果",
  };
  const side = entry.official ?? entry.legacy;
  const reason = labels[entry.comparison_reason ?? ""] ?? "未核对同轮数据";
  return (
    <tr className={`border-b border-slate-800/60 last:border-b-0 ${quantUnavailable ? "opacity-50" : ""}`}>
      <td className="py-2 pr-3">
        <div className="font-mono text-xs text-slate-300">{fundCode}</div>
        <div className="text-xs text-slate-500">{text(entry.fund_name, "")}</div>
      </td>
      <td className="py-2 pr-3">
        <SideCell direction={side?.direction} tier={side?.size_tier} score={side?.score} scoreLabel="分" />
        <span className="text-xs text-slate-400">{labels[side?.source ?? ""] ?? "历史来源待核对"}</span>
      </td>
      <td className="py-2 pr-3">
        {quantUnavailable ? (
          <Badge tone="neutral">量化数据不可用 → 沿用旧规则</Badge>
        ) : (
          <SideCell direction={entry.quant_v2?.direction} tier={entry.quant_v2?.size_tier} score={entry.quant_v2?.quant_score} scoreLabel="分" />
        )}
      </td>
      <td className="py-2 pr-3">
        {!comparable ? <Badge tone="neutral">{reason}</Badge> : <Badge tone={viewTone(agree)}>{agree ? "一致" : "不一致"}</Badge>}
      </td>
    </tr>
  );
}

/** R4 组合权重对比：model.funds（current/HRP/BL/MV/隐含方向）。静态目标比例已于 2026-10-31 舍弃。 */
function R4AllocationTable({ allocation }: { allocation?: import("../../lib/types").QuantShadowR4Allocation }) {
  if (!allocation) return <p className="text-xs text-slate-500">暂无 R4 权重产物。</p>;
  const model = allocation.model;
  const modelFunds = model?.funds ?? {};
  const modelCodes = Object.keys(modelFunds);
  if (!modelCodes.length) {
    return <p className="text-xs text-slate-500">暂无基金权重（method={text(allocation.method, "—")}）。</p>;
  }
  const w = (v: unknown) => (v === null || v === undefined ? "—" : asNullableNumber(v) !== null ? pctText(v, 1) : "—");
  return (
    <div className="space-y-2">
      {modelCodes.length ? (
        <>
          <div className="flex flex-wrap gap-2 text-xs text-slate-500">
            <span>模型：{text(model?.method, allocation.method ?? "—")}</span>
            {asNullableNumber(model?.shrinkage) !== null ? <span>shrinkage {asNumber(model!.shrinkage).toFixed(3)}</span> : null}
            {asNullableNumber(model?.n_returns) !== null ? <span>n_returns {asNumber(model!.n_returns).toFixed(0)}</span> : null}
            {asNullableNumber(model?.band_pct) !== null ? <span>band {pctUnitText(model!.band_pct, 1)}</span> : null}
          </div>
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-slate-500">
                <th className="py-1.5 pr-3 text-left font-medium">基金</th>
                <th className="py-1.5 pr-3 text-right font-medium">当前权重</th>
                <th className="py-1.5 pr-3 text-right font-medium">HRP</th>
                <th className="py-1.5 pr-3 text-right font-medium">BL</th>
                <th className="py-1.5 pr-3 text-right font-medium">MV</th>
                <th className="py-1.5 pr-3 text-left font-medium">隐含方向</th>
              </tr>
            </thead>
            <tbody>
              {modelCodes.map((code) => {
                const f = modelFunds[code] ?? {};
                return (
                  <tr key={code} className="border-b border-slate-800/60 last:border-b-0">
                    <td className="py-1.5 pr-3 font-mono text-slate-300">{code}</td>
                    <td className="py-1.5 pr-3 text-right text-slate-400">{w(f.current_weight)}</td>
                    <td className="py-1.5 pr-3 text-right text-slate-400">{w(f.hrp_weight)}</td>
                    <td className="py-1.5 pr-3 text-right text-slate-400">{w(f.bl_weight)}</td>
                    <td className="py-1.5 pr-3 text-right text-slate-400">{w(f.mv_weight)}</td>
                    <td className="py-1.5 pr-3 text-slate-300">{text(f.implied_direction, "—")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className="text-[11px] text-slate-600">
            先验权重为当前模拟持仓归一化（2026-10-31 起不再使用固定配置目标）；BL/MV 仅作量化对照，不影响 legacy 正式建议。
          </p>
        </>
      ) : null}
    </div>
  );
}

function SignalGroupRow({ group, line }: { group: QuantSignalGroup; line: "明线" | "暗线" }) {
  const n = asNumber(group.n);
  const insufficient =
    group.status === "insufficient" ||
    group.insufficient === true ||
    !Number.isFinite(n) ||
    n < MIN_SAMPLES;
  const ece = group.ece;
  return (
    <tr className={`border-b border-slate-800/60 last:border-b-0 ${insufficient ? "opacity-40" : ""}`} title={text(group.note, "")}>
      <td className="py-2 pr-3 text-slate-300">{line}</td>
      <td className="py-2 pr-3">{text(group.rule_set, "—")}</td>
      <td className="py-2 pr-3">{text(group.direction, "—")}</td>
      <td className="py-2 pr-3">{text(group.confidence_tier, "—")}</td>
      <td className="py-2 pr-3">{sizeTierLabel(text(group.size_tier, "—"))}</td>
      <td className="py-2 pr-3">{text(group.category, "—")}</td>
      <td className="py-2 pr-3">{text(group.horizon, "—")}</td>
      <td className="py-2 pr-3 text-right">{numText(group.n, 0)} / {numText(group.n_dates, 0)}</td>
      <td className="py-2 pr-3 text-right">{pctText(group.hit_rate)}</td>
      <td className="py-2 pr-3 text-right">{pctUnitText(group.avg_excess_pct ?? group.avg_excess)}</td>
      <td className="py-2 pr-3 text-right">{numText(group.ir)}</td>
      <td className="py-2 pr-3 text-right">{numText(ece, 3)}</td>
      <td className="py-2 pr-3">{insufficient ? <Badge tone="neutral">样本不足</Badge> : null}</td>
    </tr>
  );
}

function bestHorizonIc(metrics: QuantAblationLayer["metrics"]): number | null {
  const icMap = metrics?.ic;
  if (!icMap) return null;
  // 优先 T+5 专项判定口径
  const ordered = [icMap["T+5"], icMap["T+1"], ...Object.values(icMap)];
  for (const entry of ordered) {
    const ic = asNullableNumber(entry?.ic);
    if (ic !== null) return ic;
  }
  return null;
}

function AblationRow({ layerId, layer }: { layerId: string; layer: QuantAblationLayer }) {
  const m = layer.metrics;
  const status = text(m?.status, layer.reconstruction?.available === false ? "unavailable" : "ok");
  const unavailable = status === "unavailable" || layer.reconstruction?.available === false;
  const ic = bestHorizonIc(m);
  return (
    <tr className={`border-b border-slate-800/60 last:border-b-0 ${unavailable ? "opacity-40" : ""}`}>
      <td className="py-2 pr-3 font-mono text-slate-300">{layerId}</td>
      <td className="py-2 pr-3 max-w-[260px]"><span className="text-xs text-slate-400">{text(layer.description, "—")}</span></td>
      <td className="py-2 pr-3 text-right">{numText(m?.n, 0)}</td>
      <td className="py-2 pr-3 text-right">{pctText(m?.hit_rate)}</td>
      <td className="py-2 pr-3 text-right">{Number.isFinite(ic) ? (ic as number).toFixed(3) : "—"}</td>
      <td className="py-2 pr-3 text-right">{pctUnitText(m?.avg_excess_vs_benchmark_pct)}</td>
      <td className="py-2 pr-3 text-right">{numText(m?.brier)}</td>
      <td className="py-2 pr-3 text-right">{numText(m?.ece, 3)}</td>
      <td className="py-2 pr-3">
        <Badge tone={unavailable ? "neutral" : "success"}>{unavailable ? "不可用(前向积累)" : valueLabel(status)}</Badge>
      </td>
    </tr>
  );
}

function LongHorizonTicketRow({ fundCode, ticket }: { fundCode: string; ticket: QuantLongHorizonTicket }) {
  const verdict = text(ticket.verdict, ticket.long_view || "hold");
  const verdictMeta: Record<string, { label: string; tone: "success" | "danger" | "neutral" | "warning" }> = {
    accumulate: { label: "accumulate 加仓", tone: "success" },
    reduce: { label: "reduce 减仓", tone: "danger" },
    avoid: { label: "avoid 回避", tone: "warning" },
    hold: { label: "hold 持有", tone: "neutral" },
    positive: { label: "长期偏多", tone: "success" },
    negative: { label: "长期偏空", tone: "danger" }
  };
  const meta = verdictMeta[verdict] ?? { label: verdict, tone: "neutral" as const };
  const notes = ticket.notes ?? ticket.evidence ?? [];
  return (
    <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-slate-300">{fundCode}</span>
        <span className="text-sm font-semibold text-slate-100">{text(ticket.fund_name, "")}</span>
        <Badge tone={meta.tone}>{meta.label}</Badge>
        {asNullableNumber(ticket.quant_score) !== null ? <Badge tone="info">quant_score {asNumber(ticket.quant_score).toFixed(0)}</Badge> : null}
        <Badge tone="neutral">置信 {text(ticket.confidence, "—")} · 不确定度 {text(ticket.uncertainty, "—")}</Badge>
      </div>
      {Array.isArray(notes) && notes.length ? (
        <ul className="mt-2 space-y-1 text-xs leading-5 text-slate-500">
          {notes.slice(0, 4).map((item, idx) => <li key={idx}>· {String(item)}</li>)}
        </ul>
      ) : null}
    </div>
  );
}

export function QuantComparePanel({ selectedDate }: { selectedDate: string }) {
  const shadow = useQuantShadowQuery(selectedDate || undefined);
  const signalStats = useQuantSignalStatsQuery(selectedDate || undefined);
  const ablation = useQuantAblationQuery(selectedDate || undefined);
  const longHorizon = useQuantLongHorizonQuery(selectedDate || undefined);

  const shadowData = shadow.data;
  // WP-C 定稿：顶层 status=degraded（如 quant_metrics 缺失）时仍渲染表格并出横幅，而不是整体空态
  const shadowUsable = Boolean(shadowData && (shadowData.status === "ok" || shadowData.status === "degraded"));
  const shadowDegraded = Boolean(shadowData && shadowData.status === "degraded");
  // WP-C 真实形状：funds 为按 code 键的对象；兼容早期数组
  const shadowFundEntries: Array<{ code: string; entry: QuantShadowFundEntry }> = [];
  if (shadowUsable && shadowData?.funds) {
    if (Array.isArray(shadowData.funds)) {
      for (const entry of shadowData.funds) shadowFundEntries.push({ code: text(entry.fund_code, ""), entry });
    } else {
      for (const [code, entry] of Object.entries(shadowData.funds)) shadowFundEntries.push({ code, entry });
    }
  }

  const statsData = signalStats.data;
  const statsReady = statsData && statsData.status === "ok";
  const brightGroups: Array<{ group: QuantSignalGroup; line: "明线" | "暗线" }> = [];
  if (statsReady) {
    const bright = statsData.bright_line?.groups ?? [];
    const dark = statsData.dark_line?.groups ?? [];
    for (const group of bright) brightGroups.push({ group, line: "明线" });
    for (const group of dark) brightGroups.push({ group, line: "暗线" });
    // 兼容早期扁平形状
    if (!statsData.bright_line && !statsData.dark_line) {
      const ruleSets = statsData.rule_sets;
      if (ruleSets) {
        for (const [, value] of Object.entries(ruleSets)) {
          for (const group of value?.groups ?? []) brightGroups.push({ group, line: "明线" });
        }
      } else {
        for (const group of statsData.groups ?? []) brightGroups.push({ group, line: "明线" });
      }
    }
  }
  const ruleSetSummary = statsData?.bright_line?.by_rule_set ?? {};

  const ablationData = ablation.data as QuantAblationPayload | undefined;
  const ablationReady = Boolean(ablationData && ablationData.status === "ok");
  const layersMap = ablationData?.layers ?? {};
  const layerIds = Object.keys(layersMap).sort();
  const verdictText = ablationData?.t5_verdict?.verdict;

  const longData = longHorizon.data;
  const longReady = longData && longData.status === "ok";
  // WP-C 真实形状：judgments 为按 code 键的对象；兼容早期数组
  const tickets: Array<{ code: string; ticket: QuantLongHorizonTicket }> = [];
  if (longReady) {
    const judgments = longData.judgments;
    if (judgments) {
      for (const [code, ticket] of Object.entries(judgments)) tickets.push({ code, ticket });
    } else {
      for (const ticket of longData.tickets ?? longData.items ?? []) {
        tickets.push({ code: text(ticket.fund_code, ""), ticket });
      }
    }
  }

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <SectionTitle title="量化对照 / 新旧规则并排" meta={`R1/R4/R5/R6/R7/R8 · 产物日期 ${shadowData?.report_date ?? "暂无"}`} />
        {shadowUsable ? (
          <div className="space-y-4">
            {shadowDegraded ? (
              <div className="rounded-md border border-amber-500/30 bg-amber-950/20 px-3 py-2 text-xs leading-5 text-amber-100">
                <span className="font-bold">产物 degraded：</span>量化指标上游缺失或部分基金量化数据不可用，以下对照仅供参考，沿用旧规则决策。
              </div>
            ) : null}
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <Badge tone="neutral">当前生效模式 {text(shadowData?.active_mode, "legacy")}</Badge>
              <span className="flex items-center gap-1"><ShieldCheck className="h-3 w-3 text-cyan-300" />同轮可比 {shadowFundEntries.filter(({ entry }) => entry.comparable === true).length} / {shadowFundEntries.length} · 只比较方向，排除定投与历史推导值</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[640px] text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-slate-500">
                    <th className="py-1.5 pr-3 text-left font-medium">基金</th>
                    <th className="py-1.5 pr-3 text-left font-medium">正式建议 / 历史来源</th>
                    <th className="py-1.5 pr-3 text-left font-medium">新规则 quant_v2</th>
                    <th className="py-1.5 pr-3 text-left font-medium">一致性</th>
                  </tr>
                </thead>
                <tbody>
                  {shadowFundEntries.map(({ code, entry }) => <ShadowFundRow key={code} fundCode={code} entry={entry} />)}
                </tbody>
              </table>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <div className="mb-2 flex items-center gap-1.5 text-xs font-bold text-slate-400"><Scale className="h-3 w-3" />R4 组合权重对比</div>
                <R4AllocationTable allocation={shadowData?.portfolio?.r4_allocation} />
              </div>
              <div>
                <div className="mb-2 text-xs font-bold text-slate-400">R8 波动率目标缩放</div>
                <div className="rounded-md border border-slate-800 bg-slate-950/60 p-3 text-xs leading-6 text-slate-400">
                  <div>实现波动率：{pctText(shadowData?.portfolio?.r8_vol_target?.realized_vol, 2)}</div>
                  <div>目标波动率：{pctText(shadowData?.portfolio?.r8_vol_target?.target_vol, 2)}</div>
                  <div>缩放系数：{numText(shadowData?.portfolio?.r8_vol_target?.scale)}</div>
                  {asNullableNumber(shadowData?.portfolio?.r8_vol_target?.n_used) !== null ? (
                    <div>样本：n={asNumber(shadowData!.portfolio!.r8_vol_target!.n_used).toFixed(0)}</div>
                  ) : null}
                  {text(shadowData?.portfolio?.r8_vol_target?.weights_basis, "") ? (
                    <div>权重基准：{text(shadowData?.portfolio?.r8_vol_target?.weights_basis, "")}</div>
                  ) : null}
                  <div>状态：{text(shadowData?.portfolio?.r8_vol_target?.status, "—")} {text(shadowData?.portfolio?.r8_vol_target?.note, "")}</div>
                </div>
              </div>
            </div>
          </div>
        ) : (
          <EmptyState title="暂无量化对照产物" body={shadowData?.status === "missing" ? "当日没有 decision_shadow 产物，运行量化构建后这里会并排展示新旧规则。" : `产物状态：${shadowData?.status ?? "加载中"}`} />
        )}
      </Card>

      <Card className="p-4">
        <SectionTitle title="R2 命中率与校准" meta={`明线 T+1 / T+5 / T+20 · 暗线季度单列 · n<${MIN_SAMPLES} 置灰`} />
        <p className="mb-2 text-xs leading-5 text-slate-400">只统计已结算的方向信号。减仓按相反方向计分，持有不计命中。结果未扣交易费用，不能作为组合收益。</p>
        {statsReady ? (
          <div className="space-y-3">
            {Object.keys(ruleSetSummary).length ? (
              <div className="flex flex-wrap gap-2 text-xs text-slate-500">
                {Object.entries(ruleSetSummary).map(([ruleSet, summary]) => (
                  <span key={ruleSet} className="rounded-md border border-slate-800 bg-slate-950/60 px-2 py-1">
                    {ruleSet}：已评分 {numText(summary?.n_scored_signals ?? summary?.n_directional, 0)} 条 · {numText(summary?.n_dates, 0)} 个决策日
                  </span>
                ))}
              </div>
            ) : null}
            {brightGroups.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[900px] text-xs">
                  <thead>
                    <tr className="border-b border-slate-800 text-slate-500">
                      <th className="py-1.5 pr-3 text-left font-medium">分区</th>
                      <th className="py-1.5 pr-3 text-left font-medium">规则集</th>
                      <th className="py-1.5 pr-3 text-left font-medium">方向</th>
                      <th className="py-1.5 pr-3 text-left font-medium">置信</th>
                      <th className="py-1.5 pr-3 text-left font-medium">档位</th>
                      <th className="py-1.5 pr-3 text-left font-medium">类别</th>
                      <th className="py-1.5 pr-3 text-left font-medium">horizon</th>
                      <th className="py-1.5 pr-3 text-right font-medium">样本 / 天</th>
                      <th className="py-1.5 pr-3 text-right font-medium">命中率</th>
                      <th className="py-1.5 pr-3 text-right font-medium">方向超额（%）</th>
                      <th className="py-1.5 pr-3 text-right font-medium">IR</th>
                      <th className="py-1.5 pr-3 text-right font-medium">ECE</th>
                      <th className="py-1.5 pr-3" />
                    </tr>
                  </thead>
                  <tbody>
                    {brightGroups.map((row, idx) => <SignalGroupRow key={`${row.line}-${idx}`} group={row.group} line={row.line} />)}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="text-xs leading-6 text-slate-500">{text(statsData?.dark_line?.note, statsData?.bright_line?.note) || "当前没有任何分组样本。"}</p>
            )}
          </div>
        ) : (
          <EmptyState title="暂无信号统计产物" body={statsData?.status === "missing" ? "夜间 build_signal_stats 运行后展示分组命中率与校准分箱。" : `产物状态：${statsData?.status ?? "加载中"}`} />
        )}
      </Card>

      <Card className="p-4">
        <SectionTitle title="§5 消融实验 (L0–L4)" meta="各层命中率 / T+5 IC / 超额 / Brier·ECE 配对判定" />
        {ablationReady && layerIds.length ? (
          <div className="space-y-3">
            {verdictText ? (
              <div className="rounded-md border border-cyan-500/30 bg-cyan-950/20 px-3 py-2 text-xs leading-5 text-cyan-100">
                <span className="font-bold">T+5 判定结论：</span>{verdictText}
              </div>
            ) : null}
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-slate-500">
                    <th className="py-1.5 pr-3 text-left font-medium">层</th>
                    <th className="py-1.5 pr-3 text-left font-medium">说明</th>
                    <th className="py-1.5 pr-3 text-right font-medium">n</th>
                    <th className="py-1.5 pr-3 text-right font-medium">命中率</th>
                    <th className="py-1.5 pr-3 text-right font-medium">IC(T+5)</th>
                    <th className="py-1.5 pr-3 text-right font-medium">超额%</th>
                    <th className="py-1.5 pr-3 text-right font-medium">Brier</th>
                    <th className="py-1.5 pr-3 text-right font-medium">ECE</th>
                    <th className="py-1.5 pr-3 text-left font-medium">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {layerIds.map((layerId) => <AblationRow key={layerId} layerId={layerId} layer={layersMap[layerId]} />)}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <EmptyState title="暂无消融报告" body={ablationData?.status === "missing" ? "夜间 build_ablation_report 运行后展示 L0–L4 判定结论。" : `产物状态：${ablationData?.status ?? "加载中"}`} />
        )}
      </Card>

      <Card className="p-4">
        <SectionTitle title="§6 暗线长期判断" meta={`与明线分区展示 · horizon=${text(longData?.horizon, "quarter")}`} />
        {longReady && tickets.length ? (
          <div className="space-y-2">
            {tickets.map(({ code, ticket }) => <LongHorizonTicketRow key={code} fundCode={code} ticket={ticket} />)}
          </div>
        ) : (
          <EmptyState title="暂无暗线长期判断" body={longData?.status === "missing" ? "build_long_horizon_judgments 运行后展示季度级长期观点。" : `产物状态：${longData?.status ?? "加载中"}`} />
        )}
      </Card>
    </div>
  );
}
