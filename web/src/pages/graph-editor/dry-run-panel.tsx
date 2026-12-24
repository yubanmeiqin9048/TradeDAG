import { useEffect, useMemo, useState } from "react";
import { Play, RotateCcw, X } from "lucide-react";

import {
  api,
  type DryRunEntryReport,
  type DryRunEventSample,
  type DryRunEventSampleInput,
  type DryRunResponse,
  type EventSamplesQuery,
  type TradingMode,
  type Unit,
  type Watchlist,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { formatRatioPct } from "@/lib/format";
import { RESULT_STATUS, RISK_VALIDITY_LABEL, TRADING_MODE_LABEL, UNIT_RISK_OUTCOME_LABEL, type Tone } from "@/lib/labels";

const TRADING_MODE_OPTIONS: readonly [TradingMode, string][] = [
  ["allow_all", TRADING_MODE_LABEL.allow_all],
  ["reduce_only", TRADING_MODE_LABEL.reduce_only],
  ["paused", TRADING_MODE_LABEL.paused],
];
import { ROUTE_INCOMPUTABLE_PORT_ID, type DraftNode, type Graph } from "@/lib/graph";
import { cn } from "@/lib/utils";

import type { Overlay, PortStatOverlay } from "./canvas";
import { Select } from "./inspector-primitives";

export type TriggerSchedule = Extract<DraftNode["config"], { kind: "trigger" }>["schedule"];

export function isEventTrigger(node: DraftNode | undefined): boolean {
  if (!node || node.config.kind !== "trigger") return false;
  return (
    node.config.schedule.mode === "watchlist_event" ||
    node.config.schedule.mode === "order_event" ||
    node.config.schedule.mode === "unit_risk_event"
  );
}

function displayNodeName(node: DraftNode | undefined, fallbackId: string): string {
  if (!node) return fallbackId;
  if (node.name && node.name.trim()) return node.name.trim();
  if (node.config.kind === "trigger" && node.config.name.trim()) return node.config.name.trim();
  return node.node_id;
}

function fmtShortTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const match = iso.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})/);
  if (match) return `${match[1]} ${match[2]}`;
  return iso;
}

function subjectCode(subject: { code?: string; security?: { market: string; code: string; name?: string | null }; market?: string; name?: string | null }): string {
  if ("security" in subject && subject.security) {
    return `${subject.security.market}.${subject.security.code}${subject.security.name ? ` ${subject.security.name}` : ""}`;
  }
  return `${subject.market ?? ""}.${subject.code ?? ""}${subject.name ? ` ${subject.name}` : ""}`;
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
        tone: report.status === "failed" ? "fail" : "live",
        count: r ? `${r.total} 只` : undefined,
      });
    } else if (!covered.has(id)) {
      overlay.set(id, { label: "未参与本次试运行", tone: "mute", quiet: true });
    } else if (r) {
      const [statusLabel, statusTone] = RESULT_STATUS[r.status] ?? [r.status, "mute" as Tone];
      const known = r.status === "succeeded" || r.status === "partial";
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
        label: statusLabel,
        tone: statusTone,
        count: known ? `${r.total} 只` : undefined,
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
  prevTradingMode?: TradingMode;
  newTradingMode?: TradingMode;
  prevCapPct?: string;
  newCapPct?: string;
  currentPosPct?: string;
  overweightPct?: string;
  overweightAmount?: string;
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
  if (
    sched.mode !== "watchlist_event" &&
    sched.mode !== "order_event" &&
    sched.mode !== "unit_risk_event"
  ) {
    return undefined;
  }

  if (selectedSampleId !== "manual") {
    const chosen = realSamples.find((s) => s.sample_id === selectedSampleId) ?? realSamples[0];
    if (chosen) {
      return {
        manual: false,
        sample_id: chosen.sample_id,
        event_time: chosen.event_time,
        watchlist_event: chosen.watchlist_event,
        order_event: chosen.order_event,
        unit_risk_event: chosen.unit_risk_event,
      };
    }
  }

  const code = manualDraft.code.trim() || "600519";
  const market = manualDraft.market;
  const eventTime = manualDraft.eventTime.trim() || new Date().toISOString();

  if (sched.mode === "unit_risk_event") {
    const unitId = manualDraft.unitId || sched.unit_ids?.[0] || units[0]?.unit_id || "u-manual";
    const prevMode = manualDraft.prevTradingMode ?? "allow_all";
    const newMode = manualDraft.newTradingMode ?? "reduce_only";
    const prevCap = manualDraft.prevCapPct?.trim() || "1";
    const newCap = manualDraft.newCapPct?.trim() || "0.5";
    const curPos = manualDraft.currentPosPct?.trim() || "0.7";
    const owPct =
      manualDraft.overweightPct?.trim() ||
      String(Math.max(0, Number((Number(curPos) - Number(newCap)).toFixed(6))));
    const owAmt = manualDraft.overweightAmount?.trim() || "20000";
    return {
      manual: true,
      sample_id: "manual",
      event_time: eventTime,
      unit_risk_event: {
        unit_id: unitId,
        change_kind: sched.change_kind ?? "any_tightening",
        previous_trading_mode: prevMode,
        new_trading_mode: newMode,
        previous_total_position_pct: prevCap,
        new_total_position_pct: newCap,
        current_total_position_pct: curPos,
        overweight_pct: owPct,
        overweight_amount: owAmt,
        event_time: eventTime,
        source_workflow_id: null,
        source_entry_id: null,
        source_run_id: null,
      },
    };
  }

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
    if (
      sched.mode !== "watchlist_event" &&
      sched.mode !== "order_event" &&
      sched.mode !== "unit_risk_event"
    ) {
      return;
    }

    const controller = new AbortController();
    const query: EventSamplesQuery =
      sched.mode === "watchlist_event"
        ? { event_type: "watchlist_event", watchlist_id: sched.watchlist_id, change: sched.change }
        : sched.mode === "unit_risk_event"
          ? {
              event_type: "unit_risk_event",
              unit_ids: sched.unit_ids,
              change_kind: sched.change_kind,
              only_when_overweight: sched.only_when_overweight,
            }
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
        <Badge tone={hasUnsavedChanges ? "warn" : "mute"}>{hasUnsavedChanges ? "草稿" : "正式修订"}</Badge>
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
              {selectedEntryNode?.config.kind === "trigger" &&
              selectedEntryNode.config.schedule.mode === "unit_risk_event" ? (
                <>
                  {units.length > 0 && (
                    <Select
                      size="sm"
                      ariaLabel="样本单元"
                      value={manualDraft.unitId || selectedEntryNode.config.schedule.unit_ids?.[0] || units[0]?.unit_id || ""}
                      options={unitOptions}
                      onChange={(unitId) => onChangeManualDraft({ ...manualDraft, unitId })}
                      className="w-auto min-w-[96px] max-w-[160px]"
                    />
                  )}
                  <Select<TradingMode>
                    size="sm"
                    ariaLabel="样本原交易模式"
                    value={manualDraft.prevTradingMode ?? "allow_all"}
                    options={TRADING_MODE_OPTIONS}
                    onChange={(prevTradingMode) => onChangeManualDraft({ ...manualDraft, prevTradingMode })}
                    className="w-[96px]"
                  />
                  <Select<TradingMode>
                    size="sm"
                    ariaLabel="样本新交易模式"
                    value={manualDraft.newTradingMode ?? "reduce_only"}
                    options={TRADING_MODE_OPTIONS}
                    onChange={(newTradingMode) => onChangeManualDraft({ ...manualDraft, newTradingMode })}
                    className="w-[96px]"
                  />
                  <Input
                    aria-label="样本原上限"
                    value={manualDraft.prevCapPct ?? "1"}
                    onChange={(e) => onChangeManualDraft({ ...manualDraft, prevCapPct: e.target.value })}
                    placeholder="原上限 1"
                    className="h-7 w-20 font-mono text-xs"
                  />
                  <Input
                    aria-label="样本新上限"
                    value={manualDraft.newCapPct ?? "0.5"}
                    onChange={(e) => onChangeManualDraft({ ...manualDraft, newCapPct: e.target.value })}
                    placeholder="新上限 0.5"
                    className="h-7 w-20 font-mono text-xs"
                  />
                  <Input
                    aria-label="样本当前总仓位"
                    value={manualDraft.currentPosPct ?? "0.7"}
                    onChange={(e) => onChangeManualDraft({ ...manualDraft, currentPosPct: e.target.value })}
                    placeholder="当前仓位 0.7"
                    className="h-7 w-20 font-mono text-xs"
                  />
                  <Input
                    aria-label="样本超仓比例"
                    value={manualDraft.overweightPct ?? ""}
                    onChange={(e) => onChangeManualDraft({ ...manualDraft, overweightPct: e.target.value })}
                    placeholder="超仓比例"
                    className="h-7 w-20 font-mono text-xs"
                  />
                  <Input
                    aria-label="样本超仓金额"
                    value={manualDraft.overweightAmount ?? "20000"}
                    onChange={(e) => onChangeManualDraft({ ...manualDraft, overweightAmount: e.target.value })}
                    placeholder="超仓金额"
                    className="h-7 w-20 font-mono text-xs"
                  />
                </>
              ) : (
                <>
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

export function DryRunResultDrawer({
  graph,
  response,
  activeReportIndex,
  onSelectReportIndex,
  focusedNodeId,
  onFocusNodeId,
  onClose,
}: {
  graph: Graph;
  response: DryRunResponse;
  activeReportIndex: number;
  onSelectReportIndex: (index: number) => void;
  focusedNodeId: string | null;
  onFocusNodeId: (nodeId: string) => void;
  onClose: () => void;
}) {
  const report = response.reports[activeReportIndex] ?? response.reports[0];
  const [tab, setTab] = useState<"nodes" | "watchlists" | "trades" | "cancels" | "unit_risks">("nodes");

  if (!report) return null;

  const targetNode = report.target_node_id
    ? graph.nodes.find((n) => n.node_id === report.target_node_id)
    : undefined;
  const activeNodeId =
    focusedNodeId && report.node_results.some((r) => r.node_id === focusedNodeId)
      ? focusedNodeId
      : report.node_results[report.node_results.length - 1]?.node_id ?? null;
  const activePorts = activeNodeId ? (report.port_members ?? {})[activeNodeId] ?? [] : [];

  return (
    <section
      aria-label="试运行结果面板"
      className="flex max-h-[260px] flex-none flex-col border-t border-border bg-card text-xs"
    >
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft bg-inset/60 px-3 py-1.5 sm:px-4">
        <Badge tone={report.source_kind === "draft" ? "warn" : "mute"}>
          {report.source_kind === "draft" ? "草稿" : "正式修订"}
        </Badge>
        <Badge tone={report.status === "succeeded" ? "ok" : report.status === "partial" ? "warn" : "fail"}>
          {report.status === "succeeded" ? "试运行完成" : report.status === "partial" ? "部分完成" : "试运行失败"}
        </Badge>
        {response.mode === "all" ? (
          <div className="flex items-center gap-1">
            {response.reports.map((rep, idx) => (
              <button
                key={rep.entry_id}
                type="button"
                onClick={() => onSelectReportIndex(idx)}
                className={cn(
                  "rounded px-2 py-0.5 text-2xs font-medium",
                  idx === activeReportIndex
                    ? "bg-primary/15 text-foreground"
                    : "text-muted-foreground hover:bg-muted",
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
          <span className="font-mono text-2xs text-muted-foreground">
            事件时间：{fmtShortTime(report.event_time)}
          </span>
        )}
        <span className="font-mono text-2xs text-muted-foreground">
          取数时间：{fmtShortTime(report.fetched_at)}
        </span>

        <div className="ml-auto flex flex-wrap items-center gap-1">
          <div className="inline-flex flex-wrap items-center gap-0.5 rounded-lg bg-overlay/[.06] p-0.5">
            {(
              [
                ["nodes", `节点出口 (${report.node_results.length})`],
                ["watchlists", `股票池差异 (${report.watchlist_diffs.length})`],
                ["trades", `预览交易 (${report.preview_plans.length}/${report.preview_skips.length})`],
                ["cancels", `预览撤单 (${report.preview_cancels.length})`],
                ["unit_risks", `预览控仓 (${report.preview_unit_risks?.length ?? 0})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setTab(key)}
                className={cn(
                  "rounded-md px-2 py-0.5 text-2xs transition-colors",
                  tab === key
                    ? "bg-card font-medium text-foreground shadow-xs ring-1 ring-border"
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
            className="ml-1 grid size-6 place-items-center rounded-md text-faint hover:bg-muted hover:text-foreground"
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
            <div className="space-y-1">
              {report.node_results.map((nr) => {
                const n = graph.nodes.find((x) => x.node_id === nr.node_id);
                return (
                  <button
                    key={nr.node_id}
                    type="button"
                    onClick={() => onFocusNodeId(nr.node_id)}
                    className={cn(
                      "flex w-full items-center justify-between rounded-md border px-2.5 py-1.5 text-left",
                      nr.node_id === activeNodeId
                        ? "border-primary/50 bg-primary/5"
                        : "border-border-soft hover:bg-muted/50",
                    )}
                  >
                    <span className="font-medium text-foreground">{displayNodeName(n, nr.node_id)}</span>
                    <span className="font-mono text-2xs text-muted-foreground">
                      输出 {nr.total} · 跳过 {nr.skipped_total}
                    </span>
                  </button>
                );
              })}
              {report.node_results.length === 0 && (
                <p className="text-2xs text-faint">本次试运行无节点输出明细。</p>
              )}
            </div>
            <div className="space-y-2">
              {activePorts.map((pm) => (
                <div key={pm.port_id || "_terminal"} className="rounded-md border border-border-soft p-2">
                  <div className="mb-1 flex items-center justify-between text-2xs font-medium text-muted-foreground">
                    <span>出口：{pm.port_id || "结果"}</span>
                    <span>
                      交付 {pm.members.length} · 跳过 {pm.skipped.length}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {pm.members.map((m, idx) => (
                      <Badge key={idx} tone="ok">
                        {subjectCode(m.subject)}
                      </Badge>
                    ))}
                    {pm.skipped.map((m, idx) => (
                      <Badge key={`s-${idx}`} tone="warn" title={m.problem?.message}>
                        {subjectCode(m.subject)}
                      </Badge>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {(tab === "watchlists" || (tab === "nodes" && report.watchlist_diffs.length > 0)) && (
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2")}>
            {report.watchlist_diffs.map((d) => (
              <div key={`${d.watchlist_id}-${d.occurred_at}`} className="rounded-md border border-border-soft p-2">
                <div className="flex items-center gap-2 font-medium text-foreground">
                  <span>股票池差异：{d.watchlist_name}</span>
                  <Badge tone="mute">{d.operation}</Badge>
                  <span className="font-mono text-2xs text-muted-foreground">
                    +{d.joined.length} / -{d.removed.length} / 更新 {d.updated.length} / 不变 {d.unchanged.length}
                  </span>
                </div>
                {d.joined.length > 0 && (
                  <p className="mt-1 font-mono text-2xs text-ok-fg">
                    加入：{d.joined.map((m) => `${m.security.market}.${m.security.code}`).join("、")}
                  </p>
                )}
                {d.removed.length > 0 && (
                  <p className="mt-0.5 font-mono text-2xs text-fail-fg">
                    移出：{d.removed.map((m) => `${m.security.market}.${m.security.code}`).join("、")}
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
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2")}>
            {report.preview_plans.map((p) => (
              <div key={p.plan_id} className="flex flex-wrap items-center gap-2 rounded-md border border-border-soft px-2.5 py-1.5">
                <Badge tone="live">预览计划</Badge>
                <span className="font-mono text-foreground">
                  {p.position.security.market}.{p.position.security.code}
                </span>
                <span>{p.side === "buy" ? "买入" : "卖出"} {p.shares} 股 @ {p.limit_price}</span>
                <span className="text-2xs text-muted-foreground">单元 {p.position.unit_id}</span>
              </div>
            ))}
            {report.preview_skips.map((s) => (
              <div key={s.intent_id} className="flex flex-wrap items-center gap-2 rounded-md border border-border-soft px-2.5 py-1.5">
                <Badge tone="warn">跳过</Badge>
                <span className="font-mono text-foreground">
                  {s.position.security.market}.{s.position.security.code}
                </span>
                <span className="text-2xs text-muted-foreground">{s.reason}</span>
              </div>
            ))}
            {tab === "trades" && report.preview_plans.length === 0 && report.preview_skips.length === 0 && (
              <p className="text-2xs text-faint">本次试运行未生成预览交易计划或跳过项。</p>
            )}
          </div>
        )}

        {(tab === "cancels" || (tab === "nodes" && report.preview_cancels.length > 0)) && (
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2")}>
            {report.preview_cancels.map((c) => (
              <div key={`${c.node_id}-${c.order_id}`} className="flex flex-wrap items-center gap-2 rounded-md border border-border-soft px-2.5 py-1.5">
                <Badge tone="warn">预览撤单</Badge>
                <span className="font-mono text-foreground">
                  {c.security.market}.{c.security.code} · {c.order_id}
                </span>
                <span>余量 {c.remaining_shares} 股</span>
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

        {(tab === "unit_risks" || (tab === "nodes" && (report.preview_unit_risks?.length ?? 0) > 0)) && (
          <div className={cn("space-y-1.5", tab === "nodes" && "mt-3 border-t border-border-soft pt-2")}>
            {(report.preview_unit_risks ?? []).map((item, idx) => {
              const [outcomeLabel, outcomeTone] = UNIT_RISK_OUTCOME_LABEL[item.outcome] ?? [item.outcome, "mute" as Tone];
              const capText =
                item.total_position_pct != null ? `上限 ${formatRatioPct(item.total_position_pct)}` : "不收紧上限";
              const effCapText = formatRatioPct(item.effective_total_position_pct);
              return (
                <div
                  key={`${item.node_id}-${item.unit_id}-${idx}`}
                  className="flex flex-wrap items-center gap-2 rounded-md border border-border-soft px-2.5 py-1.5"
                >
                  <Badge tone={outcomeTone}>{outcomeLabel}</Badge>
                  <span className="font-mono text-foreground">{item.unit_id}</span>
                  <span>
                    拟写入：{TRADING_MODE_LABEL[item.trading_mode]} / {capText} / {RISK_VALIDITY_LABEL[item.validity]}
                  </span>
                  {item.effective_trading_mode && (
                    <span className="text-2xs text-muted-foreground">
                      预计生效：{TRADING_MODE_LABEL[item.effective_trading_mode]} / {effCapText}
                    </span>
                  )}
                  {item.reason && <span className="text-2xs text-faint">{item.reason}</span>}
                </div>
              );
            })}
            {tab === "unit_risks" && (report.preview_unit_risks?.length ?? 0) === 0 && (
              <p className="text-2xs text-faint">本次试运行无单元控仓预览记录。</p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
