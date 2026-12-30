import { useQuery } from "@tanstack/react-query";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Route,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import type { ApiError } from "@/shared/api/client";
import { queryKeys } from "@/shared/api/queries";
import {
  api,
  type CanvasReplayRunDetail,
  type CanvasReplaySessionSummary,
  type Member,
  type MemberTrace,
  type RunStockTrace,
  type StockTraceMatch,
  type Subject,
  type Unit,
  type UnitTradeTrace,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { PositionLimitActionsList } from "@/shared/components/position-limit-actions";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Skeleton } from "@/shared/ui/skeleton";
import { StatusDot } from "@/shared/ui/status-dot";
import { Switch } from "@/shared/ui/switch";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/shared/ui/tabs";
import { Tip } from "@/shared/ui/tooltip";
import {
  CANCEL_OUTCOME_LABEL,
  RULE_EVAL_STATUS_LABEL,
  TRIGGER_KIND_LABEL,
  UNSETTLED_STATUS_LABEL,
  WATCHLIST_OP_LABEL,
  collectLeafMeasurements,
  displayNodeName,
  pnlToneClass,
  portDisplayLabel,
  replayOrderStatusLabel,
  subjectKey,
  subjectParts,
} from "@/shared/lib/backtest-trace";
import {
  beijingDateTime,
  beijingTime,
  formatPrice,
  roundDecimal,
  shares,
  signedPercent,
  yuan,
} from "@/shared/lib/format";
import { ROUTE_INCOMPUTABLE_PORT_ID, type Graph } from "@/features/workflow-editor/lib/graph";
import {
  RESULT_STATUS,
  ROUTE_STOP_REASON,
  TRADE_ACTION_LABEL,
  formatValueWithUnit,
  type Tone,
} from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";

import type { Overlay, PathHighlight, PortStatOverlay } from "./canvas";
import { Select } from "./inspector-primitives";

export { replayOrderStatusLabel, subjectKey };

export function buildReplayPathHighlight(
  stockTrace?: RunStockTrace,
  memberTrace?: MemberTrace,
): PathHighlight | undefined {
  if (stockTrace && stockTrace.matches.length > 0) {
    const nodeIds = new Set<string>();
    const portKeys = new Set<string>();
    const edgeIds = new Set<string>();
    for (const match of stockTrace.matches) {
      for (const nid of match.visited_node_ids) nodeIds.add(nid);
      for (const eid of match.traversed_edge_ids) edgeIds.add(eid);
      for (const hop of match.hops) {
        if (hop.port_id) portKeys.add(`${hop.node_id}:${hop.port_id}`);
      }
    }
    return { nodeIds, portKeys, edgeIds };
  }
  if (!memberTrace) return undefined;
  return {
    nodeIds: new Set(memberTrace.node_ids),
    portKeys: new Set(
      memberTrace.hops
        .filter((h) => Boolean(h.port_id))
        .map((h) => `${h.node_id}:${h.port_id}`),
    ),
    edgeIds: new Set(memberTrace.edge_ids),
  };
}

export function ReplayStockSearchForm({
  inputValue,
  activeQuery,
  disabled,
  onInputChange,
  onSubmit,
  onClear,
}: {
  inputValue: string;
  activeQuery: string;
  disabled?: boolean;
  onInputChange: (next: string) => void;
  onSubmit: (query: string) => void;
  onClear: () => void;
}) {
  return (
    <form
      className="flex items-center gap-1"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(inputValue.trim());
      }}
    >
      <div className="relative flex items-center">
        <Search aria-hidden className="pointer-events-none absolute left-2 size-3 text-faint" />
        <Input
          aria-label="按代码或简称追踪股票"
          placeholder="代码或简称追踪…"
          disabled={disabled}
          value={inputValue}
          onChange={(e) => onInputChange(e.target.value)}
          className="h-6.5 w-36 bg-card pl-6.5 pr-2 text-2xs sm:w-44"
        />
      </div>
      <Button
        type="submit"
        size="sm"
        variant="secondary"
        disabled={disabled}
        className="h-6.5 px-2 text-2xs"
      >
        追踪
      </Button>
      {activeQuery && (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          aria-label="清除股票追踪"
          onClick={onClear}
          className="h-6.5 px-1.5 text-2xs"
        >
          <X className="size-3" />
        </Button>
      )}
    </form>
  );
}

export function ReplayStockTraceFloatingPanel({
  graph,
  kindName,
  units,
  stockQuery,
  stockTrace,
  stockLoading,
  stockError,
  tracedSubject,
  memberTrace,
  onJumpNode,
  onClearStockSearch,
  onClearMemberTrace,
}: {
  graph: Graph;
  kindName: (kind: string) => string;
  units: readonly Unit[];
  stockQuery: string;
  stockTrace?: RunStockTrace;
  stockLoading: boolean;
  stockError?: string | null;
  tracedSubject?: Subject;
  memberTrace?: MemberTrace;
  onJumpNode: (nodeId: string, portId?: string) => void;
  onClearStockSearch: () => void;
  onClearMemberTrace: () => void;
}) {
  const unitNameById = useMemo(
    () => new Map(units.map((u) => [u.unit_id, u.config.name])),
    [units],
  );

  if (stockQuery) {
    return (
      <div
        data-testid="replay-stock-trace-panel"
        className="flex max-h-[min(420px,calc(100dvh-260px))] w-[min(420px,calc(100vw-40px))] flex-col overflow-hidden rounded-xl border border-border bg-card/96 text-2xs shadow-popover backdrop-blur-xs"
      >
        <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-inset/50 px-3.5 py-2">
          <Search aria-hidden className="size-3 text-muted-foreground" />
          <span className="truncate font-semibold text-foreground">按股追溯：{stockQuery}</span>
          {stockError ? (
            <Badge tone="warn">读取失败</Badge>
          ) : stockTrace?.detail_state === "empty" ? (
            <Badge tone="mute">当轮未命中</Badge>
          ) : stockTrace ? (
            <Badge tone="ok" className="font-mono tabular-nums">
              {stockTrace.matches.length} 只命中
            </Badge>
          ) : null}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            className="ml-auto h-5 flex-none px-1.5 text-2xs"
            onClick={onClearStockSearch}
          >
            <X className="size-3" />
            关闭
          </Button>
        </div>

        <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
          {stockLoading && !stockTrace && !stockError && (
            <div className="space-y-1.5 p-3">
              <Skeleton className="h-5 w-2/3" />
              <Skeleton className="h-14 w-full rounded-lg" />
            </div>
          )}
          {stockError && (
            <div className="p-3">
              <Banner tone="fail" variant="inline" role="alert">
                {stockError}
              </Banner>
            </div>
          )}
          {stockTrace?.detail_state === "empty" && (
            <div className="p-3">
              <Banner tone="mute" variant="inline">
                本轮未命中与「{stockTrace.query}」匹配的证券记录。
              </Banner>
            </div>
          )}
          {stockTrace?.matches.map((match: StockTraceMatch) => (
            <div
              key={`${match.security.market}.${match.security.code}`}
              className="space-y-2 px-3.5 py-2.5"
            >
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-xs font-semibold text-foreground">
                  <SecurityLabel security={match.security} />
                </span>
                <span className="font-mono text-faint tabular-nums">
                  经过 {match.visited_node_ids.length} 节点 · {match.hops.length} 条记录
                </span>
              </div>

              {match.hops.length > 0 && (
                <ul className="divide-y divide-border-soft/70 overflow-hidden rounded-lg bg-inset/55">
                  {match.hops.map((hop, idx) => {
                    const nodeObj = graph.nodes.find((n) => n.node_id === hop.node_id);
                    return (
                      <li
                        key={`${hop.result_id}-${hop.port_id ?? "end"}-${idx}`}
                        className="space-y-1 px-2.5 py-1.5"
                      >
                        <div className="flex flex-wrap items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onJumpNode(hop.node_id, hop.port_id ?? undefined)}
                            className="font-medium text-foreground transition-colors hover:text-primary hover:underline"
                          >
                            {hop.node_name || kindName(hop.node_kind)}
                          </button>
                          {hop.port_id && (
                            <Badge
                              tone={
                                hop.port_id === ROUTE_INCOMPUTABLE_PORT_ID ||
                                hop.member_kind === "skipped"
                                  ? "warn"
                                  : "mute"
                              }
                            >
                              {portDisplayLabel(nodeObj, hop.port_id)}
                            </Badge>
                          )}
                          {hop.rank != null && (
                            <span className="font-mono text-muted-foreground tabular-nums">
                              第 {hop.rank} 名
                            </span>
                          )}
                          {hop.score != null && (
                            <span className="font-mono text-muted-foreground tabular-nums">
                              分 {roundDecimal(String(hop.score), 2)}
                            </span>
                          )}
                          {hop.watchlist_snapshot && (
                            <span className="font-mono text-muted-foreground tabular-nums">
                              入池价{" "}
                              {hop.watchlist_snapshot.entry_price != null
                                ? formatPrice(hop.watchlist_snapshot.entry_price, match.security)
                                : "不可计算"}
                            </span>
                          )}
                        </div>

                        {(hop.computed_fields?.length ?? 0) > 0 && (
                          <div className="flex flex-wrap gap-1">
                            {hop.computed_fields.map((cf) => (
                              <span
                                key={`${cf.source_node_id}:${cf.name}`}
                                className="inline-flex items-center gap-1 rounded bg-card px-1.5 py-0.5 font-mono text-[10px] text-body ring-1 ring-border-soft tabular-nums"
                              >
                                <span className="font-sans text-muted-foreground">{cf.name}</span>
                                <span>
                                  {cf.value == null
                                    ? "不可计算"
                                    : formatValueWithUnit(cf.value, cf.unit)}
                                </span>
                              </span>
                            ))}
                          </div>
                        )}

                        {hop.problem && <p className="text-warn-fg">{hop.problem.message}</p>}
                      </li>
                    );
                  })}
                </ul>
              )}

              {match.units.length > 0 && (
                <div className="divide-y divide-border-soft/70 border-t border-border-soft pt-1.5">
                  {match.units.map((unit: UnitTradeTrace) => (
                    <div key={unit.unit_id} className="space-y-1 py-1 first:pt-0 last:pb-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium text-foreground">
                          {unitNameById.get(unit.unit_id) ?? unit.unit_id}
                        </span>
                        <EnvironmentPill environment={unit.environment} />
                      </div>
                      {unit.plans.map((plan) => (
                        <div
                          key={plan.plan_id}
                          className="font-mono text-body tabular-nums"
                        >
                          {TRADE_ACTION_LABEL[plan.action]} ·{" "}
                          <span
                            className={
                              plan.side === "buy"
                                ? "font-semibold text-buy-fg"
                                : "font-semibold text-sell-fg"
                            }
                          >
                            {plan.side === "buy" ? "买" : "卖"}
                          </span>{" "}
                          {shares(plan.shares)} 股 @ {formatPrice(plan.limit_price, match.security)}
                        </div>
                      ))}
                      {unit.skips.map((skip) => (
                        <p key={skip.intent_id} className="text-warn-fg">
                          跳过（{skip.node_name}）：{skip.reason}
                        </p>
                      ))}
                      {unit.orders.map((ord) => (
                        <div
                          key={ord.order_id}
                          className="font-mono text-muted-foreground tabular-nums"
                        >
                          {replayOrderStatusLabel(ord)} · 已成 {shares(ord.filled_shares)} 股
                          {ord.waiting_reason ? ` · ${ord.waiting_reason}` : ""}
                        </div>
                      ))}
                      {unit.fills.map((fill) => (
                        <div
                          key={fill.fill_id}
                          className="font-mono text-muted-foreground tabular-nums"
                        >
                          成交 {shares(fill.shares)} 股 · 金额 {yuan(fill.amount)} 元
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (tracedSubject) {
    const s = subjectParts(memberTrace?.subject ?? tracedSubject);
    return (
      <div
        data-testid="replay-member-trace-pill"
        className="flex items-center gap-2 rounded-lg border border-border bg-card/95 px-2.5 py-1.5 text-2xs shadow-control backdrop-blur-xs"
      >
        <StatusDot tone="live" />
        <span className="font-medium text-foreground">
          路径高亮：{s.name ? `${s.name} ${s.code}` : s.code}
        </span>
        {memberTrace && (
          <span className="font-mono text-muted-foreground tabular-nums">
            {memberTrace.node_ids.length} 步
          </span>
        )}
        <Button
          type="button"
          size="sm"
          variant="ghost"
          aria-label="清除路径高亮"
          className="h-5 px-1.5 text-2xs"
          onClick={onClearMemberTrace}
        >
          <X className="size-3" />
          清除
        </Button>
      </div>
    );
  }

  return null;
}

export function buildReplayRunOverlay(
  graph: Graph,
  detail: Pick<CanvasReplayRunDetail, "run" | "node_results">,
): Map<string, Overlay> {
  const byNode = new Map(detail.node_results.map((r) => [r.node_id, r]));
  const covered = new Set([...detail.run.node_ids, ...byNode.keys()]);
  const overlay = new Map<string, Overlay>();

  for (const n of graph.nodes) {
    const id = n.node_id;
    const r = byNode.get(id);
    if (id === detail.run.entry_id) {
      overlay.set(id, {
        label: "回放入口",
        tone: detail.run.status === "failed" ? "fail" : "mute",
        count: r ? `${r.total} 只` : undefined,
      });
    } else if (!covered.has(id)) {
      overlay.set(id, { label: "未参与本轮", tone: "mute", quiet: true });
    } else if (r) {
      const [statusLabel, statusTone] = RESULT_STATUS[r.status] ?? [r.status, "mute" as Tone];
      const known = r.status === "succeeded" || r.status === "partial";
      const count = known ? `${r.total} 只` : undefined;
      const hasSkipped = r.skipped_total > 0;
      const showLabel =
        r.status !== "succeeded"
          ? statusLabel
          : hasSkipped
            ? `跳过 ${r.skipped_total}`
            : "";
      const tone: Tone =
        r.status !== "succeeded" ? statusTone : hasSkipped ? "warn" : "ok";
      const abnormal =
        r.status === "failed" ||
        r.status === "read_failed" ||
        r.status === "timed_out" ||
        r.status === "expired" ||
        r.status === "not_computable" ||
        hasSkipped;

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
        tone,
        count,
        outputTotal: known ? r.total : undefined,
        title: r.problem?.message ?? r.submission_problem?.message,
        inputTotal: r.input_total,
        known,
        abnormal,
        ports: portsOverlay,
      });
    }
  }
  return overlay;
}

export interface ReplaySummaryStripProps {
  summary: CanvasReplaySessionSummary;
  clearing: boolean;
  panelExpanded: boolean;
  onTogglePanel: () => void;
  onClear: () => void;
  searchBar?: ReactNode;
  actionsExtra?: ReactNode;
  actionError?: ApiError;
}

export function ReplaySummaryStrip({
  summary,
  clearing,
  panelExpanded,
  onTogglePanel,
  onClear,
  searchBar,
  actionsExtra,
  actionError,
}: ReplaySummaryStripProps) {
  const { assumptions } = summary;
  const approx = assumptions.approximations;
  const minutePrecisionTradeDays = assumptions.minute_precision_trade_days ?? [];

  const degradedCodes = Array.from(
    new Set(assumptions.fine_degradations.map((d) => `${d.security.market}.${d.security.code}`)),
  );

  return (
    <section
      aria-label="画布回放摘要条"
      className="flex flex-none flex-col gap-1.5 border-b border-border bg-inset/55 px-3 py-1.5 text-xs sm:px-4"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <div className="flex items-center gap-1.5">
          <i aria-hidden className="size-2 flex-none rounded-full border-[1.75px] border-sim" />
          <span className="font-semibold text-foreground">画布回放</span>
          <Badge tone={summary.source_kind === "draft" ? "draft" : "mute"}>
            {summary.source_kind === "draft" ? "草稿" : "已保存修订"}
          </Badge>
          <Badge tone="mute">
            {summary.matching.matching_mode === "fine" ? "精细模式" : "标准模式"}
          </Badge>
          <span className="font-mono text-2xs text-muted-foreground tabular-nums">
            {summary.start_date} ~ {summary.end_date}（{summary.trading_days.length} 交易日）
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs tabular-nums">
          <span>
            <span className="font-sans text-2xs text-faint">净值 </span>
            {roundDecimal(summary.starting_nav, 4)} →{" "}
            <b className="font-semibold text-foreground">{roundDecimal(summary.ending_nav, 4)}</b>
          </span>
          <span>
            <span className="font-sans text-2xs text-faint">收益 </span>
            <b className={cn("font-semibold", pnlToneClass(summary.total_return_pct))}>
              {signedPercent(summary.total_return_pct)}
            </b>
          </span>
          <span className="text-2xs text-muted-foreground">
            资产 {yuan(summary.initial_capital)} → {yuan(summary.ending_equity)} 元
          </span>
          <span className="text-2xs text-body">
            轮次 {summary.total_rounds}（动作 {summary.trade_action_rounds}） · 委托{" "}
            {summary.order_count} · 成交 {summary.fill_count}
            {summary.cancelled_order_count > 0 ? ` · 撤单 ${summary.cancelled_order_count}` : ""}
            {summary.dividends.length > 0 ? ` · 派息 ${summary.dividends.length}` : ""}
          </span>
        </div>

        {searchBar}

        <div className="ml-auto flex items-center gap-1.5">
          {actionsExtra}
          <Button
            type="button"
            size="sm"
            variant="ghost"
            aria-label={panelExpanded ? "收起回放面板" : "展开回放面板"}
            onClick={onTogglePanel}
            className="h-6 px-2 text-2xs text-muted-foreground"
          >
            {panelExpanded ? (
              <>
                <ChevronDown className="size-3" />
                收起明细
              </>
            ) : (
              <>
                <ChevronUp className="size-3" />
                展开明细
              </>
            )}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            aria-label="清除回放会话"
            pending={clearing}
            pendingText="清除中…"
            onClick={onClear}
            className="h-6 px-2 text-2xs text-muted-foreground hover:text-fail-fg"
          >
            {!clearing && <Trash2 className="size-3" />}
            清除回放
          </Button>
        </div>
      </div>

      {(approx.book_pricing ||
        approx.static_facts ||
        approx.non_pit_sources ||
        assumptions.coalesced_triggers.length > 0 ||
        assumptions.fine_degraded_order_count > 0 ||
        assumptions.fine_degradations.length > 0 ||
        assumptions.tick_series_days.length > 0 ||
        minutePrecisionTradeDays.length > 0 ||
        assumptions.unsettled_holdings.length > 0) && (
        <div className="flex flex-wrap items-center gap-1.5">
          {approx.book_pricing && (
            <Badge tone="warn" className="font-mono tabular-nums">
              近似：盘口档位定价
              {assumptions.book_pricing_count > 0 ? ` ×${assumptions.book_pricing_count}` : ""}
            </Badge>
          )}
          {approx.static_facts && (
            <Badge tone="warn" className="font-mono tabular-nums">
              近似：静态板块/行业与 ETF 属性
              {assumptions.static_facts_count > 0 ? ` ×${assumptions.static_facts_count}` : ""}
            </Badge>
          )}
          {(assumptions.unknown_listing_count ?? 0) > 0 && (
            <span>近似目录保留了 {assumptions.unknown_listing_count} 只上市日期未知的证券</span>
          )}
          {approx.non_pit_sources && (
            <Badge tone="warn" className="font-mono tabular-nums">
              近似：非时点选股目录
              {assumptions.non_pit_sources_count > 0 ? ` ×${assumptions.non_pit_sources_count}` : ""}
            </Badge>
          )}
          {assumptions.coalesced_triggers.map((ct) => (
            <Badge key={`${ct.workflow_id}:${ct.node_id}`} tone="warn" className="font-mono tabular-nums">
              亚分钟合并：{ct.entry_name} ({ct.original_seconds}s→{ct.coalesced_seconds}s)
            </Badge>
          ))}
          {(assumptions.fine_degraded_order_count > 0 || assumptions.fine_degradations.length > 0) && (
            <Tip
              content={assumptions.fine_degradations
                .map(
                  (d) =>
                    `${d.trading_date} ${d.security.market}.${d.security.code}（${d.order_count} 笔）：${d.reason}`,
                )
                .join("；")}
            >
              <Badge tone="warn" className="font-mono tabular-nums">
                分笔降级 {assumptions.fine_degraded_order_count} 笔
                {degradedCodes.length > 0 ? `（${degradedCodes.join("、")}）` : ""}
              </Badge>
            </Tip>
          )}
          {assumptions.tick_series_days.length > 0 && (
            <Tip content={`远期 240 点历史分时交易日：${assumptions.tick_series_days.join("、")}`}>
              <Badge tone="warn" className="font-mono tabular-nums">
                240 点分时包络 {assumptions.tick_series_days.length} 日
              </Badge>
            </Tip>
          )}
          {minutePrecisionTradeDays.length > 0 && (
            <Tip
              content={`分钟级历史分笔按桶内成交序号插值秒级时点的交易日：${minutePrecisionTradeDays.join("、")}`}
            >
              <Badge tone="warn" className="font-mono tabular-nums">
                分钟分笔插值 {minutePrecisionTradeDays.length} 日
              </Badge>
            </Tip>
          )}
          {assumptions.unsettled_holdings.length > 0 && (
            <Tip content={assumptions.unsettled_holdings.map((w) => w.reason).join("；")}>
              <Badge tone="warn" className="font-mono tabular-nums">
                尾部未了结持仓 {assumptions.unsettled_holdings.length} 只：
                {assumptions.unsettled_holdings
                  .map(
                    (w) =>
                      `${w.security.market}.${w.security.code}(${UNSETTLED_STATUS_LABEL[w.status]} @ ${formatPrice(w.last_valuation_price, w.security)})`,
                  )
                  .join("、")}
              </Badge>
            </Tip>
          )}
        </div>
      )}
      {actionError && <ErrorBanner error={actionError} />}
    </section>
  );
}

export interface ReplayWorkspacePanelProps {
  workflowId: string;
  graph: Graph;
  summary: CanvasReplaySessionSummary;
  units: readonly Unit[];
  selectedDate: string;
  onSelectDate: (tradingDate: string) => void;
  selectedRunId: string | null;
  onSelectRunId: (runId: string) => void;
  onlyTradeRounds: boolean;
  onToggleOnlyTradeRounds: (next: boolean) => void;
  runDetail?: CanvasReplayRunDetail;
  runDetailLoading: boolean;
  runDetailError?: string | null;
  focusedNodeId: string | null;
  focusedPortId?: string;
  onFocusNode: (nodeId: string, portId?: string) => void;
  onTraceMember?: (subject: Subject) => void;
}

export function ReplayWorkspacePanel({
  workflowId,
  graph,
  summary,
  units,
  selectedDate,
  onSelectDate,
  selectedRunId,
  onSelectRunId,
  onlyTradeRounds,
  onToggleOnlyTradeRounds,
  runDetail,
  runDetailLoading,
  runDetailError,
  focusedNodeId,
  focusedPortId,
  onFocusNode,
  onTraceMember,
}: ReplayWorkspacePanelProps) {
  const [tab, setTab] = useState<"nodes" | "round-actions" | "ledger">("nodes");
  const [activePortId, setActivePortId] = useState<string>("");
  const [memberKind, setMemberKind] = useState<"members" | "skipped-members">("members");
  const [memberOrder, setMemberOrder] = useState<SortOrder>("asc");

  const dayOptions = useMemo<[string, string][]>(
    () =>
      summary.days.map((d) => [
        d.trading_date,
        `${d.trading_date} · 净值 ${roundDecimal(d.ending_nav, 4)} · ${d.round_count} 轮${d.trade_action_round_count > 0 ? ` (${d.trade_action_round_count} 动作)` : ""}`,
      ]),
    [summary.days],
  );

  const dayIndex = summary.days.findIndex((d) => d.trading_date === selectedDate);
  const currentDay = dayIndex >= 0 ? summary.days[dayIndex] : summary.days[0];
  const visibleRounds = useMemo(
    () =>
      (currentDay?.rounds ?? []).filter((r) => (!onlyTradeRounds ? true : r.has_trade_action)),
    [currentDay, onlyTradeRounds],
  );

  const activeNodeResult = useMemo(() => {
    const list = runDetail?.node_results ?? [];
    if (list.length === 0) return undefined;
    if (focusedNodeId) {
      const matched = list.find((r) => r.node_id === focusedNodeId);
      if (matched) return matched;
    }
    return list[0];
  }, [runDetail?.node_results, focusedNodeId]);

  const activeNode = activeNodeResult
    ? graph.nodes.find((n) => n.node_id === activeNodeResult.node_id)
    : undefined;

  useEffect(() => {
    if (focusedPortId) {
      setActivePortId(focusedPortId);
    } else {
      setActivePortId("");
    }
    setMemberKind("members");
  }, [activeNodeResult?.node_id, focusedPortId]);

  const resolvedPortId = useMemo(() => {
    const ports = activeNodeResult?.ports ?? [];
    if (activePortId && ports.some((p) => p.port_id === activePortId)) return activePortId;
    return ports[0]?.port_id ?? "out";
  }, [activeNodeResult, activePortId]);

  const activePortStat = activeNodeResult?.ports.find((p) => p.port_id === resolvedPortId);

  const {
    page: memberPage,
    pageSize: memberPageSize,
    offset: memberOffset,
    setPage: setMemberPage,
    setPageSize: setMemberPageSize,
  } = usePagination({
    initialPageSize: 100,
    scopeKey: JSON.stringify([
      workflowId,
      summary.session_id,
      runDetail?.run.run_id ?? "",
      activeNodeResult?.node_id ?? "",
      resolvedPortId,
      memberKind,
      memberOrder,
    ]),
  });

  const portMembersQuery = useQuery({
    queryKey: queryKeys.replay.portMembers(
      workflowId,
      summary.session_id,
      runDetail?.run.run_id ?? "",
      activeNodeResult?.node_id ?? "",
      resolvedPortId,
      memberKind,
      memberOffset,
      memberPageSize,
      memberOrder,
    ),
    queryFn: ({ signal }) =>
      api.canvasReplayPortMembers(
        workflowId,
        summary.session_id,
        runDetail!.run.run_id,
        activeNodeResult!.node_id,
        resolvedPortId,
        memberKind,
        { offset: memberOffset, limit: memberPageSize, order: memberOrder },
        signal,
      ),
    enabled: Boolean(
      tab === "nodes" &&
        runDetail &&
        activeNodeResult &&
        (activeNodeResult.ports.length > 0 || activeNodeResult.total > 0 || activeNodeResult.skipped_total > 0),
    ),
  });

  const formulaSnapById = useMemo(
    () => new Map((runDetail?.formula_snapshots ?? []).map((s) => [s.snapshot_id, s])),
    [runDetail?.formula_snapshots],
  );

  const planById = useMemo(
    () =>
      new Map([
        ...summary.plans.map((p) => [p.plan_id, p] as const),
        ...(runDetail?.plans ?? []).map((p) => [p.plan_id, p] as const),
      ]),
    [summary.plans, runDetail?.plans],
  );
  const unitNameById = useMemo(
    () =>
      new Map([
        ...units.map((u) => [u.unit_id, u.config.name] as const),
        ...summary.units.map((u) => [u.config.unit_id, u.config.name] as const),
      ]),
    [units, summary.units],
  );

  const roundPositionLimitActions = useMemo(
    () => (runDetail?.node_results ?? []).flatMap((nr) => nr.position_limit_actions ?? []),
    [runDetail?.node_results],
  );
  const roundActionCount =
    (runDetail?.plans.length ?? 0) +
    (runDetail?.skips.length ?? 0) +
    (runDetail?.cancels.length ?? 0) +
    (runDetail?.watchlist_diffs.length ?? 0) +
    roundPositionLimitActions.length;

  return (
    <section
      aria-label="画布回放追溯面板"
      className="flex h-[296px] flex-none flex-col border-t border-border bg-card text-xs md:flex-row"
    >
      <div className="flex w-full flex-none flex-col border-b border-border-soft bg-inset/30 md:w-[292px] md:border-r md:border-b-0">
        <div className="flex flex-none flex-col gap-2 border-b border-border-soft px-3 py-2">
          <div className="flex items-center gap-1">
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label="上一交易日"
              disabled={dayIndex <= 0}
              onClick={() => {
                if (dayIndex > 0) onSelectDate(summary.days[dayIndex - 1]!.trading_date);
              }}
              className="size-7 shrink-0"
            >
              <ChevronLeft className="size-3.5" />
            </Button>
            <div className="min-w-0 flex-1">
              <Select
                size="sm"
                ariaLabel="选择回放交易日"
                value={currentDay?.trading_date ?? ""}
                options={dayOptions}
                disabled={dayOptions.length === 0}
                onChange={onSelectDate}
              />
            </div>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label="下一交易日"
              disabled={dayIndex < 0 || dayIndex >= summary.days.length - 1}
              onClick={() => {
                if (dayIndex >= 0 && dayIndex < summary.days.length - 1) {
                  onSelectDate(summary.days[dayIndex + 1]!.trading_date);
                }
              }}
              className="size-7 shrink-0"
            >
              <ChevronRight className="size-3.5" />
            </Button>
          </div>

          <div className="flex items-center justify-between gap-2 text-2xs">
            <span className="text-muted-foreground">仅看有交易动作轮次</span>
            <Switch
              size="sm"
              aria-label="仅看有交易动作轮次"
              checked={onlyTradeRounds}
              onCheckedChange={onToggleOnlyTradeRounds}
            />
          </div>
        </div>

        <section
          aria-label="当日触发轮次时间轴"
          className="min-h-0 flex-1 divide-y divide-border-soft/75 overflow-y-auto"
        >
          {visibleRounds.length === 0 ? (
            <p className="px-3 py-4 text-center text-2xs text-faint">
              {onlyTradeRounds ? "该交易日无含交易/撤单动作的轮次" : "该交易日无触发轮次"}
            </p>
          ) : (
            visibleRounds.map((round) => {
              const active = round.run_id === selectedRunId;
              return (
                <button
                  key={round.run_id}
                  type="button"
                  onClick={() => onSelectRunId(round.run_id)}
                  className={cn(
                    "flex w-full cursor-pointer flex-col gap-1 px-3 py-2 text-left transition-colors",
                    active
                      ? "bg-card font-medium text-foreground shadow-control"
                      : "hover:bg-card/65",
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs font-semibold text-foreground tabular-nums">
                      {beijingTime(round.virtual_time)}
                    </span>
                    <span className="flex items-center gap-1">
                      <Badge tone="mute">{TRIGGER_KIND_LABEL[round.trigger_kind]}</Badge>
                      {round.status !== "succeeded" && (
                        <Badge tone={round.status === "partial" ? "warn" : "fail"}>
                          {round.status === "partial" ? "部分完成" : "失败"}
                        </Badge>
                      )}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1 text-2xs">
                    <span className="truncate text-muted-foreground">{round.entry_name}</span>
                    {round.plan_count > 0 && (
                      <Badge tone="ok" className="font-mono tabular-nums">
                        计划 {round.plan_count}
                      </Badge>
                    )}
                    {round.submitted_order_count > 0 && (
                      <Badge tone="ok" className="font-mono tabular-nums">
                        委托 {round.submitted_order_count}
                      </Badge>
                    )}
                    {round.cancel_request_count > 0 && (
                      <Badge tone="warn" className="font-mono tabular-nums">
                        撤单 {round.cancel_request_count}
                      </Badge>
                    )}
                    {round.skip_count > 0 && (
                      <Badge tone="warn" className="font-mono tabular-nums">
                        跳过 {round.skip_count}
                      </Badge>
                    )}
                    {round.watchlist_change_count > 0 && (
                      <Badge tone="mute" className="font-mono tabular-nums">
                        池变 {round.watchlist_change_count}
                      </Badge>
                    )}
                  </div>
                </button>
              );
            })
          )}
        </section>
      </div>

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/45 px-3 py-1.5 sm:px-4">
          <Tabs
            value={tab}
            onValueChange={(v) => setTab(v as "nodes" | "round-actions" | "ledger")}
          >
            <TabsList aria-label="回放视图切换" className="h-7 p-0.5">
              <TabsTrigger value="nodes" className="h-6 px-2.5 py-0 text-2xs">
                本轮节点追溯 ({runDetail?.node_results.length ?? 0})
              </TabsTrigger>
              <TabsTrigger value="round-actions" className="h-6 px-2.5 py-0 text-2xs">
                本轮动作与跳过 ({roundActionCount})
              </TabsTrigger>
              <TabsTrigger value="ledger" className="h-6 px-2.5 py-0 text-2xs">
                区间委托与成交 ({summary.orders.length}/{summary.fills.length})
              </TabsTrigger>
            </TabsList>
          </Tabs>

          {runDetail && (
            <span className="font-mono text-2xs text-muted-foreground tabular-nums">
              虚拟时刻 {beijingDateTime(runDetail.run.started_at)}
            </span>
          )}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-3.5 py-2.5">
          {runDetailError && tab !== "ledger" && (
            <Banner tone="fail" variant="inline" className="mb-2">
              {runDetailError}
            </Banner>
          )}

          {tab === "nodes" && (
            runDetailLoading && !runDetail ? (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <Skeleton className="h-32 w-full rounded-lg" />
                <Skeleton className="h-32 w-full rounded-lg" />
              </div>
            ) : !runDetail || runDetail.node_results.length === 0 ? (
              <p className="py-4 text-2xs text-faint">当前轮次暂无节点执行结果。</p>
            ) : (
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
                <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/40 lg:col-span-5">
                  {runDetail.node_results.map((nr) => {
                    const nodeObj = graph.nodes.find((n) => n.node_id === nr.node_id);
                    const known = nr.status === "succeeded" || nr.status === "partial";
                    const isSelected = nr.node_id === activeNodeResult?.node_id;
                    return (
                      <button
                        key={nr.result_id}
                        type="button"
                        onClick={() => onFocusNode(nr.node_id)}
                        className={cn(
                          "flex w-full cursor-pointer items-center justify-between gap-2 px-2.5 py-1.5 text-left transition-colors",
                          isSelected
                            ? "bg-card font-medium text-foreground shadow-control"
                            : "hover:bg-card/65",
                        )}
                      >
                        <span className="truncate font-medium text-foreground">
                          {displayNodeName(nodeObj, nr.node_id)}
                        </span>
                        <span className="shrink-0 font-mono text-2xs text-muted-foreground tabular-nums">
                          入 {nr.input_total} · 出 {known ? nr.total : "—"} · 跳 {nr.skipped_total}
                        </span>
                      </button>
                    );
                  })}
                </div>

                <div className="flex flex-col gap-2 lg:col-span-7">
                  {activeNodeResult && (
                    <>
                      <div className="flex flex-wrap items-center justify-between gap-1.5">
                        <div className="flex flex-wrap items-center gap-1">
                          {activeNodeResult.ports.length > 1 ? (
                            activeNodeResult.ports.map((p) => (
                              <button
                                key={p.port_id}
                                type="button"
                                onClick={() => {
                                  setActivePortId(p.port_id);
                                  setMemberKind("members");
                                }}
                                className={cn(
                                  "rounded-md border px-2 py-0.5 text-2xs transition-colors",
                                  p.port_id === resolvedPortId
                                    ? "border-border bg-card font-medium text-foreground shadow-control"
                                    : "border-border-soft bg-inset/50 text-muted-foreground hover:text-foreground",
                                )}
                              >
                                {portDisplayLabel(activeNode, p.port_id)}{" "}
                                <span className="font-mono tabular-nums">{p.total}</span>
                              </button>
                            ))
                          ) : (
                            <span className="text-2xs font-medium text-foreground">
                              {displayNodeName(activeNode, activeNodeResult.node_id)} · 出口明细
                            </span>
                          )}
                        </div>

                        <div className="flex items-center gap-1.5">
                          <div className="inline-flex items-center gap-0.5 rounded-md bg-muted p-0.5">
                            <button
                              type="button"
                              onClick={() => setMemberKind("members")}
                              className={cn(
                                "rounded px-2 py-0.5 text-2xs transition-colors",
                                memberKind === "members"
                                  ? "bg-card font-medium text-foreground shadow-control"
                                  : "text-muted-foreground hover:text-foreground",
                              )}
                            >
                              交付 {activePortStat ? activePortStat.total : activeNodeResult.total}
                            </button>
                            <button
                              type="button"
                              onClick={() => setMemberKind("skipped-members")}
                              className={cn(
                                "rounded px-2 py-0.5 text-2xs transition-colors",
                                memberKind === "skipped-members"
                                  ? "bg-card font-medium text-foreground shadow-control"
                                  : "text-muted-foreground hover:text-foreground",
                              )}
                            >
                              跳过{" "}
                              {activePortStat
                                ? activePortStat.skipped_total
                                : activeNodeResult.skipped_total}
                            </button>
                          </div>
                          <SortOrderToggle
                            size="xs"
                            ascLabel="顺序"
                            descLabel="倒序"
                            order={memberOrder}
                            onChange={setMemberOrder}
                          />
                        </div>
                      </div>

                      {activeNodeResult.problem && (
                        <Banner tone="fail" variant="inline">
                          {activeNodeResult.problem.message}
                        </Banner>
                      )}

                      {(activeNodeResult.position_limit_actions?.length ?? 0) > 0 && (
                        <PositionLimitActionsList
                          title="单元总仓位上限变更"
                          actions={activeNodeResult.position_limit_actions}
                          unitNameOf={(uid) => units.find((u) => u.unit_id === uid)?.config.name ?? uid}
                        />
                      )}

                      {portMembersQuery.isLoading ? (
                        <Skeleton className="h-20 w-full rounded-lg" />
                      ) : (portMembersQuery.data?.items.length ?? 0) === 0 ? (
                        <div className="overflow-hidden rounded-lg border border-border-soft bg-inset/45">
                          <p className="px-3 py-3 text-2xs text-faint">
                            当前节点出口无{memberKind === "members" ? "交付" : "跳过"}成员记录。
                          </p>
                          {portMembersQuery.data && (
                            <PaginationBar
                              density="compact"
                              page={memberPage}
                              pageSize={memberPageSize}
                              total={portMembersQuery.data.total}
                              itemCount={portMembersQuery.data.items.length}
                              pageSizeOptions={[20, 50, 100, 200]}
                              unitLabel="项"
                              onPageChange={setMemberPage}
                              onPageSizeChange={setMemberPageSize}
                            />
                          )}
                        </div>
                      ) : (
                        <div className="overflow-hidden rounded-lg border border-border-soft bg-inset/30">
                          <ul className="divide-y divide-border-soft/80">
                          {portMembersQuery.data!.items.map((m: Member, idx: number) => {
                            const s = subjectParts(m.subject);
                            const computedFields = m.computed_fields ?? [];
                            const computedNames = new Set(computedFields.map((cf) => cf.name));
                            const extraOutputs = Object.entries(m.outputs ?? {}).flatMap(
                              ([snapId, dict]) => {
                                const snap = formulaSnapById.get(snapId);
                                const formulaLabel = snap?.definition.name ?? snapId;
                                return Object.entries(dict ?? {})
                                  .filter(([k]) => !computedNames.has(k))
                                  .map(([k, val]) => ({
                                    key: `${snapId}:${k}`,
                                    name: k ? `${formulaLabel}.${k}` : formulaLabel,
                                    val,
                                  }));
                              },
                            );

                            return (
                              <li key={idx} className="flex flex-col gap-1 px-2.5 py-2 text-2xs">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex min-w-0 items-center gap-1.5">
                                    <span className="font-medium text-foreground">
                                      {s.name || s.code}
                                    </span>
                                    {s.name && (
                                      <span className="font-mono text-muted-foreground">
                                        {s.code}
                                      </span>
                                    )}
                                    {m.rank != null && (
                                      <Badge tone="ok" className="font-mono tabular-nums">
                                        第 {m.rank} 名
                                      </Badge>
                                    )}
                                    {m.score != null && (
                                      <span className="font-mono text-muted-foreground tabular-nums">
                                        分 {roundDecimal(String(m.score), 2)}
                                      </span>
                                    )}
                                  </div>

                                  {onTraceMember && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="ghost"
                                      className="h-5 px-1.5 text-[10.5px]"
                                      onClick={() => onTraceMember(m.subject)}
                                    >
                                      <Route className="size-3" />
                                      路径高亮
                                    </Button>
                                  )}
                                </div>

                                {(computedFields.length > 0 || extraOutputs.length > 0) && (
                                  <div className="flex flex-wrap gap-1">
                                    {computedFields.map((cf) => (
                                      <span
                                        key={`${cf.source_node_id}:${cf.name}`}
                                        className={cn(
                                          "inline-flex items-center gap-1 rounded px-1.5 py-0.5 font-mono text-[10.5px] tabular-nums",
                                          cf.value == null
                                            ? "bg-warn-surface text-warn-fg"
                                            : "bg-card text-body ring-1 ring-border-soft",
                                        )}
                                      >
                                        <span className="font-sans text-muted-foreground">
                                          {cf.name}
                                        </span>
                                        <span>
                                          {cf.value == null
                                            ? "不可计算"
                                            : formatValueWithUnit(cf.value, cf.unit)}
                                        </span>
                                      </span>
                                    ))}
                                    {extraOutputs.map((out) => (
                                      <span
                                        key={out.key}
                                        className="inline-flex items-center gap-1 rounded bg-card px-1.5 py-0.5 font-mono text-[10.5px] text-body ring-1 ring-border-soft tabular-nums"
                                      >
                                        <span className="font-sans text-muted-foreground">
                                          {out.name}
                                        </span>
                                        <span>{Number(out.val.toFixed(4))}</span>
                                      </span>
                                    ))}
                                  </div>
                                )}

                                {m.evaluations.length > 0 && (
                                  <div className="flex flex-wrap items-center gap-1">
                                    {m.evaluations.map((ev) => {
                                      const ruleTitle = portDisplayLabel(activeNode, ev.port_id);
                                      const statusText =
                                        ev.hold_reason ||
                                        (RULE_EVAL_STATUS_LABEL[ev.status] ?? ev.status);
                                      const measurements = collectLeafMeasurements(ev.condition);
                                      const isWarn =
                                        ev.status === "not_computable" ||
                                        (ev.status === "matched" && ev.passed === false);
                                      return (
                                        <span
                                          key={ev.port_id}
                                          className={cn(
                                            "inline-flex flex-wrap items-center gap-1 rounded px-1.5 py-0.5 text-[10.5px]",
                                            isWarn
                                              ? "bg-warn-surface text-warn-fg"
                                              : ev.status === "matched"
                                                ? "bg-card font-medium text-foreground ring-1 ring-border-soft"
                                                : "bg-inset text-faint",
                                          )}
                                        >
                                          <span>
                                            {ruleTitle} · {statusText}
                                          </span>
                                          {measurements.length > 0 && (
                                            <span className="font-mono text-muted-foreground tabular-nums">
                                              （{measurements.join("；")}）
                                            </span>
                                          )}
                                        </span>
                                      );
                                    })}
                                    {m.stop_reason && ROUTE_STOP_REASON[m.stop_reason] && (
                                      <span className="text-[10.5px] text-faint">
                                        （{ROUTE_STOP_REASON[m.stop_reason]}）
                                      </span>
                                    )}
                                  </div>
                                )}

                                {m.problem?.message && (
                                  <p className="text-[10.5px] text-warn-fg">{m.problem.message}</p>
                                )}
                              </li>
                            );
                          })}
                          </ul>
                          <PaginationBar
                            density="compact"
                            page={memberPage}
                            pageSize={memberPageSize}
                            total={portMembersQuery.data!.total}
                            itemCount={portMembersQuery.data!.items.length}
                            pageSizeOptions={[20, 50, 100, 200]}
                            unitLabel="项"
                            onPageChange={setMemberPage}
                            onPageSizeChange={setMemberPageSize}
                          />
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            )
          )}

          {tab === "round-actions" && (
            !runDetail ? (
              <p className="py-4 text-2xs text-faint">请选择左侧触发轮次查看当轮交易与跳过依据。</p>
            ) : (
              <div className="flex flex-col gap-2.5">
                {roundPositionLimitActions.length > 0 && (
                  <PositionLimitActionsList
                    title="单元总仓位上限变更"
                    actions={roundPositionLimitActions}
                    unitNameOf={(uid) => units.find((u) => u.unit_id === uid)?.config.name ?? uid}
                  />
                )}

                {runDetail.plans.map((p) => {
                  const sec = p.position.security;
                  const linkedOrd = runDetail.orders.find((o) => o.plan_id === p.plan_id);
                  return (
                    <div
                      key={p.plan_id}
                      className="flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                    >
                      <Badge tone="ok">{TRADE_ACTION_LABEL[p.action]}</Badge>
                      <span className="font-medium text-foreground">
                        <SecurityLabel security={sec} />
                      </span>
                      <span
                        className={cn(
                          "font-mono font-medium tabular-nums",
                          p.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                        )}
                      >
                        {p.side === "buy" ? "买入" : "卖出"} {shares(p.shares)} 股 @{" "}
                        {formatPrice(p.limit_price, sec)}
                      </span>
                      <span className="font-mono text-faint tabular-nums">
                        预估费 {yuan(p.estimated_fee)} 元
                      </span>
                      {linkedOrd && (
                        <span className="font-mono text-muted-foreground tabular-nums">
                          {replayOrderStatusLabel(linkedOrd)}（已成 {shares(linkedOrd.filled_shares)} 股）
                          {linkedOrd.waiting_reason ? ` · ${linkedOrd.waiting_reason}` : ""}
                        </span>
                      )}
                    </div>
                  );
                })}

                {runDetail.fills.map((f) => {
                  const ord =
                    runDetail.orders.find((o) => o.order_id === f.order_id) ??
                    summary.orders.find((o) => o.order_id === f.order_id);
                  const plan = ord ? planById.get(ord.plan_id) : undefined;
                  const sec = plan?.position.security;
                  const unitPrice =
                    f.shares > 0 ? String(Number(f.amount) / f.shares) : null;
                  return (
                    <div
                      key={f.fill_id}
                      className="flex flex-wrap items-center gap-2 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                    >
                      <Badge tone="ok">成交</Badge>
                      {sec && (
                        <span className="font-medium text-foreground">
                          <SecurityLabel security={sec} />
                        </span>
                      )}
                      <span className="font-mono text-body tabular-nums">
                        {shares(f.shares)} 股
                        {unitPrice != null ? ` @ ${formatPrice(unitPrice, sec)}` : ""} · 金额{" "}
                        {yuan(f.amount)} 元
                      </span>
                    </div>
                  );
                })}

                {runDetail.skips.map((sk) => (
                  <div
                    key={sk.intent_id}
                    className="flex flex-wrap items-center gap-2 rounded-lg border border-warn-border bg-warn-surface/65 px-3 py-1.5 text-2xs"
                  >
                    <Badge tone="warn">规划跳过</Badge>
                    <span className="font-medium text-foreground">
                      {sk.node_name}（{TRADE_ACTION_LABEL[sk.action]}）
                    </span>
                    <span className="text-warn-fg">{sk.reason}</span>
                  </div>
                ))}

                {runDetail.cancels.map((c) => (
                  <div
                    key={c.cancel_id}
                    className="flex flex-wrap items-center gap-2 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                  >
                    <Badge tone={c.outcome === "confirmed" ? "ok" : "warn"}>
                      {CANCEL_OUTCOME_LABEL[c.outcome] ?? c.outcome}
                    </Badge>
                    <span className="font-medium text-foreground">
                      <SecurityLabel security={c.security} />
                    </span>
                    <span className="font-mono text-muted-foreground tabular-nums">
                      撤除 {shares(c.cancelled_shares)} 股
                    </span>
                    {c.reason && <span className="text-warn-fg">{c.reason}</span>}
                  </div>
                ))}

                {runDetail.watchlist_diffs.map((d) => (
                  <div
                    key={`${d.watchlist_id}-${d.occurred_at}`}
                    className="flex flex-wrap items-center gap-2 rounded-lg border border-border-soft bg-inset/40 px-3 py-1.5 text-2xs"
                  >
                    <span className="font-medium text-foreground">股票池：{d.watchlist_name}</span>
                    <Badge tone="mute">{WATCHLIST_OP_LABEL[d.operation] ?? d.operation}</Badge>
                    <span className="font-mono text-muted-foreground tabular-nums">
                      +{d.joined.length} / -{d.removed.length} / 更新 {d.updated.length}
                    </span>
                  </div>
                ))}

                {roundActionCount === 0 && (
                  <p className="py-3 text-2xs text-faint">
                    本轮未产生交易计划、规划跳过、撤单或股票池变更。
                  </p>
                )}
              </div>
            )
          )}

          {tab === "ledger" && (
            <div className="flex flex-col gap-3">
              {summary.units.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-2xs font-semibold text-muted-foreground">
                    回测单元期末汇总（{summary.units.length}）
                  </div>
                  <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    {summary.units.map((u) => (
                      <div key={u.config.unit_id} className="space-y-1 px-3 py-1.5 text-2xs">
                        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                          <span className="font-medium text-foreground">{u.config.name}</span>
                          <EnvironmentPill environment={u.config.source_environment} />
                          <span className="font-mono text-body tabular-nums">
                            净值 {roundDecimal(u.ending_nav, 4)}（
                            <b className={cn("font-semibold", pnlToneClass(u.total_return_pct))}>
                              {signedPercent(u.total_return_pct)}
                            </b>
                            ）
                          </span>
                          <span className="font-mono text-muted-foreground tabular-nums">
                            本金 {yuan(u.config.initial_capital)} → 期末 {yuan(u.ending_equity)} 元 · 累计费{" "}
                            {yuan(u.total_fee)} 元
                          </span>
                        </div>
                        {u.holdings.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 pt-0.5">
                            {u.holdings.map((h) => (
                              <span
                                key={`${h.security.market}.${h.security.code}`}
                                className="inline-flex items-center gap-1 rounded bg-card px-1.5 py-0.5 font-mono text-[10.5px] text-body ring-1 ring-border-soft tabular-nums"
                              >
                                <span className="font-sans text-foreground">
                                  {h.security.name || `${h.security.market}.${h.security.code}`}
                                </span>
                                <span>
                                  {shares(h.shares)} 股 · 成本 {formatPrice(h.cost_price, h.security)} · 估值{" "}
                                  {formatPrice(h.valuation_price, h.security)} · 持有 {h.held_days} 日
                                </span>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="space-y-1.5">
                <div className="text-2xs font-semibold text-muted-foreground">
                  原单明细（{summary.orders.length}）
                </div>
                {summary.orders.length === 0 ? (
                  <p className="text-2xs text-faint">回放区间未产生委托原单。</p>
                ) : (
                  <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    {summary.orders.map((ord) => {
                      const plan = planById.get(ord.plan_id);
                      const sec = plan?.position.security;
                      const unitName = plan
                        ? (unitNameById.get(plan.position.unit_id) ?? plan.position.unit_id)
                        : "—";
                      const reason = ord.waiting_reason || plan?.reason;
                      return (
                        <div
                          key={ord.order_id}
                          className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-3 py-1.5 text-2xs"
                        >
                          <Badge
                            tone={
                              ord.termination === "filled"
                                ? "ok"
                                : ord.termination === "rejected"
                                  ? "fail"
                                  : "warn"
                            }
                          >
                            {replayOrderStatusLabel(ord)}
                          </Badge>
                          {sec && (
                            <span className="font-medium text-foreground">
                              <SecurityLabel security={sec} />
                            </span>
                          )}
                          {plan && (
                            <span
                              className={cn(
                                "font-mono font-medium tabular-nums",
                                plan.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                              )}
                            >
                              {plan.side === "buy" ? "买入" : "卖出"} {shares(plan.shares)} 股 · 限价{" "}
                              {formatPrice(plan.limit_price, sec)}
                            </span>
                          )}
                          <span className="font-mono text-muted-foreground tabular-nums">
                            已成 {shares(ord.filled_shares)} 股 · 成交额 {yuan(ord.filled_amount)} 元 · 费用{" "}
                            {yuan(ord.calculated_fee)} 元
                          </span>
                          <span className="text-faint">{unitName}</span>
                          {reason && <span className="text-warn-fg">{reason}</span>}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="space-y-1.5">
                <div className="text-2xs font-semibold text-muted-foreground">
                  成交明细（{summary.fills.length}）
                </div>
                {summary.fills.length === 0 ? (
                  <p className="text-2xs text-faint">回放区间未产生成交记录。</p>
                ) : (
                  <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    {summary.fills.map((f) => {
                      const sec = f.position.security;
                      const unitName = unitNameById.get(f.position.unit_id) ?? f.position.unit_id;
                      return (
                        <div
                          key={f.fill_id}
                          className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-3 py-1.5 text-2xs"
                        >
                          <span className="font-mono text-muted-foreground tabular-nums">
                            {f.filled_at ? beijingDateTime(f.filled_at) : f.trading_date}
                          </span>
                          <span className="font-medium text-foreground">
                            <SecurityLabel security={sec} />
                          </span>
                          <span
                            className={cn(
                              "font-mono font-medium tabular-nums",
                              f.side === "buy" ? "text-buy-fg" : "text-sell-fg",
                            )}
                          >
                            {f.side === "buy" ? "买入" : "卖出"} {shares(f.shares)} 股 · 成交价{" "}
                            {formatPrice(f.price, sec)}
                          </span>
                          <span className="font-mono text-muted-foreground tabular-nums">
                            金额 {yuan(f.amount)} 元 · 费用 {yuan(f.fee)} 元
                          </span>
                          <span className="text-faint">{unitName}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {summary.cancels.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-2xs font-semibold text-muted-foreground">
                    撤单记录（{summary.cancels.length}）
                  </div>
                  <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    {summary.cancels.map((c) => (
                      <div
                        key={c.cancel_id}
                        className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-3 py-1.5 text-2xs"
                      >
                        <Badge tone={c.outcome === "confirmed" ? "ok" : "warn"}>
                          {CANCEL_OUTCOME_LABEL[c.outcome] ?? c.outcome}
                        </Badge>
                        <span className="font-medium text-foreground">
                          <SecurityLabel security={c.security} />
                        </span>
                        <span className="font-mono text-muted-foreground tabular-nums">
                          撤除 {shares(c.cancelled_shares)} 股 · {beijingDateTime(c.requested_at)}
                        </span>
                        {c.reason && <span className="text-warn-fg">{c.reason}</span>}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {summary.dividends.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-2xs font-semibold text-muted-foreground">
                    除权派息与送转流水（{summary.dividends.length}）
                  </div>
                  <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg border border-border-soft bg-inset/35">
                    {summary.dividends.map((d) => (
                      <div
                        key={d.dividend_id}
                        className="flex flex-wrap items-center gap-x-2.5 gap-y-1 px-3 py-1.5 text-2xs"
                      >
                        <span className="font-mono text-muted-foreground tabular-nums">
                          除权日 {d.ex_date}
                        </span>
                        <span className="font-medium text-foreground">
                          <SecurityLabel security={d.security} />
                        </span>
                        <span className="font-mono text-body tabular-nums">
                          基准 {shares(d.base_shares)} 股 · 派现 {yuan(d.cash_payout)} 元
                          {d.added_shares > 0 ? ` · 送转 +${shares(d.added_shares)} 股` : ""}
                        </span>
                        <span className="text-faint">
                          {unitNameById.get(d.unit_id) ?? d.unit_id}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
