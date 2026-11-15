import { useState, type FormEvent } from "react";
import { type OrderView } from "./api";
import { scopeName, time } from "./ui-state";
import { useDurableRequest } from "./durable-request";
import { Button } from "./components/ui/button";

type Order = OrderView["orders"][number];
type ExternalFill = { stock_code: string; original_order_date: string; trading_date: string; contract_no: string; trade_id: string; side: "buy" | "sell"; quantity: string; amount_yuan: string; fee_yuan: string; ownership: "account_external" };
type Fill = { trade_id: string; trading_date: string; quantity: string; amount_yuan: string; fee_yuan: string };


export function Reconciliation({ order, onRefresh }: { order: Order; onRefresh: () => Promise<void> }) {
  const request = useDurableRequest("pending-reconciliation");
  const saved = request.pending?.payload.order_id === order.order_id ? request.pending.payload : null;
  const [contract, setContract] = useState(String(saved?.contract_no ?? order.contract_no ?? ""));
  const [date, setDate] = useState(String(saved?.trading_date ?? order.trading_date));
  const [status, setStatus] = useState(String(saved?.final_status ?? "cancelled"));
  const [quantity, setQuantity] = useState(String(saved?.filled_quantity ?? order.filled_quantity));
  const [amount, setAmount] = useState(String(saved?.filled_amount_yuan ?? order.filled_amount_yuan));
  const [fee, setFee] = useState(String(saved?.filled_fee_yuan ?? order.filled_fee_yuan));
  const [poolQuantity, setPoolQuantity] = useState(String(saved?.pool_quantity ?? "0"));
  const [source, setSource] = useState(String(saved?.source ?? ""));
  const [fills, setFills] = useState<Fill[]>(() => (saved?.fills as Fill[] ?? []).map(fill => ({ ...fill, quantity: String(fill.quantity) })));
  async function submit(event: FormEvent) {
    event.preventDefault();
    await request.send("/api/orders/reconcile", { order_id: order.order_id, contract_no: contract, trading_date: date, final_status: status, filled_quantity: Number(quantity), filled_amount_yuan: amount, filled_fee_yuan: fee, pool_id: order.pool_id, pool_quantity: Number(poolQuantity), source, fills: fills.map(fill => ({ ...fill, quantity: Number(fill.quantity) })) });
    await onRefresh();
  }
  function updateFill(index: number, field: keyof Fill, value: string) {
    setFills(current => current.map((fill, position) => position === index ? { ...fill, [field]: value } : fill));
  }
  return <section className="section" aria-label="具体委托人工核对"><h2>人工核对 · {order.stock_code} / {order.pool_id}</h2>
    <p>请在终端核实合同、最终状态及真实成交编号。日期为原委托日，明细填写实际成交日。提交不会解除暂停或打开自动买卖。</p>
    <form onSubmit={event => void submit(event)} className="reconciliation-form"><fieldset className="evidence-fields" disabled={request.busy || !!request.pending}><legend>核实证据</legend><div className="reconciliation-form">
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
      </div></fieldset>
      {request.message && <p role="status" className="notice">{request.message}</p>}
      {request.pending ? <><p>原请求 {request.pending.payload.request_id}；查询期间证据保持原样。</p><Button type="button" disabled={request.busy} onClick={() => void request.send(request.pending!.path, request.pending!.payload).then(onRefresh)}>查询原核对请求</Button></> : <Button disabled={request.busy} type="submit">{request.busy ? "正在核对…" : "提交具体委托核对"}</Button>}
    </form>
  </section>;
}

export function RecoveryActions({ view, onRefresh }: { view: OrderView; onRefresh: () => Promise<void> }) {
  const [confirmation, setConfirmation] = useState<string | null>(null);
  const request = useDurableRequest("pending-recovery");
  const { busy, message } = request;
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [source, setSource] = useState(String(request.pending?.payload.source ?? ""));
  const [externalFills, setExternalFills] = useState<ExternalFill[]>(() => (request.pending?.payload.external_fills as ExternalFill[] ?? []).map(fill => ({ ...fill, quantity: String(fill.quantity) })));
  function updateExternal(index: number, key: keyof ExternalFill, value: string) { setExternalFills(current => current.map((fill, position) => position === index ? { ...fill, [key]: value } : fill)); }
  async function send(path: string, payload: object) {
    await request.send(path, payload as Record<string, unknown>); setConfirmation(null); await onRefresh();
  }
  return <>
    {request.pending && <section className="notice"><div><h2>恢复请求结果待核实</h2><p>请求 {request.pending.payload.request_id}；原范围与证据已冻结。</p><details><summary>原请求证据</summary><pre>{JSON.stringify(request.pending.payload, null, 2)}</pre></details></div><Button disabled={busy} onClick={() => void request.send(request.pending!.path, request.pending!.payload).then(onRefresh)}>查询原恢复请求</Button></section>}
    {view.pauses.length > 0 && <section className="section"><h2>明确恢复暂停范围</h2><p>核对通过后逐个恢复。此动作重新查询证据，保留其他暂停，自动买卖仍关闭。</p>
      {view.pauses.map(pause => <div className="status-row" key={pause.scope}><div><strong>{scopeName(pause.scope)}</strong><p>{pause.message}</p></div>
        {view.orders.some(order => order.status === "unknown" && (pause.scope === "account" || pause.scope === `stock:${order.stock_code}` || pause.scope === `sell:${order.pool_id}:${order.stock_code}`)) ? <p className="warning">结果未知须先从具体委托查询或人工核对。</p> : pause.scope.startsWith("sell:") ? <p><a href={`/orders?pool=${pause.scope.split(":")[1]}&stock=${pause.scope.split(":")[2]}`}>从原卖出委托恢复检查</a></p> : <Button disabled={busy || !!request.pending} variant="outline" onClick={() => setConfirmation(pause.scope)}>明确恢复此范围</Button>}</div>)}
      {confirmation && <div className="notice"><p>确认重新核对并解除 {scopeName(confirmation)} 的暂停？自动买卖保持关闭，其他范围仍受限制。</p><Button disabled={busy || !!request.pending} onClick={() => void send("/api/recovery/resume", { scope: confirmation })}>确认恢复范围</Button><Button variant="outline" onClick={() => setConfirmation(null)}>返回</Button></div>}
    </section>}
    {(view.recoveries ?? []).map(recovery => <section className="section" key={recovery.recovery_id}><h2>旧备份交易补核 · {recovery.status === "passed" ? "已通过" : "待处理"}</h2><p>备份时间：{recovery.backup_created_at}。当前数据副本已保留；须核实历史覆盖及每笔缺失交易、股池归属。</p>
      {recovery.differences.map((difference, index) => <label className="recovery-difference" key={index}><input type="checkbox" disabled={busy || !!request.pending} checked={!!selected[`${recovery.recovery_id}:${index}`]} onChange={event => setSelected(current => ({ ...current, [`${recovery.recovery_id}:${index}`]: event.target.checked }))} />{difference.table} · {difference.identity.join(" / ")}<small>{JSON.stringify(difference.evidence)}</small></label>)}
      {recovery.status !== "passed" && <><fieldset disabled={busy || !!request.pending} className="external-evidence"><legend>账户外部逐笔成交归属</legend><p>先查询终端历史证据，再按券商真实记录逐笔填写。这里仅登记账户外部交易，不接管为股池持仓；系统股池成交须从具体委托核对。</p>
      <a href="/holdings">查看账户持仓与查询证据</a>
      {externalFills.map((fill, index) => <div className="reconciliation-form" key={index}>{([['stock_code', '证券代码'], ['original_order_date', '原委托日'], ['trading_date', '实际成交日'], ['contract_no', '合同号'], ['trade_id', '成交编号'], ['quantity', '股数'], ['amount_yuan', '金额（元）'], ['fee_yuan', '费用（元）']] as const).map(([key, label]) => <label key={key}>{label}{label.endsWith('）') ? '' : ' '}{index + 1}<input required type={key.includes('date') ? 'date' : ['quantity', 'amount_yuan', 'fee_yuan'].includes(key) ? 'number' : 'text'} step={key === 'quantity' ? '1' : '0.01'} value={fill[key]} onChange={event => updateExternal(index, key, event.target.value)} /></label>)}<label>买卖方向 {index + 1}<select value={fill.side} onChange={event => updateExternal(index, "side", event.target.value)}><option value="buy">买入</option><option value="sell">卖出</option></select></label><p>归属：账户外部 · 仅展示</p><Button type="button" variant="outline" onClick={() => setExternalFills(current => current.filter((_, position) => position !== index))}>移除外部成交 {index + 1}</Button></div>)}
      <Button variant="outline" onClick={() => setExternalFills(current => [...current, { stock_code: "", original_order_date: "", trading_date: "", contract_no: "", trade_id: "", side: "buy", quantity: "", amount_yuan: "", fee_yuan: "0", ownership: "account_external" }])}>添加账户外部成交</Button></fieldset><label>历史交易与归属核对说明<input required disabled={busy || !!request.pending} value={source} onChange={event => setSource(event.target.value)} /></label><Button disabled={busy || !!request.pending || !source || recovery.differences.some((_, index) => !selected[`${recovery.recovery_id}:${index}`])} onClick={() => void send("/api/recovery/catch-up", { recovery_id: recovery.recovery_id, confirmed_differences: recovery.differences.map(item => item.identity), source, external_fills: externalFills.map(fill => ({ ...fill, quantity: Number(fill.quantity) })) })}>提交逐笔交易及归属补核</Button></>}
    </section>)}
    {message && <p role="status" className="notice">{message}</p>}
    {(view.reconciliations ?? []).length > 0 && <section className="section"><h2>核对与恢复记录</h2><div className="row-list">{view.reconciliations!.map(record => <div className="status-row" key={record.request_id}><div><strong>{record.status === "passed" ? "通过" : "未通过"} · {record.scope}</strong><p>{record.message}</p><small>{time(record.created_at)} · 请求 {record.request_id}</small>{record.evidence && <details><summary>核对证据与归属</summary><pre>{record.evidence}</pre></details>}</div></div>)}</div></section>}
  </>;
}

export function ExternalReconciliation({ view, onRefresh }: { view: OrderView; onRefresh: () => Promise<void> }) {
  const request = useDurableRequest("pending-external-reconciliation");
  const saved = request.pending?.payload;
  const [stock, setStock] = useState(String(saved?.stock_code ?? ""));
  const [start, setStart] = useState(String(saved?.history_start ?? view.external_reconciliation?.history_start ?? ""));
  const [end, setEnd] = useState(String(saved?.history_end ?? ""));
  const [source, setSource] = useState(String(saved?.source ?? ""));
  const [confirmed, setConfirmed] = useState(false);
  const [fills, setFills] = useState<ExternalFill[]>(() => (saved?.external_fills as ExternalFill[] ?? []).map(fill => ({ ...fill, quantity: String(fill.quantity) })));
  const blocked = request.busy || !!request.pending;
  function update(index: number, field: keyof ExternalFill, value: string) { setFills(current => current.map((fill, position) => position === index ? { ...fill, [field]: value } : fill)); }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!confirmed) return;
    await request.send("/api/orders/reconcile-external", { stock_code: stock, history_start: start, history_end: end, source, external_fills: fills.map(fill => ({ ...fill, stock_code: stock, quantity: Number(fill.quantity) })) });
    await onRefresh();
  }
  if (!request.pending && view.recoveries?.some(recovery => recovery.status !== "passed")) return <section className="section"><h2>日常外部成交核对</h2><p>当前有旧备份待补核，请先通过下方旧备份交易补核核实完整历史和归属。</p></section>;
  return <section className="section"><h2>日常外部成交核对</h2><p>手工交易引起账户差异时，在此逐笔核对。归属固定为账户外部，仅展示；不接管股池持仓。通过后保留暂停，须另行明确恢复，自动开关保持原状态。</p>
    <p className={view.external_reconciliation?.available ? "section-description" : "warning"}>{view.external_reconciliation?.message ?? "尚无可信初始账户历史边界，请先查询账户证据。"}</p>
    <form aria-label="日常外部成交核对" onSubmit={event => void submit(event)} className="reconciliation-form">
      <fieldset className="evidence-fields" disabled={blocked || !view.external_reconciliation?.available}><legend>完整历史范围与外部归属</legend><div className="reconciliation-form">
        <label>核对证券代码<input required pattern="[0-9]{6}" maxLength={6} value={stock} onChange={event => setStock(event.target.value)} /></label>
        <label>完整历史起始日<input required type="date" value={start} onChange={event => setStart(event.target.value)} /></label>
        <label>完整历史截止日<input required type="date" value={end} onChange={event => setEnd(event.target.value)} /></label>
        <p>起始日须等于已保存的初始证据边界，截止日须为本次北京时间日期。终端须独立证明完整覆盖和真实买卖方向；总量一致不能替代逐笔证据。</p>
        {fills.map((fill, index) => <div className="reconciliation-form" key={index}>
          {([['original_order_date', '原委托日'], ['trading_date', '实际成交日'], ['contract_no', '合同号'], ['trade_id', '成交编号'], ['quantity', '股数'], ['amount_yuan', '金额（元）'], ['fee_yuan', '费用（元）']] as const).map(([key, label]) => <label key={key}>{label}{label.endsWith('）') ? '' : ' '}{index + 1}<input required type={key.includes('date') ? 'date' : ['quantity', 'amount_yuan', 'fee_yuan'].includes(key) ? 'number' : 'text'} min={key === 'fee_yuan' ? '0' : key === 'quantity' ? '1' : '0.01'} step={key === 'quantity' ? '1' : '0.01'} value={fill[key]} onChange={event => update(index, key, event.target.value)} /></label>)}
          <label>买卖方向 {index + 1}<select value={fill.side} onChange={event => update(index, "side", event.target.value)}><option value="buy">买入</option><option value="sell">卖出</option></select></label><p>证券 {stock || "待填写"} · 归属：账户外部，仅展示</p>
          <Button type="button" variant="outline" onClick={() => setFills(current => current.filter((_, position) => position !== index))}>移除外部成交 {index + 1}</Button>
        </div>)}
        <Button type="button" variant="outline" onClick={() => setFills(current => [...current, { stock_code: stock, original_order_date: "", trading_date: "", contract_no: "", trade_id: "", side: "buy", quantity: "", amount_yuan: "", fee_yuan: "0", ownership: "account_external" }])}>添加账户外部成交</Button>
        <label>外部交易核对来源与说明<input required maxLength={500} value={source} onChange={event => setSource(event.target.value)} /></label>
        <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我已核对完整历史范围、买卖方向及全部外部成交归属</label>
      </div></fieldset>
      {request.pending ? <><p>请求 {request.pending.payload.request_id}；原范围和逐笔证据已冻结。</p><Button type="button" disabled={request.busy} onClick={() => void request.send(request.pending!.path, request.pending!.payload).then(onRefresh)}>查询原外部核对请求</Button></> : <Button type="submit" disabled={blocked || !confirmed || !fills.length || !view.external_reconciliation?.available}>提交外部逐笔核对</Button>}
      {request.message && <p role="status" className="notice">{request.message}</p>}
    </form>
  </section>;
}
