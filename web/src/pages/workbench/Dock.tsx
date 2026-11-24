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

/** 公式快照的展示名：name 为“公式名”或“公式名.输出名”；signal 输出按是/否显示；title 附带实际参数 */
export type OutputLabel = { name: string; title: string; signal: boolean };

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
  /** 成员 outputs 的键是公式快照 ID，按此映射换成可读名称；未读到的快照回退为短 ID */
  outputLabels: Map<string, OutputLabel>;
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
  "inline-flex items-center gap-[5px] whitespace-nowrap border-0 border-b-2 border-transparent bg-transparent px-0 pt-[10px] pb-[8px] text-meta text-muted hover:text-ink";

type ResultTone = ReturnType<typeof resultTone>;

// 运行线卡片按节点结果语气着色：左侧色条、状态圆点与状态文字同色，未列出的语气使用中性灰。
const RUNLINE_ACCENT: Partial<Record<ResultTone, string>> = {
  success: "border-l-success",
  danger: "border-l-danger",
  warning: "border-l-warning",
  info: "border-l-primary",
};
const RUNLINE_TEXT: Partial<Record<ResultTone, string>> = {
  success: "text-success",
  danger: "text-danger",
  warning: "text-warning",
  info: "text-primary",
};
const RUNLINE_DOT: Partial<Record<ResultTone, string>> = {
  success: "bg-success",
  danger: "bg-danger",
  warning: "bg-warning",
  info: "bg-primary",
};

const RUN_STATUS_TEXT: Record<Run["status"], string> = {
  running: "运行中",
  succeeded: "已完成",
  partial: "部分完成",
  failed: "失败",
  timed_out: "超时",
  interrupted: "已中断",
};

/**
 * 轮次耗时；未结束的轮次按当前时间计算。
 */
function durationText(start: string, end: string | null | undefined, now: Date): string {
  const seconds = Math.max(0, Math.round(((end ? new Date(end) : now).getTime() - new Date(start).getTime()) / 1000));
  if (seconds < 60) return `${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  return minutes < 60 ? `${minutes} 分 ${seconds % 60} 秒` : `${Math.floor(minutes / 60)} 时 ${minutes % 60} 分`;
}

function Metric({ label, value, tone }: { label: string; value: React.ReactNode; tone?: "danger" | "warning" }) {
  return (
    <div
      className={cx(
        "flex flex-col gap-0.5 rounded-md border border-line bg-panel px-2.5 py-2",
        tone === "danger" && "border-danger-border bg-danger-bg",
        tone === "warning" && "border-warning-border bg-warning-bg",
      )}
    >
      <span
        className={cx(
          "font-num text-[17px] leading-tight font-semibold tabular-nums text-ink",
          tone === "danger" && "text-danger",
          tone === "warning" && "text-warning",
        )}
      >
        {value}
      </span>
      <span className="text-micro text-muted">{label}</span>
    </div>
  );
}

function TableFrame({ children, minWidth = 720 }: { children: React.ReactNode; minWidth?: number }) {
  return (
    <div className={tableWrapClass}>
      <div style={{ minWidth }}>{children}</div>
    </div>
  );
}

/** 表格上方的汇总条：一行列出关键计数，让人不用逐行数就知道整体情况。 */
function TableSummary({ items, children }: { items: [string, React.ReactNode, ("danger" | "warning")?][]; children?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-line-soft bg-panel-subtle px-3 py-2 text-micro text-muted">
      {items.map(([label, value, tone]) => (
        <span key={label} className="inline-flex items-baseline gap-1">
          {label}
          <b
            className={cx(
              "font-num text-meta font-semibold tabular-nums text-ink",
              tone === "danger" && "text-danger",
              tone === "warning" && "text-warning",
            )}
          >
            {value}
          </b>
        </span>
      ))}
      {children ? <span className="ml-auto flex items-center gap-2">{children}</span> : null}
    </div>
  );
}

// 零值弱化，非零值保持正文色，整列数字里有内容的行一眼可见。
function Count({ value, tone }: { value: number; tone?: "danger" }) {
  return (
    <span className={value === 0 ? "text-muted" : tone === "danger" ? "font-medium text-danger" : "text-ink"}>
      {formatNumber(value, 0)}
    </span>
  );
}

// A 股惯例：买入红、卖出绿。
function SideText({ side }: { side: "buy" | "sell" }) {
  return <span className={cx("font-medium", side === "buy" ? "text-danger" : "text-success")}>{sideText(side)}</span>;
}

function SecurityText({ code, market, unitId }: { code: string; market: string; unitId?: string }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className="font-num font-semibold text-ink">{code}</span>
      <span className="rounded-sm border border-line px-1 text-micro leading-[14px] text-muted">{market === "SH" ? "沪" : "深"}</span>
      {unitId ? <span className="font-num text-micro text-muted">{shortId(unitId, 6)}</span> : null}
    </span>
  );
}

function sendTone(state: Order["send_state"]) {
  return state === "terminal_received" ? "info" : state === "possibly_sent" ? "unknown" : "neutral";
}
function sendLabel(state: Order["send_state"]) {
  return state === "terminal_received" ? "终端接收" : state === "possibly_sent" ? "可能已发" : "未发送";
}
function acceptanceTone(state: Order["acceptance"]) {
  return state === "accepted" ? "info" : state === "rejected" ? "danger" : "unknown";
}
function terminationTone(state: Order["termination"]) {
  return state === "filled" ? "success" : state === "rejected" ? "danger" : state === "unknown" ? "unknown" : "neutral";
}
function cancelTone(state: Order["cancel_state"]) {
  return state === "requested" ? "warning" : state === "confirmed" ? "muted" : state === "unknown" ? "unknown" : "neutral";
}

const CELL_CLIP = "max-w-[340px] truncate";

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
    <div className="flex items-stretch overflow-x-auto border-b border-line bg-panel-subtle px-3 py-3" aria-label="节点执行顺序">
      {ordered.map((node, index) => {
        const result = resultByNode.get(node.node_id);
        const title = nodeTitle(node, strategies, units);
        const state = result?.status ?? "waiting";
        const tone: ResultTone = result ? resultTone(result.status) : "neutral";
        const selected = selectedNodeId === node.node_id;
        const problem = result?.problem?.message;
        return (
          <div key={node.node_id} className="flex flex-none items-stretch">
            {index > 0 ? (
              <span className="flex w-[22px] flex-none items-center justify-center text-line-strong [&_svg]:size-3.5" aria-hidden="true">
                <Icon name="arrowRight" />
              </span>
            ) : null}
            <button
              type="button"
              className={cx(
                "flex w-[150px] flex-col gap-1 rounded-md border border-l-[3px] bg-panel px-2.5 py-[7px] text-left",
                selected ? "border-primary shadow-[0_0_0_2px_rgba(37,99,235,0.18)]" : "border-line hover:border-neutral-dot",
                RUNLINE_ACCENT[tone] ?? "border-l-neutral-dot",
                (!result || tone === "muted") && "opacity-60",
              )}
              data-state={state}
              onClick={() => onSelectNode(node.node_id)}
              title={result ? `${resultText(result.status)} · ${result.total} 个成员${problem ? ` · ${problem}` : ""}` : "本轮未运行"}
            >
              <span className="flex items-center justify-between gap-1.5 text-[10.5px] text-muted">
                <span>{nodeKindLabel(node.config.kind)}</span>
                <span className="font-num tabular-nums">{result ? `${result.total} 成员` : "—"}</span>
              </span>
              <span className="truncate text-meta font-semibold text-ink">{title}</span>
              <span className={cx("flex items-center gap-1 text-[10.5px] font-medium", RUNLINE_TEXT[tone] ?? "text-muted")}>
                <span className={cx("size-1.5 flex-none rounded-full", RUNLINE_DOT[tone] ?? "bg-neutral-dot")} />
                {result ? resultText(result.status) : "未运行"}
              </span>
            </button>
          </div>
        );
      })}
    </div>
  );
}

function ResultsTable({ model }: { model: DockModel }) {
  const { graph, results, selectedNodeId, strategies, units, run } = model;
  if (!run) {
    return <EmptyState icon="history" title="本轮尚未运行" description="触发轮次后会固定修订与公式快照；节点结果会在这里逐条出现。" />;
  }
  if (results.length === 0) {
    return <EmptyState icon="history" title="本轮还没有节点结果" description="节点可能仍在等待、被上游阻断，或图没有可执行路径。" />;
  }
  const succeeded = results.filter((result) => result.status === "succeeded").length;
  const failed = results.filter((result) => resultTone(result.status) === "danger").length;
  return (
    <div>
      <TableSummary
        items={[
          ["节点", results.length],
          ["计算完成", succeeded],
          ["阻断/失败", failed, failed > 0 ? "danger" : undefined],
          ["成员合计", formatNumber(results.reduce((sum, result) => sum + result.total, 0), 0)],
        ]}
      />
      <TableFrame minWidth={820}>
        <table className={tableClass}>
          <thead>
            <tr>
              <th>节点</th>
              <th>计算状态</th>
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
                    {node ? <span className="mr-1.5 text-micro text-muted">{nodeKindLabel(node.config.kind)}</span> : null}
                    <span className="font-medium text-ink">{node ? nodeTitle(node, strategies, units) : shortId(result.node_id, 10)}</span>
                    <span className="ml-1.5 font-num text-micro text-muted">{shortId(result.node_id, 6)}</span>
                  </td>
                  <td>
                    <StatusPill tone={resultTone(result.status)}>{resultText(result.status)}</StatusPill>
                  </td>
                  <td className="num"><Count value={result.total} /></td>
                  <td className="num"><Count value={result.rejected_total} tone="danger" /></td>
                  <td className="num"><Count value={result.inputs.length} /></td>
                  <td className="num"><Count value={result.snapshot_ids.length} /></td>
                  <td className="font-num text-muted">{formatShortDateTime(result.deadline)}</td>
                  <td className={cx(CELL_CLIP, result.problem ? "text-danger" : "text-muted")} title={result.problem?.message}>
                    {result.problem?.message ?? "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </TableFrame>
    </div>
  );
}

// 需关注列表的排序：失败类最先，其次可疑、进行中、等待，停用类最后。
const ISSUE_ORDER: Record<ResultTone, number> = { danger: 0, warning: 1, unknown: 1, info: 2, neutral: 3, muted: 4, success: 5 };

/**
 * 运行线页下方只列出未成功的节点，让阻断、超时等问题直接可见；完整明细在“节点结果”页。
 */
function IssueList({ model }: { model: DockModel }) {
  const { run, results, graph, strategies, units, selectedNodeId } = model;
  if (!run || results.length === 0) return <ResultsTable model={model} />;
  const issues = results
    .filter((result) => result.status !== "succeeded")
    .sort((left, right) => ISSUE_ORDER[resultTone(left.status)] - ISSUE_ORDER[resultTone(right.status)]);
  if (issues.length === 0) {
    return (
      <div className="m-3 flex items-center gap-2 rounded-md border border-success-border bg-success-bg px-3 py-2.5 text-meta text-success">
        <span className="size-1.5 rounded-full bg-success" />
        本轮 {results.length} 个节点均已完成计算。
      </div>
    );
  }
  return (
    <div className="flex flex-col">
      <div className="flex items-center justify-between px-3 pt-2.5 pb-1.5 text-micro text-muted">
        <span>
          需关注节点 <b className="font-num text-meta font-semibold text-ink">{issues.length}</b>
        </span>
        <Button size="sm" variant="link" onClick={() => model.setTab("results")}>
          全部节点结果
        </Button>
      </div>
      {issues.map((result) => {
        const node = graph.nodes.find((entry) => entry.node_id === result.node_id);
        const tone = resultTone(result.status);
        return (
          <button
            key={result.result_id}
            type="button"
            className={cx(
              "grid grid-cols-[76px_minmax(0,220px)_minmax(0,1fr)_auto] items-center gap-3 border-0 border-t border-line-soft bg-transparent px-3 py-2 text-left text-meta hover:bg-panel-subtle",
              selectedNodeId === result.node_id && "bg-primary-soft",
            )}
            onClick={() => model.onSelectNode(result.node_id)}
          >
            <span>
              <StatusPill tone={tone}>{resultText(result.status)}</StatusPill>
            </span>
            <span className="truncate font-medium text-ink">
              {node ? nodeTitle(node, strategies, units) : shortId(result.node_id, 10)}
              <span className="ml-1.5 font-num text-micro font-normal text-muted">{shortId(result.node_id, 6)}</span>
            </span>
            <span className={cx("truncate", result.problem && tone === "danger" ? "text-danger" : "text-muted")}>
              {result.problem?.message ?? "—"}
            </span>
            <span className="font-num text-micro tabular-nums text-muted">
              {result.total} 成员 · {result.rejected_total} 未通过
            </span>
          </button>
        );
      })}
    </div>
  );
}

function MembersTable({ model }: { model: DockModel }) {
  const { selectedResult, members, outputLabels, membersRejected, membersLoading, membersError, membersOffset } = model;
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
                    <td className="font-medium text-ink">{subjectText(member.subject)}</td>
                    <td className="font-num text-micro text-muted">{member.source_ids.map((id) => shortId(id, 8)).join(" · ") || "—"}</td>
                    <td>
                      {Object.entries(member.outputs).length === 0 ? (
                        <span className="text-muted">—</span>
                      ) : (
                        <span className="flex flex-wrap gap-x-3 gap-y-0.5">
                          {Object.entries(member.outputs).map(([key, value]) => {
                            const label = outputLabels.get(key);
                            return (
                              <span key={key} className="whitespace-nowrap" title={label?.title ?? key}>
                                <span className="text-muted">{label?.name ?? shortId(key, 8)}</span>{" "}
                                <span className="font-num tabular-nums text-ink">
                                  {label?.signal ? (value ? "是" : "否") : formatNumber(value, 3)}
                                </span>
                              </span>
                            );
                          })}
                        </span>
                      )}
                    </td>
                    <td>
                      {member.conditions.length === 0 ? (
                        <span className="text-muted">—</span>
                      ) : (
                        <span
                          className="inline-flex items-center gap-1"
                          title={member.conditions.map((passed, current) => `条件 ${current + 1}：${passed ? "通过" : "未通过"}`).join("\n")}
                        >
                          {member.conditions.map((passed, current) => (
                            <span key={current} className={cx("size-2 rounded-full", passed ? "bg-success" : "bg-danger")} />
                          ))}
                          <span className="ml-1 font-num text-micro tabular-nums text-muted">
                            {member.conditions.filter(Boolean).length}/{member.conditions.length}
                          </span>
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
  const pending = plans.filter((plan) => plan.status === "pending").length;
  return (
    <div>
      <TableSummary
        items={[
          ["计划", plans.length],
          ["待确认", pending, pending > 0 ? "warning" : undefined],
          ["买入", plans.filter((plan) => plan.side === "buy").length],
          ["卖出", plans.filter((plan) => plan.side === "sell").length],
        ]}
      />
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
                  <SecurityText
                    code={plan.position.security.code}
                    market={plan.position.security.market}
                    unitId={plan.position.unit_id}
                  />
                </td>
                <td>
                  <SideText side={plan.side} />
                </td>
                <td className="num">{formatPrice(plan.limit_price)}</td>
                <td className="num">{formatShares(plan.shares)}</td>
                <td className="num">{formatMoney(plan.estimated_fee)}</td>
                <td>
                  <StatusPill tone={planTone(plan.status)}>{planText(plan.status)}</StatusPill>
                </td>
                <td className="font-num text-muted">{formatRemaining(secondsUntil(plan.deadline, model.now))}</td>
                <td className="font-num text-micro text-muted">{shortId(plan.main_node_id, 8)}</td>
                <td className={cx(CELL_CLIP, "text-muted")} title={plan.reason ?? undefined}>
                  {plan.reason ?? "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableFrame>
    </div>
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
      <TableSummary
        items={[
          ["原单", orders.length],
          ["已成交", orders.filter((order) => order.termination === "filled").length],
          [
            "受理未知",
            orders.filter((order) => order.acceptance === "unknown" && order.send_state !== "not_sent").length,
            orders.some((order) => order.acceptance === "unknown" && order.send_state !== "not_sent") ? "warning" : undefined,
          ],
          [
            "被拒",
            orders.filter((order) => order.acceptance === "rejected" || order.termination === "rejected").length,
            orders.some((order) => order.acceptance === "rejected" || order.termination === "rejected") ? "danger" : undefined,
          ],
        ]}
      />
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
                      <span className="inline-flex items-center gap-2">
                        <SecurityText code={plan.position.security.code} market={plan.position.security.market} />
                        <SideText side={plan.side} />
                      </span>
                    ) : (
                      <span className="font-num text-muted">{shortId(order.plan_id, 8)}</span>
                    )}
                  </td>
                  <td className="num">{formatShares(order.filled_shares)}</td>
                  <td>
                    <StatusPill tone={sendTone(order.send_state)}>{sendLabel(order.send_state)}</StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={acceptanceTone(order.acceptance)}>{ACCEPTANCE_LABELS[order.acceptance]}</StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={terminationTone(order.termination)}>{TERMINATION_LABELS[order.termination]}</StatusPill>
                  </td>
                  <td>
                    <StatusPill tone={cancelTone(order.cancel_state)}>{CANCEL_LABELS[order.cancel_state]}</StatusPill>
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
    <div>
      <TableSummary items={[["已入账成交", fills.total]]}>
        <span className="font-num">原单 {shortId(selectedOrder.order_id, 8)}</span>
      </TableSummary>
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
                <td className="font-code text-muted">{fill.broker_fill_id ?? "—"}</td>
                <td className="font-num">{fill.trading_date}</td>
                <td className="num font-medium text-ink">{formatShares(fill.shares)}</td>
                <td className="num font-medium text-ink">{formatMoney(fill.amount)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableFrame>
    </div>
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
        <span className="text-meta font-semibold text-ink">核对证据</span>
        {evidence ? (
          <span className="inline-flex h-[15px] min-w-4 items-center justify-center rounded-full bg-hover px-1 font-num text-micro text-muted">
            {evidence.total}
          </span>
        ) : null}
        <span className="truncate text-micro text-muted" title="证据按时间追加，不覆盖；只有已证实的状态与成交可用于释放或记账。">
          证据按时间追加，不覆盖；只有已证实的状态与成交可用于释放或记账。
        </span>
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
                  <td className="font-num text-muted">{formatDateTime(entry.observed_at)}</td>
                  <td>
                    <StatusPill tone={entry.fact === "filled" ? "success" : entry.fact === "rejected" ? "danger" : entry.fact === "unknown" ? "unknown" : "info"}>
                      {EVIDENCE_FACT_LABELS[entry.fact]}
                    </StatusPill>
                  </td>
                  <td className="num">{entry.cumulative_shares ?? "—"}</td>
                  <td className="num">{entry.cancelled_shares ?? "—"}</td>
                  <td className="num"><Count value={entry.fills.length} /></td>
                  <td className={cx(CELL_CLIP, "text-muted")} title={entry.source_reference}>{entry.source_reference}</td>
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
      <div
        className={cx(
          "flex flex-col gap-1.5 rounded-md border border-line border-l-[3px] bg-panel px-3 py-2.5",
          selectedPlan.side === "buy" ? "border-l-danger" : "border-l-success",
        )}
      >
        <div className="flex items-center justify-between gap-2">
          <SecurityText code={selectedPlan.position.security.code} market={selectedPlan.position.security.market} />
          <StatusPill tone={planTone(selectedPlan.status)}>{planText(selectedPlan.status)}</StatusPill>
        </div>
        <div className="flex items-baseline gap-2 font-num tabular-nums">
          <SideText side={selectedPlan.side} />
          <span className="text-[15px] font-semibold text-ink">{formatPrice(selectedPlan.limit_price)}</span>
          <span className="text-micro text-muted">×</span>
          <span className="text-meta font-semibold text-ink">{formatShares(selectedPlan.shares)}</span>
        </div>
      </div>
      <Kv
        items={[
          ["单元", shortId(selectedPlan.position.unit_id, 10)],
          ["费用预估", formatMoney(selectedPlan.estimated_fee)],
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
      {plan ? (
        <div className="flex items-center gap-2">
          <SecurityText code={plan.position.security.code} market={plan.position.security.market} />
          <SideText side={plan.side} />
        </div>
      ) : null}
      <div className="grid grid-cols-2 gap-1.5">
        {(
          [
            ["发送", sendTone(selectedOrder.send_state), sendLabel(selectedOrder.send_state)],
            ["受理", acceptanceTone(selectedOrder.acceptance), ACCEPTANCE_LABELS[selectedOrder.acceptance]],
            ["终结", terminationTone(selectedOrder.termination), TERMINATION_LABELS[selectedOrder.termination]],
            ["撤单", cancelTone(selectedOrder.cancel_state), CANCEL_LABELS[selectedOrder.cancel_state]],
          ] as const
        ).map(([label, tone, text]) => (
          <div key={label} className="flex flex-col items-start gap-1 rounded-md border border-line bg-panel px-2.5 py-2">
            <span className="text-micro text-muted">{label}</span>
            <StatusPill tone={tone}>{text}</StatusPill>
          </div>
        ))}
      </div>
      <Kv
        items={[
          ["计划", shortId(selectedOrder.plan_id, 10)],
          ["外部单号", selectedOrder.external_order_id ?? "未返回"],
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

  const total = results.length;
  const succeededPct = total > 0 ? (succeeded / total) * 100 : 0;
  const blockedPct = total > 0 ? (blocked / total) * 100 : 0;

  return (
    <div className={DOCK_SIDE}>
      <div className={sideTitleClass}>
        <span>本轮摘要</span>
        {run ? <StatusPill tone={runTone(run.status)}>{RUN_STATUS_TEXT[run.status]}</StatusPill> : null}
      </div>
      {!run ? (
        <EmptyState icon="history" title="本轮尚未运行" description="选择一个工作流并触发轮次；新图默认暂停且未开启提交授权。" />
      ) : (
        <>
          {/* 进度条：绿色为成功节点占比，红色为阻断/失败占比，其余为等待或未运行。 */}
          <div className="flex flex-col gap-1.5">
            <div className="flex items-baseline justify-between text-micro text-muted">
              <span>节点完成度</span>
              <span className="font-num tabular-nums">
                <b className="text-meta font-semibold text-ink">{succeeded}</b> / {total} 计算完成
              </span>
            </div>
            <div className="flex h-1.5 overflow-hidden rounded-full bg-hover" aria-hidden="true">
              <span className="bg-success" style={{ width: `${succeededPct}%` }} />
              <span className="bg-danger" style={{ width: `${blockedPct}%` }} />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-1.5">
            <Metric label="计算完成节点" value={succeeded} />
            <Metric label="阻断 / 失败" value={blocked} tone={blocked > 0 ? "danger" : undefined} />
            <Metric label="待确认计划" value={pendingPlans.length} tone={pendingPlans.length > 0 ? "warning" : undefined} />
            <Metric label="结果未知" value={unknownOrders.length} tone={unknownOrders.length > 0 ? "danger" : undefined} />
          </div>
          <div className={fieldHintClass}>
            节点计算完成不代表委托已提交或成交；交易执行情况请查看计划、原单与成交记录。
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
              ["轮次", <IdText key="run" value={run.run_id} length={10} label="轮次 ID" />],
              ["开始", formatDateTime(run.started_at)],
              ["耗时", `${durationText(run.started_at, run.ended_at, now)}${run.ended_at ? "" : "（进行中）"}`],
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
            <IssueList model={model} />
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
        className="flex h-[42px] flex-none items-center gap-6 overflow-x-auto border-b border-line px-3.5"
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
              <span
                className={cx(
                  "inline-flex h-4 min-w-4 items-center justify-center rounded-full px-1.5 font-num text-micro tabular-nums",
                  tab === entry.id ? "bg-primary text-white" : counts[entry.id] === 0 ? "bg-hover text-muted opacity-60" : "bg-primary-soft text-primary",
                )}
              >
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
