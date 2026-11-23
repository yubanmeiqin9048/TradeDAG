import type {
  BookedFill,
  Graph,
  Member,
  NodeResult,
  Order,
  OrderEvidence,
  Page,
  Plan,
  Run,
  Strategy,
  Unit,
} from "../../api/types";
import {
  ACCEPTANCE_LABELS,
  CANCEL_LABELS,
  EVIDENCE_FACT_LABELS,
  RECONCILIATION_LABELS,
  TERMINATION_LABELS,
} from "../../api/types";
import { Button, EmptyState, ErrorState, IconButton, IdText, Kv, Notice, Pagination, StatusPill, Tabs, TableSkeleton, cx } from "../../components/ui";
import { Icon } from "../../components/Icon";
import { fieldHintClass, sideTitleClass, tableClass, tableToolbarClass, tableWrapClass } from "../../lib/styles";
import {
  formatDateTime,
  formatMoney,
  formatNumber,
  formatPrice,
  formatRemaining,
  formatShares,
  formatShortDateTime,
  secondsUntil,
  shortId,
  sideText,
  subjectText,
} from "../../lib/format";
import {
  canCancelOrder,
  filledText,
  nodeKindLabel,
  nodeTitle,
  planText,
  planTone,
  reconciliationTone,
  resultText,
  resultTone,
  ruleText,
  runTone,
  topoOrder,
} from "./helpers";

export type DockModel = {
  tab: string;
  setTab: (tab: string) => void;
  run: Run | null;
  graph: Graph;
  results: NodeResult[];
  resultByNode: Map<string, NodeResult>;
  selectedNodeId: string | null;
  selectedResult: NodeResult | undefined;
  plans: Plan[];
  planById: Map<string, Plan>;
  batchOrders: Order[];
  allOrders: Order[];
  ordersScope: "batch" | "all";
  setOrdersScope: (scope: "batch" | "all") => void;
  selectedPlan: Plan | null;
  selectedOrder: Order | null;
  members: Page<Member> | undefined;
  membersOffset: number;
  membersRejected: boolean;
  setMembersRejected: (value: boolean) => void;
  membersLoading: boolean;
  membersError: unknown;
  onMembersOffset: (offset: number) => void;
  fills: Page<BookedFill> | undefined;
  evidence: Page<OrderEvidence> | undefined;
  /** 成交、核对证据首次读取中；用于区分“加载中”与“确实为空” */
  fillsLoading: boolean;
  evidenceLoading: boolean;
  now: Date;
  strategies: Strategy[];
  units: Unit[];
  planPending: boolean;
  orderPending: boolean;
  planError: unknown;
  orderError: unknown;
  onSelectNode: (id: string) => void;
  onShowMembers: (id: string, rejected: boolean) => void;
  onShowPlans: () => void;
  onSelectPlan: (plan: Plan) => void;
  onSelectOrder: (order: Order) => void;
  onShowFills: () => void;
  onShowReconcile: () => void;
  onConfirmPlan: () => void;
  onQueryOrder: () => void;
  onCancelOrder: () => void;
  onOpenEvidence: () => void;
  onRefresh: () => void;
  onClearPlanError: () => void;
  onClearOrderError: () => void;
  plansTotal: number;
  resultsTotal: number;
  ordersTotal: number;
  onMembersReload: () => void;
  loadError: unknown;
  onReload: () => void;
};

const DOCK_TABS = [
  { id: "run", label: "运行线" },
  { id: "results", label: "节点结果" },
  { id: "members", label: "成员" },
  { id: "plans", label: "计划" },
  { id: "orders", label: "原单" },
  { id: "fills", label: "成交" },
  { id: "reconcile", label: "核对" },
];

// 坞右侧详情栏；窄屏（≤1100px）整列隐藏，由主表承担全部内容。
const DOCK_SIDE = "flex min-h-0 flex-col gap-2.5 overflow-auto p-3 max-[1100px]:hidden";
const NOTICE_ACTIONS = "mt-2 flex flex-wrap gap-2";
const PLAN_MINI_ROW =
  "flex items-baseline justify-between gap-2 border-b border-line-soft pb-[5px] text-micro last:border-b-0 [&_b]:text-meta [&_b]:font-semibold";
const DOCK_TAB =
  "inline-flex items-center gap-[5px] whitespace-nowrap border-0 border-b-2 border-transparent bg-transparent px-0 pt-[9px] pb-[7px] text-[11.5px] text-muted hover:text-ink";
const VERDICT_VALUE = "font-num text-body font-semibold tabular-nums text-ink-2";

function TableFrame({ children, minWidth = 720 }: { children: React.ReactNode; minWidth?: number }) {
  return (
    <div className={tableWrapClass}>
      <div style={{ minWidth }}>{children}</div>
    </div>
  );
}

function Runline({
  graph,
  resultByNode,
  selectedNodeId,
  strategies,
  units,
  onSelectNode,
}: {
  graph: Graph;
  resultByNode: Map<string, NodeResult>;
  selectedNodeId: string | null;
  strategies: Strategy[];
  units: Unit[];
  onSelectNode: (id: string) => void;
}) {
  const ordered = topoOrder(graph);
  if (ordered.length === 0) {
    return <EmptyState icon="workflow" title="这张图还没有节点" description="先添加来源或持仓节点，再连接后续节点。" />;
  }
  return (
    <div className="flex items-stretch overflow-x-auto border-b border-line px-3 py-2.5" aria-label="节点执行顺序">
      {ordered.map((node, index) => {
        const result = resultByNode.get(node.node_id);
        const title = nodeTitle(node, strategies, units);
        const state = result?.status ?? "waiting";
        const stateBorder =
          state === "succeeded"
            ? "border-success-border"
            : state === "blocked" || state === "waiting" || state === "running"
              ? "border-dashed border-warning-border"
              : state === "failed" || state === "read_failed" || state === "timed_out"
                ? "border-danger-border"
                : "";
        const faded =
          state === "disabled" || state === "expired" || state === "interrupted" || state === "not_computable"
            ? "opacity-[0.62]"
            : "";
        return (
          <div key={node.node_id} style={{ display: "flex", alignItems: "stretch" }}>
            {index > 0 ? (
              <span className="flex w-[26px] flex-none items-center justify-center text-line-strong [&_svg]:size-3.5" aria-hidden="true">
                <Icon name="arrowRight" />
              </span>
            ) : null}
            <button
              type="button"
              className={cx(
                "flex min-w-[116px] flex-col gap-[3px] rounded-md border bg-panel px-[9px] py-[7px] text-left",
                selectedNodeId === node.node_id
                  ? "border-primary outline-2 outline-offset-1 outline-primary"
                  : "border-line hover:border-neutral-dot",
                stateBorder,
                faded,
              )}
              data-state={state}
              onClick={() => onSelectNode(node.node_id)}
              title={result ? `${resultText(result.status)} · ${result.total} 个成员` : "本轮未运行"}
            >
              <span className="text-[10.5px] text-muted">{nodeKindLabel(node.config.kind)}</span>
              <span className="truncate text-meta font-semibold">{title}</span>
              <span className="flex justify-between gap-1.5 text-[10.5px] text-muted">
                <span>{result ? resultText(result.status) : "未运行"}</span>
                <span className="font-num tabular-nums">{result ? result.total : "—"}</span>
              </span>
            </button>
          </div>
        );
      })}
    </div>
  );
}

function ResultsTable({
  model,
  compact = false,
}: {
  model: DockModel;
  compact?: boolean;
}) {
  const { graph, results, selectedNodeId, strategies, units, run } = model;
  if (!run) {
    return <EmptyState icon="history" title="本轮尚未运行" description="触发轮次后会固定修订与公式快照；节点结果会在这里逐条出现。" />;
  }
  if (results.length === 0) {
    return <EmptyState icon="history" title="本轮还没有节点结果" description="节点可能仍在等待、被上游阻断，或图没有可执行路径。" />;
  }
  return (
    <TableFrame minWidth={compact ? 720 : 820}>
      <table className={tableClass}>
        <thead>
          <tr>
            <th>节点</th>
            <th>状态</th>
            <th className="num">成员</th>
            <th className="num">未通过</th>
            <th className="num">输入</th>
            <th className="num">快照</th>
            <th>截止</th>
            <th>问题</th>
          </tr>
        </thead>
        <tbody>
          {results.map((result) => {
            const node = graph.nodes.find((entry) => entry.node_id === result.node_id);
            return (
              <tr
                key={result.result_id}
                data-clickable
                data-selected={selectedNodeId === result.node_id || undefined}
                tabIndex={0}
                onClick={() => model.onSelectNode(result.node_id)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    model.onSelectNode(result.node_id);
                  }
                }}
              >
                <td>
                  {node ? nodeTitle(node, strategies, units) : shortId(result.node_id, 10)}
                  <span className="ml-1 text-muted">{shortId(result.node_id, 6)}</span>
                </td>
                <td>
                  <StatusPill tone={resultTone(result.status)}>{resultText(result.status)}</StatusPill>
                </td>
                <td className="num">{formatNumber(result.total, 0)}</td>
                <td className="num">{formatNumber(result.rejected_total, 0)}</td>
                <td className="num">{result.inputs.length}</td>
                <td className="num">{result.snapshot_ids.length}</td>
                <td>{formatShortDateTime(result.deadline)}</td>
                <td className="text-muted">{result.problem?.message ?? "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </TableFrame>
  );
}

function MembersTable({ model }: { model: DockModel }) {
  const { selectedResult, members, membersRejected, membersLoading, membersError, membersOffset } = model;
  if (!selectedResult) {
    return <EmptyState icon="list" title="先选择一个节点" description="在画布或运行线上选中节点，再查看它本轮保存的成员。" />;
  }
  return (
    <div>
      <div className={tableToolbarClass}>
        <Tabs
          className="border-b-0"
          label="成员范围"
          value={membersRejected ? "rejected" : "passed"}
          onChange={(value) => model.setMembersRejected(value === "rejected")}
          items={[
            { id: "passed", label: "通过成员", count: selectedResult.total },
            { id: "rejected", label: "未通过", count: selectedResult.rejected_total },
          ]}
        />
        <span className="ml-auto" />
        <span className="text-meta text-muted">节点 {shortId(selectedResult.result_id, 10)}</span>
      </div>
      {membersLoading && !members ? <TableSkeleton rows={5} columns={6} /> : null}
      {membersError ? <div className="p-3"><ErrorState error={membersError} onRetry={model.onMembersReload} /></div> : null}
      {members && members.items.length === 0 ? (
        <EmptyState
          icon="list"
          title={membersRejected ? "没有未通过成员" : "没有成员"}
          description={membersRejected ? "本轮所有进入该节点的成员都通过了条件。" : "成功空集是合法结果；也可以检查上游是否缩小了集合。"}
        />
      ) : null}
      {members && members.items.length > 0 ? (
        <>
          <TableFrame minWidth={860}>
            <table className={tableClass}>
              <thead>
                <tr>
                  <th>证券 / 持仓</th>
                  <th>来源</th>
                  <th>输出</th>
                  <th>条件</th>
                  <th className="num">评分</th>
                  <th className="num">名次</th>
                  <th className="num">股数</th>
                </tr>
              </thead>
              <tbody>
                {members.items.map((member, index) => (
                  <tr key={`${subjectText(member.subject)}-${index}`}>
                    <td>{subjectText(member.subject)}</td>
                    <td className="text-muted">{member.source_ids.map((id) => shortId(id, 8)).join(" · ") || "—"}</td>
                    <td>
                      {Object.entries(member.outputs).length === 0 ? (
                        <span className="text-muted">—</span>
                      ) : (
                        <span className="font-num tabular-nums">
                          {Object.entries(member.outputs)
                            .slice(0, 3)
                            .map(([key, value]) => `${key}=${formatNumber(value, 3)}`)
                            .join(" · ")}
                          {Object.keys(member.outputs).length > 3 ? ` +${Object.keys(member.outputs).length - 3}` : ""}
                        </span>
                      )}
                    </td>
                    <td>
                      {member.conditions.length === 0 ? (
                        <span className="text-muted">—</span>
                      ) : (
                        <span style={{ display: "inline-flex", gap: 4 }}>
                          {member.conditions.map((passed, current) => (
                            <StatusPill key={current} tone={passed ? "success" : "danger"}>
                              {passed ? "通过" : "未通过"}
                            </StatusPill>
                          ))}
                        </span>
                      )}
                    </td>
                    <td className="num">{member.score === null ? "—" : formatNumber(member.score, 3)}</td>
                    <td className="num">{member.rank ?? "—"}</td>
                    <td className="num">{member.shares === null ? "—" : formatShares(member.shares)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableFrame>
          <Pagination
            offset={membersOffset}
            limit={50}
            total={members.total}
            onChange={model.onMembersOffset}
            disabled={membersLoading}
          />
        </>
      ) : null}
    </div>
  );
}

function PlansTable({ model }: { model: DockModel }) {
  const { plans, selectedPlan } = model;
  if (plans.length === 0) {
    return (
      <EmptyState
        icon="execution"
        title="本轮还没有计划"
        description="买卖节点完成后会按批次生成固定计划；被阻断、暂停或没有意图时不会生成。"
      />
    );
  }
  return (
    <TableFrame minWidth={900}>
      <table className={tableClass}>
        <thead>
          <tr>
            <th>证券</th>
            <th>方向</th>
            <th className="num">限价</th>
            <th className="num">数量</th>
            <th className="num">费用预估</th>
            <th>状态</th>
            <th>期限</th>
            <th>主节点</th>
            <th>原因</th>
          </tr>
        </thead>
        <tbody>
          {plans.map((plan) => (
            <tr
              key={plan.plan_id}
              data-clickable
              data-selected={selectedPlan?.plan_id === plan.plan_id || undefined}
              tabIndex={0}
              onClick={() => model.onSelectPlan(plan)}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  model.onSelectPlan(plan);
                }
              }}
            >
              <td>
                {plan.position.security.code}
                <span className="ml-1 text-muted">{plan.position.security.market === "SH" ? "沪" : "深"}</span>
                <span className="ml-1 text-muted">{shortId(plan.position.unit_id, 6)}</span>
              </td>
              <td>{sideText(plan.side)}</td>
              <td className="num">{formatPrice(plan.limit_price)}</td>
              <td className="num">{formatShares(plan.shares)}</td>
              <td className="num">{formatMoney(plan.estimated_fee)}</td>
              <td>
                <StatusPill tone={planTone(plan.status)}>{planText(plan.status)}</StatusPill>
              </td>
              <td>{formatRemaining(secondsUntil(plan.deadline, model.now))}</td>
              <td className="text-muted">{shortId(plan.main_node_id, 8)}</td>
              <td className="text-muted">{plan.reason ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableFrame>
  );
}

function OrdersTable({ model }: { model: DockModel }) {
  const { batchOrders, allOrders, ordersScope, planById } = model;
  const orders = ordersScope === "batch" ? batchOrders : allOrders;
  if (orders.length === 0) {
    return (
      <EmptyState
        icon="execution"
        title={ordersScope === "batch" ? "本轮还没有原单" : "还没有原单"}
        description="确认计划并通过提交门禁后才会生成原单；受理、成交与结果未知分别记录。"
      />
    );
  }
  return (
    <div>
      <div className={tableToolbarClass}>
        <Tabs
          className="border-b-0"
          label="原单范围"
          value={ordersScope}
          onChange={(value) => model.setOrdersScope(value as "batch" | "all")}
          items={[
            { id: "batch", label: "本轮", count: batchOrders.length },
            { id: "all", label: "全部", count: allOrders.length },
          ]}
        />
        <span className="ml-auto" />
        <span className="text-meta text-muted">按原单身份核对；撤销申请不释放预占</span>
      </div>
      <TableFrame minWidth={980}>
        <table className={tableClass}>
          <thead>
            <tr>
              <th>原单</th>
              <th>计划 / 证券</th>
              <th className="num">成交</th>
              <th>发送</th>
              <th>受理</th>
              <th>终结</th>
              <th>撤单</th>
              <th>核对</th>
            </tr>
          </thead>
          <tbody>
            {orders.map((order) => {
              const plan = planById.get(order.plan_id);
              return (
                <tr
                  key={order.order_id}
                  data-clickable
                  data-selected={model.selectedOrder?.order_id === order.order_id || undefined}
                  tabIndex={0}
                  onClick={() => model.onSelectOrder(order)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      model.onSelectOrder(order);
                    }
                  }}
                >
                  <td>
                    <IdText value={order.order_id} length={8} label="原单 ID" />
                  </td>
                  <td>
                    {plan ? (
                      <>
                        {plan.position.security.code}
                        <span className="ml-1 text-muted">{sideText(plan.side)}</span>
                      </>
                    ) : (
                      <span className="text-muted">{shortId(order.plan_id, 8)}</span>
                    )}
                  </td>
                  <td className="num">{formatShares(order.filled_shares)}</td>
                  <td>
                    <StatusPill tone={order.send_state === "terminal_received" ? "info" : order.send_state === "possibly_sent" ? "unknown" : "neutral"}>
                      {order.send_state === "terminal_received" ? "终端接收" : order.send_state === "possibly_sent" ? "可能已发" : "未发送"}
                    </StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={order.acceptance === "accepted" ? "info" : order.acceptance === "rejected" ? "danger" : "unknown"}>
                      {ACCEPTANCE_LABELS[order.acceptance]}
                    </StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={order.termination === "filled" ? "success" : order.termination === "rejected" ? "danger" : order.termination === "unknown" ? "unknown" : "neutral"}>
                      {TERMINATION_LABELS[order.termination]}
                    </StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={order.cancel_state === "requested" ? "warning" : order.cancel_state === "confirmed" ? "muted" : order.cancel_state === "unknown" ? "unknown" : "neutral"}>
                      {CANCEL_LABELS[order.cancel_state]}
                    </StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={reconciliationTone(order.reconciliation)}>
                      {RECONCILIATION_LABELS[order.reconciliation]}
                    </StatusPill>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </TableFrame>
      {allOrders.length < model.ordersTotal ? (
        <div className="p-3 text-meta text-muted">仅显示前 {allOrders.length} 张；到「执行」页查看完整分页。</div>
      ) : null}
    </div>
  );
}

function FillsTable({ model }: { model: DockModel }) {
  const { selectedOrder, fills } = model;
  if (!selectedOrder) {
    return <EmptyState icon="execution" title="先选择一张原单" description="在「原单」页选中订单，再查看逐笔成交。" />;
  }
  if (!fills && model.fillsLoading) return <TableSkeleton rows={4} columns={5} />;
  if (!fills || fills.items.length === 0) {
    return (
      <EmptyState
        icon="execution"
        title="还没有已入账成交"
        description="成交按券商成交编号去重后入账；缺少成交明细时继续保留预占。"
      />
    );
  }
  return (
    <TableFrame minWidth={720}>
      <table className={tableClass}>
        <thead>
          <tr>
            <th>成交</th>
            <th>券商编号</th>
            <th>交易日</th>
            <th className="num">数量</th>
            <th className="num">金额</th>
          </tr>
        </thead>
        <tbody>
          {fills.items.map((fill) => (
            <tr key={fill.fill_id}>
              <td>
                <IdText value={fill.fill_id} length={10} label="成交 ID" />
              </td>
              <td className="font-code">{fill.broker_fill_id ?? "—"}</td>
              <td>{fill.trading_date}</td>
              <td className="num">{formatShares(fill.shares)}</td>
              <td className="num">{formatMoney(fill.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableFrame>
  );
}

function EvidenceTable({ model }: { model: DockModel }) {
  const { selectedOrder, evidence } = model;
  if (!selectedOrder) {
    return <EmptyState icon="shield" title="先选择一张原单" description="在「原单」页选中订单，再追加核对证据。" />;
  }
  return (
    <div>
      <div className={tableToolbarClass}>
        <strong style={{ fontSize: 12 }}>核对证据</strong>
        <span className="text-meta text-muted">证据按时间追加，不覆盖；只有已证实的状态与成交可用于释放或记账。</span>
        <span className="ml-auto" />
        <Button size="sm" variant="primary" icon="plus" onClick={model.onOpenEvidence}>
          追加核对
        </Button>
      </div>
      {!evidence && model.evidenceLoading ? (
        <TableSkeleton rows={4} columns={6} />
      ) : !evidence || evidence.items.length === 0 ? (
        <EmptyState
          icon="shield"
          title="还没有核对证据"
          description="查询窗口、券商回执或成交明细可以追加为证据；结果未知不会自动释放预占。"
        />
      ) : (
        <TableFrame minWidth={900}>
          <table className={tableClass}>
            <thead>
              <tr>
                <th>观察时间</th>
                <th>事实</th>
                <th className="num">累计股数</th>
                <th className="num">已撤股数</th>
                <th className="num">成交明细</th>
                <th>来源</th>
              </tr>
            </thead>
            <tbody>
              {evidence.items.map((entry) => (
                <tr key={entry.evidence_id}>
                  <td>{formatDateTime(entry.observed_at)}</td>
                  <td>
                    <StatusPill tone={entry.fact === "filled" ? "success" : entry.fact === "rejected" ? "danger" : entry.fact === "unknown" ? "unknown" : "info"}>
                      {EVIDENCE_FACT_LABELS[entry.fact]}
                    </StatusPill>
                  </td>
                  <td className="num">{entry.cumulative_shares ?? "—"}</td>
                  <td className="num">{entry.cancelled_shares ?? "—"}</td>
                  <td className="num">{entry.fills.length}</td>
                  <td className="truncate text-muted" title={entry.source_reference}>{entry.source_reference}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableFrame>
      )}
    </div>
  );
}

function PlanDetail({ model }: { model: DockModel }) {
  const { selectedPlan, planPending, planError } = model;
  if (!selectedPlan) {
    return (
      <div className={DOCK_SIDE}>
        <EmptyState icon="execution" title="选择一张计划" description="计划是固定内容；确认时不改价、不改量、不换主节点。" />
      </div>
    );
  }
  return (
    <div className={DOCK_SIDE}>
      <div className={sideTitleClass}>
        <span>计划</span>
        <IdText value={selectedPlan.plan_id} length={10} label="计划 ID" />
      </div>
      <Kv
        items={[
          ["证券", `${selectedPlan.position.security.code} · ${selectedPlan.position.security.market === "SH" ? "沪" : "深"}`],
          ["单元", shortId(selectedPlan.position.unit_id, 10)],
          ["方向", sideText(selectedPlan.side)],
          ["限价", formatPrice(selectedPlan.limit_price)],
          ["数量", formatShares(selectedPlan.shares)],
          ["费用预估", formatMoney(selectedPlan.estimated_fee)],
          ["状态", <StatusPill key="status" tone={planTone(selectedPlan.status)}>{planText(selectedPlan.status)}</StatusPill>],
          ["期限", formatRemaining(secondsUntil(selectedPlan.deadline, model.now))],
          ["规则", ruleText(selectedPlan)],
          ["批次", shortId(selectedPlan.batch_id, 10)],
        ]}
      />
      {selectedPlan.reason ? <Notice tone="warning" title="计划原因">{selectedPlan.reason}</Notice> : null}
      {planError ? <ErrorState error={planError} /> : null}
      <div className={NOTICE_ACTIONS}>
        {selectedPlan.status === "pending" ? (
          <Button variant="primary" onClick={model.onConfirmPlan} loading={planPending} disabled={planPending}>
            确认提交
          </Button>
        ) : null}
        <Button onClick={model.onShowPlans}>返回计划列表</Button>
      </div>
      <div className={fieldHintClass}>确认只针对这张固定计划；提交结果以原单、终端接收与券商受理分别记录。</div>
    </div>
  );
}

function OrderDetail({ model }: { model: DockModel }) {
  const { selectedOrder, orderPending, orderError } = model;
  if (!selectedOrder) {
    return (
      <div className={DOCK_SIDE}>
        <EmptyState icon="execution" title="选择一张原单" description="原单身份在发送前固定；发送、受理、终结与撤单分别表达。" />
      </div>
    );
  }
  const plan = model.planById.get(selectedOrder.plan_id);
  return (
    <div className={DOCK_SIDE}>
      <div className={sideTitleClass}>
        <span>原单</span>
        <IdText value={selectedOrder.order_id} length={10} label="原单 ID" />
      </div>
      <Kv
        items={[
          ["计划", shortId(selectedOrder.plan_id, 10)],
          ["证券", plan ? `${plan.position.security.code} · ${sideText(plan.side)}` : "—"],
          ["外部单号", selectedOrder.external_order_id ?? "未返回"],
          ["发送", selectedOrder.send_state === "terminal_received" ? "终端已接收" : selectedOrder.send_state === "possibly_sent" ? "可能已发送" : "未发送"],
          ["受理", ACCEPTANCE_LABELS[selectedOrder.acceptance]],
          ["终结", TERMINATION_LABELS[selectedOrder.termination]],
          ["撤单", CANCEL_LABELS[selectedOrder.cancel_state]],
          ["成交", filledText(selectedOrder)],
          ["计算费用", formatMoney(selectedOrder.calculated_fee)],
          ["核对", RECONCILIATION_LABELS[selectedOrder.reconciliation]],
        ]}
      />
      {selectedOrder.acceptance === "unknown" && selectedOrder.send_state !== "not_sent" ? (
        <Notice tone="unknown" title="受理未知">
          不重发、不释放预占；按原单身份重新查询，结果以证据为准。
        </Notice>
      ) : null}
      {orderError ? <ErrorState error={orderError} /> : null}
      <div className={NOTICE_ACTIONS}>
        <Button onClick={model.onQueryOrder} loading={orderPending} disabled={orderPending}>
          查询原单
        </Button>
        {canCancelOrder(selectedOrder) ? (
          <Button variant="danger" onClick={model.onCancelOrder} disabled={orderPending}>
            申请撤单
          </Button>
        ) : null}
      </div>
      <div className={NOTICE_ACTIONS}>
        <Button onClick={model.onShowFills}>查看成交</Button>
        <Button onClick={model.onShowReconcile}>追加核对</Button>
      </div>
      <div className={fieldHintClass}>撤单回显不释放余量；只有充分证据才释放预占。</div>
    </div>
  );
}

function DockSummary({ model }: { model: DockModel }) {
  const { run, results, plans, batchOrders, now } = model;
  const succeeded = results.filter((result) => result.status === "succeeded").length;
  const blocked = results.filter((result) =>
    ["blocked", "failed", "read_failed", "timed_out", "not_computable"].includes(result.status),
  ).length;
  const pendingPlans = plans.filter((plan) => plan.status === "pending");
  const unknownOrders = batchOrders.filter(
    (order) => order.acceptance === "unknown" || order.termination === "unknown",
  );
  const earliest = pendingPlans
    .map((plan) => plan.deadline)
    .sort((left, right) => new Date(left).getTime() - new Date(right).getTime())[0];

  return (
    <div className={DOCK_SIDE}>
      <div className={sideTitleClass}>
        <span>本轮摘要</span>
        {run ? <StatusPill tone={runTone(run.status)}>{run.status === "running" ? "运行中" : run.status === "succeeded" ? "已完成" : run.status === "partial" ? "部分完成" : run.status === "failed" ? "失败" : run.status === "timed_out" ? "超时" : "已中断"}</StatusPill> : null}
      </div>
      {!run ? (
        <EmptyState icon="history" title="本轮尚未运行" description="选择一个工作流并触发轮次；新图默认暂停且未开启提交授权。" />
      ) : (
        <>
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-y border-line py-2 text-micro text-muted">
            <span className="inline-flex items-baseline gap-1">
              <b className={VERDICT_VALUE}>{succeeded} / {results.length}</b> 节点成功
            </span>
            <span className="inline-flex items-baseline gap-1">
              <b className={cx(VERDICT_VALUE, blocked > 0 && "text-danger")}>{blocked}</b> 阻断/失败
            </span>
            <span className="inline-flex items-baseline gap-1">
              <b className={cx(VERDICT_VALUE, pendingPlans.length > 0 && "text-warning")}>
                {pendingPlans.length}
              </b>{" "}
              待确认计划
            </span>
            <span className="inline-flex items-baseline gap-1">
              <b className={cx(VERDICT_VALUE, unknownOrders.length > 0 && "text-danger")}>
                {unknownOrders.length}
              </b>{" "}
              结果未知
            </span>
          </div>
          {pendingPlans.length > 0 || unknownOrders.length > 0 ? (
            <div className="flex items-center justify-between gap-2 rounded-md border border-dashed border-warning-border bg-warning-bg px-[9px] py-[7px] text-micro text-warning">
              <span>
                {pendingPlans.length > 0 ? `${pendingPlans.length} 笔待确认` : ""}
                {pendingPlans.length > 0 && unknownOrders.length > 0 ? " · " : ""}
                {unknownOrders.length > 0 ? `${unknownOrders.length} 笔结果未知` : ""}
              </span>
              <span>{earliest ? formatRemaining(secondsUntil(earliest, now)) : ""}</span>
            </div>
          ) : null}
          <Kv
            items={[
              ["轮次", shortId(run.run_id, 10)],
              ["开始", formatDateTime(run.started_at)],
              ["结束", run.ended_at ? formatDateTime(run.ended_at) : "尚未结束"],
              ["截止", formatDateTime(run.deadline)],
            ]}
          />
          <div className={sideTitleClass}>
            <span>本批计划</span>
            <Button size="sm" variant="link" onClick={model.onShowPlans}>
              全部
            </Button>
          </div>
          {plans.length === 0 ? (
            <div className="text-meta text-muted">本轮没有计划。</div>
          ) : (
            <div className="flex flex-col gap-[5px]">
              {plans.slice(0, 3).map((plan) => (
                <div className={PLAN_MINI_ROW} key={plan.plan_id}>
                  <span>
                    <b>{plan.position.security.code}</b> {sideText(plan.side)} {formatShares(plan.shares)}
                  </span>
                  <span className="flex-none font-num tabular-nums">{formatPrice(plan.limit_price)}</span>
                  <StatusPill tone={planTone(plan.status)}>{planText(plan.status)}</StatusPill>
                </div>
              ))}
            </div>
          )}
          <Button size="sm" onClick={model.onShowPlans}>
            查看计划与冻结
          </Button>
        </>
      )}
    </div>
  );
}

export function Dock({ model }: { model: DockModel }) {
  const { tab, selectedResult, batchOrders, ordersScope, fills, evidence, selectedOrder } = model;
  const counts: Record<string, number | undefined> = {
    results: model.resultsTotal,
    members: selectedResult?.total,
    plans: model.plansTotal,
    orders: ordersScope === "batch" ? batchOrders.length : model.allOrders.length,
    fills: fills?.total,
    reconcile: evidence?.total,
  };

  const main = () => {
    switch (tab) {
      case "run":
        return (
          <div>
            <Runline
              graph={model.graph}
              resultByNode={model.resultByNode}
              selectedNodeId={model.selectedNodeId}
              strategies={model.strategies}
              units={model.units}
              onSelectNode={model.onSelectNode}
            />
            <ResultsTable model={model} compact />
          </div>
        );
      case "results":
        return <ResultsTable model={model} />;
      case "members":
        return <MembersTable model={model} />;
      case "plans":
        return <PlansTable model={model} />;
      case "orders":
        return <OrdersTable model={model} />;
      case "fills":
        return <FillsTable model={model} />;
      case "reconcile":
        return <EvidenceTable model={model} />;
      default:
        return <ResultsTable model={model} />;
    }
  };

  return (
    <section className="flex min-h-0 flex-col border-t border-line bg-panel [grid-area:dock]" aria-label="轮次证据">
      <div
        className="flex h-[34px] flex-none items-center gap-4 overflow-x-auto border-b border-line px-3"
        role="tablist"
        aria-label="轮次证据"
      >
        {DOCK_TABS.map((entry) => (
          <button
            key={entry.id}
            type="button"
            role="tab"
            aria-selected={tab === entry.id}
            className={cx(DOCK_TAB, tab === entry.id && "border-primary font-medium text-ink")}
            onClick={() => model.setTab(entry.id)}
          >
            {entry.label}
            {counts[entry.id] !== undefined ? (
              <span className="inline-flex h-[15px] min-w-4 items-center justify-center rounded-full bg-hover px-1 font-num text-micro text-muted">
                {counts[entry.id]}
              </span>
            ) : null}
          </button>
        ))}
        <div className="ml-auto flex items-center gap-1.5 whitespace-nowrap text-micro text-muted">
          <span>{selectedOrder ? `原单 ${shortId(selectedOrder.order_id, 8)}` : "按轮次归属"}</span>
          <IconButton icon="refresh" label="刷新轮次证据" size={14} onClick={model.onRefresh} />
        </div>
      </div>
      {/* 某项证据读取失败只在顶部提示，已读取的运行线与表格继续可用。 */}
      {model.loadError ? (
        <div className="p-3">
          <ErrorState error={model.loadError} onRetry={model.onReload} />
        </div>
      ) : null}
      <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_300px] max-[1100px]:grid-cols-[minmax(0,1fr)]">
        <div className="min-h-0 min-w-0 overflow-auto border-r border-line">{main()}</div>
        {tab === "plans" ? (
          <PlanDetail model={model} />
        ) : tab === "orders" ? (
          <OrderDetail model={model} />
        ) : tab === "fills" ? (
          <OrderDetail model={model} />
        ) : tab === "reconcile" ? (
          <OrderDetail model={model} />
        ) : (
          <DockSummary model={model} />
        )}
      </div>
    </section>
  );
}
