import { ArrowUpRight, ChevronRight, Maximize2, Minimize2, Search, X } from "lucide-react";

import { ApiError } from "@/shared/api/client";
import {
  type Definition,
  type FormulaSnapshot,
  type GraphNode,
  type MemberTrace,
  type MemberTraceHop,
  type NodeResult,
  type RunStockTrace,
  type StockTraceMatch,
  type Subject,
  type UnitTradeTrace,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { PeekLink } from "@/shared/components/quick-peek";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { formatPrice, shares, shortId, yuan } from "@/shared/lib/format";
import {
  ORDER_SCOPE_LABEL,
  orderTerminationLabel,
  POSITION_LIMIT_DURATION_LABEL,
  POSITION_LIMIT_OPERATION_LABEL,
  pricingText,
  ROUTE_STOP_REASON,
  sessionsText,
  SIDE,
  TRADE_ACTION_LABEL,
  type Tone,
} from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { Toggle } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";

import { KindIcon } from "@/features/workflow-editor/canvas";
import {
  isSignalOperand,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  type ComparisonMeasurement,
  type ConditionEvaluation,
  type ConditionNode,
  type FormulaUse,
  type NumericOperand,
} from "@/features/workflow-editor/lib/graph";
import { formatTradeSizingDetail } from "@/features/workflow-editor/lib/node-preview";
import {
  nodeSummary,
  SET_LABEL,
  SORT_LABEL,
  strategyLabel,
  unitLabel,
  unitLabelWithType,
  watchlistLabel,
  type SummaryCatalog,
} from "@/features/workflow-editor/lib/node-summary";
import {
  conditionSummary,
  formulaText,
  operandText,
  routeSummary,
} from "@/features/workflow-editor/lib/route-rules";
import { PLAN_OUTCOME } from "./run-history";
import { num, outputPortLabel } from "./run-members";

export type NodeCatalog = SummaryCatalog;

type AnyFormulaUse = FormulaUse | FormulaSnapshot["use"];
type RouteConditionGroup = Extract<GraphNode["config"], { kind: "route" }>["rules"][number]["condition"];
type RouteConditionNode = RouteConditionGroup["items"][number];
type RouteLeafCondition = Exclude<RouteConditionNode, { kind: "group" }>;

export function snapshotDefinitions(snaps?: readonly FormulaSnapshot[]): Definition[] {
  if (!snaps?.length) return [];
  const byId = new Map<string, Definition>();
  for (const sn of snaps) {
    if (!byId.has(sn.definition.formula_id)) byId.set(sn.definition.formula_id, sn.definition);
  }
  return [...byId.values()];
}

export function collectLeafConditions(group: RouteConditionGroup): RouteLeafCondition[] {
  const leaves: RouteLeafCondition[] = [];
  for (const item of group.items) {
    if (item.kind === "group") {
      leaves.push(...collectLeafConditions(item));
    } else {
      leaves.push(item);
    }
  }
  return leaves;
}

function formatMeasurement(m?: ComparisonMeasurement | null, isSignal = false): string | null {
  if (!m) return null;
  if (m.left_value == null && m.right_value == null && m.upper_value == null) return null;
  if (isSignal) {
    return m.left_value == null ? "缺失" : m.left_value !== 0 ? "是" : "否";
  }
  const fmt = (v: number | null | undefined) => (v == null ? "缺失" : num(v));
  if (m.upper_value != null) {
    return `${fmt(m.left_value)} vs [${fmt(m.right_value)}, ${fmt(m.upper_value)}]`;
  }
  return `${fmt(m.left_value)} vs ${fmt(m.right_value)}`;
}

export function evaluationMeasurementText(
  ev: ConditionEvaluation,
  node?: RouteConditionNode,
  defs: readonly Definition[] = [],
): string | null {
  if (ev.measurement) {
    const isSignal = node?.kind === "compare" && isSignalOperand(node.left as NumericOperand, defs);
    return formatMeasurement(ev.measurement, isSignal);
  }
  return null;
}

function measurementForEvaluatedCondition(
  status: ConditionEvaluation["status"] | "not_evaluated",
  measurement: ComparisonMeasurement | null | undefined,
  isSignal: boolean,
): string | null {
  return status === "not_evaluated" ? null : formatMeasurement(measurement, isSignal);
}

export const EVAL_STATUS_LABEL = {
  matched: "满足",
  not_matched: "不满足",
  not_computable: "不可计算",
  not_evaluated: "未求值",
} as const;

const EVAL_STATUS_TONE: Record<ConditionEvaluation["status"], Tone> = {
  matched: "ok",
  not_matched: "fail",
  not_computable: "warn",
  not_evaluated: "mute",
};

export function subjectKey(subject: Subject): string {
  return "security" in subject
    ? `${subject.security.market}:${subject.security.code}:${subject.unit_id}`
    : `${subject.market}:${subject.code}`;
}

export function ConditionEvalTree({
  node,
  evalNode,
  snaps,
  depth = 0,
}: {
  node: RouteConditionNode | RouteConditionGroup;
  evalNode: ConditionEvaluation | undefined;
  snaps?: FormulaSnapshot[];
  depth?: number;
}) {
  const status = evalNode?.status ?? "not_evaluated";
  const statusLabel = EVAL_STATUS_LABEL[status];
  const statusTone = EVAL_STATUS_TONE[status];

  if (node.kind === "group") {
    const combineText = node.combine === "all" ? "全部满足" : "任一满足";
    return (
      <div className={cn("flex flex-col gap-1.5", depth > 0 && "ml-3 border-l border-border-soft pl-3")}>
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="font-medium text-muted-foreground">{combineText}</span>
          <Badge tone={statusTone} className="h-4 px-1.5 text-[10px]">
            {statusLabel}
          </Badge>
          {status === "not_computable" && evalNode?.problem?.message && (
            <span className="text-[10.5px] text-body">{evalNode.problem.message}</span>
          )}
        </div>
        <div className="flex flex-col gap-1">
          {node.items.map((child, idx) => (
            <ConditionEvalTree
              key={idx}
              node={child}
              evalNode={evalNode?.items[idx]}
              snaps={snaps}
              depth={depth + 1}
            />
          ))}
        </div>
      </div>
    );
  }

  const defs = snapshotDefinitions(snaps);
  const label = conditionSummary(node as ConditionNode, defs);
  const meas = measurementForEvaluatedCondition(
    status,
    evalNode?.measurement,
    isSignalOperand(node.left as NumericOperand, defs),
  );
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-1.5 rounded-md bg-inset/60 px-2.5 py-1.5 text-[11px]",
        depth > 0 && "ml-3",
      )}
    >
      <span className="font-medium text-foreground">{label}</span>
      <Badge tone={statusTone} className="h-4 px-1.5 text-[10px]">
        {statusLabel}
      </Badge>
      {meas && (
        <span className="rounded bg-card px-1.5 py-0.5 font-mono text-[10.5px] text-foreground tabular-nums">
          实测 {meas}
        </span>
      )}
      {status === "not_computable" && evalNode?.problem?.message && (
        <span className="text-[10.5px] text-body">{evalNode.problem.message}</span>
      )}
    </div>
  );
}

export function MemberTracePanel({
  trace,
  loading,
  error,
  nodes,
  currentNodeId,
  kindName,
  catalog,
  snaps,
  expanded,
  onExpandedChange,
  onClear,
  onJumpNode,
}: {
  trace: MemberTrace | undefined;
  loading: boolean;
  error: ApiError | null | undefined;
  nodes: GraphNode[];
  currentNodeId: string;
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  snaps?: FormulaSnapshot[];
  expanded: boolean;
  onExpandedChange: (expanded: boolean) => void;
  onClear: () => void;
  onJumpNode: (resultId: string, portId?: string) => void;
}) {
  const nodeById = new Map(nodes.map((n) => [n.node_id, n]));
  const hopsByNode = new Map<string, MemberTraceHop[]>();
  for (const hop of trace?.hops ?? []) {
    const group = hopsByNode.get(hop.node_id);
    if (group) group.push(hop);
    else hopsByNode.set(hop.node_id, [hop]);
  }
  const hopGroups = Array.from(hopsByNode.values());
  const hopLabel = (hop: MemberTraceHop) => {
    const node = nodeById.get(hop.node_id);
    const title = kindName(hop.node_kind);
    const portText = hop.port_id ? outputPortLabel(node, hop.port_id) : undefined;
    return portText ? `${title}（${portText}）` : title;
  };
  const stopReasonText = (hop: MemberTraceHop, node: GraphNode | undefined) => {
    if (!hop.stop_reason) return null;
    if (hop.stop_reason === "matched_rule" && hop.matched_port_id) {
      return `命中规则「${outputPortLabel(node, hop.matched_port_id)}」：${ROUTE_STOP_REASON.matched_rule}`;
    }
    return ROUTE_STOP_REASON[hop.stop_reason];
  };

  return (
    <div
      data-testid="member-trace-panel"
      className={cn(
        "flex min-h-0 flex-col border-t border-border bg-card",
        expanded ? "flex-1" : "max-h-[max(180px,46%)] flex-none",
      )}
    >
      <div className="flex flex-none flex-wrap items-center gap-1.5 border-b border-border-soft bg-inset/45 px-3 py-1.5 sm:gap-2 sm:px-5 sm:py-2">
        <StatusDot tone="live" />
        <span className="text-xs font-semibold text-foreground">实际判断路径追溯</span>
        {trace && (
          <span className="font-mono text-2xs font-medium text-body">
            <SecurityLabel security={trace.subject} />
            {"unit_id" in trace.subject ? ` · ${unitLabel(trace.subject.unit_id, catalog)}` : ""}
          </span>
        )}
        {trace && (
          <span className="font-mono text-2xs text-faint tabular-nums">
            {hopGroups.length} 节点
          </span>
        )}
        <div className="ml-auto flex items-center gap-1">
          <Tip content={expanded ? "还原分栏视图" : "展开追溯占满抽屉"}>
            <Toggle
              render={<Button size="sm" variant="ghost" className="h-6 px-1.5 text-2xs sm:px-2" />}
              aria-label={expanded ? "还原分栏视图" : "展开追溯面板"}
              pressed={expanded}
              onPressedChange={onExpandedChange}
            >
              {expanded ? <Minimize2 className="size-3" /> : <Maximize2 className="size-3" />}
              <span className="hidden sm:inline">{expanded ? "还原分栏" : "全览追溯"}</span>
            </Toggle>
          </Tip>
          <Tip content="清除高亮">
            <Button size="sm" variant="ghost" aria-label="清除高亮" className="h-6 px-1.5 text-2xs sm:px-2" onClick={onClear}>
              <X className="size-3" />
              <span className="hidden sm:inline">清除高亮</span>
            </Button>
          </Tip>
        </div>
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        {error && (
          <div className="px-3 pt-3 sm:px-5">
            <ErrorBanner error={error} />
          </div>
        )}
        {loading && !trace && (
          <div className="flex flex-col gap-2 px-3 py-3 sm:px-5">
            <Skeleton className="h-7 w-2/3" />
            <Skeleton className="h-20 w-full rounded-lg" />
          </div>
        )}
        {trace && (
          <>
            <div className="flex flex-none flex-wrap items-center gap-1 border-b border-border-soft bg-inset/25 px-3 py-2 text-2xs sm:px-5">
              {trace.hops.length === 0 ? (
                <span className="text-muted-foreground">该成员在本轮未留下节点轨迹</span>
              ) : (
                trace.hops.map((hop, idx) => (
                  <span key={`${hop.node_id}:${hop.port_id ?? ""}:${idx}`} className="inline-flex items-center gap-1">
                    {idx > 0 && (trace.hops[idx - 1]?.node_id === hop.node_id
                      ? <span className="text-faint">、</span>
                      : <ChevronRight aria-hidden className="size-3 text-faint" />)}
                    <button
                      type="button"
                      onClick={() => onJumpNode(hop.result_id, hop.port_id ?? undefined)}
                      className={cn(
                        "rounded-md px-2 py-0.5 font-medium transition-colors",
                        hop.node_id === currentNodeId
                          ? "bg-muted text-foreground"
                          : "text-muted-foreground hover:bg-inset hover:text-foreground",
                      )}
                    >
                      {hopLabel(hop)}
                    </button>
                  </span>
                ))
              )}
            </div>
            <div className="flex-none divide-y divide-border-soft">
              {hopGroups.map((group) => {
                const hop = group[0]!;
                const node = nodeById.get(hop.node_id);
                const routeCfg = node?.config.kind === "route" ? node.config : undefined;
                const reasonText = routeCfg && stopReasonText(hop, node);
                const matchedPortText = group.map((item) => item.port_id)
                  .filter((portId): portId is string => Boolean(portId))
                  .map((portId) => outputPortLabel(node, portId)).join("、");
                const problem = group.find((item) => item.problem)?.problem;
                const isCurrent = hop.node_id === currentNodeId;
                return (
                  <div
                    key={hop.node_id}
                    data-trace-hop={hop.node_id}
                    className={cn(
                      "flex flex-col gap-2 px-5 py-3",
                      isCurrent && "bg-inset",
                    )}
                  >
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <KindIcon kind={hop.node_kind} className="size-5 rounded-sm" />
                      <span className="font-semibold text-foreground">{kindName(hop.node_kind)}</span>
                      {matchedPortText && (
                        <Badge
                          tone={
                            group.some((item) => item.port_id === ROUTE_INCOMPUTABLE_PORT_ID || item.member_kind === "skipped")
                              ? "warn"
                              : "ok"
                          }
                        >
                          {hop.node_kind === "route" ? `命中出口：${matchedPortText}` : `出口：${matchedPortText}`}
                        </Badge>
                      )}
                      {hop.member_kind === "skipped" && (
                        <Badge tone="warn">不可计算 / 拦截</Badge>
                      )}
                      {reasonText && (
                        <span className="text-2xs text-muted-foreground">停止原因：{reasonText}</span>
                      )}
                    </div>
                    {problem && (
                      <Banner tone="warn" variant="inline" className="text-2xs">
                        {problem.message}
                      </Banner>
                    )}
                    {routeCfg && hop.evaluations.length > 0 && (
                      <div className="flex flex-col gap-2 pl-7">
                        {routeCfg.rules.map((rule, rIdx) => {
                          const ruleEval = hop.evaluations.find((ev) => ev.port_id === rule.port_id);
                          const rStatus = ruleEval?.status ?? "not_evaluated";
                          return (
                            <div
                              key={rule.port_id}
                              data-testid={`trace-rule-${rule.port_id}`}
                              className={cn(
                                "flex flex-col gap-1.5",
                                rStatus === "not_evaluated" && "opacity-70",
                              )}
                            >
                              <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                                <span className="inline-flex size-4 items-center justify-center rounded bg-inset font-mono text-[10px] font-semibold text-muted-foreground">
                                  {rIdx + 1}
                                </span>
                                <span className="font-semibold text-foreground">{rule.name}</span>
                                <Badge tone={EVAL_STATUS_TONE[rStatus]} className="h-4 px-1.5 text-[10px]">
                                  {EVAL_STATUS_LABEL[rStatus]}
                                </Badge>
                              </div>
                              <ConditionEvalTree
                                node={rule.condition}
                                evalNode={ruleEval?.condition}
                                snaps={snaps}
                              />
                            </div>
                          );
                        })}
                      </div>
                    )}
                    {!routeCfg &&
                      (hop.rank != null ||
                        hop.score != null ||
                        hop.shares != null ||
                        hop.strategy_hit_count != null ||
                        (hop.source_ids?.length ?? 0) > 0 ||
                        (hop.holdings?.length ?? 0) > 0) && (
                        <div className="flex flex-wrap gap-3 pl-7 font-mono text-2xs text-muted-foreground tabular-nums">
                          {hop.rank != null && <span>名次 #{hop.rank}</span>}
                          {hop.score != null && <span>评分 {num(hop.score)}</span>}
                          {hop.strategy_hit_count != null && <span>命中 {hop.strategy_hit_count} 个策略</span>}
                          {(hop.source_ids?.length ?? 0) > 0 && (
                            <span>来源 {(hop.source_ids ?? []).map((sid) => strategyLabel(sid, catalog)).join("、")}</span>
                          )}
                          {(hop.holdings?.length ?? 0) > 0 ? (
                            (hop.holdings ?? []).map((h) => (
                              <span key={h.unit_id}>
                                {unitLabelWithType(h.unit_id, catalog)} 持仓 {shares(h.shares)} / 可卖{" "}
                                {shares(h.sellable_shares)} / 成本 {h.cost_price}
                              </span>
                            ))
                          ) : (
                            hop.shares != null && <span>股数 {shares(hop.shares)}</span>
                          )}
                        </div>
                      )}
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

export function sameUse(a: AnyFormulaUse, b: AnyFormulaUse): boolean {
  if (a.formula_id !== b.formula_id) return false;
  if (a.outputs.length !== b.outputs.length || a.outputs.some((o, i) => o !== b.outputs[i])) {
    return false;
  }
  const ak = Object.keys(a.parameters);
  const bk = Object.keys(b.parameters);
  if (
    ak.length !== bk.length ||
    ak.some((k) => JSON.stringify(a.parameters[k]) !== JSON.stringify(b.parameters[k]))
  ) {
    return false;
  }
  const aSec = a.security ? `${a.security.market}.${a.security.code}` : null;
  const bSec = b.security ? `${b.security.market}.${b.security.code}` : null;
  return (
    aSec === bSec &&
    a.inputs.period === b.inputs.period &&
    a.inputs.adjustment === b.inputs.adjustment &&
    a.inputs.include_in_progress === b.inputs.include_in_progress &&
    a.inputs.window === b.inputs.window
  );
}

export function evaluationLeaves(item: ConditionEvaluation): ConditionEvaluation[] {
  return item.kind === "group" ? item.items.flatMap(evaluationLeaves) : [item];
}

/** 成员展开区顶部的节点配置/选择条件说明条目。 */
export function nodeConfigDetails(
  node: GraphNode | undefined,
  nodes: GraphNode[],
  edges: readonly { source_node_id: string; target_node_id: string; target_port_id: string; kind: string }[],
  kindName: (k: string) => string,
  catalog: NodeCatalog,
  snaps?: FormulaSnapshot[],
  activePortId?: string,
  scopedToSwimlane = false,
): { heading: string; items: string[] } | null {
  if (!node) return null;
  const c = node.config;
  const defs = snapshotDefinitions(snaps);
  switch (c.kind) {
    case "trigger": return {heading:"触发入口",items:[c.name]};
    case "source":
      return {
        heading: "选股来源",
        items: [`策略：${strategyLabel({ plugin_id: c.plugin_id, strategy_id: c.strategy_id }, catalog)}`],
      };
    case "watchlist":
      return {
        heading: "读取股票池",
        items: [`目标：${c.watchlist_id.trim() ? watchlistLabel(c.watchlist_id, catalog) : "未选股票池"}`],
      };
    case "positions":
      return {
        heading: "持仓范围",
        items: c.unit_ids.map((id) => unitLabelWithType(id, catalog)),
      };
    case "open_orders":
      return {
        heading: "在途委托范围",
        items: [
          `单元：${(c.unit_ids ?? []).length ? (c.unit_ids ?? []).map((id) => unitLabelWithType(id, catalog)).join("、") : "未选单元"}`,
          `方向：${c.side ? SIDE[c.side] : "全部"}`,
          `归属：${ORDER_SCOPE_LABEL[c.scope ?? "current_workflow"]}`,
        ],
      };
    case "securities":
      return {
        heading: "指定股票",
        items: c.securities.map((sec) => (sec.name ? `${sec.market}.${sec.code} ${sec.name}` : `${sec.market}.${sec.code}`)),
      };
    case "compute":
      return {
        heading: "顺序计算项",
        items: c.fields.map((item, idx) =>
          item.kind === "field"
            ? `${idx + 1}. ${item.name} = ${operandText(item.value as NumericOperand, defs)}`
            : `${idx + 1}. ${formulaText(item.use as FormulaUse, defs)}`,
        ),
      };
    case "route": {
      const prefix = scopedToSwimlane ? [] : [routeSummary(c)];
      if (activePortId === ROUTE_OTHER_PORT_ID) {
        return {
          heading: "条件分流规则",
          items: [...prefix, "兜底：全部普通规则明确不满足"],
        };
      }
      if (activePortId === ROUTE_INCOMPUTABLE_PORT_ID) {
        return {
          heading: "条件分流规则",
          items: [...prefix, "不可计算：任一前提缺值或公式无法判定"],
        };
      }
      const ruleIdx = activePortId ? c.rules.findIndex((r) => r.port_id === activePortId) : -1;
      if (ruleIdx >= 0) {
        const rule = c.rules[ruleIdx]!;
        return {
          heading: "条件分流规则",
          items: [...prefix, `${ruleIdx + 1}. ${rule.name}：${conditionSummary(rule.condition as ConditionNode, defs)}`],
        };
      }
      return {
        heading: "条件分流规则",
        items: [
          ...prefix,
          ...c.rules.map((rule, idx) => `${idx + 1}. ${rule.name}：${conditionSummary(rule.condition as ConditionNode, defs)}`),
          "兜底：其他（全部规则明确不满足）",
        ],
      };
    }
    case "set": {
      const items: string[] = [`运算：${SET_LABEL[c.operation]}`];
      if (c.operation === "difference") {
        const formatUpstream = (nodeId: string) => {
          const found = nodes.find((x) => x.node_id === nodeId);
          return found ? `${kindName(found.config.kind)}（${nodeSummary(found.config, catalog)}）` : shortId(nodeId, "N-");
        };
        const minuends = edges
          .filter((e) => e.kind === "data" && e.target_node_id === node.node_id && e.target_port_id === "minuend")
          .map((e) => formatUpstream(e.source_node_id));
        const subtrahends = edges
          .filter((e) => e.kind === "data" && e.target_node_id === node.node_id && e.target_port_id === "subtrahend")
          .map((e) => formatUpstream(e.source_node_id));
        if (minuends.length) items.push(`保留名单：${minuends.join("、")}`);
        if (subtrahends.length) items.push(`排除名单：${subtrahends.join("、")}`);
      }
      return { heading: "集合规则", items };
    }
    case "sort":
      return {
        heading: `排序规则（${SORT_LABEL[c.method]}）`,
        items: c.terms.map((t, idx) => {
          const dir = t.direction === "descending" ? "↓降序" : "↑升序";
          const weight = c.method === "weighted" ? ` · 权重 ${t.weight}` : t.weight === 0 ? " · 权重 0（未启用）" : "";
          const label = operandText(t.value as NumericOperand, defs);
          return `${idx + 1}. ${label} ${dir}${weight}`;
        }),
      };
    case "take":
      return { heading: "截取规则", items: [`保留前 ${c.count} 只`] };
    case "watchlist_write":
      return {
        heading: "写入股票池",
        items: [
          `目标：${c.watchlist_id.trim() ? watchlistLabel(c.watchlist_id, catalog) : "未选股票池"}`,
          `方式：${c.operation === "add" ? (c.update_existing ? "添加（更新已有快照）" : "添加（保留已有快照）") : c.operation === "replace" ? "覆盖" : "移除"}`,
        ],
      };
    case "position_limit": {
      const unitDesc =
        (c.unit_scope ?? "fixed") === "inherit"
          ? "沿用输入归属"
          : (c.unit_ids ?? []).length
            ? (c.unit_ids ?? []).map((id) => unitLabelWithType(id, catalog)).join("、")
            : "未选单元";
      return {
        heading: "设置单元仓位",
        items: [
          `单元：${unitDesc}`,
          `有效期：${POSITION_LIMIT_DURATION_LABEL[c.duration]}`,
          `方式：${POSITION_LIMIT_OPERATION_LABEL[c.operation]}`,
          `目标：${operandText(c.value as NumericOperand, defs)}`,
        ],
      };
    }
    case "trade": {
      const actionLabel = TRADE_ACTION_LABEL[c.action];
      const unitDesc =
        c.unit_scope === "inherit"
          ? "沿用输入归属"
          : c.unit_ids.length
            ? c.unit_ids.map((id) => unitLabelWithType(id, catalog)).join("、")
            : "未选单元";
      const sizingDesc = formatTradeSizingDetail(c.action, c.sizing, c.max_buy_count, defs).join(" · ");
      return {
        heading: `${actionLabel}规则`,
        items: [
          `单元：${unitDesc}`,
          `数量：${sizingDesc}`,
          `时段：${sessionsText(c.rule)}`,
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          ...((c.rule.priority ?? 0) !== 0 ? [`优先级 ${c.rule.priority}`] : []),
        ],
      };
    }
    case "cancel": {
      const unitDesc =
        (c.unit_scope ?? "inherit") === "inherit"
          ? "沿用输入归属"
          : (c.unit_ids ?? []).length
            ? (c.unit_ids ?? []).map((id) => unitLabelWithType(id, catalog)).join("、")
            : "未选单元";
      return {
        heading: "撤单规则",
        items: [
          `单元：${unitDesc}`,
          `方向：${c.side ? SIDE[c.side] : "全部"}`,
          `归属：${ORDER_SCOPE_LABEL[c.scope ?? "current_workflow"]}`,
        ],
      };
    }
  }
}


export function RunStockSearchFloat({
  stockSearchQuery,
  stockTraceQuery,
  activeStockTrace,
  tracedSubject,
  activeTrace,
  drawerResult,
  list,
  nodes,
  kindName,
  catalog,
  onClearStockSearch,
  onClearTrace,
  onOpenDrawerFor,
}: {
  stockSearchQuery: string;
  stockTraceQuery: { isLoading: boolean; error: ApiError | null };
  activeStockTrace?: RunStockTrace;
  tracedSubject?: Subject;
  activeTrace?: MemberTrace;
  drawerResult?: NodeResult;
  list: NodeResult[];
  nodes: GraphNode[];
  kindName: (kind: string) => string;
  catalog: NodeCatalog;
  onClearStockSearch: () => void;
  onClearTrace: () => void;
  onOpenDrawerFor: (rid: string, portId?: string) => void;
}) {
  const setStockSearchInput = (_v: string) => {};
  const setStockSearchQuery = (_v: string) => onClearStockSearch();
  const setTracedSubject = (_v: Subject | undefined) => onClearTrace();
  const setTraceExpanded = (_v: boolean) => {};
  const openDrawerFor = onOpenDrawerFor;
  void setStockSearchInput;
  void setTraceExpanded;
  return (
    <>
      {
            stockSearchQuery ? (
              <div
                data-testid="stock-trace-panel"
                className="flex max-h-[min(520px,calc(100dvh-176px))] w-[min(436px,calc(100vw-340px))] flex-col overflow-hidden rounded-xl border border-border bg-card/96 text-2xs shadow-popover backdrop-blur-xs"
              >
                <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-inset/50 px-3.5 py-2">
                  <Search aria-hidden className="size-3 text-muted-foreground" />
                  <span className="truncate font-semibold text-foreground">按股追溯：{stockSearchQuery}</span>
                  {stockTraceQuery.error ? (
                    <Badge tone="warn">读取失败</Badge>
                  ) : activeStockTrace?.detail_state === "pruned" ? (
                    <Badge tone="mute">已清理</Badge>
                  ) : activeStockTrace?.detail_state === "empty" ? (
                    <Badge tone="mute">当轮为空</Badge>
                  ) : activeStockTrace ? (
                    <Badge tone="ok" className="font-mono tabular-nums">
                      {activeStockTrace.matches.length} 只命中
                    </Badge>
                  ) : null}
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="ml-auto h-5 flex-none px-1.5 text-2xs"
                    onClick={() => {
                      setStockSearchInput("");
                      setStockSearchQuery("");
                    }}
                  >
                    <X className="size-3" />
                    关闭
                  </Button>
                </div>
                <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
                  {(stockTraceQuery.isLoading && !activeStockTrace && !stockTraceQuery.error) && (
                    <div className="space-y-1.5 p-3.5">
                      <Skeleton className="h-5 w-2/3" />
                      <Skeleton className="h-14 w-full rounded-lg" />
                    </div>
                  )}
                  {stockTraceQuery.error && (
                    <div className="p-3.5">
                      <Banner tone="fail" variant="inline" role="alert">
                        读取失败：{stockTraceQuery.error.problem.message}
                      </Banner>
                    </div>
                  )}
                  {activeStockTrace?.detail_state === "pruned" && (
                    <div className="p-3.5">
                      <Banner tone="mute" variant="inline">
                        已清理：该轮次超过保留期限的非交易逐股中间明细已清理；各节点出口计数、集合统计分母及受保护交易依据仍完整保留。
                      </Banner>
                    </div>
                  )}
                  {activeStockTrace?.detail_state === "empty" && (
                    <div className="p-3.5">
                      <Banner tone="mute" variant="inline">
                        当轮为空：本轮次未命中与「{activeStockTrace.query}」匹配的证券记录。
                      </Banner>
                    </div>
                  )}
                  {activeStockTrace?.matches.map((match: StockTraceMatch) => (
                    <div
                      key={`${match.security.market}.${match.security.code}`}
                      className="space-y-2.5 px-3.5 py-3"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-xs font-semibold text-foreground">
                          <SecurityLabel security={match.security} />
                        </span>
                        <span className="font-mono text-faint tabular-nums">
                          经过 {match.visited_node_ids.length} 节点 · {match.hops.length} 条记录
                        </span>
                        {match.protected && <Badge tone="ok">受保护交易依据</Badge>}
                      </div>
                      {match.hops.length > 0 && (
                        <ul className="divide-y divide-border-soft/70 overflow-hidden rounded-lg bg-inset/55">
                          {match.hops.map((hop, idx) => {
                            const canJump = list.some((r) => r.result_id === hop.result_id);
                            return (
                              <li
                                key={`${hop.result_id}-${hop.port_id ?? "end"}-${idx}`}
                                className="px-2.5 py-1.5"
                              >
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {canJump ? (
                                    <button
                                      type="button"
                                      onClick={() => openDrawerFor(hop.result_id, hop.port_id ?? undefined)}
                                      className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                                    >
                                      {hop.node_name || kindName(hop.node_kind)}
                                    </button>
                                  ) : (
                                    <span className="font-medium text-foreground">
                                      {hop.node_name || kindName(hop.node_kind)}
                                    </span>
                                  )}
                                  {hop.port_id && (
                                    <Badge
                                      tone={hop.port_id === ROUTE_INCOMPUTABLE_PORT_ID || hop.member_kind === "skipped" ? "warn" : "mute"}
                                    >
                                      {outputPortLabel(nodes.find((n) => n.node_id === hop.node_id), hop.port_id)}
                                    </Badge>
                                  )}
                                  {hop.rank != null && <span className="font-mono text-muted-foreground tabular-nums">第 {hop.rank} 名</span>}
                                  {hop.score != null && <span className="font-mono text-muted-foreground tabular-nums">分 {num(hop.score)}</span>}
                                  {hop.watchlist_snapshot && (
                                    <span className="font-mono text-muted-foreground tabular-nums">
                                      入池价 {hop.watchlist_snapshot.entry_price != null ? formatPrice(hop.watchlist_snapshot.entry_price, match.security) : "不可算"}
                                      {hop.watchlist_snapshot.entry_rank != null ? ` · 入池第 ${hop.watchlist_snapshot.entry_rank} 名` : ""}
                                    </span>
                                  )}
                                </div>
                                {hop.order_event && (
                                  <p className="mt-0.5 font-mono text-muted-foreground tabular-nums">
                                    委托事件：累计成交 {hop.order_event.cumulative_filled_shares} 股
                                  </p>
                                )}
                                {hop.problem && <p className="mt-0.5 text-warn-fg">{hop.problem.message}</p>}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                      {match.units.length > 0 && (
                        <div className="divide-y divide-border-soft/70 border-t border-border-soft pt-2">
                          {match.units.map((unit: UnitTradeTrace) => (
                            <div key={unit.unit_id} className="space-y-1 py-1.5 first:pt-0 last:pb-0">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <PeekLink
                                  target={{ kind: "unit", id: unit.unit_id }}
                                  className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                                >
                                  {unitLabel(unit.unit_id, catalog)}
                                </PeekLink>
                                <EnvironmentPill environment={unit.environment} />
                                <span className="font-mono text-faint tabular-nums">
                                  计划 {unit.plans.length} · 原单 {unit.orders.length} · 成交 {unit.fills.length}
                                </span>
                              </div>
                              {unit.plans.map((plan) => (
                                <div key={plan.plan_id} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-body tabular-nums">
                                  <span>
                                    {TRADE_ACTION_LABEL[plan.action]} ·{" "}
                                    <span className={plan.side === "buy" ? "font-semibold text-buy-fg" : "font-semibold text-sell-fg"}>
                                      {plan.side === "buy" ? "买" : "卖"}
                                    </span>{" "}
                                    {plan.shares} 股 @ {formatPrice(plan.limit_price, match.security)}（{plan.current_shares} → {plan.target_shares}）· {PLAN_OUTCOME[plan.status]}
                                  </span>
                                  <PeekLink
                                    target={{ kind: "plan", id: plan.plan_id }}
                                    className="inline-flex items-center gap-0.5 text-info-fg hover:underline"
                                  >
                                    {shortId(plan.plan_id, "P-")}
                                    <ArrowUpRight aria-hidden className="size-2.5" />
                                  </PeekLink>
                                </div>
                              ))}
                              {unit.skips.map((skip) => (
                                <p key={skip.intent_id} className="text-warn-fg">
                                  跳过（{skip.node_name}）：{skip.reason}
                                </p>
                              ))}
                              {unit.orders.map((ord) => (
                                <div key={ord.order_id} className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 font-mono text-muted-foreground tabular-nums">
                                  <PeekLink
                                    target={{ kind: "order", id: ord.order_id }}
                                    className="inline-flex items-center gap-0.5 text-info-fg hover:underline"
                                  >
                                    原单 {shortId(ord.order_id, "O-")}
                                    <ArrowUpRight aria-hidden className="size-2.5" />
                                  </PeekLink>
                                  <span>
                                    · 已成 {ord.filled_shares} 股 · {orderTerminationLabel(ord.termination, ord.filled_shares)}
                                  </span>
                                </div>
                              ))}
                              {unit.fills.map((fill) => (
                                <p key={fill.fill_id} className="font-mono text-muted-foreground tabular-nums">
                                  成交 {fill.shares} 股 · 金额 {yuan(fill.amount)}
                                </p>
                              ))}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                  {activeStockTrace && activeStockTrace.formula_snapshots.length > 0 && (
                    <div className="bg-inset/35 px-3.5 py-2 text-2xs text-muted-foreground">
                      <span className="font-medium text-foreground">冻结公式快照：</span>
                      {activeStockTrace.formula_snapshots.map((snap) => snap.definition.name).join("、")}
                    </div>
                  )}
                </div>
              </div>
            ) : tracedSubject ? (
              <div className="flex items-center gap-2 rounded-lg border border-border-soft bg-card/95 px-2.5 py-1.5 text-2xs shadow-control backdrop-blur-xs">
                <StatusDot tone="live" />
                <span className="font-medium text-foreground">
                  实际路径高亮：{securityText(activeTrace?.subject ?? tracedSubject)}
                </span>
                {activeTrace && (
                  <span className="font-mono text-muted-foreground tabular-nums">
                    {activeTrace.node_ids.length} 步
                  </span>
                )}
                {!drawerResult && activeTrace?.hops[0] && (
                  <Button
                    size="sm"
                    variant="ghost"
                    className="h-5 px-1.5 text-2xs text-foreground"
                    onClick={() => openDrawerFor(activeTrace.hops[0]!.result_id, activeTrace.hops[0]!.port_id ?? undefined)}
                  >
                    查看依据
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-5 px-1.5 text-2xs"
                  onClick={() => {
                    setTracedSubject(undefined);
                    setTraceExpanded(false);
                  }}
                >
                  <X className="size-3" />
                  清除
                </Button>
              </div>
            ) : undefined
      }
    </>
  );
}
