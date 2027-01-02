import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { workflowEventSamplesQueryOptions } from "@/shared/api/queries";
import { api, type DryRunResponse, type EventSamplesQuery } from "@/shared/api/resources";
import { useAction } from "@/shared/hooks/use-command";
import { toast } from "@/shared/ui/toast";

import { buildEventSampleInput, type ManualSampleDraft } from "./dry-run-panel";
import type { Graph } from "./lib/graph";
import type { Catalog } from "./nodes/types";

export function useDryRun({
  workflowId,
  graph,
  hasUnsavedChanges,
  catalog,
  debugModalNodeId,
}: {
  workflowId: string;
  graph: Graph;
  hasUnsavedChanges: boolean;
  catalog: Catalog;
  debugModalNodeId: string | null;
}) {
  const drySessionIdRef = useRef<string>(
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `dry-${Date.now()}-${Math.random().toString(36).slice(2)}`,
  );
  const drySessionActiveRef = useRef(false);
  const [drySessionActive, setDrySessionActive] = useState(false);
  const [dryDrawerExpanded, setDryDrawerExpanded] = useState(false);

  const triggerIds = useMemo(
    () => graph.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id),
    [graph.nodes],
  );
  const [dryEntryId, setDryEntryId] = useState<string>(() => triggerIds[0] ?? "all");
  const [drySampleId, setDrySampleId] = useState<string>("");
  const [dryManualDraft, setDryManualDraft] = useState<ManualSampleDraft>({
    market: "SH",
    code: "600519",
    eventTime: "",
    side: "buy",
    fillPrice: "10.00",
    fillShares: "100",
    unitId: "",
  });
  const [dryRunResult, setDryRunResult] = useState<DryRunResponse | null>(null);
  const [dryReportIdx, setDryReportIdx] = useState(0);
  const [dryFocusedNodeId, setDryFocusedNodeId] = useState<string | null>(null);
  const dryRunAction = useAction(api.dryRunWorkflow);
  const dryResetAction = useAction(api.resetDryRunSession);

  const selectedEntryNode = useMemo(
    () => graph.nodes.find((n) => n.config.kind === "trigger" && n.node_id === dryEntryId),
    [graph.nodes, dryEntryId],
  );
  const schedKey =
    selectedEntryNode?.config.kind === "trigger" &&
    (selectedEntryNode.config.schedule.mode === "watchlist_event" ||
      selectedEntryNode.config.schedule.mode === "order_event")
      ? JSON.stringify(selectedEntryNode.config.schedule)
      : "";
  const eventSamplesQuery = useMemo<EventSamplesQuery | undefined>(() => {
    if (!selectedEntryNode || selectedEntryNode.config.kind !== "trigger") return undefined;
    const sched = selectedEntryNode.config.schedule;
    if (sched.mode === "watchlist_event") {
      return {
        event_type: "watchlist_event",
        watchlist_id: sched.watchlist_id,
        change: sched.change,
      };
    }
    if (sched.mode === "order_event") {
      return {
        event_type: "order_event",
        event_kind: sched.event_kind,
        scope: sched.scope,
        side: sched.side ?? undefined,
        unit_ids: sched.unit_ids,
        node_ids: sched.node_ids,
      };
    }
    return undefined;
  }, [selectedEntryNode?.node_id, schedKey]);

  const samplesQuery = useQuery(
    workflowEventSamplesQueryOptions(workflowId, selectedEntryNode?.node_id ?? "", eventSamplesQuery),
  );
  const dryRealSamples = useMemo(
    () => (eventSamplesQuery && samplesQuery.data ? samplesQuery.data.samples : []),
    [eventSamplesQuery, samplesQuery.data],
  );

  useEffect(() => {
    setDrySampleId("");
  }, [selectedEntryNode?.node_id, schedKey]);

  useEffect(() => {
    if (!eventSamplesQuery || drySampleId !== "") return;
    if (samplesQuery.isSuccess || samplesQuery.isError) {
      setDrySampleId(samplesQuery.data?.samples[0]?.sample_id ?? "manual");
    }
  }, [eventSamplesQuery, drySampleId, samplesQuery.isSuccess, samplesQuery.isError, samplesQuery.data]);

  useEffect(() => {
    if (dryEntryId === "all") return;
    if (!triggerIds.includes(dryEntryId)) {
      setDryEntryId(triggerIds[0] ?? "all");
    }
  }, [dryEntryId, triggerIds]);

  useEffect(() => {
    const sid = drySessionIdRef.current;
    return () => {
      if (drySessionActiveRef.current) {
        void api.resetDryRunSession(workflowId, sid).catch(() => undefined);
      }
    };
  }, [workflowId]);

  const activeDryReport = dryRunResult
    ? (dryRunResult.reports[dryReportIdx] ?? dryRunResult.reports[0])
    : undefined;

  const runDryRun = async (targetNodeId?: string) => {
    const sourceKind = hasUnsavedChanges ? "draft" : "revision";
    const entryForReq = targetNodeId
      ? dryEntryId === "all"
        ? undefined
        : dryEntryId
      : dryEntryId || undefined;
    const chosenEntryNode =
      entryForReq && entryForReq !== "all"
        ? graph.nodes.find((n) => n.node_id === entryForReq)
        : undefined;
    const samplePayload = buildEventSampleInput(
      chosenEntryNode,
      drySampleId,
      dryRealSamples,
      dryManualDraft,
      catalog.watchlists ?? [],
      catalog.units,
    );
    const res = await dryRunAction.run(workflowId, {
      graph,
      source_kind: sourceKind,
      session_id: drySessionIdRef.current,
      entry_id: entryForReq ?? null,
      target_node_id: targetNodeId ?? null,
      event_sample: samplePayload ?? null,
      event_samples: {},
    });
    if (!res) {
      if (dryRunAction.error?.problem.message) {
        toast.error("试运行未通过", dryRunAction.error.problem.message);
      }
      return;
    }
    if (res.mode === "single") {
      drySessionActiveRef.current = true;
      setDrySessionActive(true);
    }
    setDryRunResult(res);
    setDryReportIdx(0);
    setDryFocusedNodeId(targetNodeId ?? null);
    if (!debugModalNodeId) {
      setDryDrawerExpanded(true);
    }
  };

  const resetDryRun = async () => {
    await dryResetAction.run(workflowId, drySessionIdRef.current);
    drySessionActiveRef.current = false;
    setDrySessionActive(false);
    setDryRunResult(null);
    setDryFocusedNodeId(null);
    toast.success("已重置试运行状态", "临时股票池、来源进度与条件历史均已清空");
  };

  return {
    drySessionActive,
    dryDrawerExpanded,
    setDryDrawerExpanded,
    dryEntryId,
    setDryEntryId,
    dryRealSamples,
    drySampleId,
    setDrySampleId,
    dryManualDraft,
    setDryManualDraft,
    dryRunResult,
    setDryRunResult,
    dryReportIdx,
    setDryReportIdx,
    dryFocusedNodeId,
    setDryFocusedNodeId,
    dryRunAction,
    dryResetAction,
    activeDryReport,
    runDryRun,
    resetDryRun,
  };
}
