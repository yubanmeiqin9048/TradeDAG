import { useEffect, useState, type KeyboardEvent } from "react";
import { api } from "../api/client";
import type {
  Batch,
  BookedFill,
  Order,
  OrderEvidence,
  Page,
  Plan,
  Unit,
} from "../api/types";
import {
  ACCEPTANCE_LABELS,
  CANCEL_LABELS,
  RECONCILIATION_LABELS,
  SEND_STATE_LABELS,
  TERMINATION_LABELS,
} from "../api/types";
import { go, href, useRoute } from "../lib/route";
import { useHotkeys } from "../lib/hotkeys";
import { useAsync, useCommand } from "../lib/useAsync";
import {
  errorMessage,
  formatDateTime,
  formatMoney,
  formatPrice,
  formatShares,
  formatShortDateTime,
  shortId,
  sideText,
} from "../lib/format";
import {
  Button,
  ConfirmDialog,
  CountBadge,
  EmptyState,
  ErrorState,
  Field,
  IconButton,
  Notice,
  Page as PageFrame,
  PageHeader,
  Pagination,
  Panel,
  Select,
  StatusPill,
  TableSkeleton,
  TableWrap,
  Tabs,
  cx,
  useToast,
} from "../components/ui";
import { buttonClass, linkButtonClass, panelClass, tableClass } from "../lib/styles";
import { EvidenceDialog } from "./workbench/EvidenceDialog";
import {
  orderStateTone,
  planText,
  planTone,
  reconciliationTone,
} from "./workbench/helpers";
import { PlanDetail } from "./execution/PlanDetail";
import { OrderDetail } from "./execution/OrderDetail";

type ExecTab = "batches" | "plans" | "orders";

function rowKey(handler: () => void) {
  return (event: KeyboardEvent<HTMLTableRowElement>) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      handler();
    }
  };
}

export function ExecutionPage() {
  const route = useRoute();
  const toast = useToast();
  const tab: ExecTab =
    route.tab === "plans" || route.tab === "orders"
      ? route.tab
      : route.order
        ? "orders"
        : route.plan
          ? "plans"
          : "batches";
  const [version, setVersion] = useState(0);
  const [planStatus, setPlanStatus] = useState("");
  const [planUnit, setPlanUnit] = useState("");
  const [orderRecon, setOrderRecon] = useState("");
  const [orderUnit, setOrderUnit] = useState("");
  const [plansOffset, setPlansOffset] = useState(0);
  const [ordersOffset, setOrdersOffset] = useState(0);
  const [batchesOffset, setBatchesOffset] = useState(0);
  const [confirmPlanOpen, setConfirmPlanOpen] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);

  const planCommand = useCommand();
  const queryCommand = useCommand();
  const cancelCommand = useCommand();
  const findOrderCommand = useCommand();

  const units = useAsync<Page<Unit>>(() => api.units.list({ limit: 100 }), []);
  const batches = useAsync<Page<Batch> | undefined>(
    () =>
      tab === "batches"
        ? api.execution.batches({ limit: 50, offset: batchesOffset })
        : Promise.resolve(undefined),
    [tab, batchesOffset, version],
  );
  const plans = useAsync<Page<Plan> | undefined>(
    () =>
      tab === "plans"
        ? api.execution.plans({
            limit: 50,
            offset: plansOffset,
            status: planStatus || undefined,
            unit_id: planUnit || undefined,
            batch_id: route.batch,
          })
        : Promise.resolve(undefined),
    [tab, plansOffset, planStatus, planUnit, route.batch, version],
  );
  const orders = useAsync<Page<Order> | undefined>(
    () =>
      tab === "orders"
        ? api.execution.orders({
            limit: 50,
            offset: ordersOffset,
            reconciliation: orderRecon || undefined,
            unit_id: orderUnit || undefined,
          })
        : Promise.resolve(undefined),
    [tab, ordersOffset, orderRecon, orderUnit, version],
  );
  const planLookup = useAsync<Page<Plan>>(() => api.execution.plans({ limit: 200 }), [version]);
  const planById = new Map((planLookup.data?.items ?? []).map((plan) => [plan.plan_id, plan]));

  const selectedPlan = useAsync<Plan | undefined>(
    () => (route.plan ? api.execution.plan(route.plan) : Promise.resolve(undefined)),
    [route.plan, version],
  );
  const selectedOrder = useAsync<Order | undefined>(
    () => (route.order ? api.execution.order(route.order) : Promise.resolve(undefined)),
    [route.order, version],
  );
  const selectedPlanValue =
    selectedPlan.data?.plan_id === route.plan ? selectedPlan.data : undefined;
  const selectedOrderValue =
    selectedOrder.data?.order_id === route.order ? selectedOrder.data : undefined;
  const orderPlan = useAsync<Plan | undefined>(
    () =>
      selectedOrderValue
        ? api.execution.plan(selectedOrderValue.plan_id)
        : Promise.resolve(undefined),
    [selectedOrderValue?.plan_id, version],
  );

  useEffect(() => {
    planCommand.clear();
    queryCommand.clear();
    cancelCommand.clear();
  }, [route.plan, route.order]);
  const fills = useAsync<Page<BookedFill> | undefined>(
    () =>
      route.order
        ? api.execution.fills(route.order, { limit: 50 })
        : Promise.resolve(undefined),
    [route.order, version],
  );
  const evidence = useAsync<Page<OrderEvidence> | undefined>(
    () =>
      route.order
        ? api.execution.evidence(route.order, { limit: 50 })
        : Promise.resolve(undefined),
    [route.order, version],
  );

  const unitName = (id: string | undefined) =>
    id ? units.data?.items.find((unit) => unit.unit_id === id)?.config.name : undefined;

  const switchTab = (next: ExecTab) => {
    setPlansOffset(0);
    setOrdersOffset(0);
    setBatchesOffset(0);
    go({ tab: next, plan: undefined, order: undefined, batch: undefined });
  };

  const closeDetail = () => go({ plan: undefined, order: undefined });

  useHotkeys({
    escape: () => {
      if (!route.plan && !route.order) return false;
      closeDetail();
    },
  });

  const confirmPlan = async () => {
    const plan = selectedPlanValue;
    if (!plan) return;
    const result = await planCommand.run(() => api.execution.confirmPlan(plan.plan_id));
    // 失败时保留对话框，错误在对话框内展示，与运行台同名操作一致。
    if (result.ok) {
      setConfirmPlanOpen(false);
      setVersion((value) => value + 1);
      go({ tab: "orders", order: result.value.order_id, plan: undefined });
      toast.push({
        tone: "success",
        title: "计划已确认并生成原单",
        description: `原单 ${shortId(result.value.order_id, 12)}`,
      });
    }
  };

  const queryOrder = async () => {
    const order = selectedOrderValue;
    if (!order) return;
    const result = await queryCommand.run(() => api.execution.queryOrder(order.order_id));
    if (result.ok) {
      setVersion((value) => value + 1);
      toast.push({ tone: "success", title: "已重新查询原单状态" });
    }
  };

  const cancelOrder = async () => {
    const order = selectedOrderValue;
    if (!order) return;
    const result = await cancelCommand.run(() => api.execution.cancelOrder(order.order_id));
    if (result.ok) {
      setCancelOpen(false);
      setVersion((value) => value + 1);
      toast.push({
        tone: "warning",
        title: "撤单申请已记录",
        description: "申请不等于已撤；预占在确认撤销或成交前继续保留。",
      });
    }
  };

  const openPlanOrder = async () => {
    const plan = selectedPlanValue;
    if (!plan) return;
    const result = await findOrderCommand.run(() =>
      api.execution.orders({ plan_id: plan.plan_id, limit: 1 }),
    );
    const order = result.ok ? result.value.items[0] : undefined;
    if (order) {
      go({ tab: "orders", order: order.order_id, plan: undefined });
      return;
    }
    toast.push({
      tone: result.ok ? "info" : "danger",
      title: result.ok ? "没有找到这张计划的原单" : "原单查找未完成",
      description: result.ok ? "计划可能尚未提交，或原单已超出当前历史范围。" : errorMessage(result.error),
    });
  };

  const refresh = () => setVersion((value) => value + 1);

  return (
    <PageFrame>
      <PageHeader
        title="执行"
        description="固定计划、本机原单与核对证据。确认、查询、撤单分别记录；不以请求成功代替已证实的事实。"
        meta={
          <>
            <span>确认不接受改价或缩量</span>
            <span>结果未知不释放预占</span>
            <span>证据不足继续保留</span>
          </>
        }
        actions={<IconButton icon="refresh" label="刷新执行历史" onClick={refresh} />}
      />

      <Tabs
        items={[
          { id: "batches", label: "批次" },
          { id: "plans", label: "计划" },
          { id: "orders", label: "原单" },
        ]}
        value={tab}
        onChange={(id) => switchTab(id as ExecTab)}
        label="执行历史分区"
      />

      {/* 两栏：列表主体 + 详情；1439px 及以下收窄详情栏，批次页只保留单栏。 */}
      <div
        className={cx(
          "mt-4 grid items-start gap-4",
          tab === "batches"
            ? "grid-cols-[minmax(0,1fr)]"
            : "grid-cols-[minmax(0,1fr)_380px] max-[1439px]:grid-cols-[minmax(0,1fr)_320px] max-[1439px]:gap-3",
        )}
      >
        <div className="min-w-0">
          {tab === "batches" ? (
            <Panel
              title="批次"
              subtitle="一图一轮的成功交易路径，在收拢后一次进入账户规划。"
              actions={<CountBadge value={batches.data?.total ?? 0} />}
              flush
            >
              {batches.status === "loading" && !batches.data ? (
                <TableSkeleton rows={5} columns={6} />
              ) : batches.error && !batches.data ? (
                <div className="p-3">
                  <ErrorState error={batches.error} onRetry={batches.reload} />
                </div>
              ) : !batches.data || batches.data.items.length === 0 ? (
                <EmptyState
                  icon="execution"
                  title="还没有批次"
                  description="触发一次产生交易意图的轮次后，成功路径会在这里收拢为批次。"
                />
              ) : (
                <>
                  <TableWrap className="max-h-[calc(100vh-350px)]">
                    <table className={tableClass}>
                      <thead>
                        <tr>
                          <th>批次</th>
                          <th>工作流</th>
                          <th>轮次</th>
                          <th>意图</th>
                          <th className="num">计划时限</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {batches.data.items.map((batch) => {
                          const buys = batch.intents.filter((intent) => intent.side === "buy").length;
                          const sells = batch.intents.length - buys;
                          return (
                            <tr key={batch.batch_id}>
                              <td>
                                <code className="font-code" title={batch.batch_id}>
                                  {shortId(batch.batch_id, 12)}
                                </code>
                              </td>
                              <td>
                                <code className="font-code" title={batch.workflow_id}>
                                  {shortId(batch.workflow_id, 10)}
                                </code>
                              </td>
                              <td>
                                <code className="font-code" title={batch.run_id}>
                                  {shortId(batch.run_id, 10)}
                                </code>
                              </td>
                              <td>
                                {batch.intents.length} 条
                                <span className="text-muted"> · {buys} 买 / {sells} 卖</span>
                              </td>
                              <td className="num">{batch.plan_seconds} 秒</td>
                              <td className="flex items-center justify-end gap-1 whitespace-nowrap">
                                <Button
                                  size="sm"
                                  onClick={() => {
                                    setPlansOffset(0);
                                    go({
                                      tab: "plans",
                                      batch: batch.batch_id,
                                      plan: undefined,
                                      order: undefined,
                                    });
                                  }}
                                >
                                  查看计划
                                </Button>
                                <a
                                  className={buttonClass("ghost", "sm")}
                                  href={href({
                                    area: "workflows",
                                    workflow: batch.workflow_id,
                                    run: batch.run_id,
                                  })}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  运行台
                                </a>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </TableWrap>
                  <Pagination
                    offset={batchesOffset}
                    limit={50}
                    total={batches.data.total}
                    onChange={setBatchesOffset}
                    disabled={batches.refreshing}
                  />
                </>
              )}
            </Panel>
          ) : null}

          {tab === "plans" ? (
            <Panel
              title="计划"
              subtitle="固定价格、股数、主节点与截止时点；确认后生成原单。"
              actions={<CountBadge value={plans.data?.total ?? 0} />}
              flush
            >
              <div className="flex flex-wrap items-end gap-3 border-b border-line px-3.5 py-2.5">
                <Field label="状态" className="w-40">
                  <Select
                    value={planStatus}
                    onChange={(event) => {
                      setPlanStatus(event.currentTarget.value);
                      setPlansOffset(0);
                    }}
                  >
                    <option value="">全部状态</option>
                    <option value="pending">待确认</option>
                    <option value="authorized">已授权</option>
                    <option value="submitted">已提交</option>
                    <option value="invalid">已失效</option>
                  </Select>
                </Field>
                <Field
                  label="单元"
                  className="w-40"
                  error={
                    units.error && !units.data ? (
                      <>
                        单元读取失败，暂不能按单元筛选{" "}
                        <button type="button" className={linkButtonClass} onClick={units.reload}>
                          重试
                        </button>
                      </>
                    ) : undefined
                  }
                >
                  <Select
                    value={planUnit}
                    onChange={(event) => {
                      setPlanUnit(event.currentTarget.value);
                      setPlansOffset(0);
                    }}
                  >
                    <option value="">全部单元</option>
                    {(units.data?.items ?? []).map((unit) => (
                      <option key={unit.unit_id} value={unit.unit_id}>
                        {unit.config.name}
                      </option>
                    ))}
                  </Select>
                </Field>
                {route.batch ? (
                  <div className="flex h-[30px] items-center gap-1.5 rounded-md border border-[#b2c8ff] bg-primary-soft px-2 text-micro text-ink-2">
                    <span>
                      批次{" "}
                      <code className="font-code" title={route.batch}>
                        {shortId(route.batch, 10)}
                      </code>
                    </span>
                    <IconButton
                      icon="close"
                      label="清除批次筛选"
                      size={12}
                      onClick={() => go({ batch: undefined })}
                    />
                  </div>
                ) : null}
              </div>
              {plans.status === "loading" && !plans.data ? (
                <TableSkeleton rows={6} columns={7} />
              ) : plans.error && !plans.data ? (
                <div className="p-3">
                  <ErrorState error={plans.error} onRetry={plans.reload} />
                </div>
              ) : !plans.data || plans.data.items.length === 0 ? (
                <EmptyState
                  icon="execution"
                  title="没有符合条件的计划"
                  description="计划在节点计算成功并进入账户规划后生成；待确认计划受截止时点约束。"
                />
              ) : (
                <>
                  <TableWrap className="max-h-[calc(100vh-350px)]">
                    <table className={tableClass}>
                      <thead>
                        <tr>
                          <th>计划</th>
                          <th>证券</th>
                          <th>方向</th>
                          <th className="num">限价</th>
                          <th className="num">股数</th>
                          <th className="num">预估费用</th>
                          <th>截止</th>
                          <th>状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {plans.data.items.map((plan) => {
                          const open = () => go({ plan: plan.plan_id, order: undefined });
                          return (
                            <tr
                              key={plan.plan_id}
                              data-clickable
                              data-selected={route.plan === plan.plan_id ? "" : undefined}
                              className="focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
                              tabIndex={0}
                              onClick={open}
                              onKeyDown={rowKey(open)}
                            >
                              <td>
                                <code className="font-code" title={plan.plan_id}>
                                  {shortId(plan.plan_id, 10)}
                                </code>
                              </td>
                              <td>
                                <b>{plan.position.security.code}</b>{" "}
                                <span className="text-muted">
                                  {plan.position.security.market === "SH" ? "沪" : "深"}
                                </span>
                              </td>
                              <td>{sideText(plan.side)}</td>
                              <td className="num">{formatPrice(plan.limit_price)}</td>
                              <td className="num">{formatShares(plan.shares)}</td>
                              <td className="num">{formatMoney(plan.estimated_fee)}</td>
                              <td>{formatShortDateTime(plan.deadline)}</td>
                              <td>
                                <StatusPill tone={planTone(plan.status)}>
                                  {planText(plan.status)}
                                </StatusPill>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </TableWrap>
                  <Pagination
                    offset={plansOffset}
                    limit={50}
                    total={plans.data.total}
                    onChange={setPlansOffset}
                    disabled={plans.refreshing}
                  />
                </>
              )}
            </Panel>
          ) : null}

          {tab === "orders" ? (
            <Panel
              title="原单"
              subtitle="发送、受理、终结与撤单分别表达；结果未知不释放占用。"
              actions={<CountBadge value={orders.data?.total ?? 0} />}
              flush
            >
              <div className="flex flex-wrap items-end gap-3 border-b border-line px-3.5 py-2.5">
                <Field label="核对" className="w-40">
                  <Select
                    value={orderRecon}
                    onChange={(event) => {
                      setOrderRecon(event.currentTarget.value);
                      setOrdersOffset(0);
                    }}
                  >
                    <option value="">全部</option>
                    <option value="tracking">跟踪中</option>
                    <option value="needs_evidence">待补证据</option>
                    <option value="reconciled">已核对</option>
                  </Select>
                </Field>
                <Field
                  label="单元"
                  className="w-40"
                  error={
                    units.error && !units.data ? (
                      <>
                        单元读取失败，暂不能按单元筛选{" "}
                        <button type="button" className={linkButtonClass} onClick={units.reload}>
                          重试
                        </button>
                      </>
                    ) : undefined
                  }
                >
                  <Select
                    value={orderUnit}
                    onChange={(event) => {
                      setOrderUnit(event.currentTarget.value);
                      setOrdersOffset(0);
                    }}
                  >
                    <option value="">全部单元</option>
                    {(units.data?.items ?? []).map((unit) => (
                      <option key={unit.unit_id} value={unit.unit_id}>
                        {unit.config.name}
                      </option>
                    ))}
                  </Select>
                </Field>
              </div>
              {orders.status === "loading" && !orders.data ? (
                <TableSkeleton rows={6} columns={8} />
              ) : orders.error && !orders.data ? (
                <div className="p-3">
                  <ErrorState error={orders.error} onRetry={orders.reload} />
                </div>
              ) : !orders.data || orders.data.items.length === 0 ? (
                <EmptyState
                  icon="execution"
                  title="没有符合条件的原单"
                  description="确认计划后生成本机原单；发送与受理状态以查询和核对证据更新。"
                />
              ) : (
                <>
                  <TableWrap className="max-h-[calc(100vh-350px)]">
                    <table className={tableClass}>
                      <thead>
                        <tr>
                          <th>原单</th>
                          <th>证券</th>
                          <th>发送</th>
                          <th>受理</th>
                          <th>终结</th>
                          <th>撤单</th>
                          <th className="num">成交</th>
                          <th>核对</th>
                        </tr>
                      </thead>
                      <tbody>
                        {orders.data.items.map((order) => {
                          const plan = planById.get(order.plan_id);
                          const open = () => go({ order: order.order_id, plan: undefined });
                          return (
                            <tr
                              key={order.order_id}
                              data-clickable
                              data-selected={route.order === order.order_id ? "" : undefined}
                              className="focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
                              tabIndex={0}
                              onClick={open}
                              onKeyDown={rowKey(open)}
                            >
                              <td>
                                <code className="font-code" title={order.order_id}>
                                  {shortId(order.order_id, 10)}
                                </code>
                              </td>
                              <td>
                                {plan ? (
                                  <>
                                    <b>{plan.position.security.code}</b>{" "}
                                    <span className="text-muted">
                                      {plan.position.security.market === "SH" ? "沪" : "深"} ·{" "}
                                      {sideText(plan.side)}
                                    </span>
                                  </>
                                ) : (
                                  <span className="text-muted">
                                    计划 {shortId(order.plan_id, 8)}
                                  </span>
                                )}
                              </td>
                              <td>
                                <StatusPill tone={orderStateTone(order.send_state)}>
                                  {SEND_STATE_LABELS[order.send_state]}
                                </StatusPill>
                              </td>
                              <td>
                                <StatusPill tone={orderStateTone(order.acceptance)}>
                                  {ACCEPTANCE_LABELS[order.acceptance]}
                                </StatusPill>
                              </td>
                              <td>
                                <StatusPill tone={orderStateTone(order.termination)}>
                                  {TERMINATION_LABELS[order.termination]}
                                </StatusPill>
                              </td>
                              <td>
                                <StatusPill tone={orderStateTone(order.cancel_state)}>
                                  {CANCEL_LABELS[order.cancel_state]}
                                </StatusPill>
                              </td>
                              <td className="num">{formatShares(order.filled_shares)}</td>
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
                  </TableWrap>
                  <Pagination
                    offset={ordersOffset}
                    limit={50}
                    total={orders.data.total}
                    onChange={setOrdersOffset}
                    disabled={orders.refreshing}
                  />
                </>
              )}
            </Panel>
          ) : null}
        </div>

        {tab !== "batches" ? (
          <aside className={cx(panelClass, "sticky top-0 max-h-[calc(100vh-210px)] overflow-auto")}>
            {route.order ? (
              <OrderDetail
                order={selectedOrderValue}
                plan={
                  orderPlan.data?.plan_id === selectedOrderValue?.plan_id
                    ? orderPlan.data
                    : undefined
                }
                fills={fills}
                evidence={evidence}
                loading={!selectedOrderValue && !selectedOrder.error}
                error={selectedOrder.error}
                onRetry={selectedOrder.reload}
                onClose={closeDetail}
                onQuery={queryOrder}
                onCancel={() => setCancelOpen(true)}
                onEvidence={() => setEvidenceOpen(true)}
                queryPending={queryCommand.pending}
                cancelPending={cancelCommand.pending}
                queryError={queryCommand.error}
                cancelError={cancelCommand.error}
                onClearQueryError={queryCommand.clear}
                onClearCancelError={cancelCommand.clear}
              />
            ) : route.plan ? (
              <PlanDetail
                plan={selectedPlanValue}
                unitName={unitName(selectedPlanValue?.position.unit_id)}
                loading={!selectedPlanValue && !selectedPlan.error}
                error={selectedPlan.error}
                onRetry={selectedPlan.reload}
                onClose={closeDetail}
                onRequestConfirm={() => setConfirmPlanOpen(true)}
                onOpenOrder={openPlanOrder}
                openOrderPending={findOrderCommand.pending}
                pending={planCommand.pending}
                commandError={planCommand.error}
                onClearError={planCommand.clear}
              />
            ) : (
              <div className="px-5 py-10">
                <EmptyState
                  icon="execution"
                  title="选择一行查看"
                  description="计划展示固定价格、费率和截止；原单展示发送、受理、终结、撤单与核对状态。"
                />
              </div>
            )}
          </aside>
        ) : null}
      </div>

      <ConfirmDialog
        open={confirmPlanOpen}
        title="确认提交固定计划？"
        description={
          selectedPlanValue
            ? `${selectedPlanValue.position.security.code} · ${sideText(selectedPlanValue.side)} · 限价 ${formatPrice(selectedPlanValue.limit_price)} · ${formatShares(selectedPlanValue.shares)} · 截止 ${formatDateTime(selectedPlanValue.deadline)}。`
            : undefined
        }
        confirmLabel="确认并提交"
        pending={planCommand.pending}
        onConfirm={confirmPlan}
        onCancel={() => {
          if (planCommand.pending) return;
          setConfirmPlanOpen(false);
          planCommand.clear();
        }}
      >
        <Notice tone="warning" title="确认后不接受改价、缩量或改主节点">
          服务端会重新校验现金、名额和截止时点；发送结果未知时预占继续保留，必须查询或核对后再判断。
        </Notice>
        {planCommand.error ? <ErrorState error={planCommand.error} /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={cancelOpen}
        title="申请撤单？"
        description={
          selectedOrderValue
            ? `原单 ${selectedOrderValue.order_id} 将记录撤单申请。`
            : undefined
        }
        confirmLabel="申请撤单"
        tone="danger"
        pending={cancelCommand.pending}
        onConfirm={cancelOrder}
        onCancel={() => {
          if (cancelCommand.pending) return;
          setCancelOpen(false);
          cancelCommand.clear();
        }}
      >
        <Notice tone="warning" title="申请撤单不等于已撤">
          撤单请求不会立即释放现金或股数预占；只有确认撤销或成交证据入账后，余量才会释放。
        </Notice>
        {cancelCommand.error ? <ErrorState error={cancelCommand.error} /> : null}
      </ConfirmDialog>

      <EvidenceDialog
        open={evidenceOpen && Boolean(selectedOrderValue)}
        order={selectedOrderValue ?? null}
        onClose={() => setEvidenceOpen(false)}
        onSubmitted={() => {
          setEvidenceOpen(false);
          setVersion((value) => value + 1);
          toast.push({
            tone: "success",
            title: "核对证据已追加",
            description: "预占与成交状态按已证实事实更新；未证实余量继续保留。",
          });
        }}
      />
    </PageFrame>
  );
}
