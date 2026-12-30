import { AlertTriangle, FlaskConical } from "lucide-react";
import { useQuantShadowQuery, useQuantStatusQuery } from "../../lib/workbenchQuery";
import { Badge } from "../ui";

/**
 * Today 页角标：展示当前 decision_rules.mode（legacy/quant_v2）。
 * 旧后端没有 /api/quant/* 路由时静默不渲染任何内容，不影响今日页。
 * mode=quant_v2 但 shadow 产物不可用时显示回退提示。
 * WP-C 定稿：validated_advice 携带 decision_rule_fallback，取值为
 * "legacy_fallback"（整体回退旧规则）或 "<code>:quant_unavailable"（单基金量化不可用），
 * 两类都要在 Today 页给出提示。
 */
export function DecisionRuleModeBadge({
  selectedDate,
  fallback
}: {
  selectedDate: string;
  /** /api/today 中 validated_advice 的 decision_rule_fallback（可选） */
  fallback?: string;
}) {
  const statusQuery = useQuantStatusQuery({ enabled: true, retry: false });
  const shadowQuery = useQuantShadowQuery(selectedDate || undefined, { enabled: Boolean(selectedDate), retry: false });

  if (statusQuery.isError) return null;
  const mode = statusQuery.data?.decision_rules?.mode || "legacy";
  const isV2 = mode === "quant_v2";

  const shadowStatus = shadowQuery.data?.status;
  const shadowMissing = Boolean(shadowQuery.data) && shadowStatus !== "ok";

  let fallbackText: string | null = null;
  if (isV2 && fallback) {
    if (fallback === "legacy_fallback") {
      fallbackText = "quant_v2 不可用，已整体回退旧规则";
    } else if (fallback.includes(":quant_unavailable")) {
      const code = fallback.split(":")[0];
      fallbackText = `${code} 量化数据不可用，该基金沿用旧规则`;
    }
  } else if (isV2 && shadowMissing) {
    fallbackText = "quant_v2 产物不可用，已回退旧规则";
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <Badge tone={isV2 ? "accent" : "neutral"} className="gap-1">
        <FlaskConical className="h-3 w-3" />
        决策规则：{isV2 ? "量化 v2" : "旧版"}
      </Badge>
      {fallbackText ? (
        <span className="flex items-center gap-1 rounded-sm border border-amber-500/40 bg-amber-950/35 px-2 py-1 text-xs font-semibold text-amber-200">
          <AlertTriangle className="h-3 w-3" />
          {fallbackText}
        </span>
      ) : null}
    </div>
  );
}
