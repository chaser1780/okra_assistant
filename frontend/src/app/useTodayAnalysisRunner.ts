import { useEffect, useRef, useState } from "react";
import { ApiError, runTask } from "../lib/api";
import { getTodayAnalysisRuntime, hasTodayAnalysisResult, isTodayAnalysisRunComplete } from "../lib/todayAnalysis";
import type { TodayPagePayload } from "../lib/types";

type TodayQueryLike = {
  data: TodayPagePayload | undefined;
  refetch: () => Promise<{ data: TodayPagePayload | undefined }>;
};

type UseTodayAnalysisRunnerArgs = {
  autoRunToday: boolean;
  todayQuery: TodayQueryLike;
  refreshAll: () => Promise<void>;
  selectedDate: string;
};

export const AUTO_RUN_TODAY_STORAGE_KEY = "okra.ui.v1.autoRunToday";

export function readAutoRunTodayPreference() {
  try {
    return window.localStorage.getItem(AUTO_RUN_TODAY_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

export function writeAutoRunTodayPreference(enabled: boolean) {
  try {
    window.localStorage.setItem(AUTO_RUN_TODAY_STORAGE_KEY, String(enabled));
  } catch {
    // The runtime preference remains in React state when storage is unavailable.
  }
}

export function useTodayAnalysisRunner({ autoRunToday, todayQuery, refreshAll, selectedDate }: UseTodayAnalysisRunnerArgs) {
  const [dailyRunning, setDailyRunning] = useState(false);
  const [dailyError, setDailyError] = useState("");
  const [activeDailyRunId, setActiveDailyRunId] = useState("");
  const autoDailyStarted = useRef("");
  const dailyPollRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (dailyPollRef.current !== null) {
        window.clearInterval(dailyPollRef.current);
        dailyPollRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const data = todayQuery.data;
    if (!autoRunToday || !data || dailyRunning) return;
    const today = localDateString();
    if (data.selectedDate !== today) return;
    const runtime = getTodayAnalysisRuntime(data.system);
    if (String(runtime?.status ?? "").toLowerCase() === "running" && String(runtime?.runId ?? "")) {
      setDailyRunning(true);
      setActiveDailyRunId(String(runtime?.runId ?? ""));
      void pollDailyResult(String(runtime?.runId ?? ""));
      return;
    }
    if (autoDailyStarted.current === today) return;
    if (hasTodayAnalysisResult(data)) return;
    autoDailyStarted.current = today;
    void triggerDaily(true);
  }, [autoRunToday, dailyRunning, selectedDate, todayQuery.data]);

  async function pollDailyResult(runId: string) {
    if (!runId) return;
    if (dailyPollRef.current !== null) {
      window.clearInterval(dailyPollRef.current);
    }
    let missed = 0;
    dailyPollRef.current = window.setInterval(() => {
      void todayQuery
        .refetch()
        .then((result) => {
          const data = result.data;
          const runtime = getTodayAnalysisRuntime(data?.system);
          const complete = isTodayAnalysisRunComplete(runtime, runId);
          missed = runtime?.runId === runId && runtime.status === "running" ? 0 : missed + 1;
          if (complete || missed >= 12) {
            if (!complete) setDailyError("暂时无法确认任务状态，请在系统页查看运行记录。");
            if (dailyPollRef.current !== null) {
              window.clearInterval(dailyPollRef.current);
              dailyPollRef.current = null;
            }
            setDailyRunning(false);
            setActiveDailyRunId("");
            void refreshAll();
          }
        })
        .catch((err) => {
          if (dailyPollRef.current !== null) {
            window.clearInterval(dailyPollRef.current);
            dailyPollRef.current = null;
          }
          setDailyRunning(false);
          setActiveDailyRunId("");
          setDailyError(err instanceof Error ? err.message : "刷新今日分析结果失败。");
        });
    }, 5000);
  }

  async function triggerDaily(automatic = false) {
    setDailyError("");
    setDailyRunning(true);
    try {
      const runDate = selectedDate || todayQuery.data?.selectedDate || localDateString();
      if (runDate !== localDateString()) {
        setDailyError("所选日期仅供查阅。历史研究须使用当时冻结的快照，不能用今天的数据重建建议。");
        setDailyRunning(false);
        return;
      }
      const result = await runTask("daily", { force: !automatic, date: runDate, automatic });
      const runId = String(result.runId ?? "");
      setActiveDailyRunId(runId);
      await refreshAll();
      if (runId) {
        await pollDailyResult(runId);
      } else {
        setDailyRunning(false);
        setActiveDailyRunId("");
        if (result.skipped) {
          const reason = String(result.reason ?? "trading_calendar_not_ready");
          setDailyError(formatDailySkipReason(reason));
        }
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.code === "already_running") {
        const runId = String(err.details?.runId ?? "");
        setDailyError("");
        setDailyRunning(true);
        setActiveDailyRunId(runId);
        await refreshAll();
        if (runId) {
          await pollDailyResult(runId);
          return;
        }
      }
      setDailyRunning(false);
      setActiveDailyRunId("");
      setDailyError(err instanceof Error ? err.message : "今日分析启动失败。");
    }
  }

  return {
    activeDailyRunId,
    dailyError,
    dailyRunning,
    triggerDaily
  };
}

function formatDailySkipReason(reason: string) {
  if (reason === "non_trading_day" || reason === "calendar_non_trading_day") {
    return "今天不是交易日，已跳过自动分析。";
  }
  if (reason === "trading_calendar_expired") return "交易日历已过期，已阻止自动分析，请先更新日历。";
  if (reason === "trading_calendar_date_out_of_coverage") return "交易日历未覆盖目标日期，已阻止自动分析。";
  if (reason === "trading_calendar_unconfigured") return "交易日历尚未配置，已阻止自动分析。";
  return "交易日历暂不可用，已阻止自动分析，请稍后重试。";
}

export function localDateString() {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}
