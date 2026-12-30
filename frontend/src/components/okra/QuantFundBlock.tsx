import { AlertTriangle } from "lucide-react";
import type { QuantFundReportBlock } from "../../lib/types";
import { asNumber, fractionPct, signedPct, text } from "../../lib/format";
import { Badge, Card, SectionTitle } from "../ui";
import { useQuantFundQuery } from "../../lib/workbenchQuery";

function kv(data: Record<string, unknown>, keys: string[], format: (v: unknown) => string): Array<[string, string]> {
  return keys
    .filter((key) => data[key] !== undefined && data[key] !== null && data[key] !== "")
    .map((key) => [key, format(data[key])] as [string, string]);
}

function MetricCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-3 rounded-md border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs">
      <span className="text-slate-500">{label}</span>
      <span className="metric-number font-semibold text-slate-200">{value}</span>
    </div>
  );
}

function MissingLine({ block, label }: { block: QuantFundReportBlock | undefined; label: string }) {
  const reason = block?.reason;
  return (
    <p className="text-xs leading-6 text-slate-500">
      {label}：{text(reason, block?.status === "degraded" ? "产物 degraded，该基金暂无数据" : "产物缺失或未生成")}
    </p>
  );
}

function RiskProfileBlock({ block }: { block: QuantFundReportBlock | undefined }) {
  if (!block || block.status !== "ok" || !block.data) {
    return <MissingLine block={block} label="R1" />;
  }
  const data = block.data;
  const basis = data.return_basis as Record<string, unknown> | undefined;
  const benchmark = data.benchmark_type === "etf" ? "ETF 代理基准" : "对照基准";
  const overall = (data.risk_profile as Record<string, unknown> | undefined)?.overall as Record<string, unknown> | undefined;
  const items: Array<[string, string]> = [
    ...kv(data, ["quant_score"], (v) => asNumber(v).toFixed(1)),
    ...(overall ? kv(overall, ["annualized_return", "annualized_vol", "max_drawdown"], (v) => signedPct(asNumber(v) * 100)) : []),
    ...(overall ? kv(overall, ["sharpe"], (v) => asNumber(v).toFixed(1)) : [])
  ];
  return (
    <div className="space-y-2">
      <div className="grid gap-2 sm:grid-cols-2">
        {items.map(([k, v]) => <MetricCell key={k} label={k} value={v} />)}
      </div>
      <p className="text-xs text-slate-500">
        {benchmark} {text(data.benchmark_key, "—")} · 净值样本 n={asNumber(data.n_nav).toFixed(0)}
        {basis?.method === "cash_reinvested_v1" && (
          asNumber(basis.unadjusted_periods) || asNumber(basis.invalid_rows)
            ? " · 部分区间缺少完整分红或净值数据" : " · 按分红再投资估算"
        )}
        {data.score_window ? " · 评分窗口 " + String(data.score_window) + " 个交易日" : ""}
        {data.peer_percentile == null ? " · 同类分位暂缺" : ""}
      </p>
    </div>
  );
}

function StyleBlock({ block }: { block: QuantFundReportBlock | undefined }) {
  if (!block || block.status !== "ok" || !block.data) {
    return <MissingLine block={block} label="R5" />;
  }
  const data = block.data;
  if (typeof data.r2 === "number" && data.r2 <= 0) {
    return <p className="text-xs text-amber-300">风格模型拟合不足（R² ≤ 0），暂不展示风格权重。</p>;
  }
  const weights = (data.weights ?? data.exposures ?? {}) as Record<string, number>;
  const entries = Object.entries(weights).sort((a, b) => asNumber(b[1]) - asNumber(a[1]));
  return (
    <div className="space-y-2">
      {entries.length ? (
        entries.map(([name, value]) => (
          <div key={name} className="flex items-center gap-3 text-xs">
            <span className="w-24 truncate text-slate-500">{name}</span>
            <div className="h-2 flex-1 overflow-hidden rounded-sm bg-slate-800">
              <div className="h-full bg-cyan-500/70" style={{ width: `${Math.min(100, Math.max(0, asNumber(value) * 100))}%` }} />
            </div>
            <span className="metric-number w-12 text-right text-slate-300">{fractionPct(value, 2)}</span>
          </div>
        ))
      ) : (
        <p className="text-xs text-slate-500">无可展示的风格权重。</p>
      )}
    </div>
  );
}

function AbilityBlock({ block }: { block: QuantFundReportBlock | undefined }) {
  if (!block || block.status !== "ok" || !block.data) {
    return <MissingLine block={block} label="R6" />;
  }
  const data = block.data;
  const confidence = text(data.confidence, "");
  const low = confidence === "low";
  const unavailable = confidence === "unavailable" || confidence === "";
  const items = kv(data, ["alpha_annual", "alpha_t", "n_observations"], (v) => String(v));
  return (
    <div className="space-y-2">
      {items.length ? (
        <div className="grid gap-2 sm:grid-cols-2">
          {items.map(([k, v]) => <MetricCell key={k} label={k} value={v} />)}
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={low ? "warning" : unavailable ? "neutral" : "success"}>置信度 {confidence || "未知"}</Badge>
        <p className="text-xs text-slate-400">{data.attribution_scope === "manager_tenure" ? "按经理任职期截取" : "基金历史窗口，不能单独归因于现任经理"} · 置信度描述估计可靠性，不代表收益方向。</p>
      {low ? (
          <span className="flex items-center gap-1 text-xs text-amber-300">
            <AlertTriangle className="h-3 w-3" />
            低置信，超额收益证据不足
          </span>
        ) : null}
        {unavailable ? (
          <span className="text-xs text-slate-500">R6 因子数据缺失，经理能力暂不可估</span>
        ) : null}
      </div>
    </div>
  );
}

function HoldingsBlock({ block }: { block: QuantFundReportBlock | undefined }) {
  if (!block || block.status !== "ok" || !block.data) {
    return <MissingLine block={block} label="R7" />;
  }
  const data = block.data;
  return (
    <div className="space-y-2 text-xs">
      <div className="flex flex-wrap gap-2">
        <Badge tone="info">报告期 {text(data.report_period, "—")}</Badge>
        <Badge tone="neutral">{data.disclose_date_source === "statutory_estimate" ? "估算披露日" : "披露日"} {text(data.report_disclose_date ?? data.disclose_date, "—")}</Badge>
        {data.disclose_date_source === "statutory_estimate" && <Badge tone="warning">非实际公告时间</Badge>}
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        {kv(data, ["top10_weight", "concentration_hhi", "industry_count", "stock_count"], (v) => String(v)).map(([k, v]) => (
          <MetricCell key={k} label={k} value={v} />
        ))}
      </div>
    </div>
  );
}

/**
 * FundDetail 页的量化画像块（R1 风险 / R5 风格 / R6 经理能力 / R7 持仓穿透）。
 * 整块产物缺失时不渲染，避免在旧数据环境下制造噪音。
 */
export function QuantFundBlock({ fundCode, selectedDate }: { fundCode: string; selectedDate: string }) {
  const query = useQuantFundQuery(fundCode, selectedDate || undefined, { retry: false, enabled: Boolean(fundCode) });
  if (query.isError) return null;
  const data = query.data;
  if (!data || data.status !== "ok" || !data.reports) return null;
  const reports = data.reports;

  return (
    <Card className="p-4">
      <SectionTitle title="量化画像 / QUANT PROFILE" meta={`R1 风险 · R5 风格 · R6 经理能力 · R7 持仓穿透 · 产物日期 ${reports.risk_profile?.report_date ?? "暂无"}`} />
      <div className="grid gap-4 lg:grid-cols-2">
        <div>
          <div className="mb-2 text-xs font-bold text-slate-400">R1 风险画像</div>
          <RiskProfileBlock block={reports.risk_profile} />
        </div>
        <div>
          <div className="mb-2 text-xs font-bold text-slate-400">R5 风格暴露 (RBSA)</div>
          <StyleBlock block={reports.style_exposure} />
        </div>
        <div>
          <div className="mb-2 text-xs font-bold text-slate-400">R6 经理能力</div>
          <AbilityBlock block={reports.manager_ability} />
        </div>
        <div>
          <div className="mb-2 text-xs font-bold text-slate-400">R7 持仓穿透（按披露日截断）</div>
          <HoldingsBlock block={reports.holdings_pit} />
        </div>
      </div>
    </Card>
  );
}
