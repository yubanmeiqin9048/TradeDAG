/**
 * 当前修订预览态的只读节点检视面板：
 * 展示任意非触发节点的完整配置、关联实时资源（单元/公式/股票池/来源插件）、
 * 所属入口、上下游链路跳转、当前修订最近一轮产出，以及直达编辑图定位修改该节点的入口。
 */
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpLeft,
  ArrowUpRight,
  Clock,
  GitBranch,
  History,
  Pencil,
  X,
} from "lucide-react";
import type { ReactNode } from "react";

import { queryKeys } from "@/api/queries";
import {
  api,
  type Definition,
  type EntryOverview,
  type GraphNode,
  type Run,
  type StrategyGroup,
  type Unit,
  type Watchlist,
  type Workflow,
} from "@/api/resources";
import { EnvironmentPill } from "@/components/environment-pill";
import { PeekLink } from "@/components/quick-peek";
import { SecurityLabel } from "@/components/security-label";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CopyableId } from "@/components/ui/copy-button";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import { Tip } from "@/components/ui/tooltip";
import { subtractDecimal } from "@/lib/decimal";
import { beijingTime, shortId, yuan } from "@/lib/format";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  type ConditionGroup,
  type Edge,
  type FormulaUse,
  type InputSpec,
  type NumericOperand,
} from "@/lib/graph";
import {
  ENVIRONMENT_LABEL,
  INPUT_ADJUSTMENT_LABEL,
  INPUT_PERIOD_LABEL,
  ORDER_SCOPE_LABEL,
  RESULT_STATUS,
  RISK_VALIDITY_LABEL,
  RUN_STATUS,
  SIDE,
  TRADE_ACTION_LABEL,
  TRADING_MODE_LABEL,
  WATCHLIST_LIFETIME_LABEL,
  WATCHLIST_OPERATION_LABEL,
  pricingText,
  resultCountText,
  sessionsText,
} from "@/lib/labels";
import {
  computeNodeLineage,
  connectionPortNote,
  extractNodeFormulaIds,
  findLatestMatchingRunForNode,
  formatTradeSizingDetail,
} from "@/lib/node-preview";
import { SET_LABEL, SORT_LABEL, nodeDisplayTitle, unitLabelWithType } from "@/lib/node-summary";
import { workbenchQueryOptions } from "@/lib/query";
import { useOrigin } from "@/lib/return-link";
import {
  ROUTE_MODES,
  conditionSummary,
  confirmationSummary,
  formulaText,
  operandText,
} from "@/lib/route-rules";
import { resolveSourceRef } from "@/lib/source-catalog";
import { cn } from "@/lib/utils";
import { KindIcon } from "@/pages/graph-editor/canvas";

export interface NodePreviewCatalog {
  strategies: StrategyGroup[];
  units: Unit[];
  watchlists: Watchlist[];
  formulas: Definition[];
}

function formatInputSpec(inputs: InputSpec): string {
  const parts = [
    INPUT_PERIOD_LABEL[inputs.period] ?? inputs.period,
    INPUT_ADJUSTMENT_LABEL[inputs.adjustment] ?? inputs.adjustment,
    `窗口 ${inputs.window}`,
  ];
  if (inputs.include_in_progress) parts.push("含进行中 K 线");
  return parts.join(" · ");
}

function SectionHeading({ title, aside }: { title: string; aside?: ReactNode }) {
  return (
    <div className="mb-2 flex items-center justify-between gap-2">
      <h3 className="text-2xs font-semibold text-muted-foreground">{title}</h3>
      {aside && <div className="flex items-center gap-1.5 text-2xs text-faint">{aside}</div>}
    </div>
  );
}

function DetailList({ items }: { items: Array<{ label: string; value: ReactNode }> }) {
  return (
    <dl className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/35 text-2xs">
      {items.map((item) => (
        <div key={item.label} className="flex flex-col gap-0.5 px-2.5 py-2">
          <dt className="text-faint">{item.label}</dt>
          <dd className="leading-relaxed font-medium text-foreground">{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function UnitSummaryList({
  unitIds,
  units,
  emptyLabel = "未选择交易单元",
}: {
  unitIds: readonly string[];
  units: readonly Unit[];
  emptyLabel?: string;
}) {
  if (!unitIds.length) {
    return <p className="text-2xs text-faint">{emptyLabel}</p>;
  }
  return (
    <ul className="space-y-1.5">
      {unitIds.map((unitId) => {
        const unit = units.find((u) => u.unit_id === unitId);
        if (!unit) {
          return (
            <li
              key={unitId}
              className="flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/40 px-2.5 py-2 text-2xs"
            >
              <span className="font-mono text-muted-foreground">{shortId(unitId, "U-")}</span>
              <Badge tone="warn">未找到单元</Badge>
            </li>
          );
        }
        const availableCash = subtractDecimal(unit.cash, unit.reserved_cash);
        const hasBlocker = unit.blockers.length > 0;
        return (
          <li
            key={unitId}
            className="rounded-lg border border-border-soft bg-inset/40 px-2.5 py-2 text-2xs transition-colors hover:border-border"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-1.5">
                <PeekLink
                  target={{ kind: "unit", id: unit.unit_id }}
                  className="truncate font-medium text-foreground hover:underline"
                >
                  {unit.config.name}
                </PeekLink>
                <EnvironmentPill environment={unit.environment} />
                {unit.archived && <Badge tone="mute">已归档</Badge>}
                {unit.effective_trading_mode === "paused" && <Badge tone="fail">暂停委托</Badge>}
                {unit.effective_trading_mode === "reduce_only" && <Badge tone="warn">只减不增</Badge>}
              </div>
              <PeekLink
                target={{ kind: "unit", id: unit.unit_id }}
                className="inline-flex shrink-0 items-center gap-0.5 text-faint hover:text-foreground"
              >
                <span>速览</span>
                <ArrowUpRight className="size-3" />
              </PeekLink>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 font-mono text-muted-foreground tabular-nums">
              <span>可用 {yuan(availableCash)} 元</span>
              <span>
                名额 {unit.occupied_holding_quota}/{unit.config.max_holdings}
              </span>
              {unit.config.max_single_position_pct != null &&
                Number.isFinite(Number(unit.config.max_single_position_pct)) && (
                  <span>
                    单股上限 {Number((Number(unit.config.max_single_position_pct) * 100).toPrecision(10))}%
                  </span>
                )}
            </div>
            {hasBlocker && (
              <div className="mt-1 flex items-center gap-1 text-warn-fg">
                <AlertTriangle aria-hidden className="size-3 shrink-0" />
                <span className="truncate">{unit.blockers[0]!.message}</span>
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

function WatchlistSummaryRow({
  watchlistId,
  watchlists,
  from,
}: {
  watchlistId: string;
  watchlists: readonly Watchlist[];
  from: string;
}) {
  if (!watchlistId.trim()) {
    return <span className="text-faint">未选择股票池</span>;
  }
  const wl = watchlists.find((w) => w.watchlist_id === watchlistId);
  if (!wl) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <span className="font-mono text-muted-foreground">{shortId(watchlistId, "WL-")}</span>
        <Badge tone="warn">未找到股票池</Badge>
      </span>
    );
  }
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <span className="font-medium text-foreground">{wl.name}</span>
        <Badge tone="mute">{WATCHLIST_LIFETIME_LABEL[wl.lifetime]}</Badge>
        <span className="font-mono text-muted-foreground tabular-nums">{wl.member_count} 只</span>
      </div>
      <Link
        to="/watchlists"
        search={{ from }}
        className="inline-flex shrink-0 items-center gap-0.5 text-2xs font-normal text-muted-foreground hover:text-foreground hover:underline"
      >
        <span>查看股票池</span>
        <ArrowUpRight className="size-3" />
      </Link>
    </div>
  );
}

function ReferencedFormulasSection({
  formulaIds,
  formulas,
  from,
}: {
  formulaIds: readonly string[];
  formulas: readonly Definition[];
  from: string;
}) {
  if (!formulaIds.length) return null;
  return (
    <section className="px-3 py-3">
      <SectionHeading title="引用公式" aside={`${formulaIds.length} 个`} />
      <ul className="space-y-1.5">
        {formulaIds.map((formulaId) => {
          const def = formulas.find((f) => f.formula_id === formulaId);
          return (
            <li
              key={formulaId}
              className="flex items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset/40 px-2.5 py-1.5 text-2xs"
            >
              <div className="min-w-0">
                <div className="truncate font-medium text-foreground">
                  {def ? def.name : shortId(formulaId, "F-")}
                </div>
                <div className="truncate text-faint">
                  {def
                    ? `${def.archived ? "已归档 · " : ""}${def.outputs.length} 个输出`
                    : "公式库中未找到此公式"}
                </div>
              </div>
              {def ? (
                <Link
                  to="/formulas/$formulaId"
                  params={{ formulaId: def.formula_id }}
                  search={{ from }}
                  className="inline-flex shrink-0 items-center gap-0.5 text-muted-foreground hover:text-foreground hover:underline"
                >
                  <span>公式库</span>
                  <ArrowUpRight className="size-3" />
                </Link>
              ) : (
                <Badge tone="warn">缺失</Badge>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function NodePreviewInspector({
  wf,
  graph,
  node,
  focusedPortId,
  kindName,
  catalog,
  entries,
  runs,
  latestRun,
  onClose,
  onEditNode,
  onSelectNode,
  onSelectEntry,
  onFocusPort,
  onOpenRun,
}: {
  wf: Workflow;
  graph: { nodes: readonly GraphNode[]; edges: readonly Edge[] };
  node: GraphNode;
  focusedPortId?: string;
  kindName: (kind: string) => string;
  catalog: NodePreviewCatalog;
  entries: readonly EntryOverview[];
  runs: readonly Run[];
  latestRun?: Run;
  onClose: () => void;
  onEditNode: (nodeId: string) => void;
  onSelectNode: (nodeId: string, portId?: string) => void;
  onSelectEntry: (entryId: string) => void;
  onFocusPort: (portId: string | undefined) => void;
  onOpenRun: (runId: string, nodeId?: string) => void;
}) {
  const from = useOrigin();
  const byId = new Map(graph.nodes.map((n) => [n.node_id, n]));
  const entryById = new Map(entries.map((e) => [e.entry_id, e]));
  const lineage = computeNodeLineage(graph, node.node_id, focusedPortId);
  const formulaIds = extractNodeFormulaIds(node.config);
  const matchingRun = findLatestMatchingRunForNode(
    runs,
    wf.revision_id,
    node.node_id,
    lineage.coveringEntryIds,
  );

  const matchingResults = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.runs.results(matchingRun?.run_id ?? "", matchingRun?.status ?? ""),
      queryFn: (s) => api.runResults(matchingRun!.run_id, { offset: 0, limit: 200 }, s),
      enabled: Boolean(matchingRun),
      topics: ["runs"],
    }),
  );
  const latestNodeResult = matchingResults.data?.items.find((r) => r.node_id === node.node_id);

  const title = nodeDisplayTitle(node, kindName);
  const kindLabel =
    node.config.kind === "trade"
      ? TRADE_ACTION_LABEL[node.config.action]
      : kindName(node.config.kind);
  const isUnreachable = lineage.coveringEntryIds.length === 0;

  const renderConfigSection = (): ReactNode => {
    const c = node.config;
    switch (c.kind) {
      case "trigger":
        return null;
      case "source": {
        const refStatus = resolveSourceRef(
          { plugin_id: c.plugin_id, strategy_id: c.strategy_id },
          catalog.strategies,
        );
        const statusBadge =
          refStatus.state === "available" ? (
            <Badge tone="ok">可用</Badge>
          ) : refStatus.state === "unset" ? (
            <Badge tone="mute">未配置</Badge>
          ) : (
            <Badge tone="warn">
              {refStatus.state === "plugin_unavailable"
                ? "插件不可用"
                : refStatus.state === "plugin_missing"
                  ? "插件缺失"
                  : "策略未提供"}
            </Badge>
          );
        const items: Array<{ label: string; value: ReactNode }> = [
          {
            label: "来源插件",
            value: (
              <div className="flex items-center justify-between gap-2">
                <span>
                  {refStatus.state === "available" ||
                  refStatus.state === "plugin_unavailable" ||
                  refStatus.state === "strategy_missing"
                    ? refStatus.plugin_name
                    : c.plugin_id || "未选择插件"}
                </span>
                {statusBadge}
              </div>
            ),
          },
          {
            label: "外部策略",
            value:
              refStatus.state === "available"
                ? refStatus.strategy_name
                : c.strategy_id || "未选择策略",
          },
        ];
        if (refStatus.state === "plugin_unavailable" && refStatus.reason) {
          items.push({
            label: "受限原因",
            value: <span className="text-warn-fg">{refStatus.reason}</span>,
          });
        }
        return (
          <div className="space-y-2">
            <DetailList items={items} />
            {refStatus.state !== "available" && refStatus.state !== "unset" && (
              <Link
                to="/plugins"
                search={{ from }}
                className="inline-flex items-center gap-1 text-2xs font-medium text-foreground hover:underline"
              >
                <span>前往插件管理检查</span>
                <ArrowUpRight className="size-3" />
              </Link>
            )}
          </div>
        );
      }
      case "watchlist":
        return (
          <DetailList
            items={[
              {
                label: "目标股票池",
                value: (
                  <WatchlistSummaryRow
                    watchlistId={c.watchlist_id}
                    watchlists={catalog.watchlists}
                    from={from}
                  />
                ),
              },
            ]}
          />
        );
      case "positions":
        return (
          <div className="space-y-2">
            <p className="text-2xs text-muted-foreground">读取以下交易单元的当前持仓（分单元独立核算）：</p>
            <UnitSummaryList unitIds={c.unit_ids} units={catalog.units} />
          </div>
        );
      case "open_orders":
        return (
          <div className="space-y-2.5">
            <DetailList
              items={[
                { label: "买卖方向", value: c.side ? SIDE[c.side] : "全部方向" },
                { label: "委托归属范围", value: ORDER_SCOPE_LABEL[c.scope ?? "current_workflow"] },
              ]}
            />
            <div className="space-y-1.5">
              <div className="text-2xs text-faint">交易单元范围</div>
              <UnitSummaryList unitIds={c.unit_ids ?? []} units={catalog.units} />
            </div>
          </div>
        );
      case "securities":
        if (!c.securities.length) {
          return <p className="text-2xs text-faint">未指定任何股票</p>;
        }
        return (
          <ul className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/35 text-2xs">
            {c.securities.map((sec) => (
              <li
                key={`${sec.market}.${sec.code}`}
                className="flex items-center justify-between gap-2 px-2.5 py-1.5"
              >
                <SecurityLabel security={sec} />
              </li>
            ))}
          </ul>
        );
      case "compute":
        if (!c.fields.length) {
          return <p className="text-2xs text-faint">尚未配置计算项</p>;
        }
        return (
          <ol className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/35 text-2xs">
            {c.fields.map((item, idx) => (
              <li key={idx} className="space-y-1 px-2.5 py-2">
                {item.kind === "field" ? (
                  <>
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono text-faint tabular-nums">{idx + 1}.</span>
                      <span className="font-semibold text-foreground">
                        {item.name.trim() || "未命名字段"}
                      </span>
                    </div>
                    <div className="pl-4 font-mono text-body break-all">
                      {operandText(item.value as NumericOperand, catalog.formulas)}
                    </div>
                  </>
                ) : (
                  <>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-faint tabular-nums">{idx + 1}.</span>
                      <span className="font-semibold text-foreground">
                        {formulaText(item.use as FormulaUse, catalog.formulas)}
                      </span>
                    </div>
                    <div className="pl-4 text-muted-foreground">
                      {formatInputSpec(item.use.inputs)}
                    </div>
                    {Object.keys(item.aliases ?? {}).length > 0 && (
                      <div className="pl-4 text-faint">
                        输出命名：
                        {Object.entries(item.aliases ?? {})
                          .map(([orig, alias]) => `${orig} → ${alias}`)
                          .join("、")}
                      </div>
                    )}
                  </>
                )}
              </li>
            ))}
          </ol>
        );
      case "route": {
        const modeMeta = ROUTE_MODES.find((m) => m.value === c.match_mode);
        const connectedPorts = new Set(
          graph.edges.filter((e) => e.source_node_id === node.node_id).map((e) => e.source_port_id),
        );
        return (
          <div className="space-y-2.5">
            <DetailList
              items={[
                {
                  label: "匹配方式",
                  value: (
                    <div>
                      <div>{modeMeta?.label ?? c.match_mode}</div>
                      {modeMeta && (
                        <p className="mt-0.5 text-2xs font-normal text-muted-foreground">
                          {modeMeta.description}
                        </p>
                      )}
                    </div>
                  ),
                },
                ...((c.unit_ids?.length ?? 0) > 0
                  ? [
                      {
                        label: "分单元独立判断",
                        value: c.unit_ids.map((id) => unitLabelWithType(id, catalog)).join("、"),
                      },
                    ]
                  : []),
              ]}
            />
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-2xs">
                <span className="text-faint">分流规则（{c.rules.length} 路）</span>
                {focusedPortId && (
                  <button
                    type="button"
                    onClick={() => onFocusPort(undefined)}
                    className="cursor-pointer text-muted-foreground hover:text-foreground hover:underline"
                  >
                    显示全部分支
                  </button>
                )}
              </div>
              <ol className="space-y-1.5">
                {c.rules.map((rule, idx) => {
                  const isFocused = focusedPortId === rule.port_id;
                  const connected = connectedPorts.has(rule.port_id);
                  const conf = confirmationSummary(rule);
                  return (
                    <li key={rule.port_id}>
                      <button
                        type="button"
                        onClick={() => onFocusPort(isFocused ? undefined : rule.port_id)}
                        className={cn(
                          "w-full cursor-pointer rounded-lg border px-2.5 py-2 text-left text-2xs transition-colors",
                          isFocused
                            ? "border-primary/50 bg-primary/[.06] ring-1 ring-inset ring-primary/25"
                            : "border-border-soft bg-inset/35 hover:border-border hover:bg-inset/60",
                        )}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex min-w-0 items-center gap-1.5 font-semibold text-foreground">
                            <span className="inline-flex size-4 shrink-0 items-center justify-center rounded bg-card font-mono text-[10px] text-muted-foreground ring-1 ring-inset ring-border-soft">
                              {idx + 1}
                            </span>
                            <span className="truncate">{rule.name}</span>
                          </span>
                          <span className="shrink-0 text-[10.5px] text-faint">
                            {connected ? "已连下游" : "未连"}
                          </span>
                        </div>
                        <p className="mt-1 pl-5.5 leading-relaxed text-body">
                          {rule.condition.items.length
                            ? conditionSummary(rule.condition as ConditionGroup, catalog.formulas)
                            : "未配置条件"}
                        </p>
                        {conf && (
                          <p className="mt-1 pl-5.5 text-muted-foreground">确认与放行：{conf}</p>
                        )}
                      </button>
                    </li>
                  );
                })}
              </ol>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pt-0.5 text-2xs text-faint">
                <span>
                  其他（兜底）：{connectedPorts.has(ROUTE_OTHER_PORT_ID) ? "已连下游" : c.show_other ? "已显示未连" : "已隐藏"}
                </span>
                <span>
                  不可计算：{connectedPorts.has(ROUTE_INCOMPUTABLE_PORT_ID) ? "已连下游" : c.show_incomputable ? "已显示未连" : "已隐藏"}
                </span>
              </div>
            </div>
          </div>
        );
      }
      case "set": {
        const items: Array<{ label: string; value: ReactNode }> = [
          { label: "集合运算", value: SET_LABEL[c.operation] ?? c.operation },
        ];
        if (c.operation === "difference") {
          const nameOfEdge = (edge: Edge) => {
            const src = byId.get(edge.source_node_id);
            return src ? nodeDisplayTitle(src, kindName) : shortId(edge.source_node_id, "N-");
          };
          const minuends = graph.edges
            .filter(
              (e) =>
                e.kind === "data" &&
                e.target_node_id === node.node_id &&
                e.target_port_id === "minuend",
            )
            .map(nameOfEdge);
          const subtrahends = graph.edges
            .filter(
              (e) =>
                e.kind === "data" &&
                e.target_node_id === node.node_id &&
                e.target_port_id === "subtrahend",
            )
            .map(nameOfEdge);
          items.push({
            label: "保留名单（被减集）",
            value: minuends.length ? minuends.join("、") : "未连接",
          });
          items.push({
            label: "排除名单（减集）",
            value: subtrahends.length ? subtrahends.join("、") : "未连接",
          });
        }
        return <DetailList items={items} />;
      }
      case "sort":
        return (
          <div className="space-y-2">
            <DetailList
              items={[
                { label: "排序方式", value: SORT_LABEL[c.method] ?? c.method },
                ...(c.top_n != null
                  ? [{ label: "内置截取", value: `仅保留前 ${c.top_n} 只` }]
                  : []),
              ]}
            />
            {c.terms.length > 0 ? (
              <ol className="divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/35 text-2xs">
                {c.terms.map((term, idx) => {
                  const metric = operandText(term.value as NumericOperand, catalog.formulas);
                  return (
                    <li key={idx} className="flex items-start justify-between gap-2 px-2.5 py-2">
                      <span className="min-w-0 text-foreground">
                        <span className="mr-1.5 font-mono text-faint">{idx + 1}.</span>
                        <span className="font-medium break-all">{metric}</span>
                      </span>
                      <span className="shrink-0 font-mono text-muted-foreground tabular-nums">
                        {term.direction === "descending" ? "↓降序" : "↑升序"}
                        {c.method === "weighted" ? ` · 权重 ${term.weight}` : ""}
                      </span>
                    </li>
                  );
                })}
              </ol>
            ) : (
              <p className="text-2xs text-faint">未配置排序项</p>
            )}
          </div>
        );
      case "take":
        return <DetailList items={[{ label: "截取数量", value: `按当前顺序保留前 ${c.count} 只` }]} />;
      case "watchlist_write":
        return (
          <DetailList
            items={[
              {
                label: "目标股票池",
                value: (
                  <WatchlistSummaryRow
                    watchlistId={c.watchlist_id}
                    watchlists={catalog.watchlists}
                    from={from}
                  />
                ),
              },
              {
                label: "写入方式",
                value:
                  c.operation === "add"
                    ? c.update_existing
                      ? "添加（更新已有成员快照）"
                      : "添加（保留已有成员快照）"
                    : WATCHLIST_OPERATION_LABEL[c.operation],
              },
              ...(c.operation !== "remove" && (c.capture_fields?.length ?? 0) > 0
                ? [
                    {
                      label: "捕获快照字段",
                      value: c.capture_fields.join("、"),
                    },
                  ]
                : []),
            ]}
          />
        );
      case "trade": {
        const sizingLines = formatTradeSizingDetail(
          c.action,
          c.sizing,
          c.max_buy_count,
          catalog.formulas,
        );
        const scope = c.unit_scope ?? "fixed";
        const detailItems: Array<{ label: string; value: ReactNode }> = [
          { label: "交易动作", value: TRADE_ACTION_LABEL[c.action] },
          {
            label: "数量 / 仓位规则",
            value: (
              <div className="space-y-0.5">
                {sizingLines.map((line) => (
                  <div key={line}>{line}</div>
                ))}
              </div>
            ),
          },
          { label: "委托定价", value: pricingText(c.rule.pricing) },
          {
            label: "确认方式",
            value:
              c.rule.confirmation === "auto"
                ? "自动提交（仍受入口提交许可约束）"
                : "人工确认",
          },
          { label: "允许交易时段", value: sessionsText(c.rule) },
          {
            label: "优先级与约束",
            value: [
              `优先级 ${c.rule.priority}`,
              c.rule.shortage_policy === "skip" ? "资金/份额不足时跳过" : "资金/份额不足时按可用量缩减",
              ...(c.rule.pre_submit ? ["允许预提交"] : []),
            ].join(" · "),
          },
        ];
        return (
          <div className="space-y-2.5">
            <DetailList items={detailItems} />
            <div className="space-y-1.5">
              <div className="text-2xs text-faint">目标交易单元</div>
              {scope === "inherit" ? (
                <p className="rounded-lg border border-border-soft bg-inset/35 px-2.5 py-2 text-2xs text-body">
                  沿用输入股票集合的交易单元归属
                </p>
              ) : (
                <UnitSummaryList unitIds={c.unit_ids ?? []} units={catalog.units} />
              )}
            </div>
          </div>
        );
      }
      case "cancel": {
        const scope = c.unit_scope ?? "inherit";
        return (
          <div className="space-y-2.5">
            <DetailList
              items={[
                { label: "撤单方向", value: c.side ? SIDE[c.side] : "全部方向" },
                { label: "委托归属范围", value: ORDER_SCOPE_LABEL[c.scope ?? "current_workflow"] },
              ]}
            />
            <div className="space-y-1.5">
              <div className="text-2xs text-faint">目标交易单元</div>
              {scope === "inherit" ? (
                <p className="rounded-lg border border-border-soft bg-inset/35 px-2.5 py-2 text-2xs text-body">
                  沿用输入股票集合的交易单元归属
                </p>
              ) : (
                <UnitSummaryList unitIds={c.unit_ids ?? []} units={catalog.units} />
              )}
            </div>
          </div>
        );
      }
      case "unit_risk": {
        return (
          <div className="space-y-2.5">
            <DetailList
              items={[
                { label: "目标交易模式", value: TRADING_MODE_LABEL[c.trading_mode ?? "allow_all"] },
                {
                  label: "总仓位上限",
                  value: c.total_position_pct ? operandText(c.total_position_pct, catalog.formulas) : "不额外收紧上限",
                },
                { label: "约束有效期", value: RISK_VALIDITY_LABEL[c.validity ?? "trading_day"] },
                ...(c.label?.trim() ? [{ label: "备注标签", value: c.label.trim() }] : []),
              ]}
            />
            <div className="space-y-1.5">
              <div className="text-2xs text-faint">目标交易单元</div>
              <UnitSummaryList unitIds={c.unit_ids ?? []} units={catalog.units} />
            </div>
          </div>
        );
      }
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-card">
      {/* 头部：节点图标、标题、编辑直达与关闭 */}
      <div className="flex h-10 flex-none items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-3">
        <div className="flex min-w-0 items-center gap-2">
          <KindIcon
            kind={node.config.kind}
            action={node.config.kind === "trade" ? node.config.action : undefined}
            className="size-6 rounded-[6px]"
            iconClassName="size-3"
          />
          <div className="flex min-w-0 items-center gap-1.5">
            <h2 className="truncate text-xs font-semibold text-foreground">{title}</h2>
            <Badge tone="mute" className="flex-none">
              {kindLabel}
            </Badge>
          </div>
        </div>
        <div className="flex flex-none items-center gap-1">
          {!wf.archived && (
            <Tip content="进入编辑图并定位到此节点">
              <Button
                size="sm"
                variant="secondary"
                className="h-6.5 px-2 text-2xs"
                onClick={() => onEditNode(node.node_id)}
              >
                <Pencil className="size-3" />
                编辑节点
              </Button>
            </Tip>
          )}
          <Button
            size="icon"
            variant="ghost"
            aria-label="关闭节点检视"
            onClick={onClose}
            className="size-7 text-faint hover:text-foreground"
          >
            <X className="size-3.5" />
          </Button>
        </div>
      </div>

      {/* 主内容滚动区 */}
      <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
        {/* 状态与所属入口 */}
        <section className="space-y-2 px-3 py-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5">
              {!node.enabled && <Badge tone="mute">已停用</Badge>}
              {isUnreachable && <Badge tone="warn">未连接入口</Badge>}
              {node.enabled && !isUnreachable && (
                <span className="inline-flex items-center gap-1.5 text-2xs text-muted-foreground">
                  <GitBranch aria-hidden className="size-3" />
                  <span>当前修订只读配置</span>
                </span>
              )}
            </div>
            <CopyableId value={node.node_id} label="节点编号" display={shortId(node.node_id, "N-")} />
          </div>

          {lineage.coveringEntryIds.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-2xs text-faint">所属入口：</span>
              {lineage.coveringEntryIds.map((entryId) => {
                const entryNode = byId.get(entryId);
                const overview = entryById.get(entryId);
                const label =
                  overview?.name ??
                  (entryNode ? nodeDisplayTitle(entryNode, kindName) : shortId(entryId, "E-"));
                const authSummary = overview
                  ? `${ENVIRONMENT_LABEL.live}${overview.live_authorized ? "允" : "禁"} · ${ENVIRONMENT_LABEL.simulated}${overview.simulated_authorized ? "允" : "禁"}`
                  : undefined;
                return (
                  <Tip key={entryId} content={authSummary ? `点击查看入口控制（${authSummary}）` : "点击查看入口控制"}>
                    <button
                      type="button"
                      onClick={() => onSelectEntry(entryId)}
                      className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-border-soft bg-inset/60 px-2 py-0.5 text-2xs font-medium text-body transition-colors hover:border-border hover:bg-accent/70 hover:text-foreground"
                    >
                      <StatusDot tone={overview?.paused ? "warn" : "ok"} />
                      <span className="max-w-[160px] truncate">{label}</span>
                    </button>
                  </Tip>
                );
              })}
            </div>
          ) : (
            <p className="text-2xs text-muted-foreground">
              该节点未连接到任何触发入口，正式运行时不会被执行。
            </p>
          )}
        </section>

        {/* 节点完整配置 */}
        <section className="px-3 py-3">
          <SectionHeading title="节点配置" />
          {renderConfigSection()}
        </section>

        {/* 引用公式快捷入口 */}
        <ReferencedFormulasSection
          formulaIds={formulaIds}
          formulas={catalog.formulas}
          from={from}
        />

        {/* 上下游链路跳转 */}
        <section className="px-3 py-3">
          <SectionHeading title="上下游链路" />
          <div className="space-y-2 text-2xs">
            <div className="space-y-1">
              <div className="flex items-center gap-1 text-faint">
                <ArrowUpLeft aria-hidden className="size-3" />
                <span>上游输入（{lineage.directUpstream.length}）</span>
              </div>
              {lineage.directUpstream.length > 0 ? (
                <div className="flex flex-wrap gap-1.5">
                  {lineage.directUpstream.map((conn) => {
                    const src = byId.get(conn.nodeId);
                    const note = connectionPortNote(src, node, conn);
                    return (
                      <button
                        key={conn.edgeId}
                        type="button"
                        onClick={() => {
                          if (src?.config.kind === "trigger") onSelectEntry(src.node_id);
                          else onSelectNode(conn.nodeId);
                        }}
                        className="inline-flex max-w-full cursor-pointer items-center gap-1.5 rounded-md border border-border-soft bg-card px-2 py-1 text-left text-2xs text-body transition-colors hover:border-border hover:bg-accent/60 hover:text-foreground"
                      >
                        {src && (
                          <KindIcon
                            kind={src.config.kind}
                            action={src.config.kind === "trade" ? src.config.action : undefined}
                            className="size-4 rounded-[4px]"
                            iconClassName="size-2.5"
                          />
                        )}
                        <span className="truncate font-medium">
                          {src ? nodeDisplayTitle(src, kindName) : shortId(conn.nodeId, "N-")}
                        </span>
                        {note && <span className="shrink-0 text-faint">· {note}</span>}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <p className="text-faint">无上游节点</p>
              )}
            </div>

            <div className="space-y-1 border-t border-border-soft pt-2">
              <div className="flex items-center gap-1 text-faint">
                <ArrowDownRight aria-hidden className="size-3" />
                <span>
                  下游去向（{lineage.directDownstream.length}）
                  {focusedPortId ? " · 当前选中出口" : ""}
                </span>
              </div>
              {lineage.directDownstream.length > 0 ? (
                <div className="flex flex-wrap gap-1.5">
                  {lineage.directDownstream.map((conn) => {
                    const dst = byId.get(conn.nodeId);
                    const note = connectionPortNote(node, dst, conn);
                    return (
                      <button
                        key={conn.edgeId}
                        type="button"
                        onClick={() => onSelectNode(conn.nodeId)}
                        className="inline-flex max-w-full cursor-pointer items-center gap-1.5 rounded-md border border-border-soft bg-card px-2 py-1 text-left text-2xs text-body transition-colors hover:border-border hover:bg-accent/60 hover:text-foreground"
                      >
                        {dst && (
                          <KindIcon
                            kind={dst.config.kind}
                            action={dst.config.kind === "trade" ? dst.config.action : undefined}
                            className="size-4 rounded-[4px]"
                            iconClassName="size-2.5"
                          />
                        )}
                        <span className="truncate font-medium">
                          {dst ? nodeDisplayTitle(dst, kindName) : shortId(conn.nodeId, "N-")}
                        </span>
                        {note && <span className="shrink-0 text-faint">· {note}</span>}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <p className="text-faint">无下游节点（末端）</p>
              )}
            </div>
          </div>
        </section>

        {/* 当前修订最近一轮产出 */}
        <section className="px-3 py-3">
          <SectionHeading
            title="最近一轮表现"
            aside={
              matchingRun ? (
                <span className="font-mono tabular-nums">{shortId(matchingRun.run_id, "#")}</span>
              ) : undefined
            }
          />
          {matchingRun ? (
            <div className="space-y-2 rounded-lg border border-border-soft bg-inset/35 p-2.5 text-2xs">
              <div className="flex items-center justify-between gap-2">
                <span className="flex min-w-0 items-center gap-1.5 text-body">
                  <Clock aria-hidden className="size-3 shrink-0 text-faint" />
                  <span className="font-mono tabular-nums">{beijingTime(matchingRun.started_at)}</span>
                  <span className="truncate text-muted-foreground">
                    {entryById.get(matchingRun.entry_id)?.name ?? shortId(matchingRun.entry_id, "E-")}
                  </span>
                </span>
                <Badge
                  tone={RUN_STATUS[matchingRun.status][1]}
                  dot={matchingRun.status === "running"}
                >
                  {RUN_STATUS[matchingRun.status][0]}
                </Badge>
              </div>

              {matchingResults.isPending && !matchingResults.data ? (
                <Skeleton className="h-5 w-40" />
              ) : matchingResults.error ? (
                <p className="text-warn-fg">节点结果读取失败：{matchingResults.error.problem.message}</p>
              ) : latestNodeResult ? (
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={RESULT_STATUS[latestNodeResult.status][1]}>
                    {RESULT_STATUS[latestNodeResult.status][0]}
                  </Badge>
                  {(latestNodeResult.status === "succeeded" || latestNodeResult.status === "partial") && (
                    <span className="font-mono font-medium text-foreground tabular-nums">
                      {resultCountText(
                        node.config.kind,
                        latestNodeResult,
                        node.config.kind === "route" && node.config.match_mode === "independent"
                          ? "不可计算"
                          : undefined,
                        node.config.kind === "trade" ? node.config.action : undefined,
                      )}
                    </span>
                  )}
                  {latestNodeResult.problem && (
                    <span className="text-fail-fg">{latestNodeResult.problem.message}</span>
                  )}
                </div>
              ) : (
                <p className="text-muted-foreground">该轮次尚未生成此节点结果</p>
              )}

              <Button
                size="sm"
                variant="secondary"
                className="h-7 w-full justify-center text-2xs"
                onClick={() => onOpenRun(matchingRun.run_id, node.node_id)}
              >
                <History className="size-3" />
                进入轮次 {shortId(matchingRun.run_id, "#")} 查看明细
              </Button>
            </div>
          ) : (
            <div className="space-y-1.5 text-2xs text-muted-foreground">
              <p>当前修订尚无覆盖此节点的运行记录。</p>
              {latestRun && latestRun.revision_id !== wf.revision_id && (
                <button
                  type="button"
                  onClick={() => onOpenRun(latestRun.run_id)}
                  className="inline-flex cursor-pointer items-center gap-1 font-medium text-foreground hover:underline"
                >
                  <span>
                    查看最近一轮旧修订 {shortId(latestRun.revision_id, "r-")}（{shortId(latestRun.run_id, "#")}）
                  </span>
                  <ArrowUpRight className="size-3" />
                </button>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
