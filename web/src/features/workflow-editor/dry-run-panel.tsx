import { useEffect, useMemo, useRef, useState } from "react";
import { Columns3, Play, RotateCcw, X } from "lucide-react";

import {
  api,
  type DryRunEntryReport,
  type DryRunEventSample,
  type DryRunEventSampleInput,
  type DryRunResponse,
  type EventSamplesQuery,
  type Unit,
  type Watchlist,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { PositionLimitActionsList } from "@/shared/components/position-limit-actions";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";
import { beijingDateTime, formatPrice, yuan } from "@/shared/lib/format";
import { RESULT_STATUS, type Tone } from "@/shared/lib/labels";
import { ROUTE_INCOMPUTABLE_PORT_ID, findPort, type DraftNode, type Graph } from "@/features/workflow-editor/lib/graph";
import { cn } from "@/shared/lib/utils";

import type { Overlay, PortStatOverlay } from "./canvas";
import { Select } from "./inspector-primitives";

export type TriggerSchedule = Extract<DraftNode["config"], { kind: "trigger" }>["schedule"];

export function isEventTrigger(node: DraftNode | undefined): boolean {
  if (!node || node.config.kind !== "trigger") return false;
  return node.config.schedule.mode === "watchlist_event" || node.config.schedule.mode === "order_event";
}

function displayNodeName(node: DraftNode | undefined, fallbackId: string): string {
  if (!node) return fallbackId;
  if (node.name && node.name.trim()) return node.name.trim();
  if (node.config.kind === "trigger" && node.config.name.trim()) return node.config.name.trim();
  return node.node_id;
}

function subjectParts(subject: {
  code?: string;
  security?: { market: string; code: string; name?: string | null };
  market?: string;
  name?: string | null;
}): { name: string; code: string } {
  if ("security" in subject && subject.security) {
    return {
      name: subject.security.name?.trim() ?? "",
      code: `${subject.security.market}.${subject.security.code}`,
    };
  }
  return {
    name: subject.name?.trim() ?? "",
    code: `${subject.market ?? ""}.${subject.code ?? ""}`,
  };
}

export function buildDryRunOverlay(graph: Graph, report: DryRunEntryReport): Map<string, Overlay> {
  const byNode = new Map(report.node_results.map((r) => [r.node_id, r]));
  const covered = new Set(report.covered_node_ids);
  const overlay = new Map<string, Overlay>();

  for (const n of graph.nodes) {
    const id = n.node_id;
    const r = byNode.get(id);
    if (id === report.entry_id) {
      overlay.set(id, {
        label: report.source_kind === "draft" ? "试运行入口(草稿)" : "试运行入口",
        tone: report.status === "failed" ? "fail" : "mute",
        count: r ? `${r.total} 只` : undefined,
      });
    } else if (!covered.has(id)) {
      overlay.set(id, { label: "未参与本次试运行", tone: "mute", quiet: true });
    } else if (r) {
      const [statusLabel, statusTone] = RESULT_STATUS[r.status] ?? [r.status, "mute" as Tone];
      const known = r.status === "succeeded" || r.status === "partial";
      const count = known ? `${r.total} 只` : undefined;
      const showLabel = r.status === "succeeded" && count ? "" : statusLabel;
      const abnormal =
        r.status === "failed" ||
        r.status === "read_failed" ||
        r.status === "timed_out" ||
        r.status === "expired" ||
        r.status === "not_computable" ||
        r.skipped_total > 0;
      let portsOverlay: Record<string, PortStatOverlay> | undefined;
      if (n.config.kind === "route" && r.ports.length > 0) {
        portsOverlay = {};
        for (const p of r.ports) {
          const portKnown = p.status === "succeeded" || p.status === "partial";
          const connected = graph.edges.some(
            (e) => e.kind === "data" && e.source_node_id === id && e.source_port_id === p.port_id,
          );
          portsOverlay[p.port_id] = {
            portId: p.port_id,
            total: p.total,
            skippedTotal: p.skipped_total,
            status: p.status,
            ratioPercent:
              p.hit_ratio != null
                ? Math.round(p.hit_ratio * 1000) / 10
                : portKnown && r.input_total > 0
                  ? Math.round((p.total / r.input_total) * 1000) / 10
                  : undefined,
            connected,
            abnormal: p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0,
          };
        }
      }
      overlay.set(id, {
        label: showLabel,
        tone: statusTone,
        count,
        outputTotal: known ? r.total : undefined,
        title: r.problem?.message,
        inputTotal: r.input_total,
        known,
        abnormal,
        ports: portsOverlay,
      });
    }
  }
  return overlay;
}

export interface ManualSampleDraft {
  market: "SH" | "SZ";
  code: string;
  eventTime: string;
  side: "buy" | "sell";
  fillPrice: string;
  fillShares: string;
  unitId: string;
}

export function buildEventSampleInput(
  entryNode: DraftNode | undefined,
  selectedSampleId: string,
  realSamples: DryRunEventSample[],
  manualDraft: ManualSampleDraft,
  watchlists: Watchlist[],
  units: Unit[],
): DryRunEventSampleInput | undefined {
  if (!entryNode || entryNode.config.kind !== "trigger") return undefined;
  const sched = entryNode.config.schedule;
  if (sched.mode !== "watchlist_event" && sched.mode !== "order_event") return undefined;

  if (selectedSampleId !== "manual") {
    const chosen = realSamples.find((s) => s.sample_id === selectedSampleId) ?? realSamples[0];
    if (chosen) {
      return {
        manual: false,
        sample_id: chosen.sample_id,
        event_time: chosen.event_time,
        watchlist_event: chosen.watchlist_event,
        order_event: chosen.order_event,
      };
    }
  }

  const code = manualDraft.code.trim() || "600519";
  const market = manualDraft.market;
  const eventTime = manualDraft.eventTime.trim() || new Date().toISOString();

  if (sched.mode === "watchlist_event") {
    const wl = watchlists.find((w) => w.watchlist_id === sched.watchlist_id);
    return {
      manual: true,
      sample_id: "manual",
      event_time: eventTime,
      watchlist_event: {
        watchlist_id: sched.watchlist_id,
        watchlist_name: wl?.name ?? sched.watchlist_id,
        change: sched.change,
        operation: sched.change === "joined" ? "add" : "remove",
        event_time: eventTime,
        members: [
          {
            security: { market, code, name: null },
            entered_at: eventTime,
            entry_price: manualDraft.fillPrice.trim() || null,
            entry_price_problem: null,
            entry_quote_at: null,
            source_ids: [],
            entry_rank: null,
            entry_score: null,
            snapshot_fields: [],
            updated_at: null,
          },
        ],
        source_workflow_id: null,
        source_entry_id: null,
        source_node_id: null,
        source_run_id: null,
      },
    };
  }

  const unitId = manualDraft.unitId || units[0]?.unit_id || "u-manual";
  const unitEnv = units.find((u) => u.unit_id === unitId)?.environment ?? "simulated";
  const shares = Math.max(100, Number.parseInt(manualDraft.fillShares || "100", 10) || 100);
  const priceStr = manualDraft.fillPrice.trim() || "10.00";
  const priceNum = Number.parseFloat(priceStr) || 10;
  const amountStr = (priceNum * shares).toFixed(2);
  const isFill = sched.event_kind === "each_fill" || sched.event_kind === "first_fill";

  return {
    manual: true,
    sample_id: "manual",
    event_time: eventTime,
    order_event: {
      event_kind: sched.event_kind,
      order_id: "manual-order",
      plan_id: "manual-plan",
      source_workflow_id: "manual",
      source_node_id: "manual",
      source_node_ids: [],
      unit_id: unitId,
      environment: unitEnv,
      side: sched.side ?? manualDraft.side,
      security: { market, code, name: null },
      event_time: eventTime,
      termination: isFill ? null : "filled",
      fill_id: isFill ? "manual-fill" : null,
      fill_price: isFill ? priceStr : null,
      fill_shares: isFill ? shares : null,
      fill_amount: isFill ? amountStr : null,
      cumulative_filled_shares: shares,
      cumulative_filled_amount: amountStr,
      average_fill_price: priceStr,
    },
  };
}

export function DryRunToolbar({
  workflowId,
  graph,
  hasUnsavedChanges,
  selectedEntryId,
  onSelectEntryId,
  selectedSampleId,
  onSelectSampleId,
  realSamples,
  onSamplesLoaded,
  manualDraft,
  onChangeManualDraft,
  units,
  pending,
  resetting,
  onRun,
  onReset,
}: {
  workflowId: string;
  graph: Graph;
  hasUnsavedChanges: boolean;
  selectedEntryId: string;
  onSelectEntryId: (entryId: string) => void;
  selectedSampleId: string;
  onSelectSampleId: (sampleId: string) => void;
  realSamples: DryRunEventSample[];
  onSamplesLoaded: (samples: DryRunEventSample[]) => void;
  manualDraft: ManualSampleDraft;
  onChangeManualDraft: (next: ManualSampleDraft) => void;
  units: Unit[];
  pending: boolean;
  resetting: boolean;
  onRun: () => void;
  onReset: () => void;
}) {
  const triggerNodes = useMemo(
    () => graph.nodes.filter((n) => n.config.kind === "trigger"),
    [graph.nodes],
  );
  const selectedEntryNode = useMemo(
    () => triggerNodes.find((n) => n.node_id === selectedEntryId),
    [triggerNodes, selectedEntryId],
  );
  const eventEntry = isEventTrigger(selectedEntryNode);
  const schedKey =
    selectedEntryNode && selectedEntryNode.config.kind === "trigger"
      ? JSON.stringify(selectedEntryNode.config.schedule)
      : "";

  useEffect(() => {
    if (!selectedEntryNode || selectedEntryNode.config.kind !== "trigger") return;
    const sched = selectedEntryNode.config.schedule;
    if (sched.mode !== "watchlist_event" && sched.mode !== "order_event") return;

    const controller = new AbortController();
    const query: EventSamplesQuery =
      sched.mode === "watchlist_event"
        ? { event_type: "watchlist_event", watchlist_id: sched.watchlist_id, change: sched.change }
        : {
            event_type: "order_event",
            event_kind: sched.event_kind,
            scope: sched.scope,
            side: sched.side ?? undefined,
            unit_ids: sched.unit_ids,
            node_ids: sched.node_ids,
          };

    api
      .listEventSamples(workflowId, selectedEntryNode.node_id, query, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        onSamplesLoaded(res.samples);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        onSamplesLoaded([]);
      });
    return () => controller.abort();
  }, [workflowId, selectedEntryNode?.node_id, schedKey]);

  const effectiveManual = eventEntry && (selectedSampleId === "manual" || realSamples.length === 0);
  const entryOptions: [string, string][] = [
    ...triggerNodes.map((n): [string, string] => [n.node_id, `入口：${displayNodeName(n, n.node_id)}`]),
    ...(triggerNodes.length > 0 ? ([["all", "全部入口预览"]] as [string, string][]) : []),
  ];
  const sampleOptions: [string, string][] = [
    ...realSamples.map((s): [string, string] => [s.sample_id, s.label || s.sample_id]),
    ["manual", "手动填写样本"],
  ];
  const unitOptions: [string, string][] = units.map((u) => [u.unit_id, u.config.name]);

  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-border-soft bg-inset/50 px-3 py-1.5 text-xs sm:px-4">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <span className="font-medium text-muted-foreground">试运行</span>
        <Badge tone={hasUnsavedChanges ? "draft" : "mute"}>{hasUnsavedChanges ? "草稿" : "正式修订"}</Badge>
        <div className="min-w-0 max-w-full">
          <Select
            size="sm"
            ariaLabel="试运行入口"
            value={selectedEntryId}
            placeholder="选择试运行入口"
            disabled={entryOptions.length === 0}
            options={entryOptions}
            onChange={onSelectEntryId}
            className="w-auto min-w-[140px] max-w-[220px]"
          />
        </div>
      </div>

      {eventEntry && (
        <div className="flex min-w-0 flex-wrap items-center gap-1.5 sm:border-l sm:border-border-soft sm:pl-2">
          <div className="min-w-0 max-w-[min(240px,100%)]">
            <Select
              size="sm"
              ariaLabel="事件样本"
              value={effectiveManual ? "manual" : selectedSampleId}
              options={sampleOptions}
              onChange={onSelectSampleId}
              className="w-auto min-w-[132px] max-w-[240px]"
            />
          </div>

          {effectiveManual && (
            <>
              <Badge tone="warn">手动样本</Badge>
              <Select<"SH" | "SZ">
                size="sm"
                ariaLabel="样本市场"
                value={manualDraft.market}
                options={[
                  ["SH", "SH"],
                  ["SZ", "SZ"],
                ]}
                onChange={(market) => onChangeManualDraft({ ...manualDraft, market })}
                className="w-[68px]"
              />
              <Input
                aria-label="样本证券代码"
                value={manualDraft.code}
                onChange={(e) => onChangeManualDraft({ ...manualDraft, code: e.target.value })}
                placeholder="600519"
                className="h-7 w-24 font-mono text-xs"
              />
              {selectedEntryNode?.config.kind === "trigger" &&
                selectedEntryNode.config.schedule.mode === "order_event" && (
                  <>
                    <Input
                      aria-label="样本成交价"
                      value={manualDraft.fillPrice}
                      onChange={(e) => onChangeManualDraft({ ...manualDraft, fillPrice: e.target.value })}
                      placeholder="10.00"
                      className="h-7 w-20 font-mono text-xs"
                    />
                    <Input
                      aria-label="样本股数"
                      value={manualDraft.fillShares}
                      onChange={(e) => onChangeManualDraft({ ...manualDraft, fillShares: e.target.value })}
                      placeholder="100"
                      className="h-7 w-16 font-mono text-xs"
                    />
                    {units.length > 0 && (
                      <Select
                        size="sm"
                        ariaLabel="样本单元"
                        value={manualDraft.unitId || units[0]?.unit_id || ""}
                        options={unitOptions}
                        onChange={(unitId) => onChangeManualDraft({ ...manualDraft, unitId })}
                        className="w-auto min-w-[96px] max-w-[160px]"
                      />
                    )}
                  </>
                )}
            </>
          )}
        </div>
      )}

      <div className="ml-auto flex items-center gap-1.5">
        <Button
          size="sm"
          variant="secondary"
          disabled={triggerNodes.length === 0}
          pending={pending}
          pendingText="试运行中…"
          onClick={onRun}
        >
          {!pending && <Play />}
          试运行
        </Button>
        <Button
          size="sm"
          variant="ghost"
          pending={resetting}
          pendingText="重置中…"
          onClick={onReset}
        >
          {!resetting && <RotateCcw />}
          重置试运行状态
        </Button>
      </div>
    </div>
  );
}

const WATCHLIST_WRITE_OP_LABEL: Record<string, string> = {
  add: "添加",
  replace: "覆盖",
  remove: "移除",
};

export function DryRunResultDrawer({
  graph,
  response,
  units = [],
  activeReportIndex,
  onSelectReportIndex,
  focusedNodeId,
  onFocusNodeId,
  onOpenDebugNode,
  onClose,
}: {
  graph: Graph;
  response: DryRunResponse;
  units?: readonly Unit[];
  activeReportIndex: number;
  onSelectReportIndex: (index: number) => void;
  focusedNodeId: string | null;
  onFocusNodeId: (nodeId: string) => void;
  onOpenDebugNode?: (nodeId: string) => void;
  onClose: () => void;
}) {
  const report = response.reports[activeReportIndex] ?? response.reports[0];
  const [tab, setTab] = useState<"nodes" | "watchlists" | "trades" | "cancels">("nodes");
  const nodeRowRefs = useRef<Map<string, HTMLDivElement>>(new Map());

  const activeNodeId = useMemo(() => {
    if (!report) return null;
    if (focusedNodeId && report.node_results.some((r) => r.node_id === focusedNodeId)) {
      return focusedNodeId;
    }
    if (
      report.target_node_id &&
      report.node_results.some((r) => r.node_id === report.target_node_id)
    ) {
      return report.target_node_id;
    }
    return report.node_results[0]?.node_id ?? null;
  }, [report, focusedNodeId]);

  useEffect(() => {
    if (!activeNodeId) return;
    nodeRowRefs.current.get(activeNodeId)?.scrollIntoView?.({ block: "nearest" });
  }, [activeNodeId]);

  if (!report) return null;

  const unitNameById = new Map(units.map((u) => [u.unit_id, u.config.name]));
  const targetNode = report.target_node_id
    ? graph.nodes.find((n) => n.node_id === report.target_node_id)
    : undefined;
  const activeNode = activeNodeId ? graph.nodes.find((n) => n.node_id === activeNodeId) : undefined;
  const activeNodeResult = activeNodeId
    ? report.node_results.find((r) => r.node_id === activeNodeId)
    : undefined;
  const activePorts = activeNodeId ? (report.port_members ?? {})[activeNodeId] ?? [] : [];

  return (
    <section
      aria-label="试运行结果面板"
      className="flex max-h-[268px] flex-none flex-col border-t border-border bg-card text-xs"
    >
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft bg-inset/60 px-3 py-1.5 sm:px-4">
        <Badge tone={report.source_kind === "draft" ? "draft" : "mute"}>
          {report.source_kind === "draft" ? "草稿" : "正式修订"}
        </Badge>
        <Badge tone={report.status === "succeeded" ? "ok" : report.status === "partial" ? "warn" : "fail"}>
          {report.status === "succeeded" ? "试运行完成" : report.status === "partial" ? "部分完成" : "试运行失败"}
        </Badge>
        {response.mode === "all" ? (
          <div className="flex items-center gap-1 rounded-md bg-muted p-0.5">
            {response.reports.map((rep, idx) => (
              <button
                key={rep.entry_id}
                type="button"
                onClick={() => onSelectReportIndex(idx)}
                className={cn(
                  "rounded px-2 py-0.5 text-2xs font-medium transition-colors",
                  idx === activeReportIndex
                    ? "bg-card text-foreground shadow-control"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {rep.entry_name}
              </button>
            ))}
          </div>
        ) : (
          <span className="font-medium text-foreground">入口：{report.entry_name}</span>
        )}
        {targetNode && <Badge tone="live">局部至：{displayNodeName(targetNode, targetNode.node_id)}</Badge>}
        {report.event_sample_manual && <Badge tone="warn">手动样本</Badge>}
        {report.event_time && (
          <span className="font-mono text-2xs text-muted-foreground tabular-nums">
            事件时间：{beijingDateTime(report.event_time)}
          </span>
        )}
        <span className="font-mono text-2xs text-muted-foreground tabular-nums">
          取数时间：{beijingDateTime(report.fetched_at)}
        </span>

        <div className="ml-auto flex flex-wrap items-center gap-1">
          <div className="inline-flex flex-wrap items-center gap-0.5 rounded-lg bg-muted p-0.5">
            {(
              [
                ["nodes", `节点出口 (${report.node_results.length})`],
                ["watchlists", `股票池差异 (${report.watchlist_diffs.length})`],
                ["trades", `预览交易 (${report.preview_plans.length}/${report.preview_skips.length})`],
                ["cancels", `预览撤单 (${report.preview_cancels.length})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setTab(key)}
                className={cn(
                  "rounded-md px-2 py-0.5 text-2xs transition-colors",
                  tab === key
                    ? "bg-card font-medium text-foreground shadow-control"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {label}
              </button>
            ))}
          </div>
          <button
            type="button"
            aria-label="关闭试运行结果"
            onClick={onClose}
            className="ml-1 grid size-6 place-items-center rounded-md text-faint hover:bg-accent hover:text-foreground"
          >
            <X className="size-3.5" />
          </button>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-2.5">
        {report.problem && (
          <Banner tone="fail" variant="inline" className="mb-2">
            {report.problem.message}
          </Banner>
        )}

        {tab === "nodes" && (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg bg-inset/55 p-1">
              {report.node_results.map((nr) => {
                const n = graph.nodes.find((x) => x.node_id === nr.node_id);
                const known = nr.status === "succeeded" || nr.status === "partial";
                const isActive = nr.node_id === activeNodeId;
                return (
                  <div
                    key={nr.node_id}
                    ref={(el) => {
                      if (el) nodeRowRefs.current.set(nr.node_id, el);
                      else nodeRowRefs.current.delete(nr.node_id);
                    }}
                    data-active={isActive ? "true" : undefined}
                    className={cn(
                      "flex items-center justify-between gap-2 rounded-md px-2.5 py-1.5 transition-colors",
                      isActive
                        ? "bg-card font-medium text-foreground shadow-control ring-1 ring-primary/40"
                        : "hover:bg-card/65",
                    )}
                  >
                    <button
                      type="button"
                      onClick={() => onFocusNodeId(nr.node_id)}
                      className="flex min-w-0 flex-1 items-center justify-between gap-2 text-left"
                    >
                      <span className="truncate font-medium text-foreground">
                        {displayNodeName(n, nr.node_id)}
                      </span>
                      <span className="shrink-0 font-mono text-2xs text-muted-foreground tabular-nums">
                        输出 {known ? nr.total : "—"} · 跳过 {nr.skipped_total}
                      </span>
                    </button>
                    {onOpenDebugNode && (
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-5 px-1.5 text-[10.5px]"
                        onClick={() => onOpenDebugNode(nr.node_id)}
                      >
                        <Columns3 className="size-3" />
                        三栏
                      </Button>
                    )}
                  </div>
                );
              })}
              {report.node_results.length === 0 && (
                <p className="px-3 py-2.5 text-2xs text-faint">本次试运行无节点输出明细。</p>
              )}
            </div>
            <div className="space-y-2">
              {(activeNodeResult?.position_limit_actions?.length ?? 0) > 0 && (
                <PositionLimitActionsList
                  title="单元总仓位上限预览"
                  actions={activeNodeResult!.position_limit_actions}
                  unitNameOf={(uid) => unitNameById.get(uid) ?? uid}
                />
              )}
              {activePorts.map((pm) => {
                const portDesc = activeNode && pm.port_id ? findPort(activeNode.config, pm.port_id) : undefined;
                const portTitle = portDesc?.label ?? (pm.port_id || "结果");
                const nodeTitle = activeNode
                  ? displayNodeName(activeNode, activeNode.node_id)
                  : activeNodeId;
                return (
                  <div key={pm.port_id || "_terminal"} className="rounded-lg bg-inset/55 p-2.5">
                    <div className="mb-1.5 flex items-center justify-between gap-2 text-2xs font-medium text-muted-foreground">
                      <span className="truncate">
                        {nodeTitle ? `${nodeTitle} · ` : ""}出口：{portTitle}
                      </span>
                      <span className="shrink-0 font-mono tabular-nums">
                        交付 {pm.members.length} · 跳过 {pm.skipped.length}
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {pm.members.map((m, idx) => {
                        const s = subjectParts(m.subject);
                        return (
                          <Badge key={idx} tone="ok" className="gap-1">
                            {s.name && <span className="font-medium text-foreground">{s.name}</span>}
                            <span className="font-mono text-muted-foreground">{s.code}</span>
                          </Badge>
                        );
                      })}
                      {pm.skipped.map((m, idx) => {
                        const s = subjectParts(m.subject);
                        return (
                          <Badge key={`s-${idx}`} tone="warn" title={m.problem?.message} className="gap-1">
                            {s.name && <span className="font-medium">{s.name}</span>}
                            <span className="font-mono">{s.code}</span>
                          </Badge>
                        );
                      })}
                      {pm.members.length === 0 && pm.skipped.length === 0 && (
                        <span className="text-2xs text-faint">该出口无交付或跳过成员</span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {(tab === "watchlists" || (tab === "nodes" && report.watchlist_diffs.length > 0)) && (
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2.5")}>
            {report.watchlist_diffs.map((d) => (
              <div key={`${d.watchlist_id}-${d.occurred_at}`} className="rounded-lg bg-inset/55 px-3 py-2">
                <div className="flex flex-wrap items-center gap-2 font-medium text-foreground">
                  <span>股票池差异：{d.watchlist_name}</span>
                  <Badge tone="mute">{WATCHLIST_WRITE_OP_LABEL[d.operation] ?? d.operation}</Badge>
                  <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                    +{d.joined.length} / -{d.removed.length} / 更新 {d.updated.length} / 不变 {d.unchanged.length}
                  </span>
                </div>
                {d.joined.length > 0 && (
                  <p className="mt-1 text-2xs text-foreground">
                    加入：
                    {d.joined
                      .map((m) =>
                        m.security.name
                          ? `${m.security.name} ${m.security.market}.${m.security.code}`
                          : `${m.security.market}.${m.security.code}`,
                      )
                      .join("、")}
                  </p>
                )}
                {d.removed.length > 0 && (
                  <p className="mt-0.5 text-2xs text-muted-foreground">
                    移出：
                    {d.removed
                      .map((m) =>
                        m.security.name
                          ? `${m.security.name} ${m.security.market}.${m.security.code}`
                          : `${m.security.market}.${m.security.code}`,
                      )
                      .join("、")}
                  </p>
                )}
              </div>
            ))}
            {tab === "watchlists" && report.watchlist_diffs.length === 0 && (
              <p className="text-2xs text-faint">本次试运行无股票池写入变更。</p>
            )}
          </div>
        )}

        {(tab === "trades" || (tab === "nodes" && (report.preview_plans.length > 0 || report.preview_skips.length > 0))) && (
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2.5")}>
            {report.preview_plans.map((p) => (
              <div key={p.plan_id} className="flex flex-wrap items-center gap-2 rounded-lg bg-inset/55 px-3 py-1.5">
                <EnvironmentPill environment={p.environment} />
                <span className="text-foreground">
                  {p.position.security.name && (
                    <span className="mr-1.5 font-medium">{p.position.security.name}</span>
                  )}
                  <span className="font-mono text-muted-foreground">
                    {p.position.security.market}.{p.position.security.code}
                  </span>
                </span>
                <span
                  className={cn(
                    "font-mono font-medium tabular-nums",
                    p.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                  )}
                >
                  {p.side === "buy" ? "买入" : "卖出"} {p.shares} 股 @ {formatPrice(p.limit_price, p.position.security)}
                </span>
                <span className="font-mono text-2xs text-faint tabular-nums">
                  预估费 {yuan(p.estimated_fee)} 元
                </span>
                <span className="text-2xs text-muted-foreground">
                  {unitNameById.get(p.position.unit_id) ?? `单元 ${p.position.unit_id}`}
                </span>
              </div>
            ))}
            {report.preview_skips.map((s) => (
              <div key={s.intent_id} className="flex flex-wrap items-center gap-2 rounded-lg border border-warn-border bg-warn-surface/60 px-3 py-1.5">
                <Badge tone="warn">跳过</Badge>
                <span className="text-foreground">
                  {s.position.security.name && (
                    <span className="mr-1.5 font-medium">{s.position.security.name}</span>
                  )}
                  <span className="font-mono text-muted-foreground">
                    {s.position.security.market}.{s.position.security.code}
                  </span>
                </span>
                <span className="text-2xs text-warn-fg">{s.reason}</span>
              </div>
            ))}
            {tab === "trades" && report.preview_plans.length === 0 && report.preview_skips.length === 0 && (
              <p className="text-2xs text-faint">本次试运行未生成预览交易计划或跳过项。</p>
            )}
          </div>
        )}

        {(tab === "cancels" || (tab === "nodes" && report.preview_cancels.length > 0)) && (
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2.5")}>
            {report.preview_cancels.map((c) => (
              <div key={`${c.node_id}-${c.order_id}`} className="flex flex-wrap items-center gap-2 rounded-lg bg-inset/55 px-3 py-1.5">
                <Badge tone="warn">预览撤单</Badge>
                <span className="text-foreground">
                  {c.security.name && <span className="mr-1.5 font-medium">{c.security.name}</span>}
                  <span className="font-mono text-muted-foreground">
                    {c.security.market}.{c.security.code} · {c.order_id}
                  </span>
                </span>
                <span className="font-mono tabular-nums">余量 {c.remaining_shares} 股</span>
                <span className="text-2xs text-muted-foreground">
                  范围：{c.scope === "current_workflow" ? "仅本工作流" : "单元受管委托"} · {c.message}
                </span>
              </div>
            ))}
            {tab === "cancels" && report.preview_cancels.length === 0 && (
              <p className="text-2xs text-faint">本次试运行无匹配到的待撤在途委托。</p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
