import { Link } from "@tanstack/react-router";
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  ChevronRight,
  GitFork,
  X,
} from "lucide-react";
import type { ReactNode, RefObject } from "react";

import { ApiError } from "@/shared/api/client";
import {
  type FormulaSnapshot,
  type GraphNode,
  type MemberTrace,
  type NodeResult,
  type Plan,
  type Run,
  type Subject,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { PeekLink } from "@/shared/components/quick-peek";
import { PositionLimitActionsList } from "@/shared/components/position-limit-actions";
import { SecurityLabel } from "@/shared/components/security-label";
import { beijingTime, formatPrice, shares, shortId, yuan } from "@/shared/lib/format";
import {
  calcPortRatioPercent,
  formatPortRatio,
  pipelineStepLabel,
  resultCountText,
  SIDE,
  TRADE_ACTION_LABEL,
  type Tone,
} from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { Tip } from "@/shared/ui/tooltip";

import { KindIcon } from "@/features/workflow-editor/canvas";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  SET_STAT_LABELS,
  type Graph,
  type RunBranch,
} from "@/features/workflow-editor/lib/graph";
import { unitLabel } from "@/features/workflow-editor/lib/node-summary";
import {
  BranchSelect,
  PLAN_OUTCOME,
  skipLabel,
  type NodeSkip,
  type RunDrawerState,
} from "./run-history";
import { Members, outputPortLabel, PollStatus } from "./run-members";
import { MemberTracePanel, type NodeCatalog } from "./run-stock-trace";
import { blockingTarget } from "./workflow-navigation";

export interface DescribedNodeResult {
  statusLabel: string;
  statusTone: Tone;
  badgeLabel: string;
  badgeTone: Tone;
  known: boolean;
  node: GraphNode | undefined;
  tradeAction: "buy" | "sell" | "rebalance" | undefined;
  kind: GraphNode["config"]["kind"] | undefined;
  independent: boolean;
  trade: boolean;
  outcome: string | undefined;
  outcomeTone: "mute" | "ok" | "warn" | "info" | "fail";
  summary: string | undefined;
  plans: Plan[];
  skips: NodeSkip[];
  attention: boolean;
}

export interface SwimlaneStepMeta {
  branchPortId?: string;
  portResult?: NodeResult["ports"][number];
  portLabel?: string;
  isRouteOutlet: boolean;
  portKnown: boolean;
  countText: number | string;
  ratio?: string;
  dotTone: Tone;
}

export function RunDetailDrawer({
  drawerOpen,
  drawerPanelRef,
  drawerState,
  setDrawerState,
  drawerWide,
  drawerWidthToggle,
  drawerResult,
  drawerResultId,
  drawerPortId,
  drawerMeta,
  drawerIndex,
  run,
  tone,
  runStatusLabel,
  entryDisplayName,
  ok,
  list,
  overviewFilter,
  overviewList,
  attentionResults,
  results,
  graph,
  nodes,
  branches,
  activeBranch,
  activeBranchName,
  branchList,
  branchLabel,
  selectBranch,
  kindName,
  kindOf,
  catalog,
  describeResult,
  describeSwimlaneStep,
  openDrawerFor,
  handleDrawerPortChange,
  runSnapshots,
  tracedKey,
  tracedSubject,
  setTracedSubject,
  traceExpanded,
  setTraceExpanded,
  activeTrace,
  memberTraceQuery,
}: {
  drawerOpen: boolean;
  drawerPanelRef: RefObject<HTMLDivElement | null>;
  drawerState: RunDrawerState;
  setDrawerState: (next: RunDrawerState) => void;
  drawerWide: boolean;
  drawerWidthToggle: ReactNode;
  drawerResult?: NodeResult;
  drawerResultId?: string;
  drawerPortId?: string;
  drawerMeta?: DescribedNodeResult;
  drawerIndex: number;
  run: Run;
  tone: Tone;
  runStatusLabel: string;
  entryDisplayName: string;
  ok: number;
  list: NodeResult[];
  overviewFilter: "all" | "attention";
  overviewList: NodeResult[];
  attentionResults: NodeResult[];
  results: { isPending: boolean; data?: unknown; error: ApiError | null };
  graph: Graph;
  nodes: GraphNode[];
  branches: RunBranch[];
  activeBranch?: RunBranch;
  activeBranchName?: string;
  branchList: NodeResult[];
  branchLabel: (branch: RunBranch, idx: number) => string;
  selectBranch: (branchId: string) => void;
  kindName: (kind: string) => string;
  kindOf: (nodeId: string) => string;
  catalog: NodeCatalog;
  describeResult: (r: NodeResult) => DescribedNodeResult;
  describeSwimlaneStep: (r: NodeResult, meta: DescribedNodeResult) => SwimlaneStepMeta;
  openDrawerFor: (rid: string, portId?: string) => void;
  handleDrawerPortChange: (nextPortId: string) => void;
  runSnapshots?: FormulaSnapshot[];
  tracedKey: string;
  tracedSubject?: Subject;
  setTracedSubject: (next?: Subject) => void;
  traceExpanded: boolean;
  setTraceExpanded: (next: boolean) => void;
  activeTrace?: MemberTrace;
  memberTraceQuery: { isLoading: boolean; error: ApiError | null };
}) {
  return (
    <>
      {drawerOpen && (
        <div
          ref={drawerPanelRef}
          role="dialog"
          aria-modal="false"
          aria-label={
            drawerState.mode === "overview"
              ? "本轮节点总览"
              : `${kindOf(drawerResult?.node_id ?? "")} · 成员明细`
          }
          tabIndex={-1}
          onKeyDown={(e) => {
            if (e.key === "Escape" && !e.defaultPrevented) {
              e.stopPropagation();
              setDrawerState({ mode: "closed" });
            }
          }}
          className={cn(
            "flex h-full flex-none flex-col overflow-hidden bg-card text-card-foreground transition-[width] duration-200 focus:outline-none motion-reduce:transition-none",
            drawerWide
              ? "absolute inset-y-0 right-0 z-30 w-[min(1040px,calc(100%-12px))] border-l border-border shadow-popover 2xl:w-[min(1160px,calc(100%-16px))]"
              : "absolute inset-y-0 right-0 z-30 w-[min(580px,calc(100%-12px))] border-l border-border shadow-popover xl:static xl:inset-auto xl:z-auto xl:w-[480px] xl:border-border-soft xl:shadow-none 2xl:w-[620px]",
          )}
        >
          {drawerState.mode === "overview" ? (
            <>
              <div className="flex flex-none items-start gap-3 border-b border-border-soft bg-card px-3 py-2.5 sm:px-5 sm:py-3">
                <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-[15px] leading-snug font-semibold text-foreground">本轮节点总览</h3>
                      <Badge tone={tone}>
                        {runStatusLabel}
                      </Badge>
                    </div>
                    <p className="mt-0.5 font-mono text-2xs text-muted-foreground tabular-nums">
                      入口 {entryDisplayName} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(run.deadline)} · {ok}/{list.length}
                    </p>
                  </div>
                  <div className="flex flex-none items-center gap-1.5">
                    {attentionResults.length > 0 && (
                      <Tabs
                        value={overviewFilter}
                        onValueChange={(next) =>
                          setDrawerState({ mode: "overview", filter: next as "all" | "attention" })
                        }
                      >
                        <TabsList aria-label="总览筛选" className="h-7 p-0.5">
                          <TabsTrigger value="all" className="h-6 px-2.5 py-0 text-2xs">
                            全部 {list.length}
                          </TabsTrigger>
                          <TabsTrigger value="attention" className="h-6 px-2.5 py-0 text-2xs">
                            需关注 {attentionResults.length}
                          </TabsTrigger>
                        </TabsList>
                      </Tabs>
                    )}
                    {drawerWidthToggle}
                    <button
                      type="button"
                      aria-label="关闭抽屉"
                      onClick={() => setDrawerState({ mode: "closed" })}
                      className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    >
                      <X className="size-4" />
                    </button>
                  </div>
                </div>
              </div>
              <div className="flex min-h-0 flex-1 flex-col overflow-auto bg-background">
                {results.isPending && !results.data ? (
                  <div className="flex flex-col gap-2.5 p-5">
                    <Skeleton className="h-14 w-full rounded-lg" />
                    <Skeleton className="h-14 w-full rounded-lg" />
                    <Skeleton className="h-14 w-full rounded-lg" />
                  </div>
                ) : overviewList.length > 0 ? (
                  <ul aria-label="本轮节点总览" className="divide-y divide-border-soft bg-card">
                    {overviewList.map((r) => {
                      const meta = describeResult(r);
                      const customDeadline = r.deadline !== run.deadline;
                      return (
                        <li
                          key={r.result_id}
                          data-overview-result={r.result_id}
                          className={cn(
                            "group flex flex-col gap-2 px-3 py-2.5 transition-colors hover:bg-inset/45 sm:px-5 sm:py-3",
                            meta.attention && "bg-inset",
                          )}
                        >
                          <button
                            type="button"
                            aria-label={`查看${kindOf(r.node_id)}成员`}
                            onClick={() => openDrawerFor(r.result_id)}
                            className="flex w-full flex-wrap items-center gap-x-2.5 gap-y-1.5 rounded-md text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                          >
                            {meta.kind && <KindIcon kind={meta.kind} action={meta.tradeAction} className="size-6 flex-none" />}
                            <span className="flex-none text-xs font-semibold text-foreground">
                              {kindOf(r.node_id)}
                            </span>
                            {meta.summary && (
                              <span className="min-w-0 flex-1 truncate text-2xs text-muted-foreground">
                                {meta.summary}
                              </span>
                            )}
                            <div className="ml-auto flex flex-none items-center gap-2 font-mono tabular-nums">
                              <Badge tone={meta.badgeTone}>
                                {meta.badgeLabel}
                              </Badge>
                              {(customDeadline || r.deadline_reason) && (
                                <span className="text-2xs whitespace-nowrap text-faint">
                                  截止 {beijingTime(r.deadline)}
                                  {r.deadline_reason ? `（${r.deadline_reason}）` : ""}
                                </span>
                              )}
                              {meta.known ? (
                                <>
                                  <span className="text-2xs font-semibold text-foreground">
                                    {meta.kind
                                      ? resultCountText(
                                          meta.kind,
                                          {
                                            total: r.total,
                                            skipped_total: 0,
                                          },
                                          undefined,
                                          meta.tradeAction,
                                        )
                                      : r.total}
                                  </span>
                                  {!!r.skipped_total && (
                                    <span className="rounded-md bg-muted px-1.5 py-0.5 text-2xs text-body">
                                      {meta.independent ? "不可计算" : "跳过"} {r.skipped_total}
                                    </span>
                                  )}
                                </>
                              ) : (
                                <>
                                  <span className="text-2xs text-faint">—</span>
                                  {!!r.skipped_total && (
                                    <span className="rounded-md bg-muted px-1.5 py-0.5 text-2xs text-body">
                                      跳过 {r.skipped_total}
                                    </span>
                                  )}
                                </>
                              )}
                              <ChevronRight aria-hidden className="size-3.5 text-faint transition-transform group-hover:translate-x-0.5 group-hover:text-foreground" />
                            </div>
                          </button>

                          {r.ports.length > 1 && (
                            <div className="flex flex-wrap items-center gap-1.5 pl-8.5">
                              {r.ports.map((p) => {
                                const connected = graph.edges.some(
                                  (e) => e.kind === "data" && e.source_node_id === r.node_id && e.source_port_id === p.port_id,
                                );
                                const portKnown = p.status === "succeeded" || p.status === "partial";
                                const ratio = formatPortRatio(
                                  calcPortRatioPercent(p.total, r.input_total, portKnown),
                                );
                                const isIncompWarn =
                                  p.port_id === ROUTE_INCOMPUTABLE_PORT_ID && portKnown && p.total > 0;
                                return (
                                  <button
                                    key={p.port_id}
                                    type="button"
                                    onClick={() => openDrawerFor(r.result_id, p.port_id)}
                                    className={cn(
                                      "inline-flex h-6 items-center gap-1.5 rounded-md border px-2 text-2xs transition-colors hover:border-border hover:bg-accent/55 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                                      isIncompWarn
                                        ? "border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80"
                                        : portKnown && p.total === 0
                                          ? "border-border-soft bg-inset/50 text-faint opacity-75"
                                          : "border-border-soft bg-inset/70 text-body",
                                    )}
                                  >
                                    <span>
                                      {outputPortLabel(meta.node, p.port_id)}
                                      {!connected ? "（未连接）" : ""}
                                    </span>
                                    <span className="font-mono font-semibold tabular-nums">
                                      {portKnown ? p.total : "—"}
                                    </span>
                                    {portKnown && r.input_total > 0 && ratio !== "—" && (
                                      <span className="font-mono text-[10px] text-faint tabular-nums">{ratio}</span>
                                    )}
                                  </button>
                                );
                              })}
                            </div>
                          )}

                          {(r.position_limit_actions?.length ?? 0) > 0 && (
                            <div className="pl-8.5">
                              <PositionLimitActionsList
                                actions={r.position_limit_actions}
                                unitNameOf={(uid) => unitLabel(uid, catalog)}
                              />
                            </div>
                          )}

                          {(meta.outcome || meta.skips.length > 0) && (
                            <div className="flex flex-col gap-1.5 pl-8.5 text-2xs">
                              {meta.outcome && (
                                <span
                                  className={cn(
                                    "inline-flex items-center gap-1.5 leading-relaxed",
                                    meta.outcomeTone === "fail" && "font-medium text-fail-fg",
                                    meta.outcomeTone === "warn" && "font-medium text-warn-fg",
                                    meta.outcomeTone === "ok" && "font-medium text-body",
                                    meta.outcomeTone === "info" && "font-medium text-foreground",
                                    meta.outcomeTone === "mute" && "text-muted-foreground",
                                  )}
                                >
                                  {meta.outcomeTone === "ok" && <StatusDot tone="ok" className="flex-none" />}
                                  <span>{meta.outcome}</span>
                                </span>
                              )}
                              {meta.skips.length > 0 && (
                                <div className="flex flex-wrap gap-1.5">
                                  {meta.skips.map((skip) => {
                                    const id = skip.blocking_plan_id ?? skip.blocking_order_id;
                                    const label = skipLabel(skip, catalog);
                                    return id ? (
                                      <Tip key={skip.intent_id} content={`跳转到阻挡项 ${id}`}>
                                        <Link
                                          {...blockingTarget(id, !!skip.blocking_plan_id)}
                                          className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                                        >
                                          <span>{label} {shortId(id, skip.blocking_plan_id ? "P-" : "O-")}</span>
                                          <ArrowUpRight aria-hidden className="size-3 shrink-0" />
                                        </Link>
                                      </Tip>
                                    ) : (
                                      <span
                                        key={skip.intent_id}
                                        className="inline-flex items-center rounded-md border border-border-soft bg-inset px-2 py-0.5 text-2xs text-body"
                                      >
                                        {label}
                                      </span>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <div className="p-6">
                    <PollStatus poll={{ error: results.error, loading: results.isPending }} compact empty="该轮次尚无节点结果" count={overviewList.length} />
                  </div>
                )}
              </div>
            </>
          ) : drawerResult && drawerMeta ? (
            <>
              <div className="flex h-10 flex-none items-center gap-1.5 border-b border-border-soft bg-inset/50 px-3 sm:gap-2 sm:px-4">
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="返回节点总览"
                  className="-ml-1.5 h-7 flex-none px-1.5 text-2xs text-muted-foreground hover:text-foreground sm:px-2"
                  onClick={() => {
                    setTraceExpanded(false);
                    setDrawerState({ mode: "overview", filter: "all" });
                  }}
                >
                  <ArrowLeft className="size-3.5" />
                  <span className="hidden sm:inline">总览</span>
                </Button>
                {(branchList.length > 1 || branches.length > 1) ? (
                  <>
                    <span className="h-3.5 w-px flex-none bg-border-soft" aria-hidden />
                    {branches.length > 1 && activeBranch && (
                      <div className="flex flex-none items-center">
                        <BranchSelect
                          ariaLabel="切换抽屉分支"
                          value={activeBranch.id}
                          branches={branches}
                          labelOf={branchLabel}
                          onValueChange={selectBranch}
                        />
                      </div>
                    )}
                    <nav
                      aria-label="抽屉步骤切换"
                      onWheel={(e) => {
                        if (e.deltaY !== 0 && !e.ctrlKey && !e.metaKey) {
                          e.currentTarget.scrollLeft += e.deltaY;
                        }
                      }}
                      className="flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
                    >
                      {branchList.map((r, idx) => {
                        const active = r.result_id === drawerResultId;
                        const itemMeta = describeResult(r);
                        const step = describeSwimlaneStep(r, itemMeta);
                        return (
                          <div key={r.result_id} className="flex flex-none items-center gap-0.5">
                            {idx > 0 && <ChevronRight aria-hidden className="size-3 text-faint/60" />}
                            <Tip
                              content={
                                <div className="flex flex-col gap-0.5">
                                  <div className="font-semibold">
                                    {kindOf(r.node_id)}
                                    {step.portLabel ? ` · ${step.portLabel}` : itemMeta.summary ? ` · ${itemMeta.summary}` : ""}
                                  </div>
                                  <div className="text-muted-foreground">
                                    {itemMeta.badgeLabel}
                                    {step.portResult && step.portKnown
                                      ? ` · 本出口 ${step.portResult.total}${step.ratio && step.ratio !== "—" ? `（${step.ratio}）` : ""}`
                                      : itemMeta.known && itemMeta.kind
                                        ? ` · ${resultCountText(itemMeta.kind, r, itemMeta.independent ? "不可计算" : undefined)}`
                                        : ""}
                                  </div>
                                  {itemMeta.outcome && <div className="text-body">{itemMeta.outcome}</div>}
                                </div>
                              }
                            >
                              <button
                                type="button"
                                aria-current={active ? "step" : undefined}
                                onClick={() => openDrawerFor(r.result_id, step.branchPortId)}
                                className={cn(
                                  "inline-flex h-6.5 items-center gap-1.5 rounded-md px-2 text-2xs whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                                  active
                                    ? "bg-card font-medium text-foreground shadow-control ring-1 ring-border"
                                    : "text-muted-foreground hover:bg-card/70 hover:text-foreground",
                                )}
                              >
                                <StatusDot tone={step.dotTone} />
                                {step.isRouteOutlet ? (
                                  <>
                                    <GitFork aria-hidden className="size-3 shrink-0 text-faint" />
                                    <span className="max-w-[136px] truncate">{step.portLabel}</span>
                                  </>
                                ) : (
                                  <span>{pipelineStepLabel(itemMeta.kind, itemMeta.known, kindOf(r.node_id), itemMeta.tradeAction)}</span>
                                )}
                                <span className="font-mono text-2xs font-semibold tabular-nums">
                                  {step.countText}
                                </span>
                              </button>
                            </Tip>
                          </div>
                        );
                      })}
                    </nav>
                    <div className="flex flex-none items-center gap-0.5">
                      <Tip content="上一节点">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="size-6.5 p-0"
                          aria-label="上一节点"
                          disabled={drawerIndex <= 0}
                          onClick={() => {
                            if (drawerIndex <= 0) return;
                            const prev = branchList[drawerIndex - 1]!;
                            openDrawerFor(prev.result_id, activeBranch?.routePorts?.[prev.node_id]);
                          }}
                        >
                          <ArrowLeft />
                        </Button>
                      </Tip>
                      <Tip content="下一节点">
                        <Button
                          size="sm"
                          variant="ghost"
                          className="size-6.5 p-0"
                          aria-label="下一节点"
                          disabled={drawerIndex < 0 || drawerIndex >= branchList.length - 1}
                          onClick={() => {
                            if (drawerIndex < 0 || drawerIndex >= branchList.length - 1) return;
                            const next = branchList[drawerIndex + 1]!;
                            openDrawerFor(next.result_id, activeBranch?.routePorts?.[next.node_id]);
                          }}
                        >
                          <ArrowRight />
                        </Button>
                      </Tip>
                    </div>
                  </>
                ) : (
                  <div className="flex-1" />
                )}

                <span className="h-3.5 w-px flex-none bg-border-soft" aria-hidden />
                {drawerWidthToggle}
                <button
                  type="button"
                  aria-label="关闭抽屉"
                  onClick={() => setDrawerState({ mode: "closed" })}
                  className="grid size-7 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <X className="size-4" />
                </button>
              </div>

              <div className="flex-none border-b border-border-soft bg-card px-3 py-2 sm:px-5 sm:py-2.5">
                <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 sm:gap-x-5 sm:gap-y-2">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      {drawerMeta.kind && (
                        <KindIcon kind={drawerMeta.kind} action={drawerMeta.tradeAction} className="size-6 flex-none" />
                      )}
                      <h3 className="text-[15px] leading-snug font-semibold text-foreground">
                        {kindOf(drawerResult.node_id)} · 成员明细
                      </h3>
                      <Badge tone={drawerMeta.badgeTone}>
                        {drawerMeta.badgeLabel}
                      </Badge>
                    </div>
                    <p className="mt-0.5 truncate text-2xs text-muted-foreground">
                      {branches.length > 1 && activeBranchName ? `${activeBranchName} · ` : ""}
                      步骤 {String(Math.max(drawerIndex, 0) + 1).padStart(2, "0")}/{String(branchList.length).padStart(2, "0")} · 轮次 {shortId(run.run_id, "#")} · 截止 {beijingTime(drawerResult.deadline)}
                      {drawerResult.deadline_reason ? `（${drawerResult.deadline_reason}）` : ""}
                      {drawerMeta.summary ? ` · ${drawerMeta.summary}` : ""}
                    </p>
                  </div>

                  <div className="flex flex-none flex-wrap items-center divide-x divide-border-soft text-right">
                    {drawerMeta.known && (
                      <div className="pr-3">
                        <span className="block text-[10.5px] text-faint">输入成员</span>
                        <b className="font-mono text-xs font-semibold text-foreground tabular-nums">
                          {drawerResult.input_total}
                        </b>
                      </div>
                    )}
                    {(() => {
                      const scopedPortId =
                        branches.length > 1 ? activeBranch?.routePorts?.[drawerResult.node_id] : undefined;
                      const scopedActive = Boolean(scopedPortId && (!drawerPortId || drawerPortId === scopedPortId));
                      const scopedPort = scopedActive
                        ? drawerResult.ports.find((p) => p.port_id === scopedPortId)
                        : undefined;
                      const scopedKnown = scopedPort
                        ? scopedPort.status === "succeeded" || scopedPort.status === "partial"
                        : false;
                      const scopedRatio =
                        scopedPort && scopedKnown
                          ? formatPortRatio(calcPortRatioPercent(scopedPort.total, drawerResult.input_total, scopedKnown))
                          : undefined;
                      return (
                        <div className={cn(drawerMeta.known && "pl-3", (drawerMeta.kind === "route" || drawerMeta.kind === "sort" || (drawerResult.skipped_total ?? 0) > 0 || drawerMeta.trade) && "pr-3")}>
                          <span className="block text-[10.5px] text-faint">
                            {scopedPort ? "本出口输出" : "输出成员"}
                          </span>
                          <b className="font-mono text-xs font-semibold text-foreground tabular-nums">
                            {scopedPort
                              ? scopedKnown
                                ? `${scopedPort.total}${scopedRatio && scopedRatio !== "—" ? `（${scopedRatio}）` : ""}`
                                : "—"
                              : drawerMeta.known
                                ? drawerMeta.kind
                                  ? resultCountText(drawerMeta.kind, {
                                      total: drawerResult.total,
                                      skipped_total: 0,
                                    })
                                  : drawerResult.total
                                : "—"}
                          </b>
                        </div>
                      );
                    })()}
                    {(drawerMeta.kind === "route" || drawerMeta.kind === "sort" || (drawerResult.skipped_total ?? 0) > 0) && (
                      <div className={cn("pl-3", drawerMeta.trade && "pr-3")}>
                        <span className="block text-[10.5px] text-faint">不可计算</span>
                        <b className={cn("font-mono text-xs font-semibold tabular-nums", (drawerResult.skipped_total ?? 0) > 0 ? "text-body" : "text-muted-foreground")}>
                          {drawerResult.skipped_total ?? 0}
                        </b>
                      </div>
                    )}
                    {drawerMeta.trade && (
                      <div className="pl-3">
                        <span className="block text-[10.5px] text-faint">执行跳过</span>
                        <b className={cn("font-mono text-xs font-semibold tabular-nums", drawerMeta.skips.length > 0 ? "text-body" : "text-muted-foreground")}>
                          {drawerMeta.skips.length}
                        </b>
                      </div>
                    )}
                  </div>
                </div>

                {(drawerResult.set_stats?.length ?? 0) > 0 && (
                  <div className="mt-2.5 flex flex-wrap gap-1.5" aria-label="集合统计汇总">
                    {drawerResult.set_stats.map((st, idx) => (
                      <div
                        key={`${st.label || st.stat}-${idx}`}
                        className="inline-flex items-center gap-1.5 rounded border border-border bg-muted/30 px-2 py-1 text-2xs"
                      >
                        <span className="font-medium text-foreground">
                          {st.label || SET_STAT_LABELS[st.stat] || st.stat}
                        </span>
                        <span className="font-mono tabular-nums text-body">
                          {st.value != null
                            ? st.stat === "match_ratio"
                              ? `${(st.value * 100).toFixed(1)}%`
                              : st.value.toFixed(4).replace(/\.?0+$/, "")
                            : st.stat === "share_of_sum" && !st.problem
                              ? "按股占比"
                              : "不可计算"}
                        </span>
                        <span className="text-faint tabular-nums">
                          有效 {st.valid_count} / 缺失 {st.missing_count}
                          {st.denominator != null ? ` · 分母 ${st.denominator}` : ""}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {(drawerMeta.outcome || drawerMeta.skips.length > 0) && (
                  <div className="mt-2.5 flex flex-col gap-1.5">
                    {drawerMeta.outcome && (
                      drawerMeta.outcomeTone === "ok" ? (
                        <Banner tone="mute" variant="inline" icon={false}>
                          <span className="inline-flex items-center gap-1.5 font-medium text-body">
                            <StatusDot tone="ok" />
                            {drawerMeta.outcome}
                          </span>
                        </Banner>
                      ) : (
                        <Banner
                          tone={
                            drawerMeta.outcomeTone === "fail"
                              ? "fail"
                              : drawerMeta.outcomeTone === "warn"
                                ? "warn"
                                : drawerMeta.outcomeTone === "info"
                                  ? "info"
                                  : "mute"
                          }
                          variant="inline"
                        >
                          {drawerMeta.outcome}
                        </Banner>
                      )
                    )}
                    {drawerMeta.plans.length > 0 && (
                      <div className="divide-y divide-border-soft overflow-hidden rounded-lg border border-border-soft bg-inset/55">
                        {drawerMeta.plans.map((plan) => (
                          <div
                            key={plan.plan_id}
                            className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2.5 py-1.5 text-2xs"
                          >
                            <EnvironmentPill environment={plan.environment} />
                            <PeekLink
                              target={{ kind: "unit", id: plan.position.unit_id }}
                              className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                            >
                              {unitLabel(plan.position.unit_id, catalog)}
                            </PeekLink>
                            <span className="text-body">
                              {TRADE_ACTION_LABEL[plan.action ?? plan.side]}→
                              <span className={plan.side === "buy" ? "font-semibold text-buy-fg" : "font-semibold text-sell-fg"}>
                                {SIDE[plan.side]}
                              </span>{" "}
                              <SecurityLabel security={plan.position.security} />
                            </span>
                            <span className="font-mono text-muted-foreground tabular-nums">
                              {shares(plan.current_shares ?? 0)}→{shares(plan.target_shares ?? plan.shares)} 股（差额{" "}
                              {(plan.delta_shares ?? 0) >= 0 ? "+" : ""}
                              {shares(plan.delta_shares ?? plan.shares)}） · {formatPrice(plan.limit_price, plan.position.security)} 元 ×{" "}
                              {shares(plan.shares)} 股 · 费 {yuan(plan.estimated_fee)} 元
                            </span>
                            {(plan.source_node_ids?.length ?? 0) > 1 && (
                              <span className="text-2xs text-muted-foreground">
                                合并来源：{plan.source_node_ids.join("、")}
                              </span>
                            )}
                            <div className="ml-auto flex items-center gap-1.5">
                              <Badge
                                tone={
                                  plan.status === "submitted"
                                    ? "ok"
                                    : plan.status === "pending"
                                      ? "warn"
                                      : plan.status === "authorized"
                                        ? "live"
                                        : "mute"
                                }
                              >
                                {PLAN_OUTCOME[plan.status]}
                              </Badge>
                              <PeekLink
                                target={{ kind: "plan", id: plan.plan_id }}
                                className="inline-flex items-center gap-0.5 font-mono text-2xs text-info-fg hover:underline"
                              >
                                {shortId(plan.plan_id, "P-")}
                                <ArrowUpRight aria-hidden className="size-3" />
                              </PeekLink>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                    {drawerMeta.skips.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {drawerMeta.skips.map((skip) => {
                          const id = skip.blocking_plan_id ?? skip.blocking_order_id;
                          const label = skipLabel(skip, catalog);
                          return id ? (
                            <Link
                              key={skip.intent_id}
                              {...blockingTarget(id, !!skip.blocking_plan_id)}
                              className="inline-flex items-center gap-1 rounded-md border border-border-soft bg-inset px-2 py-1 text-2xs font-medium text-foreground transition-colors hover:bg-accent"
                            >
                              <span>{label} {shortId(id, skip.blocking_plan_id ? "P-" : "O-")}</span>
                              <ArrowUpRight aria-hidden className="size-3 shrink-0" />
                            </Link>
                          ) : (
                            <span
                              key={skip.intent_id}
                              className="inline-flex items-center rounded-md border border-border-soft bg-inset px-2 py-1 text-2xs text-body"
                            >
                              {label}
                            </span>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </div>
              <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                <Members
                  key={drawerResult.result_id}
                  result={drawerResult}
                  node={drawerMeta.node}
                  nodes={nodes}
                  edges={graph.edges}
                  kindName={kindName}
                  catalog={catalog}
                  initialPortId={drawerPortId}
                  swimlanePortId={branches.length > 1 ? activeBranch?.routePorts?.[drawerResult.node_id] : undefined}
                  onActivePortChange={handleDrawerPortChange}
                  runSnapshots={runSnapshots}
                  selectedSubjectKey={tracedKey || undefined}
                  onSelectSubject={setTracedSubject}
                  traceExpanded={Boolean(tracedSubject && traceExpanded)}
                  tracePanel={
                    tracedSubject ? (
                      <MemberTracePanel
                        trace={activeTrace}
                        loading={memberTraceQuery.isLoading}
                        error={memberTraceQuery.error}
                        nodes={nodes}
                        currentNodeId={drawerResult.node_id}
                        kindName={kindName}
                        catalog={catalog}
                        snaps={runSnapshots}
                        expanded={traceExpanded}
                        onExpandedChange={setTraceExpanded}
                        onClear={() => {
                          setTracedSubject(undefined);
                          setTraceExpanded(false);
                        }}
                        onJumpNode={(rid, pid) => openDrawerFor(rid, pid)}
                      />
                    ) : undefined
                  }
                />
              </div>
            </>
          ) : null}
        </div>
      )}
    </>
  );
}
