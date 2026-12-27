import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";

import { ApiError, newCommandKey } from "@/shared/api/client";
import { queryKeys } from "@/shared/api/queries";
import {
  api,
  type CanvasReplayRequest,
  type CanvasReplaySessionSummary,
  type Subject,
} from "@/shared/api/resources";
import { useAction, useCommand } from "@/shared/hooks/use-command";
import { useOrigin } from "@/shared/lib/return-link";
import { toast } from "@/shared/ui/toast";

import type { Graph } from "./lib/graph";
import { buildReplayPathHighlight, subjectKey } from "./replay-panel";

export function useCanvasReplay({
  workflowId,
  revId,
  graph,
  flushAutosaveDraft,
  releaseGuard,
  onStartSuccess,
}: {
  workflowId: string;
  revId: string;
  graph: Graph;
  flushAutosaveDraft: (revId: string, graph: Graph) => void;
  releaseGuard: () => void;
  onStartSuccess: () => void;
}) {
  const [replaySummary, setReplaySummary] = useState<CanvasReplaySessionSummary | null>(null);
  const [replayPanelExpanded, setReplayPanelExpanded] = useState(true);
  const [replaySelectedDate, setReplaySelectedDate] = useState<string>("");
  const [replaySelectedRunId, setReplaySelectedRunId] = useState<string | null>(null);
  const [replayOnlyTradeRounds, setReplayOnlyTradeRounds] = useState(false);
  const [replayFocusedNodeId, setReplayFocusedNodeId] = useState<string | null>(null);
  const [replayFocusedPortId, setReplayFocusedPortId] = useState<string | undefined>(undefined);
  const [replayStockInput, setReplayStockInput] = useState("");
  const [replayStockQuery, setReplayStockQuery] = useState("");
  const [replayTracedSubject, setReplayTracedSubject] = useState<Subject | undefined>(undefined);

  const activeReplaySessionRef = useRef<string | null>(null);
  const inflightReplaySessionRef = useRef<string | null>(null);
  const replayAbortRef = useRef<AbortController | null>(null);
  const replayCancelledRef = useRef(false);
  const [replayPending, setReplayPending] = useState(false);
  const [replayCancelling, setReplayCancelling] = useState(false);
  const [replayError, setReplayError] = useState<ApiError | undefined>(undefined);

  const replayDeleteAction = useAction(api.deleteCanvasReplay);
  const replaySaveReportCmd = useCommand(api.saveCanvasReplayReport);
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const origin = useOrigin();

  const replayRunQuery = useQuery({
    queryKey: queryKeys.replay.run(
      workflowId,
      replaySummary?.session_id ?? "",
      replaySelectedRunId ?? "",
    ),
    queryFn: ({ signal }) =>
      api.getCanvasReplayRun(
        workflowId,
        replaySummary!.session_id,
        replaySelectedRunId!,
        signal,
      ),
    enabled: Boolean(replaySummary && replaySelectedRunId),
  });
  const activeReplayRunDetail =
    replaySummary &&
    replaySelectedRunId &&
    replayRunQuery.data?.session_id === replaySummary.session_id &&
    replayRunQuery.data.run.run_id === replaySelectedRunId
      ? replayRunQuery.data
      : undefined;

  const replayStockTraceQuery = useQuery({
    queryKey: queryKeys.replay.stockTrace(
      workflowId,
      replaySummary?.session_id ?? "",
      replaySelectedRunId ?? "",
      replayStockQuery,
    ),
    queryFn: ({ signal }) =>
      api.traceCanvasReplayRunStock(
        workflowId,
        replaySummary!.session_id,
        replaySelectedRunId!,
        replayStockQuery,
        signal,
      ),
    enabled: Boolean(replaySummary && replaySelectedRunId && replayStockQuery),
  });
  const activeReplayStockTrace =
    replayStockQuery &&
    replayStockTraceQuery.data?.run_id === replaySelectedRunId
      ? replayStockTraceQuery.data
      : undefined;

  const replayTracedKey = replayTracedSubject ? subjectKey(replayTracedSubject) : "";
  const replayMemberTraceQuery = useQuery({
    queryKey: queryKeys.replay.memberTrace(
      workflowId,
      replaySummary?.session_id ?? "",
      replaySelectedRunId ?? "",
      replayTracedKey,
    ),
    queryFn: ({ signal }) =>
      api.canvasReplayMemberTrace(
        workflowId,
        replaySummary!.session_id,
        replaySelectedRunId!,
        replayTracedSubject!,
        signal,
      ),
    enabled: Boolean(replaySummary && replaySelectedRunId && replayTracedSubject),
  });
  const activeReplayMemberTrace =
    replayTracedSubject &&
    replayMemberTraceQuery.data?.run_id === replaySelectedRunId
      ? replayMemberTraceQuery.data
      : undefined;

  const replayPathHighlight = useMemo(
    () =>
      replaySummary
        ? buildReplayPathHighlight(activeReplayStockTrace, activeReplayMemberTrace)
        : undefined,
    [replaySummary, activeReplayStockTrace, activeReplayMemberTrace],
  );

  useEffect(
    () => () => {
      replayAbortRef.current?.abort();
    },
    [],
  );

  useEffect(() => {
    return () => {
      if (activeReplaySessionRef.current) {
        void api.deleteCanvasReplay(workflowId, activeReplaySessionRef.current).catch(() => undefined);
      }
    };
  }, [workflowId]);

  const cancelCanvasReplay = async () => {
    const sid = inflightReplaySessionRef.current;
    const controller = replayAbortRef.current;
    replayCancelledRef.current = true;
    setReplayCancelling(true);
    controller?.abort();
    try {
      await api.cancelCanvasReplay(workflowId, sid ? { session_id: sid } : null).catch(() => undefined);
    } finally {
      inflightReplaySessionRef.current = null;
      replayAbortRef.current = null;
      setReplayCancelling(false);
      setReplayPending(false);
      setReplayError(undefined);
    }
    toast.info("已取消画布回放");
  };

  const startCanvasReplay = async (body: CanvasReplayRequest): Promise<boolean> => {
    replayAbortRef.current?.abort();
    const controller = new AbortController();
    const targetSessionId =
      body.session_id && body.session_id.trim()
        ? body.session_id.trim()
        : (activeReplaySessionRef.current ?? `replay-${newCommandKey()}`);
    replayAbortRef.current = controller;
    inflightReplaySessionRef.current = targetSessionId;
    replayCancelledRef.current = false;
    setReplayPending(true);
    setReplayError(undefined);

    let res: CanvasReplaySessionSummary | undefined;
    try {
      res = await api.startCanvasReplay(
        workflowId,
        { ...body, session_id: targetSessionId },
        controller.signal,
      );
    } catch (err) {
      const wasAborted =
        replayCancelledRef.current ||
        controller.signal.aborted ||
        (err instanceof DOMException && err.name === "AbortError");
      if (!wasAborted) {
        const apiErr =
          err instanceof ApiError
            ? err
            : new ApiError(0, { code: "read_failed", message: "请求未完成" });
        setReplayError(apiErr);
        toast.error("画布回放未通过", apiErr.problem.message);
      }
      return false;
    } finally {
      if (replayAbortRef.current === controller) {
        replayAbortRef.current = null;
        inflightReplaySessionRef.current = null;
        setReplayPending(false);
      }
    }

    activeReplaySessionRef.current = res.session_id;
    replaySaveReportCmd.reset();
    setReplaySummary(res);
    setReplayPanelExpanded(true);
    setReplayOnlyTradeRounds(false);
    setReplayFocusedNodeId(null);
    setReplayFocusedPortId(undefined);
    setReplayStockInput("");
    setReplayStockQuery("");
    setReplayTracedSubject(undefined);
    const firstDay = res.days.find((d) => d.rounds.length > 0) ?? res.days[0];
    setReplaySelectedDate(firstDay?.trading_date ?? "");
    setReplaySelectedRunId(firstDay?.rounds[0]?.run_id ?? null);
    onStartSuccess();
    return true;
  };

  const handleSelectReplayDate = (nextDate: string) => {
    setReplaySelectedDate(nextDate);
    if (!replaySummary) return;
    const day = replaySummary.days.find((d) => d.trading_date === nextDate);
    if (!day) {
      setReplaySelectedRunId(null);
      return;
    }
    const candidates = replayOnlyTradeRounds
      ? day.rounds.filter((r) => r.has_trade_action)
      : day.rounds;
    const nextRun = candidates[0] ?? day.rounds[0];
    setReplaySelectedRunId(nextRun?.run_id ?? null);
  };

  const handleToggleReplayOnlyTradeRounds = (next: boolean) => {
    setReplayOnlyTradeRounds(next);
    if (!next || !replaySummary) return;
    const day =
      replaySummary.days.find((d) => d.trading_date === replaySelectedDate) ??
      replaySummary.days[0];
    if (!day) return;
    const curRound = day.rounds.find((r) => r.run_id === replaySelectedRunId);
    if (!curRound || !curRound.has_trade_action) {
      const firstActionRound = day.rounds.find((r) => r.has_trade_action);
      if (firstActionRound) {
        setReplaySelectedRunId(firstActionRound.run_id);
      }
    }
  };

  const clearCanvasReplay = async () => {
    const sid = replaySummary?.session_id ?? activeReplaySessionRef.current;
    if (sid) {
      await replayDeleteAction.run(workflowId, sid);
    }
    activeReplaySessionRef.current = null;
    setReplaySummary(null);
    setReplaySelectedDate("");
    setReplaySelectedRunId(null);
    setReplayFocusedNodeId(null);
    setReplayFocusedPortId(undefined);
    setReplayStockInput("");
    setReplayStockQuery("");
    setReplayTracedSubject(undefined);
    setReplayError(undefined);
    replaySaveReportCmd.reset();
    toast.info("已清除画布回放会话");
  };

  const promoteCanvasReplay = async () => {
    if (!replaySummary || replaySaveReportCmd.pending) return;
    const saved = await replaySaveReportCmd.run(workflowId, replaySummary.session_id);
    if (!saved) return;
    flushAutosaveDraft(revId, graph);
    void queryClient.invalidateQueries({ queryKey: queryKeys.backtests.all });
    toast.success("已保存为正式回测报告", saved.name);
    releaseGuard();
    void navigate({
      to: "/backtests/$reportId",
      params: { reportId: saved.report_id },
      search: origin.startsWith("/workflows") ? { from: origin } : {},
    });
  };

  return {
    replaySummary,
    replayPanelExpanded,
    setReplayPanelExpanded,
    replaySelectedDate,
    replaySelectedRunId,
    setReplaySelectedRunId,
    replayOnlyTradeRounds,
    replayFocusedNodeId,
    setReplayFocusedNodeId,
    replayFocusedPortId,
    setReplayFocusedPortId,
    replayStockInput,
    setReplayStockInput,
    replayStockQuery,
    setReplayStockQuery,
    replayTracedSubject,
    setReplayTracedSubject,
    replayPending,
    replayCancelling,
    replayError,
    replayDeleteAction,
    replaySaveReportCmd,
    replayRunQuery,
    activeReplayRunDetail,
    replayStockTraceQuery,
    activeReplayStockTrace,
    activeReplayMemberTrace,
    replayPathHighlight,
    cancelCanvasReplay,
    startCanvasReplay,
    handleSelectReplayDate,
    handleToggleReplayOnlyTradeRounds,
    clearCanvasReplay,
    promoteCanvasReplay,
  };
}
