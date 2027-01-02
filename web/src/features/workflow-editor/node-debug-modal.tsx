import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ArrowRightFromLine,
  CircleExclamationPoint,
  Database,
  Play,
  Search,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import type {
  DryRunEntryReport,
  DryRunPortMembers,
  Member,
  NodeType,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/shared/ui/dialog";
import { Input } from "@/shared/ui/input";
import { Switch } from "@/shared/ui/switch";
import { formatPrice, shortId, yuan } from "@/shared/lib/format";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  findPort,
  type DraftNode,
  type Graph,
  type GraphWarning,
  type NodeConfig,
} from "@/features/workflow-editor/lib/graph";
import {
  RESULT_STATUS,
  ROUTE_STOP_REASON,
  TRADE_ACTION_LABEL,
  formatValueWithUnit,
  type Tone,
} from "@/shared/lib/labels";
import { nodeDisplayTitle } from "@/features/workflow-editor/lib/node-summary";
import { cn } from "@/shared/lib/utils";

import { KindIcon } from "./canvas";
import { NodeForm, type Catalog } from "./node-form";
import { useAvailableFields } from "./value-spec-editor";

const WATCHLIST_OP_LABEL: Record<string, string> = {
  add: "添加",
  replace: "覆盖",
  remove: "移除",
};

const RULE_EVAL_STATUS_LABEL: Record<string, string> = {
  matched: "满足",
  not_matched: "未满足",
  not_computable: "不可计算",
  not_evaluated: "未求值",
};

function subjectText(subject: {
  code?: string;
  market?: string;
  name?: string | null;
  security?: { market: string; code: string; name?: string | null };
}): { code: string; name: string } {
  if ("security" in subject && subject.security) {
    return {
      code: `${subject.security.market}.${subject.security.code}`,
      name: subject.security.name ?? "",
    };
  }
  return {
    code: `${subject.market ?? ""}.${subject.code ?? ""}`,
    name: subject.name ?? "",
  };
}

function portDisplayLabel(node: DraftNode, portId: string): string {
  if (!portId) return "输出结果";
  const found = findPort(node.config, portId);
  return found?.label ?? portId;
}

type PortMemberItem = DryRunPortMembers["members"][number];

function MemberDetailList({
  members,
  currentNode,
}: {
  members: readonly PortMemberItem[];
  currentNode?: DraftNode;
}) {
  return (
    <ul className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card">
      {members.slice(0, 80).map((rawMember, idx) => {
        const m = rawMember as Partial<Member> & { subject: PortMemberItem["subject"] };
        const s = subjectText(m.subject);
        const computedFields = m.computed_fields ?? [];
        const evaluations = currentNode?.config.kind === "route" ? (m.evaluations ?? []) : [];

        return (
          <li key={idx} className="flex flex-col gap-1 px-2.5 py-2 text-2xs">
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 truncate">
                <span className="font-medium text-foreground">{s.name || s.code}</span>
                {s.name && <span className="ml-1.5 font-mono text-faint">{s.code}</span>}
              </span>
              <span className="flex shrink-0 items-center gap-1.5 font-mono text-[10.5px] text-muted-foreground tabular-nums">
                {m.strategy_hit_count != null && m.strategy_hit_count > 1 && (
                  <span>{m.strategy_hit_count} 策</span>
                )}
                {m.shares != null && <span>{m.shares} 股</span>}
                {m.score != null && <span>分 {Number(m.score).toFixed(2)}</span>}
                {m.rank != null && <span>#{m.rank}</span>}
              </span>
            </div>

            {computedFields.length > 0 && (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {computedFields.map((cf) => {
                  const isNewHere =
                    currentNode?.config.kind === "compute" &&
                    cf.source_node_id === currentNode.node_id;
                  const missing = cf.value == null;
                  return (
                    <span
                      key={`${cf.source_node_id}:${cf.name}`}
                      className={cn(
                        "inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-[10.5px] tabular-nums",
                        missing
                          ? "bg-warn-surface text-warn-fg"
                          : isNewHere
                            ? "bg-inset font-medium text-foreground ring-1 ring-border-soft"
                            : "bg-inset/70 text-body",
                      )}
                    >
                      <span className="font-sans text-muted-foreground">{cf.name}</span>
                      <span>
                        {missing ? "不可计算" : formatValueWithUnit(cf.value!, cf.unit)}
                      </span>
                    </span>
                  );
                })}
              </div>
            )}

            {evaluations.length > 0 && (
              <div className="flex flex-wrap items-center gap-1 pt-0.5">
                {evaluations.map((ev) => {
                  const ruleLabel = currentNode
                    ? portDisplayLabel(currentNode, ev.port_id)
                    : ev.port_id;
                  const [statusText] = [RULE_EVAL_STATUS_LABEL[ev.status] ?? ev.status];
                  const isIncomp = ev.status === "not_computable";
                  const isHeld = ev.status === "matched" && ev.passed === false;
                  return (
                    <span
                      key={ev.port_id}
                      className={cn(
                        "inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px]",
                        isIncomp || isHeld
                          ? "bg-warn-surface text-warn-fg"
                          : ev.status === "matched"
                            ? "bg-inset font-medium text-foreground"
                            : "bg-inset/55 text-faint",
                      )}
                    >
                      <span className="max-w-[110px] truncate">{ruleLabel}</span>
                      <span>·</span>
                      <span>{ev.hold_reason ? ev.hold_reason : statusText}</span>
                    </span>
                  );
                })}
                {m.stop_reason && ROUTE_STOP_REASON[m.stop_reason] && (
                  <span className="text-[10px] text-faint">
                    （{ROUTE_STOP_REASON[m.stop_reason]}）
                  </span>
                )}
              </div>
            )}

            {m.problem?.message && (
              <p className="text-[10.5px] leading-snug text-warn-fg">{m.problem.message}</p>
            )}
          </li>
        );
      })}
      {members.length > 80 && (
        <li className="bg-inset/50 px-2.5 py-1 text-center font-mono text-[10.5px] text-faint tabular-nums">
          已显示前 80 只（共 {members.length} 只）
        </li>
      )}
    </ul>
  );
}

export interface NodeDebugModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workflowId: string;
  graph: Graph;
  node: DraftNode;
  nodeTypes: NodeType[];
  kindName: (kind: string) => string;
  catalog: Catalog;
  labelOf: (nodeId: string) => string;
  issues: Array<{ node_id?: string | null; message: string }>;
  warnings: GraphWarning[];
  dryRunReport?: DryRunEntryReport;
  dryRunPending: boolean;
  focusedPortId?: string;
  onFocusPort: (portId: string) => void;
  onChangeNode: (patch: Partial<DraftNode>) => void;
  onDeleteRule: (portId: string) => void;
  onRunToNode: () => void;
  onSelectNode?: (nodeId: string) => void;
  hasTradePath: boolean;
  headerExtra?: ReactNode;
}

/**
 * 三栏节点调试视窗（输入 | 配置 | 输出）：
 * 支持视窗内快速切换上/下游相邻节点、查看新增计算字段与分流求值明细，以及诚实表达未知与不可计算状态。
 */
export function NodeDebugModal({
  open,
  onOpenChange,
  workflowId,
  graph,
  node,
  kindName,
  catalog,
  labelOf,
  issues,
  warnings,
  dryRunReport,
  dryRunPending,
  focusedPortId,
  onFocusPort,
  onChangeNode,
  onDeleteRule,
  onRunToNode,
  onSelectNode,
  hasTradePath,
  headerExtra,
}: NodeDebugModalProps) {
  const compactDebug = useMediaQuery("(max-width: 1023px)");
  const [debugPane, setDebugPane] = useState<"input" | "config" | "output">("config");
  const [inputSearch, setInputSearch] = useState("");
  const [outputSearch, setOutputSearch] = useState("");
  const [activeOutPort, setActiveOutPort] = useState<string>("");
  const [leftTab, setLeftTab] = useState<"data" | "fields">("data");

  useEffect(() => {
    setActiveOutPort("");
    setInputSearch("");
    setOutputSearch("");
  }, [node.node_id]);

  const editorContext = useMemo(
    () => ({ workflowId, nodeId: node.node_id, graph }),
    [workflowId, node.node_id, graph],
  );
  const availableFields = useAvailableFields(editorContext);

  const incomingEdges = useMemo(
    () => graph.edges.filter((e) => e.target_node_id === node.node_id),
    [graph.edges, node.node_id],
  );
  const outgoingEdges = useMemo(
    () => graph.edges.filter((e) => e.source_node_id === node.node_id),
    [graph.edges, node.node_id],
  );

  const upstreamNeighbors = useMemo(() => {
    const seen = new Set<string>();
    const list: DraftNode[] = [];
    for (const edge of incomingEdges) {
      if (seen.has(edge.source_node_id)) continue;
      seen.add(edge.source_node_id);
      const found = graph.nodes.find((n) => n.node_id === edge.source_node_id);
      if (found) list.push(found);
    }
    return list;
  }, [incomingEdges, graph.nodes]);

  const downstreamNeighbors = useMemo(() => {
    const seen = new Set<string>();
    const list: DraftNode[] = [];
    for (const edge of outgoingEdges) {
      if (seen.has(edge.target_node_id)) continue;
      seen.add(edge.target_node_id);
      const found = graph.nodes.find((n) => n.node_id === edge.target_node_id);
      if (found) list.push(found);
    }
    return list;
  }, [outgoingEdges, graph.nodes]);

  const upstreamGroups = useMemo(() => {
    if (!dryRunReport) return [];
    const groups: Array<{
      edgeId: string;
      sourceNodeId: string;
      sourceLabel: string;
      portLabel: string;
      members: DryRunPortMembers["members"];
    }> = [];
    for (const edge of incomingEdges) {
      if (edge.kind !== "data") continue;
      const srcNode = graph.nodes.find((n) => n.node_id === edge.source_node_id);
      const srcPorts = (dryRunReport.port_members ?? {})[edge.source_node_id] ?? [];
      const matchedPort =
        srcPorts.find((p) => p.port_id === edge.source_port_id) ?? srcPorts[0];
      groups.push({
        edgeId: edge.edge_id,
        sourceNodeId: edge.source_node_id,
        sourceLabel: srcNode ? nodeDisplayTitle(srcNode, kindName) : edge.source_node_id,
        portLabel: srcNode ? portDisplayLabel(srcNode, edge.source_port_id) : edge.source_port_id,
        members: matchedPort?.members ?? [],
      });
    }
    return groups;
  }, [dryRunReport, incomingEdges, graph.nodes, kindName]);

  const currentResult = useMemo(
    () => dryRunReport?.node_results.find((r) => r.node_id === node.node_id),
    [dryRunReport, node.node_id],
  );
  const currentPortMembers = useMemo(
    () => (dryRunReport?.port_members ?? {})[node.node_id] ?? [],
    [dryRunReport, node.node_id],
  );
  const portResultById = useMemo(
    () => new Map((currentResult?.ports ?? []).map((p) => [p.port_id, p])),
    [currentResult],
  );

  const effectiveOutPortId =
    activeOutPort && currentPortMembers.some((p) => p.port_id === activeOutPort)
      ? activeOutPort
      : currentPortMembers[0]?.port_id ?? "";
  const activePortData = currentPortMembers.find((p) => p.port_id === effectiveOutPortId);

  const unitNameById = useMemo(
    () => new Map(catalog.units.map((u) => [u.unit_id, u.config.name])),
    [catalog.units],
  );

  const previewPlans = useMemo(
    () =>
      node.config.kind === "trade"
        ? (dryRunReport?.preview_plans ?? []).filter(
            (p) =>
              p.main_node_id === node.node_id ||
              (p.source_node_ids ?? []).includes(node.node_id),
          )
        : [],
    [dryRunReport, node.node_id, node.config.kind],
  );
  const previewSkips = useMemo(
    () =>
      node.config.kind === "trade"
        ? (dryRunReport?.preview_skips ?? []).filter((s) => s.node_id === node.node_id)
        : [],
    [dryRunReport, node.node_id, node.config.kind],
  );
  const previewCancels = useMemo(
    () =>
      node.config.kind === "cancel"
        ? (dryRunReport?.preview_cancels ?? []).filter((c) => c.node_id === node.node_id)
        : [],
    [dryRunReport, node.node_id, node.config.kind],
  );
  const watchlistDiff = currentResult?.watchlist_diff ?? null;

  const nodeIssues = issues.filter((i) => i.node_id === node.node_id);
  const title = nodeDisplayTitle(node, kindName);
  const incomingDataCount = incomingEdges.filter((e) => e.kind === "data").length;
  const resultKnown =
    currentResult?.status === "succeeded" || currentResult?.status === "partial";

  const inNeedle = inputSearch.trim().toLowerCase();
  const outNeedle = outputSearch.trim().toLowerCase();

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showClose={false}
        className="flex h-[min(880px,92vh)] w-[min(1480px,96vw)] max-w-none flex-col gap-0 overflow-hidden p-0"
      >
        <DialogTitle className="sr-only">节点三栏调试：{title}</DialogTitle>
        <DialogDescription className="sr-only">
          左侧查看上游输入数据与可用字段，中间配置节点参数，右侧预览单节点试算输出
        </DialogDescription>

        <header className="flex flex-none flex-col border-b border-border bg-card">
          <div className="flex min-h-12 flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-1.5 sm:px-4">
            <KindIcon
              kind={node.config.kind}
              action={node.config.kind === "trade" ? node.config.action : undefined}
              className="size-7 rounded-lg"
            />
            <div className="flex min-w-0 flex-1 items-center gap-2">
              {node.config.kind === "trigger" ? (
                <input
                  type="text"
                  aria-label="入口名称"
                  value={node.config.name}
                  onChange={(e) =>
                    onChangeNode({
                      config: { ...node.config, name: e.target.value } as NodeConfig,
                    })
                  }
                  className="min-w-[112px] max-w-[240px] flex-1 rounded-md bg-transparent px-1.5 py-0.5 text-sm font-semibold text-foreground hover:bg-inset focus:bg-card focus:ring-1 focus:ring-ring focus:outline-none"
                />
              ) : (
                <input
                  type="text"
                  aria-label="节点名称"
                  placeholder={
                    node.config.kind === "trade"
                      ? TRADE_ACTION_LABEL[node.config.action]
                      : kindName(node.config.kind)
                  }
                  value={node.name ?? ""}
                  onChange={(e) => onChangeNode({ name: e.target.value })}
                  className="min-w-[112px] max-w-[240px] flex-1 rounded-md bg-transparent px-1.5 py-0.5 text-sm font-semibold text-foreground hover:bg-inset focus:bg-card focus:ring-1 focus:ring-ring focus:outline-none"
                />
              )}
              <span className="hidden font-mono text-2xs text-faint sm:inline">
                {node.config.kind === "trade"
                  ? TRADE_ACTION_LABEL[node.config.action]
                  : kindName(node.config.kind)}
                {" · "}
                {shortId(node.node_id.replace(/^n_/, ""), "n-")}
              </span>
            </div>

            {headerExtra}

            <div className="ml-auto flex flex-none items-center gap-2">
              {node.config.kind !== "trigger" && (
                <label className="inline-flex items-center gap-1.5 text-2xs text-muted-foreground">
                  <Switch
                    size="sm"
                    aria-label="启用节点"
                    checked={node.enabled}
                    onCheckedChange={(checked) => onChangeNode({ enabled: checked })}
                  />
                  {node.enabled ? "已启用" : "已停用"}
                </label>
              )}
              <Button
                size="sm"
                variant="primary"
                pending={dryRunPending}
                pendingText="试算中…"
                onClick={onRunToNode}
              >
                {!dryRunPending && <Play className="size-3.5" />}
                试算本节点
              </Button>
              <Button
                size="icon"
                variant="ghost"
                aria-label="关闭三栏调试"
                onClick={() => onOpenChange(false)}
              >
                <X className="size-4" />
              </Button>
            </div>
          </div>

          {onSelectNode && (upstreamNeighbors.length > 0 || downstreamNeighbors.length > 0) && (
            <nav
              aria-label="相邻节点切换"
              className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border-soft bg-inset/55 px-3 py-1.5 text-2xs sm:px-4"
            >
              <div className="flex min-w-0 items-center gap-1">
                <span className="shrink-0 text-faint">上游</span>
                {upstreamNeighbors.length === 0 ? (
                  <span className="text-faint">—</span>
                ) : (
                  upstreamNeighbors.map((up) => {
                    const upTitle = nodeDisplayTitle(up, kindName);
                    return (
                      <button
                        key={up.node_id}
                        type="button"
                        onClick={() => onSelectNode(up.node_id)}
                        className="inline-flex max-w-[168px] cursor-pointer items-center gap-1 rounded-md bg-card px-2 py-0.5 font-medium text-body shadow-control transition-colors hover:bg-accent hover:text-foreground"
                      >
                        <ArrowLeft aria-hidden className="size-3 shrink-0 text-faint" />
                        <span className="truncate">{upTitle}</span>
                      </button>
                    );
                  })
                )}
              </div>

              <span className="h-3 w-px bg-border-soft" aria-hidden />

              <div className="flex min-w-0 items-center gap-1">
                <span className="shrink-0 text-faint">下游</span>
                {downstreamNeighbors.length === 0 ? (
                  <span className="text-faint">—</span>
                ) : (
                  downstreamNeighbors.map((down) => {
                    const downTitle = nodeDisplayTitle(down, kindName);
                    return (
                      <button
                        key={down.node_id}
                        type="button"
                        onClick={() => onSelectNode(down.node_id)}
                        className="inline-flex max-w-[168px] cursor-pointer items-center gap-1 rounded-md bg-card px-2 py-0.5 font-medium text-body shadow-control transition-colors hover:bg-accent hover:text-foreground"
                      >
                        <span className="truncate">{downTitle}</span>
                        <ArrowRight aria-hidden className="size-3 shrink-0 text-faint" />
                      </button>
                    );
                  })
                )}
              </div>
            </nav>
          )}
          {compactDebug && (
            <div className="flex flex-none items-center border-t border-border-soft bg-inset/45 px-3 py-1.5 sm:px-4">
              <div
                role="tablist"
                aria-label="调试分栏切换"
                onKeyDown={(e) => {
                  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
                  e.preventDefault();
                  const order: Array<"input" | "config" | "output"> = ["input", "config", "output"];
                  const idx = order.indexOf(debugPane);
                  const nextIdx =
                    e.key === "ArrowRight"
                      ? (idx + 1) % order.length
                      : (idx - 1 + order.length) % order.length;
                  setDebugPane(order[nextIdx]!);
                  const tabs = e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]');
                  tabs[nextIdx]?.focus();
                }}
                className="grid w-full grid-cols-3 gap-0.5 rounded-lg bg-muted p-0.5"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={debugPane === "input"}
                  onClick={() => setDebugPane("input")}
                  className={cn(
                    "inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                    debugPane === "input"
                      ? "bg-card text-foreground shadow-control"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <span>输入</span>
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={debugPane === "config"}
                  onClick={() => setDebugPane("config")}
                  className={cn(
                    "inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                    debugPane === "config"
                      ? "bg-card text-foreground shadow-control"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <span>参数配置</span>
                  {nodeIssues.length > 0 && (
                    <Badge tone="fail" className="h-4 px-1 text-[10px]">
                      {nodeIssues.length}
                    </Badge>
                  )}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={debugPane === "output"}
                  onClick={() => setDebugPane("output")}
                  className={cn(
                    "inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                    debugPane === "output"
                      ? "bg-card text-foreground shadow-control"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  <span>本节点输出</span>
                  {currentResult && (() => {
                    const [statusLabel, statusTone] = RESULT_STATUS[currentResult.status] ?? [
                      currentResult.status,
                      "mute" as Tone,
                    ];
                    return (
                      <Badge tone={statusTone} className="h-4 px-1 text-[10px]">
                        {statusLabel}
                      </Badge>
                    );
                  })()}
                </button>
              </div>
            </div>
          )}
        </header>

        <div
          className={cn(
            "grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[248px_minmax(0,1fr)_268px] lg:divide-x lg:divide-y-0 xl:grid-cols-[296px_minmax(0,1fr)_328px] 2xl:grid-cols-[348px_minmax(420px,1fr)_396px]",
            !compactDebug && "divide-y divide-border-soft",
          )}
        >
          <section
            aria-label="上游输入"
            className={cn(
              "flex min-h-0 flex-col bg-inset/40",
              compactDebug && debugPane !== "input" && "hidden",
            )}
          >
            <div className="flex h-10 flex-none items-center justify-between border-b border-border-soft px-3.5">
              <div className="flex items-center gap-1.5">
                <Database aria-hidden className="size-3.5 text-muted-foreground" />
                <span className="text-xs font-semibold text-foreground">输入</span>
              </div>
              <div className="inline-flex items-center gap-0.5 rounded-md bg-muted p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => setLeftTab("data")}
                  className={cn(
                    "rounded px-2 py-0.5 transition-colors",
                    leftTab === "data"
                      ? "bg-card font-medium text-foreground shadow-control"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  上游样本
                </button>
                <button
                  type="button"
                  onClick={() => setLeftTab("fields")}
                  className={cn(
                    "rounded px-2 py-0.5 transition-colors",
                    leftTab === "fields"
                      ? "bg-card font-medium text-foreground shadow-control"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  可用字段 ({availableFields.length})
                </button>
              </div>
            </div>

            {leftTab === "data" ? (
              <div className="flex min-h-0 flex-1 flex-col">
                {incomingDataCount > 0 && dryRunReport && (
                  <div className="border-b border-border-soft p-2.5">
                    <div className="relative">
                      <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint" />
                      <Input
                        aria-label="筛选上游股票"
                        placeholder="按代码或名称筛选…"
                        value={inputSearch}
                        onChange={(e) => setInputSearch(e.target.value)}
                        className="h-7 bg-card pl-7 text-2xs"
                      />
                    </div>
                  </div>
                )}
                <div className="min-h-0 flex-1 overflow-y-auto p-3">
                  {incomingDataCount === 0 ? (
                    <div className="rounded-lg bg-card/75 p-4 text-center text-2xs leading-relaxed text-muted-foreground">
                      {node.config.kind === "trigger"
                        ? "触发入口为工作流起点，点击右侧「立即试算到此节点」可预览入口产生或触发的初始集合。"
                        : "当前节点无上游数据连线，直接从选股来源、持仓、在途委托或股票池读取数据。"}
                    </div>
                  ) : !dryRunReport ? (
                    <div className="flex flex-col items-center gap-2.5 rounded-lg bg-card p-5 text-center shadow-control">
                      <p className="text-xs font-medium text-foreground">暂无上游试算样本</p>
                      <p className="text-2xs leading-relaxed text-muted-foreground">
                        执行一次试算即可拉取流入本节点的真实股票集合与上游计算字段，方便对照实际数值编写条件。
                      </p>
                      <Button
                        size="sm"
                        variant="secondary"
                        pending={dryRunPending}
                        onClick={onRunToNode}
                      >
                        {!dryRunPending && <Play className="size-3" />}
                        拉取上游并试算
                      </Button>
                    </div>
                  ) : (
                    <div className="flex flex-col gap-3">
                      {upstreamGroups.map((grp) => {
                        const filtered = grp.members.filter((m) => {
                          if (!inNeedle) return true;
                          const s = subjectText(m.subject);
                          return (
                            s.code.toLowerCase().includes(inNeedle) ||
                            s.name.toLowerCase().includes(inNeedle)
                          );
                        });
                        return (
                          <div key={grp.edgeId} className="flex flex-col gap-1.5">
                            <div className="flex items-center justify-between gap-2 text-2xs">
                              {onSelectNode ? (
                                <button
                                  type="button"
                                  onClick={() => onSelectNode(grp.sourceNodeId)}
                                  className="truncate text-left font-medium text-foreground hover:underline"
                                >
                                  {grp.sourceLabel} · {grp.portLabel}
                                </button>
                              ) : (
                                <span className="truncate font-medium text-foreground">
                                  {grp.sourceLabel} · {grp.portLabel}
                                </span>
                              )}
                              <span className="shrink-0 font-mono text-muted-foreground tabular-nums">
                                {grp.members.length} 只
                              </span>
                            </div>
                            {filtered.length === 0 ? (
                              <div className="rounded-lg bg-card/75 px-2.5 py-2 text-2xs text-faint">
                                {grp.members.length === 0 ? "上游交付 0 只股票" : "无匹配股票"}
                              </div>
                            ) : (
                              <MemberDetailList members={filtered} />
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <div className="min-h-0 flex-1 overflow-y-auto p-3">
                {availableFields.length === 0 ? (
                  <p className="text-2xs text-faint">当前位置暂无可用字段目录。</p>
                ) : (
                  <ul className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card">
                    {availableFields.map((f) => (
                      <li
                        key={`${f.namespace}.${f.field}.${f.source_node_id ?? ""}`}
                        className="px-2.5 py-2"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-2xs font-medium text-foreground">
                            {f.display_label || f.label}
                          </span>
                          <span className="shrink-0 rounded bg-inset px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                            {f.expression_token}
                          </span>
                        </div>
                        {f.description && (
                          <p className="mt-0.5 text-[10.5px] text-faint">{f.description}</p>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </section>

          <section
            aria-label="节点配置"
            className={cn(
              "flex min-h-0 flex-col bg-card",
              compactDebug && debugPane !== "config" && "hidden",
            )}
          >
            <div className="flex h-10 flex-none items-center justify-between border-b border-border-soft px-4">
              <span className="text-xs font-semibold text-foreground">参数配置</span>
              {nodeIssues.length > 0 && (
                <Badge tone="fail">{nodeIssues.length} 项待修正</Badge>
              )}
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              <div className="flex flex-col gap-3.5">
                {!node.enabled && (
                  <Banner tone="mute" variant="inline">
                    当前节点已停用，轮次执行时不会参与计算。
                  </Banner>
                )}
                {nodeIssues.length > 0 && (
                  <div
                    role="alert"
                    className="rounded-lg border border-fail-border bg-fail-surface/75 px-3 py-2.5"
                  >
                    <p className="mb-1 flex items-center gap-1.5 text-2xs font-semibold text-fail-fg">
                      <CircleExclamationPoint aria-hidden className="size-3.5" />
                      需修正 {nodeIssues.length} 项配置问题
                    </p>
                    <ul className="list-disc space-y-0.5 pl-4">
                      {nodeIssues.map((i, k) => (
                        <li key={k} className="text-2xs text-fail-fg">
                          {i.message}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                <NodeForm
                  key={node.node_id}
                  config={node.config}
                  catalog={catalog}
                  inputs={incomingEdges.map((e) => {
                    const srcNode = graph.nodes.find((n) => n.node_id === e.source_node_id);
                    const srcPort = srcNode ? findPort(srcNode.config, e.source_port_id) : undefined;
                    const tgtPort = findPort(node.config, e.target_port_id);
                    return {
                      edgeId: e.edge_id,
                      sourceNodeId: e.source_node_id,
                      sourcePortId: e.source_port_id,
                      targetPortId: e.target_port_id,
                      label: srcPort
                        ? `${labelOf(e.source_node_id)} · ${srcPort.label}`
                        : labelOf(e.source_node_id),
                      targetPortLabel: tgtPort?.label ?? e.target_port_id,
                    };
                  })}
                  connectedOutputPorts={
                    new Set(
                      graph.edges
                        .filter((e) => e.source_node_id === node.node_id)
                        .map((e) => e.source_port_id),
                    )
                  }
                  hasTradePath={hasTradePath}
                  editorContext={editorContext}
                  onChange={(config) => onChangeNode({ config })}
                  routeContext={
                    node.config.kind === "route"
                      ? {
                          focusedPortId,
                          onFocusPort,
                          outgoingCountByPort: (() => {
                            const counts = new Map<string, number>();
                            for (const e of graph.edges) {
                              if (e.source_node_id === node.node_id) {
                                counts.set(e.source_port_id, (counts.get(e.source_port_id) ?? 0) + 1);
                              }
                            }
                            return counts;
                          })(),
                          onDeleteRule,
                          warnings: warnings.filter((w) => w.node_id === node.node_id),
                        }
                      : undefined
                  }
                />
              </div>
            </div>
          </section>

          <section
            aria-label="试算输出"
            className={cn(
              "flex min-h-0 flex-col bg-inset/40",
              compactDebug && debugPane !== "output" && "hidden",
            )}
          >
            <div className="flex h-10 flex-none items-center justify-between border-b border-border-soft px-3.5">
              <div className="flex items-center gap-1.5">
                <ArrowRightFromLine aria-hidden className="size-3.5 text-muted-foreground" />
                <span className="text-xs font-semibold text-foreground">本节点输出</span>
              </div>
              {currentResult && (() => {
                const [statusLabel, statusTone] = RESULT_STATUS[currentResult.status] ?? [
                  currentResult.status,
                  "mute" as Tone,
                ];
                return <Badge tone={statusTone}>{statusLabel}</Badge>;
              })()}
            </div>

            {!currentResult ? (
              <div className="grid flex-1 place-items-center p-6 text-center">
                <div className="flex max-w-[276px] flex-col items-center gap-2.5 rounded-xl bg-card p-5 shadow-control">
                  <p className="text-xs font-semibold text-foreground">尚未试算此节点</p>
                  <p className="text-2xs leading-relaxed text-muted-foreground">
                    基于当前草稿从入口执行局部试运行至「{title}」，即时查看各出口股票、计算结果与交易计划预览（不落盘、不发实单）。
                  </p>
                  <Button
                    size="sm"
                    variant="secondary"
                    pending={dryRunPending}
                    pendingText="试算中…"
                    onClick={onRunToNode}
                  >
                    {!dryRunPending && <Play className="size-3" />}
                    立即试算到此节点
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col">
                <div className="grid grid-cols-3 divide-x divide-border-soft border-b border-border-soft bg-card px-2 py-2 text-center">
                  <div>
                    <div className="text-[10px] text-faint">输入</div>
                    <div className="font-mono text-xs font-semibold text-foreground tabular-nums">
                      {incomingDataCount === 0 && currentResult.input_total === 0
                        ? "—"
                        : currentResult.input_total}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-faint">输出</div>
                    <div
                      className={cn(
                        "font-mono text-xs font-semibold tabular-nums",
                        resultKnown ? "text-foreground" : "text-warn-fg",
                      )}
                    >
                      {resultKnown ? currentResult.total : "—"}
                    </div>
                  </div>
                  <div>
                    <div className="text-[10px] text-faint">跳过 / 不可计算</div>
                    <div
                      className={cn(
                        "font-mono text-xs font-semibold tabular-nums",
                        currentResult.skipped_total > 0 ? "text-warn-fg" : "text-muted-foreground",
                      )}
                    >
                      {currentResult.skipped_total}
                    </div>
                  </div>
                </div>

                {currentResult.problem && (
                  <div className="border-b border-border-soft p-2.5">
                    <Banner tone="fail" variant="inline">
                      {currentResult.problem.message}
                    </Banner>
                  </div>
                )}

                {currentPortMembers.length > 1 && (
                  <div className="flex flex-wrap gap-1 border-b border-border-soft bg-inset/60 p-2">
                    {currentPortMembers.map((pm) => {
                      const active = pm.port_id === effectiveOutPortId;
                      const pr = portResultById.get(pm.port_id);
                      const portKnown =
                        !pr || pr.status === "succeeded" || pr.status === "partial";
                      const isIncompPort =
                        pm.port_id === ROUTE_INCOMPUTABLE_PORT_ID && pm.members.length > 0;
                      const ratioPct =
                        pr?.hit_ratio != null
                          ? Math.round(pr.hit_ratio * 1000) / 10
                          : portKnown && currentResult.input_total > 0
                            ? Math.round((pm.members.length / currentResult.input_total) * 1000) / 10
                            : null;
                      return (
                        <button
                          key={pm.port_id}
                          type="button"
                          onClick={() => {
                            setActiveOutPort(pm.port_id);
                            if (node.config.kind === "route" && pm.port_id) {
                              onFocusPort(pm.port_id);
                            }
                          }}
                          className={cn(
                            "inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] transition-colors",
                            active
                              ? "bg-card font-medium text-foreground shadow-control"
                              : "text-muted-foreground hover:bg-card/65 hover:text-foreground",
                          )}
                        >
                          <span className={cn(isIncompPort && "text-warn-fg")}>
                            {portDisplayLabel(node, pm.port_id)}
                          </span>
                          <span
                            className={cn(
                              "font-mono text-[10px] tabular-nums",
                              isIncompPort || !portKnown ? "text-warn-fg" : "text-faint",
                            )}
                          >
                            {portKnown ? pm.members.length : "—"}
                            {ratioPct != null ? ` (${ratioPct}%)` : ""}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}

                {activePortData && activePortData.members.length > 0 && (
                  <div className="border-b border-border-soft p-2.5">
                    <div className="relative">
                      <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint" />
                      <Input
                        aria-label="筛选输出股票"
                        placeholder="按代码或名称筛选输出…"
                        value={outputSearch}
                        onChange={(e) => setOutputSearch(e.target.value)}
                        className="h-7 bg-card pl-7 text-2xs"
                      />
                    </div>
                  </div>
                )}

                <div className="min-h-0 flex-1 overflow-y-auto p-3">
                  <div className="flex flex-col gap-3">
                    {activePortData && (
                      <>
                        <div>
                          <div className="mb-1.5 flex items-center justify-between text-2xs font-medium text-muted-foreground">
                            <span>
                              {effectiveOutPortId === ROUTE_INCOMPUTABLE_PORT_ID
                                ? "不可计算成员"
                                : "交付成员"}
                            </span>
                            <span className="font-mono tabular-nums">
                              {resultKnown ? `${activePortData.members.length} 只` : "结果未知"}
                            </span>
                          </div>
                          {!resultKnown && activePortData.members.length === 0 ? (
                            <div className="rounded-lg border border-warn-border bg-warn-surface/65 px-3 py-2 text-2xs text-warn-fg">
                              本节点结果状态为「
                              {(RESULT_STATUS[currentResult.status] ?? [currentResult.status])[0]}
                              」，归属未知，不按 0 只处理。
                            </div>
                          ) : activePortData.members.length === 0 ? (
                            <div className="rounded-lg bg-card/75 px-3 py-2 text-2xs text-faint">
                              该出口本次未输出股票
                            </div>
                          ) : (
                            <MemberDetailList
                              currentNode={node}
                              members={activePortData.members.filter((m) => {
                                if (!outNeedle) return true;
                                const s = subjectText(m.subject);
                                return (
                                  s.code.toLowerCase().includes(outNeedle) ||
                                  s.name.toLowerCase().includes(outNeedle)
                                );
                              })}
                            />
                          )}
                        </div>

                        {activePortData.skipped.length > 0 && (
                          <div>
                            <div className="mb-1.5 flex items-center justify-between text-2xs font-medium text-warn-fg">
                              <span className="inline-flex items-center gap-1">
                                <AlertTriangle className="size-3" />
                                跳过 / 不可计算
                              </span>
                              <span className="font-mono tabular-nums">
                                {activePortData.skipped.length} 只
                              </span>
                            </div>
                            <ul className="divide-y divide-warn-border/60 overflow-hidden rounded-lg border border-warn-border bg-warn-surface/65">
                              {activePortData.skipped.slice(0, 50).map((m, idx) => {
                                const s = subjectText(m.subject);
                                return (
                                  <li key={idx} className="px-2.5 py-1.5 text-2xs">
                                    <div className="font-medium text-foreground">
                                      {s.name || s.code}{" "}
                                      {s.name && <span className="font-mono text-faint">{s.code}</span>}
                                    </div>
                                    <div className="mt-0.5 text-[10.5px] text-warn-fg">
                                      {m.problem?.message ?? "缺少有效输入或行情依据，不可计算"}
                                    </div>
                                  </li>
                                );
                              })}
                            </ul>
                          </div>
                        )}
                      </>
                    )}

                    {watchlistDiff && (
                      <div className="flex flex-col gap-1.5 border-t border-border-soft pt-3">
                        <div className="flex items-center justify-between text-2xs">
                          <span className="font-semibold text-foreground">
                            临时股票池差异 · {watchlistDiff.watchlist_name}
                          </span>
                          <Badge tone="mute">
                            {WATCHLIST_OP_LABEL[watchlistDiff.operation] ?? watchlistDiff.operation}
                          </Badge>
                        </div>
                        <div className="rounded-lg bg-card p-2.5 text-2xs shadow-control">
                          <div className="font-mono text-muted-foreground tabular-nums">
                            +{watchlistDiff.joined.length} 加入 · -{watchlistDiff.removed.length} 移出 ·{" "}
                            {watchlistDiff.updated.length} 更新 · {watchlistDiff.unchanged.length} 不变
                          </div>
                          {watchlistDiff.skipped.length > 0 && (
                            <p className="mt-1 text-warn-fg">
                              因归属未知跳过 {watchlistDiff.skipped.length} 只
                            </p>
                          )}
                        </div>
                      </div>
                    )}

                    {node.config.kind === "trade" &&
                      (previewPlans.length > 0 || previewSkips.length > 0) && (
                        <div className="flex flex-col gap-2 border-t border-border-soft pt-3">
                          <div className="flex items-center justify-between text-2xs">
                            <span className="font-semibold text-foreground">交易意图预览</span>
                            <span className="font-mono text-muted-foreground tabular-nums">
                              计划 {previewPlans.length} · 跳过 {previewSkips.length}
                            </span>
                          </div>
                          {previewPlans.length > 0 && (
                            <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card">
                              {previewPlans.map((p) => (
                                <div key={p.plan_id} className="flex flex-col gap-1 px-2.5 py-2 text-2xs">
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="min-w-0 truncate">
                                      <span className="font-medium text-foreground">
                                        {p.position.security.name ||
                                          `${p.position.security.market}.${p.position.security.code}`}
                                      </span>
                                      {p.position.security.name && (
                                        <span className="ml-1.5 font-mono text-faint">
                                          {p.position.security.market}.{p.position.security.code}
                                        </span>
                                      )}
                                    </span>
                                    <div className="flex shrink-0 items-center gap-1.5">
                                      <EnvironmentPill
                                        environment={p.environment}
                                        className="h-4 px-1.5 text-[10px]"
                                      />
                                      <span className="text-[11px] text-muted-foreground">
                                        {unitNameById.get(p.position.unit_id) ?? p.position.unit_id}
                                      </span>
                                    </div>
                                  </div>
                                  <div className="flex items-center justify-between gap-2 font-mono tabular-nums">
                                    <span
                                      className={cn(
                                        "font-semibold",
                                        p.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                                      )}
                                    >
                                      {p.side === "buy" ? "买入" : "卖出"} {p.shares} 股 @ {formatPrice(p.limit_price, p.position.security)}
                                    </span>
                                    <span className="text-[10.5px] text-faint">
                                      费用 {yuan(p.estimated_fee)} 元
                                    </span>
                                  </div>
                                  {p.action === "rebalance" && (
                                    <div className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
                                      调仓：{p.current_shares} 股 → 目标 {p.target_shares} 股
                                    </div>
                                  )}
                                </div>
                              ))}
                            </div>
                          )}
                          {previewSkips.map((s) => (
                            <div
                              key={s.intent_id}
                              className="rounded-lg border border-warn-border bg-warn-surface/65 px-2.5 py-1.5 text-2xs"
                            >
                              <div className="flex items-center justify-between gap-2">
                                <span className="font-mono font-medium text-foreground">
                                  {s.position.security.market}.{s.position.security.code}
                                </span>
                                <span className="text-[11px] text-muted-foreground">
                                  {unitNameById.get(s.position.unit_id) ?? s.position.unit_id}
                                </span>
                              </div>
                              <p className="mt-0.5 text-[10.5px] text-warn-fg">{s.reason}</p>
                            </div>
                          ))}
                        </div>
                      )}

                    {node.config.kind === "cancel" && previewCancels.length > 0 && (
                      <div className="flex flex-col gap-1.5 border-t border-border-soft pt-3">
                        <div className="text-2xs font-semibold text-foreground">
                          预览撤单 ({previewCancels.length})
                        </div>
                        <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-card">
                          {previewCancels.map((c) => (
                            <div key={c.order_id} className="px-2.5 py-2 text-2xs">
                              <div className="flex items-center justify-between gap-2 font-mono tabular-nums">
                                <span className="font-medium text-foreground">
                                  {c.security.market}.{c.security.code}
                                </span>
                                <span className="text-warn-fg">余量 {c.remaining_shares} 股</span>
                              </div>
                              <div className="mt-0.5 text-[10.5px] text-muted-foreground">
                                原单 {c.order_id} · {c.message}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            )}
          </section>
        </div>
      </DialogContent>
    </Dialog>
  );
}
