import { useCallback, useEffect, useRef, useState } from "react";
import { api, type HoldingsView, type OrderView, type PoolListing, type TaskProgress } from "./api";
import { changed, Freshness, scopeName, useResource } from "./ui-state";
import { taskStates, useTaskProgress } from "./task-progress";
import { Button } from "./components/ui/button";

const triggers: Record<string, string> = { take_profit: "止盈", stop_loss: "止损", duration: "持有期限到期", timed: "指定时间到期" };
type Request = { request_id: string; action: "sell_check" | "order_query"; target_id: string };

export default function Holdings() {
  const holdings = useResource<HoldingsView>("/api/holdings");
  const listing = useResource<PoolListing>("/api/pools");
  const lifecycle = useResource<OrderView>("/api/orders");
  const view = holdings.data, pools = listing.data, orders = lifecycle.data;
  const [poolId, setPoolId] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [confirmation, setConfirmation] = useState<Request | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const [pending, setPending] = useState<Request | null>(() => {
    try { return JSON.parse(window.localStorage.getItem("pending-holding-action") ?? "null"); } catch { return null; }
  });
  const refresh = useCallback(async () => {
    const [, next] = await Promise.all([holdings.refresh(), listing.refresh(), lifecycle.refresh()]);
    if (next) setPoolId(previous => previous || new URLSearchParams(window.location.search).get("pool") || next.pools[0]?.pool_id || "");
  }, [holdings.refresh, listing.refresh, lifecycle.refresh]);
  const { progress, remember: setProgress, query } = useTaskProgress("last-holding-operation", refresh, setError);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { if (confirmation) dialog.current?.showModal(); }, [confirmation]);
  async function submit(request: Request) {
    setBusy(true); setConfirmation(null); dialog.current?.close();
    setPending(request); window.localStorage.setItem("pending-holding-action", JSON.stringify(request));
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request) });
      setProgress(task); setPending(null); window.localStorage.removeItem("pending-holding-action"); changed(); await refresh();
    } catch { setError("操作结果待核实，保留原请求，请查询原操作。"); }
    finally { setBusy(false); }
  }
  async function queryProgress() {
    if (!progress) return;
    await query(progress.operation_id);
  }
  return <>
    <header className="page-header"><div><h1>持仓</h1><p>按股池查看系统份额，核对账户总量、可卖数量与卖出条件。</p></div><Button variant="outline" disabled={busy} onClick={() => void refresh()}>刷新记录</Button></header>
    {(error || holdings.error || listing.error || lifecycle.error) && <p className="error-banner" role="alert">{error || holdings.error || listing.error || lifecycle.error}</p>}
    <Freshness lastSuccess={holdings.lastSuccess} error={holdings.error || listing.error || lifecycle.error} />
    {pending && <section className="notice"><div><strong>操作结果待核实</strong><p>原请求：{pending.request_id}</p></div><Button disabled={busy} onClick={() => void submit(pending)}>查询原操作</Button></section>}
    {!view || !pools || !orders ? <div className="loading" aria-label="正在读取持仓归属" aria-busy="true"><span /><span /><span /></div> : <>
      {orders.pauses.length > 0 && <section className="notice"><div><h2>持仓需要核对或恢复</h2>{orders.pauses.map(pause => <p key={pause.scope}>{scopeName(pause.scope)}：{pause.message}</p>)}<a href="/orders">查看委托并处理暂停</a></div></section>}
      <section className="section"><div className="section-heading"><div><h2>股池归属</h2><p>只管理本系统买入成交份额。成交日为第 0 日，T+1 后仍受账户可卖数量与预占约束。</p></div></div>
        <div className="holding-controls"><label htmlFor="holding-pool">检查股池</label><select id="holding-pool" value={poolId} onChange={event => setPoolId(event.target.value)}>{pools.pools.map(pool => <option key={pool.pool_id} value={pool.pool_id}>{pool.configuration.name}</option>)}</select><Button disabled={busy || !poolId || Boolean(pending)} onClick={() => setConfirmation({ request_id: crypto.randomUUID(), action: "sell_check", target_id: poolId })}>检查卖出条件</Button><Button variant="outline" disabled={busy || !!pending} onClick={() => void submit({ request_id: crypto.randomUUID(), action: "order_query", target_id: poolId })}>查询账户与成交证据</Button></div>
        <p className="section-description">人工检查同样受已配置条件限制；无条件卖出请在交易终端处理。暂停股池轮询不影响持仓检查。</p>
        {view.positions.length === 0 ? <div className="empty-state"><h3>尚无系统持仓</h3><p>只有可靠买入成交才形成股池归属。账户原有持仓不会自动接管。</p></div> : <div className="candidate-table-wrap"><table className="candidate-table"><thead><tr><th>证券 / 股池</th><th>归属数量</th><th>买入均价 / 本金</th><th>可卖 / 预占</th><th>成交日 / 持有日数</th></tr></thead><tbody>{view.positions.map(position => <tr key={`${position.pool_id}:${position.stock_code}`}><td><strong>{position.stock_code}</strong><small className="source-label">{pools.pools.find(pool => pool.pool_id === position.pool_id)?.configuration.name ?? position.pool_id}</small></td><td>{position.quantity} 股</td><td>{position.average_buy_price_yuan} 元<small className="source-label">本金 {position.principal_yuan} 元 · 均价不含手续费</small></td><td>{position.sellable_quantity} / {position.reserved_quantity} 股</td><td>{position.lots.map((lot, index) => <small className="source-label" key={index}>{lot.filled_on} · {lot.quantity} 份额 · {lot.holding_days === null ? "持有日数未知" : `第 ${lot.holding_days} 个交易日`}</small>)}</td></tr>)}</tbody></table></div>}
      </section>
      <section className="section"><h2>账户总持仓</h2><p className="section-description">账户原有份额仅展示。外部手工交易造成差异时暂停相关股票，核对完成后才能恢复。</p>{view.account_positions.length === 0 ? <p>尚无可靠账户快照，请查询账户与成交证据。查询失败时保留成功记录。</p> : <div className="candidate-table-wrap"><table className="candidate-table"><thead><tr><th>证券</th><th>账户总量</th><th>账户可卖</th><th>原有账户份额</th><th>快照时间</th></tr></thead><tbody>{view.account_positions.map(position => <tr key={position.stock_code}><td>{position.stock_code}</td><td>{position.quantity} 股</td><td>{position.sellable_quantity} 股</td><td>{position.external_quantity} 股 · 仅展示</td><td>{new Date(position.fetched_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}</td></tr>)}</tbody></table></div>}</section>
      <section className="section"><h2>卖出检查结果</h2>{view.checks.length === 0 ? <p>尚无卖出检查。未配置卖出条件时不会自动卖出。</p> : view.checks.map(check => <div className="holding-check" key={check.operation_id}><strong>{check.pool_id}</strong><small className="operation-id">操作 {check.operation_id}</small>{check.items.map(item => <div className="holding-result" key={item.stock_code}><strong>{item.stock_code}</strong><span>{item.triggers.map(trigger => triggers[trigger] ?? trigger).join("、") || "条件未满足"}</span><p>{item.reason}</p>{item.order_id && <a href={`/orders?order=${item.order_id}`}>查看卖出委托与成交</a>}</div>)}</div>)}</section>
    </>}
    {progress && <section className="task-detail" aria-live="polite"><h3>操作进度 · {taskStates[progress.status]}</h3><p>{progress.message}</p><p className="operation-id">操作 {progress.operation_id}</p><Button variant="outline" onClick={() => void queryProgress()}>查询任务进度</Button></section>}
    <dialog ref={dialog} aria-label="确认卖出检查" onCancel={() => setConfirmation(null)}><h2>确认卖出检查</h2><p>检查股池 {pools?.pools.find(pool => pool.pool_id === confirmation?.target_id)?.configuration.name ?? confirmation?.target_id} 的持仓。任一已配置条件满足时，提交对应全部可卖份额；T+1、行情、暂停和预占仍会检查。</p><div className="order-actions"><Button variant="outline" onClick={() => { setConfirmation(null); dialog.current?.close(); }}>返回</Button><Button onClick={() => confirmation && void submit(confirmation)}>确认卖出检查</Button></div></dialog>
  </>;
}
