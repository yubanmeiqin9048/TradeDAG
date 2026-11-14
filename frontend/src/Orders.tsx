import { useCallback, useEffect, useRef, useState } from "react";
import { api, type OrderView, type TaskProgress } from "./api";
import { changed, Freshness, scopeName, time, useResource } from "./ui-state";
import { taskStates, useTaskProgress } from "./task-progress";
import { savedRequest } from "./durable-request";
import { ExternalReconciliation, Reconciliation, RecoveryActions } from "./Reconciliation";
import { Button } from "./components/ui/button";

const states: Record<string, string> = { pending_submit: "待提交", submitting: "提交待确认", accepted: "已受理", partially_filled: "部分成交", filled: "全部成交", cancelled: "已撤余量", rejected: "已拒绝", unknown: "结果未知", blocked: "发送前已阻止" };
const actionNames = { order_query: "查询委托证据", order_cancel: "撤销余量", order_retry: "重新尝试", sell_resume: "恢复该股票卖出检查" };
type OrderAction = keyof typeof actionNames;
type PendingAction = { request_id: string; action: OrderAction; target_id: string };

export default function Orders() {
  const [reconciling, setReconciling] = useState<OrderView["orders"][number] | null>(null);
  const resource = useResource<OrderView>("/api/orders");
  const view = resource.data;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [confirmation, setConfirmation] = useState<PendingAction | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState<PendingAction | null>(() => {
    try { return JSON.parse(window.localStorage.getItem("pending-order-action") ?? "null"); } catch { return null; }
  });
  const refresh = useCallback(async () => { await resource.refresh(); }, [resource.refresh]);
  const { progress, remember: setProgress, query } = useTaskProgress("last-order-operation", refresh, setError);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { if (!reconciling && view) { const order = view.orders.find(item => item.order_id === savedRequest("pending-reconciliation")?.payload.order_id); if (order) setReconciling(order); } }, [view, reconciling]);
  useEffect(() => { if (confirmation && !dialog.current?.open) dialog.current?.showModal(); }, [confirmation]);

  async function submit(request: PendingAction) {
    setPending(request); window.localStorage.setItem("pending-order-action", JSON.stringify(request)); setBusy(true); setConfirmation(null); dialog.current?.close();
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) });
      setProgress(task); setPending(null); window.localStorage.removeItem("pending-order-action"); setError(""); changed(); await refresh();
    } catch { setError("操作结果待核实，请查询原操作；保留原请求标识，不新建委托。"); }
    finally { setBusy(false); }
  }
  function act(action: OrderAction, target_id: string) {
    const request = { request_id: crypto.randomUUID(), action, target_id };
    if (action === "order_query") void submit(request); else setConfirmation(request);
  }
  async function queryProgress() {
    if (!progress) return;
    await query(progress.operation_id);
  }

  const params = new URLSearchParams(window.location.search);
  const [filter, setFilter] = useState(params.get("stock") ?? "");
  const [stateFilter, setStateFilter] = useState("");
  const [sort, setSort] = useState("recent");
  const [page, setPage] = useState(1);
  const filtered = (view?.orders ?? []).filter(order => (!filter || `${order.stock_code} ${order.pool_id} ${order.contract_no ?? ""}`.includes(filter)) && (!params.get("pool") || order.pool_id === params.get("pool")) && (!params.get("order") || order.order_id === params.get("order")) && (!stateFilter || order.status === stateFilter));
  if (sort === "stock") filtered.sort((a, b) => a.stock_code.localeCompare(b.stock_code));
  const pageCount = Math.max(1, Math.ceil(filtered.length / 20));
  const currentPage = Math.min(page, pageCount);
  const confirmedOrder = view?.orders.find(order => order.order_id === confirmation?.target_id);
  return <>
    <header className="page-header"><div><h1>委托与成交</h1><p>逐笔查询受理和成交证据，处理撤单及需要人工重试的动作。</p></div><Button variant="outline" disabled={busy} onClick={() => void refresh()}>刷新记录</Button></header>
    {(error || resource.error) && <p role="alert" className="error-banner">{error || resource.error}</p>}
    <Freshness lastSuccess={resource.lastSuccess} error={resource.error} />
    {pending && <div className="notice"><div><strong>操作结果待核实</strong><p>原请求：{pending.request_id}</p></div><Button disabled={busy} onClick={() => void submit(pending)}>查询原操作</Button></div>}
    {!view ? <div className="loading" aria-label="正在读取委托与成交" aria-busy="true"><span /><span /><span /></div> : <>
      {!view.terminal.accepted && <section className="notice"><div><h2>交易终端待验收</h2><p>{view.terminal.message}</p></div></section>}
      {view.pauses.length > 0 && <section className="section"><h2>新委托暂停范围</h2><div className="row-list">{view.pauses.map(pause => <div className="status-row" key={pause.scope}><strong>{scopeName(pause.scope)}</strong><p>{pause.message}</p></div>)}</div></section>}
      <section className="section"><h2>委托记录</h2><p className="section-description">撤单确认前原单仍可能成交。结果未知保留预占；已受理未成交持续跟踪，不自动追价或重挂。</p>
        <div className="holding-controls"><label>筛选证券、股池或合同<input value={filter} onChange={event => { setFilter(event.target.value); setPage(1); }} /></label><label>委托状态<select value={stateFilter} onChange={event => { setStateFilter(event.target.value); setPage(1); }}><option value="">全部状态</option>{Object.entries(states).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label><label>展示排序<select value={sort} onChange={event => setSort(event.target.value)}><option value="recent">最近更新</option><option value="stock">证券代码</option></select></label></div>
        {view.orders.length === 0 ? <div className="empty-state"><h3>尚无委托记录</h3><p>在股池页面完成候选筛选后，确认一次买入检查。</p><a href="/pools">前往股池</a></div> : <div className="candidate-table-wrap"><table className="candidate-table orders-table"><thead><tr><th>证券 / 股池</th><th>状态 / 撤单</th><th>委托 / 合同号</th><th>累计成交</th><th>余量预占</th><th>操作</th></tr></thead><tbody>{filtered.slice((currentPage - 1) * 20, currentPage * 20).map(order => <tr key={order.order_id}>
          <td><strong>{order.stock_code} · {order.side === "sell" ? "卖出" : "买入"}</strong><small className="source-label"><a href={`/pools?pool=${order.pool_id}`}>{order.pool_id}</a> · {order.trading_date} · v{order.configuration_version}</small></td>
          <td>{states[order.status] ?? order.status}<small className="source-label">{order.cancel_status === "pending" ? "撤单待确认" : order.cancel_status === "confirmed" ? "撤余量已确认" : "无撤单请求"}</small></td>
          <td>{order.quantity} 股 × {order.price_yuan} 元<small className="source-label">{order.contract_no ?? "尚无合同号"}</small></td>
          <td>{order.filled_quantity} 股 / {order.filled_amount_yuan} 元<small className="source-label">实际费用 {order.filled_fee_yuan} 元</small></td>
          <td>{order.reservation.quantity} 股 / {order.reservation.principal_yuan} 元<small className="source-label">费用预占 {order.reservation.fee_yuan} 元</small></td>
          <td><div className="order-actions"><Button variant="outline" disabled={busy} onClick={() => { if (!savedRequest("pending-reconciliation")) setReconciling(order); }}>人工核对</Button><Button variant="outline" disabled={busy || !!pending} onClick={() => act("order_query", order.order_id)}>查询证据</Button>{order.contract_no && !["filled", "cancelled", "rejected", "blocked"].includes(order.status) && <Button variant="outline" disabled={busy || !!pending || order.cancel_status === "pending"} onClick={() => act("order_cancel", order.order_id)}>撤销余量</Button>}{order.side !== "sell" && ["rejected", "cancelled"].includes(order.status) && order.filled_quantity === 0 && <Button variant="outline" disabled={busy || !!pending} onClick={() => act("order_retry", order.order_id)}>重新尝试</Button>}{order.side === "sell" && ["rejected", "cancelled"].includes(order.status) && <Button variant="outline" disabled={busy || !!pending} onClick={() => act("sell_resume", order.order_id)}>恢复卖出检查</Button>}</div><p>{order.message}</p><small>最近核对：{time(order.updated_at)} · 暂停范围：{view.pauses.filter(pause => pause.scope === "account" || pause.scope.includes(order.stock_code)).map(pause => scopeName(pause.scope)).join("、") || "无"}</small><small className="operation-id">操作 {order.operation_id}</small></td>
        </tr>)}</tbody></table></div>}
        {view.orders.length > 0 && <div className="pagination"><span>{filtered.length} 条 · 第 {currentPage} / {pageCount} 页</span><Button variant="outline" disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}>上一页</Button><Button variant="outline" disabled={currentPage >= pageCount} onClick={() => setPage(currentPage + 1)}>下一页</Button></div>}
      </section>
      {(() => { const order = reconciling ?? view.orders.find(item => item.order_id === savedRequest("pending-reconciliation")?.payload.order_id); return order ? <Reconciliation key={order.order_id} order={order} onRefresh={refresh} /> : null; })()}
      <ExternalReconciliation view={view} onRefresh={refresh} />
      <RecoveryActions view={view} onRefresh={refresh} />
      <section className="section"><h2>可靠成交明细</h2>{view.fills.length === 0 ? <p>尚无可靠成交证据，提交回显和合同号均不计为成交。</p> : <div className="candidate-table-wrap"><table className="candidate-table fills-table"><thead><tr><th>交易日</th><th>证券 / 股池</th><th>合同号 / 成交标识</th><th>股数</th><th>金额 / 实际费用（元）</th></tr></thead><tbody>{view.fills.map(fill => <tr key={`${fill.trading_date}:${fill.contract_no}:${fill.trade_id}`}><td>{fill.trading_date}</td><td>{fill.stock_code} / {fill.pool_id}</td><td>{fill.contract_no} / {fill.trade_id}</td><td>{fill.quantity}</td><td>{fill.amount_yuan} / {fill.fee_yuan}</td></tr>)}</tbody></table></div>}</section>
    </>}
    {progress && <div className="task-detail" aria-live="polite"><h3>操作进度 · {taskStates[progress.status]}</h3><p>{progress.message}</p><p className="operation-id">操作标识：{progress.operation_id}</p><Button variant="outline" onClick={() => void queryProgress()}>查询任务进度</Button></div>}
    <dialog ref={dialog} aria-label={`确认${confirmation ? actionNames[confirmation.action] : "操作"}`} onCancel={() => setConfirmation(null)}>
      <h2>确认{confirmation ? actionNames[confirmation.action] : "操作"}</h2><p className="confirmation-scope">股池 {confirmedOrder?.pool_id ?? "—"} · 股票 {confirmedOrder?.stock_code ?? "—"} · {confirmedOrder?.side === "sell" ? "卖出" : "买入"}<br />原委托 {confirmation?.target_id} · 合同号 {confirmedOrder?.contract_no ?? "—"} · 未成交余量 {confirmedOrder ? confirmedOrder.quantity - confirmedOrder.filled_quantity : "—"} 股</p><p>{confirmation?.action === "order_cancel" ? "仅撤销原委托未成交余量。发送后仍需查询确认，原单可能继续成交。" : confirmation?.action === "sell_resume" ? `仅恢复委托 ${confirmation.target_id} 对应股池该股票的卖出检查；重新判断剩余份额、条件与当前价格，不能解除账户或结果未知暂停。` : "重新检查当日候选、因子、预算、行情与账户约束后产生新动作。"}</p><div className="order-actions"><Button variant="outline" onClick={() => { setConfirmation(null); dialog.current?.close(); }}>返回</Button><Button onClick={() => confirmation && void submit(confirmation)}>{confirmation?.action === "order_cancel" ? "确认撤单" : confirmation?.action === "sell_resume" ? "确认恢复卖出检查" : "确认重新尝试"}</Button></div>
    </dialog>
  </>;
}
