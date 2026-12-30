import { copilotResponseSchema, fundLookupResponseSchema, screenshotPreviewSchema } from "./schemas";
import type {
  ApiEnvelope,
  CopilotRequest,
  CopilotResponse,
  FundDetailPayload,
  FundLookupResponse,
  MemoryAction,
  QuantAblationPayload,
  QuantFundDetailPayload,
  QuantLongHorizonPayload,
  QuantShadowPayload,
  QuantSignalStatsPayload,
  QuantStatusPayload,
  ScreenshotPreview,
  Snapshot,
  StrategySimulationOverview
} from "./types";
import { getDesktopRuntimeConfig } from "./desktopRuntime";

// Keep this module as the low-level HTTP boundary plus command-style mutations.
// Page queries should prefer workbenchApi/workbenchQuery so payload validation stays centralized.
type ErrorEnvelope = {
  error_code?: string;
  error_message?: string;
  error?: {
    error_code?: string;
    error_message?: string;
    details?: Record<string, unknown>;
  } | null;
  details?: Record<string, unknown>;
};

export class ApiError extends Error {
  status: number;
  details?: Record<string, unknown>;
  code?: string;

  constructor(status: number, message: string, details?: Record<string, unknown>, code?: string) {
    super(message);
    this.status = status;
    this.details = details;
    this.code = code;
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const runtime = await getDesktopRuntimeConfig();
  if (!runtime.configured || !runtime.apiBase) {
    throw new ApiError(0, "Remote API base is not configured. Set OKRA_REMOTE_API_BASE or VITE_OKRA_API_BASE.", {
      mode: runtime.mode,
    }, "api_base_not_configured");
  }
  let response: Response;
  try {
    response = await fetch(`${runtime.apiBase}${path}`, {
      ...init,
      credentials: init?.credentials ?? "include",
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers ?? {})
      }
    });
  } catch (error) {
    throw new ApiError(
      0,
      `${runtime.mode === "remote" ? "Remote" : "Local"} API is unavailable: ${runtime.diagnosticApiBase}`,
      { mode: runtime.mode, apiBase: runtime.diagnosticApiBase, cause: error instanceof Error ? error.message : String(error) },
      "api_unreachable"
    );
  }
  if (!response.ok) {
    const text = await response.text();
    try {
      const parsed = JSON.parse(text || "{}") as ErrorEnvelope;
      const nestedError = parsed.error ?? undefined;
      throw new ApiError(
        response.status,
        nestedError?.error_message || parsed.error_message || nestedError?.error_code || parsed.error_code || `request failed: ${response.status}`,
        nestedError?.details || parsed.details,
        nestedError?.error_code || parsed.error_code
      );
    } catch (error) {
      if (error instanceof ApiError) throw error;
      throw new ApiError(response.status, text || `request failed: ${response.status}`);
    }
  }
  const payload = (await response.json()) as T | ApiEnvelope<T>;
  if (isApiEnvelope(payload)) {
    if (!payload.ok) {
      const error = payload.error;
      throw new ApiError(
        response.status,
        error?.error_message || error?.error_code || `request failed: ${response.status}`,
        error?.details,
        error?.error_code
      );
    }
    return payload.data as T;
  }
  return payload as T;
}

function isApiEnvelope<T>(value: unknown): value is ApiEnvelope<T> {
  if (!value || typeof value !== "object") return false;
  return "ok" in value && "data" in value;
}

export function getSnapshot(date?: string): Promise<Snapshot> {
  const query = date ? `?date=${encodeURIComponent(date)}` : "";
  return request<Snapshot>(`/api/snapshot${query}`);
}

export function getFundDetail(fundCode: string, date?: string, range = "since_inception"): Promise<FundDetailPayload> {
  const params = new URLSearchParams();
  if (date) params.set("date", date);
  if (range) params.set("range", range);
  const query = params.toString() ? `?${params.toString()}` : "";
  return request<FundDetailPayload>(`/api/fund/${encodeURIComponent(fundCode)}${query}`);
}

export function runTask(
  kind: "daily" | "realtime",
  options: { force?: boolean; date?: string; automatic?: boolean } = {}
): Promise<{ ok: boolean; pid: number; runId?: string; task: string; runDate: string; force?: boolean; logPath?: string; alreadyRunning?: boolean; skipped?: boolean; reason?: string; calendar?: { ready?: boolean; reason?: string; checked_at?: string; coverage_start?: string; coverage_end?: string } }> {
  return request(`/api/run/${kind}`, { method: "POST", body: JSON.stringify(options) });
}

export function getTaskStatus(kind: "daily" | "realtime", date?: string): Promise<{ ok: boolean; task: string; runDate: string; running: boolean; pid: number; runId?: string; status?: string; endedAt?: string }> {
  const params = new URLSearchParams({ kind });
  if (date) params.set("date", date);
  return request(`/api/run/status?${params.toString()}`);
}

export function recordExecutionTrade(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  return request("/api/execution-sync/trade", { method: "POST", body: JSON.stringify(payload) });
}

export function recordExecutionConversion(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  return request("/api/execution-sync/conversion", { method: "POST", body: JSON.stringify(payload) });
}

export async function parseAlipayScreenshots(payload: Record<string, unknown>): Promise<ScreenshotPreview> {
  const result = await request<unknown>("/api/execution-sync/alipay-screenshot/parse", { method: "POST", body: JSON.stringify(payload) });
  return screenshotPreviewSchema.parse(result) as ScreenshotPreview;
}

export async function lookupExecutionFund(name: string): Promise<FundLookupResponse> {
  const result = await request<unknown>("/api/execution-sync/fund/lookup", {
    method: "POST",
    body: JSON.stringify({ name })
  });
  return fundLookupResponseSchema.parse(result) as FundLookupResponse;
}

export async function registerExecutionFund(payload: {
  reconcileId: string;
  expectedPreviewSha256: string;
  displayName: string;
  fundCode: string;
  userConfirmed: true;
}): Promise<ScreenshotPreview> {
  const result = await request<unknown>("/api/execution-sync/reconcile/register-fund", {
    method: "POST",
    body: JSON.stringify(payload)
  });
  return screenshotPreviewSchema.parse(result) as ScreenshotPreview;
}

export function applyExecutionReconcile(payload: {
  reconcileId: string;
  previewSha256: string;
  expectedPortfolioStateSha256: string;
  dropMissing: boolean;
  confirmReplace?: string;
}): Promise<Record<string, unknown>> {
  return request("/api/execution-sync/reconcile/apply", { method: "POST", body: JSON.stringify(payload) });
}

export function updateExecutionConfirmations(payload: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
  return request("/api/execution-sync/confirmation/update", { method: "POST", body: JSON.stringify(payload) });
}

export function getStrategySimulation(): Promise<StrategySimulationOverview> {
  return request<StrategySimulationOverview>("/api/strategy-simulation");
}

export function createStrategyExperiment(payload: { experimentId?: string; label: string; asOfDate?: string; note?: string }): Promise<Record<string, unknown>> {
  return request("/api/strategy-simulation/experiment", { method: "POST", body: JSON.stringify(payload) });
}

export function recordStrategySimulationAction(payload: {
  experimentId: string;
  action: "buy" | "sell" | "switch_in" | "switch_out";
  fundCode: string;
  amount: number;
  tradeNav?: number;
  units?: number;
  asOfDate?: string;
  note?: string;
}): Promise<Record<string, unknown>> {
  return request("/api/strategy-simulation/action", { method: "POST", body: JSON.stringify(payload) });
}

export function runLongMemoryAction(
  memoryId: string,
  action: MemoryAction,
  note = ""
): Promise<{ ok: boolean; record: Record<string, unknown> }> {
  return request("/api/long-memory/action", {
    method: "POST",
    body: JSON.stringify({ memoryId, action, note })
  });
}

export async function askCopilot(payload: CopilotRequest, signal?: AbortSignal): Promise<CopilotResponse> {
  const result = await request<unknown>("/api/copilot/explain", {
    method: "POST",
    signal,
    body: JSON.stringify(payload)
  });
  return copilotResponseSchema.parse(result) as CopilotResponse;
}

export function openExternalUrl(url: string): Promise<{ ok: boolean; url: string; opened?: boolean }> {
  return request("/api/open-url", {
    method: "POST",
    body: JSON.stringify({ url })
  });
}

// ===== 量化对照只读路由（/api/quant/*）。产物缺失时后端返回 200 + status:"missing"，
// 因此这里不做 zod 严格校验，保持宽松透传，由各面板自行容错渲染。 =====

function quantDateQuery(date?: string) {
  return date ? `?date=${encodeURIComponent(date)}` : "";
}

export function getQuantShadow(date?: string): Promise<QuantShadowPayload> {
  return request<QuantShadowPayload>(`/api/quant/shadow${quantDateQuery(date)}`);
}

export function getQuantSignalStats(date?: string): Promise<QuantSignalStatsPayload> {
  return request<QuantSignalStatsPayload>(`/api/quant/signal-stats${quantDateQuery(date)}`);
}

export function getQuantAblation(date?: string): Promise<QuantAblationPayload> {
  return request<QuantAblationPayload>(`/api/quant/ablation${quantDateQuery(date)}`);
}

export function getQuantLongHorizon(date?: string): Promise<QuantLongHorizonPayload> {
  return request<QuantLongHorizonPayload>(`/api/quant/long-horizon${quantDateQuery(date)}`);
}

export function getQuantFund(fundCode: string, date?: string): Promise<QuantFundDetailPayload> {
  return request<QuantFundDetailPayload>(`/api/quant/fund/${encodeURIComponent(fundCode)}${quantDateQuery(date)}`);
}

export function getQuantStatus(): Promise<QuantStatusPayload> {
  return request<QuantStatusPayload>("/api/quant/status");
}
