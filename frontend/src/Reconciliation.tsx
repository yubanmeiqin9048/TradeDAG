import { useState, type FormEvent } from "react";
import { api, type OrderView } from "./api";
import { Button } from "./components/ui/button";

type Order = OrderView["orders"][number];
type Fill = { trade_id: string; trading_date: string; quantity: string; amount_yuan: string; fee_yuan: string };
type Result = { status: string; message: string };

export function Reconciliation({ order, onRefresh }: { order: Order; onRefresh: () => Promise<void> }) {
  const [contract, setContract] = useState(order.contract_no ?? "");
  const [date, setDate] = useState(order.trading_date);
  const [status, setStatus] = useState("cancelled");
  const [quantity, setQuantity] = useState(String(order.filled_quantity));
  const [amount, setAmount] = useState(order.filled_amount_yuan);
  const [fee, setFee] = useState(order.filled_fee_yuan);
  const [poolQuantity, setPoolQuantity] = useState("0");
  const [source, setSource] = useState("");
  const [fills, setFills] = useState<Fill[]>([]);
  const [requestId, setRequestId] = useState(crypto.randomUUID());
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError("");
    try {
      const response = await api<Result>("/api/orders/reconcile", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, order_id: order.order_id, contract_no: contract, trading_date: date, final_status: status, filled_quantity: Number(quantity), filled_amount_yuan: amount, filled_fee_yuan: fee, pool_id: order.pool_id, pool_quantity: Number(poolQuantity), source, fills: fills.map(fill => ({ ...fill, quantity: Number(fill.quantity) })) }) });
      setResult(response); setRequestId(crypto.randomUUID()); await onRefresh();
    } catch (reason) { setError(`${reason instanceof Error ? reason.message : "核对请求未完成。"} 请保留输入，使用原请求重查。`); }
    finally { setBusy(false); }
  }
  function updateFill(index: number, field: keyof Fill, value: string) {
    setFills(current => current.map((fill, position) => position === index ? { ...fill, [field]: value } : fill));
  }
  return <section className="section" aria-label="具体委托人工核对"><h2>人工核对 · {order.stock_code} / {order.pool_id}</h2>
    <p>请在终端核实合同、最终状态及真实成交编号。日期为原委托日，明细填写实际成交日。提交不会解除暂停或打开自动买卖。</p>
    <form onSubmit={event => void submit(event)} className="reconciliation-form">
      <label>核实合同号<input required value={contract} onChange={event => setContract(event.target.value)} /></label>
      <label>原委托交易日期<input required type="date" value={date} onChange={event => setDate(event.target.value)} /></label>
      <label>核实最终状态<select value={status} onChange={event => setStatus(event.target.value)}><option value="cancelled">已撤余量</option><option value="filled">全部成交</option><option value="rejected">已拒绝</option></select></label>
      <label>累计成交股数<input required type="number" min="0" step="1" value={quantity} onChange={event => setQuantity(event.target.value)} /></label>
      <label>累计成交金额（元）<input required type="number" min="0" step="0.01" value={amount} onChange={event => setAmount(event.target.value)} /></label>
      <label>累计实际费用（元）<input required type="number" min="0" step="0.01" value={fee} onChange={event => setFee(event.target.value)} /></label>
      <label>核实本股池当前份额<input required type="number" min="0" step="1" value={poolQuantity} onChange={event => setPoolQuantity(event.target.value)} /></label>
      <label>核对来源与说明<input required maxLength={500} value={source} onChange={event => setSource(event.target.value)} /></label>
      <fieldset><legend>新增或待确认的真实成交明细</legend><p>使用券商真实成交编号，已保存明细无需重复填写；不能用累计数代替逐笔证据。</p>
        {fills.map((fill, index) => <div className="reconciliation-form" key={index}>
          <label>成交编号 {index + 1}<input required value={fill.trade_id} onChange={event => updateFill(index, "trade_id", event.target.value)} /></label>
          <label>成交日期 {index + 1}<input required type="date" value={fill.trading_date} onChange={event => updateFill(index, "trading_date", event.target.value)} /></label>
          <label>成交股数 {index + 1}<input required type="number" min="1" step="1" value={fill.quantity} onChange={event => updateFill(index, "quantity", event.target.value)} /></label>
          <label>成交金额（元）{index + 1}<input required type="number" min="0.01" step="0.01" value={fill.amount_yuan} onChange={event => updateFill(index, "amount_yuan", event.target.value)} /></label>
          <label>实际费用（元）{index + 1}<input required type="number" min="0" step="0.01" value={fill.fee_yuan} onChange={event => updateFill(index, "fee_yuan", event.target.value)} /></label>
          <Button type="button" variant="outline" onClick={() => setFills(current => current.filter((_, position) => position !== index))}>移除此明细</Button>
        </div>)}
        <Button type="button" variant="outline" onClick={() => setFills(current => [...current, { trade_id: "", trading_date: date, quantity: "", amount_yuan: "", fee_yuan: "0" }])}>添加真实成交明细</Button>
      </fieldset>
      {error && <p role="alert" className="error-banner">{error}</p>}{result && <p role="status">{result.message}</p>}
      <Button disabled={busy} type="submit">{busy ? "正在核对…" : "提交具体委托核对"}</Button>
    </form>
  </section>;
}

export function RecoveryActions({ view, onRefresh }: { view: OrderView; onRefresh: () => Promise<void> }) {
  const [confirmation, setConfirmation] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [source, setSource] = useState("");
  const [requests] = useState(new Map<string, string>());
  async function send(path: string, key: string, payload: object) {
    if (!requests.has(key)) requests.set(key, crypto.randomUUID());
    setBusy(true);
    try {
      const result = await api<Result>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...payload, request_id: requests.get(key) }) });
      requests.delete(key); setMessage(result.message); setConfirmation(null); await onRefresh();
    } catch (reason) { setMessage(`${reason instanceof Error ? reason.message : "恢复请求未完成。"} 请用原操作重查。`); }
    finally { setBusy(false); }
  }
  return <>
    {view.pauses.length > 0 && <section className="section"><h2>明确恢复暂停范围</h2><p>核对通过后逐个恢复。此动作重新查询证据，保留其他暂停，自动买卖仍关闭。</p>
      {view.pauses.map(pause => <div className="status-row" key={pause.scope}><div><strong>{pause.scope}</strong><p>{pause.message}</p></div>
        <Button disabled={busy} variant="outline" onClick={() => setConfirmation(pause.scope)}>明确恢复此范围</Button></div>)}
      {confirmation && <div className="notice"><p>确认重新核对并解除 {confirmation} 的暂停？</p><Button disabled={busy} onClick={() => void send("/api/recovery/resume", `resume:${confirmation}`, { scope: confirmation })}>确认恢复范围</Button><Button variant="outline" onClick={() => setConfirmation(null)}>返回</Button></div>}
    </section>}
    {(view.recoveries ?? []).map(recovery => <section className="section" key={recovery.recovery_id}><h2>旧备份交易补核 · {recovery.status === "passed" ? "已通过" : "待处理"}</h2><p>备份时间：{recovery.backup_created_at}。当前数据副本已保留；须核实历史覆盖及每笔缺失交易、股池归属。</p>
      {recovery.differences.map((difference, index) => <label className="recovery-difference" key={index}><input type="checkbox" checked={!!selected[`${recovery.recovery_id}:${index}`]} onChange={event => setSelected(current => ({ ...current, [`${recovery.recovery_id}:${index}`]: event.target.checked }))} />{difference.table} · {difference.identity.join(" / ")}<small>{JSON.stringify(difference.evidence)}</small></label>)}
      {recovery.status !== "passed" && <><label>历史交易与归属核对说明<input required value={source} onChange={event => setSource(event.target.value)} /></label><Button disabled={busy || !source || recovery.differences.some((_, index) => !selected[`${recovery.recovery_id}:${index}`])} onClick={() => void send("/api/recovery/catch-up", `catchup:${recovery.recovery_id}`, { recovery_id: recovery.recovery_id, confirmed_differences: recovery.differences.map(item => item.identity), source })}>提交逐笔交易及归属补核</Button></>}
    </section>)}
    {message && <p role="status" className="notice">{message}</p>}
    {(view.reconciliations ?? []).length > 0 && <section className="section"><h2>核对与恢复记录</h2><div className="row-list">{view.reconciliations!.map(record => <div className="status-row" key={record.request_id}><div><strong>{record.status === "passed" ? "通过" : "未通过"} · {record.scope}</strong><p>{record.message}</p><small>{record.created_at} · 请求 {record.request_id}</small></div></div>)}</div></section>}
  </>;
}
