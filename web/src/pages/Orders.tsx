import { useState } from "react";

import { ApiError, api, jsonHeaders, type OrdersView } from "../api";
import { useOperation, useResource } from "../data";
import { money, number, orderStatusText, statusText, time } from "../format";
import TerminalDiagnostics from "../TerminalDiagnostics";
import { Empty, ErrorBanner, Field, Icon, Loading, Notice, PageHeader, StatusMark } from "../ui";

interface ReconcileForm {
  contractNo: string;
  tradingDate: string;
  finalStatus: "filled" | "cancelled" | "rejected";
  filledQuantity: string;
  filledAmount: string;
  filledFee: string;
  poolQuantity: string;
  source: string;
  tradeId: string;
  fillDate: string;
  fillQuantity: string;
  fillAmount: string;
  fillFee: string;
}

function formFor(order: OrdersView["orders"][number]): ReconcileForm {
  const filled = order.filled_quantity > 0;
  return {
    contractNo: order.contract_no ?? "",
    tradingDate: order.trading_date,
    finalStatus: filled ? "filled" : "cancelled",
    filledQuantity: String(order.filled_quantity),
    filledAmount: order.filled_amount_yuan === "0" ? "" : order.filled_amount_yuan,
    filledFee: order.filled_fee_yuan === "0" ? "" : order.filled_fee_yuan,
    poolQuantity: String(order.filled_quantity || order.quantity),
    source: "券商终端核对",
    tradeId: "",
    fillDate: order.trading_date,
    fillQuantity: filled ? String(order.filled_quantity) : "",
    fillAmount: order.filled_amount_yuan === "0" ? "" : order.filled_amount_yuan,
    fillFee: order.filled_fee_yuan === "0" ? "" : order.filled_fee_yuan,
  };
}

export default function Orders() {
  const orders = useResource<OrdersView>("/api/orders", { intervalMs: 10000 });
  const operation = useOperation(() => void orders.refresh());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [form, setForm] = useState<ReconcileForm | null>(null);
  const [requestId, setRequestId] = useState("");
  const [error, setError] = useState("");
  const [result, setResult] = useState("");
  const [busy, setBusy] = useState(false);

  const data = orders.data;
  const selected = data?.orders.find((item) => item.order_id === selectedId) ?? null;

  function selectOrder(order: OrdersView["orders"][number]) {
    setSelectedId(order.order_id);
    setForm(formFor(order));
    setRequestId(crypto.randomUUID());
    setError("");
    setResult("");
  }

  function update(key: keyof ReconcileForm, value: string) {
    setForm((current) => (current ? { ...current, [key]: value } : current));
  }

  async function submit() {
    if (!form || !selected) return;
    setError("");
    setResult("");
    if (!form.contractNo.trim()) {
      setError("请先填写券商准确合同号。");
      return;
    }
    if (!form.source.trim()) {
      setError("请填写独立核对依据。");
      return;
    }
    if (form.finalStatus === "filled" && (form.filledAmount.trim() === "" || form.filledFee.trim() === "")) {
      setError("成交金额与费用必须分别确认；缺失费用不能按零入账。");
      return;
    }
    setBusy(true);
    try {
      const fills =
        form.finalStatus === "filled" && form.tradeId.trim()
          ? [
              {
                trade_id: form.tradeId.trim(),
                trading_date: form.fillDate,
                quantity: Number(form.fillQuantity),
                amount_yuan: form.fillAmount,
                fee_yuan: form.fillFee,
              },
            ]
          : [];
      const audit = await api<{ message?: string }>("/api/orders/reconcile", {
        method: "POST",
        headers: jsonHeaders,
        body: JSON.stringify({
          request_id: requestId,
          order_id: selected.order_id,
          contract_no: form.contractNo.trim(),
          trading_date: form.tradingDate,
          final_status: form.finalStatus,
          filled_quantity: Number(form.filledQuantity || 0),
          filled_amount_yuan: form.filledAmount || "0",
          filled_fee_yuan: form.filledFee || "0",
          pool_id: selected.pool_id,
          pool_quantity: Number(form.poolQuantity || 0),
          source: form.source.trim(),
          fills,
        }),
      });
      setResult(audit.message ?? "核对证据已接收。");
      setRequestId(crypto.randomUUID());
      await orders.refresh();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : reason instanceof Error ? reason.message : "核对未完成。");
    } finally {
      setBusy(false);
    }
  }

  async function queryOrder() {
    if (!selected) return;
    setError("");
    setResult("");
    await operation.start(`order-${selected.order_id}`, { action: "order_query", target_id: selected.order_id });
  }

  return (
    <>
      <PageHeader
        title="委托与成交"
        meta="任务状态不代替原单状态；受理不等于成交，回显也不等于余量已确认"
        actions={
          <button className="btn" onClick={() => void orders.refresh()} type="button">
            <Icon name="refresh" size={14} />
            刷新
          </button>
        }
      />
      {orders.error ? <ErrorBanner message={orders.error} onRetry={() => void orders.refresh()} /> : null}
      {orders.loading && !data ? <Loading label="正在读取委托与成交" /> : null}
      {operation.error ? <ErrorBanner message={operation.error} /> : null}
      {operation.task ? (
        <Notice tone={operation.task.status === "failed" || operation.task.status === "blocked" ? "error" : "info"} title={`任务 ${statusText(operation.task.status)}`}>
          {operation.task.message}
        </Notice>
      ) : null}
      {error ? <ErrorBanner message={error} /> : null}
      {result ? <Notice title="核对结果">{result}</Notice> : null}

      {data ? (
        <>
          {data.pauses.length > 0 ? (
            <div className="mt-3 space-y-2">
              {data.pauses.map((pause) => (
                <Notice key={pause.scope} tone="warn" title={`暂停范围 ${pause.scope}`}>
                  {pause.message}
                </Notice>
              ))}
            </div>
          ) : null}
          <div className="mt-3">
            <TerminalDiagnostics
              mode="compact"
              onSettled={() => void orders.refresh()}
              terminal={data.terminal}
            />
          </div>

          <div className="report-grid report-grid--audit mt-3">
            <section className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>原单</h2>
                <span>{data.orders.length} 笔</span>
              </div>
              {data.orders.length === 0 ? (
                <Empty title="尚无原单">提交买入或卖出检查后，原单与其独立证据会保留在这里。</Empty>
              ) : (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>日期</th>
                      <th>股池</th>
                      <th>代码</th>
                      <th>方向</th>
                      <th className="num">数量</th>
                      <th className="num">价格</th>
                      <th>状态</th>
                      <th className="num">成交</th>
                      <th className="num">预占</th>
                      <th>合同号</th>
                      <th>说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.orders.map((order) => (
                      <tr
                        className="click-row"
                        data-selected={order.order_id === selectedId}
                        key={order.order_id}
                        onClick={() => selectOrder(order)}
                      >
                        <td className="mono text-[10px]">{order.trading_date}</td>
                        <td className="code">{order.pool_id}</td>
                        <td className="code">{order.stock_code}</td>
                        <td className="text-[10px]">{order.side === "sell" ? "卖出" : "买入"}</td>
                        <td className="num">{number(order.quantity, 0)}</td>
                        <td className="num">{money(order.price_yuan)}</td>
                        <td>
                          <StatusMark status={order.status} label={orderStatusText(order.status)} />
                        </td>
                        <td className="num">{number(order.filled_quantity, 0)}</td>
                        <td className="num">{number(order.reservation.quantity, 0)}</td>
                        <td className="code text-[10px]">{order.contract_no ?? "—"}</td>
                        <td className="max-w-[26ch] truncate text-[10px] text-muted" title={order.message}>
                          {order.message}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                核对成功不会自动解除暂停；未知状态保留预占，禁止盲目重发。
              </div>
            </section>

            <aside className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>原单核对</h2>
                <span>{selected ? selected.order_id : "未选择"}</span>
              </div>
              {selected && form ? (
                <>
                  <div className="border-b border-hair px-4 py-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-[16px] font-semibold">
                          {selected.stock_code} · {selected.side === "sell" ? "卖出" : "买入"}
                        </div>
                        <div className="mt-1 text-[10px] text-muted">
                          {selected.pool_id} · {selected.trading_date} · 配置 v{selected.configuration_version}
                        </div>
                      </div>
                      <StatusMark status={selected.status} />
                    </div>
                    <p className="mt-2 text-[10px] text-muted">{selected.message}</p>
                    <button className="btn btn--quiet mt-2 px-0" disabled={operation.busy} onClick={() => void queryOrder()} type="button">
                      <Icon name="refresh" size={13} />
                      {operation.busy ? "正在查询…" : "查询委托证据"}
                    </button>
                  </div>
                  <div className="px-4 py-3">
                    <Notice tone="warn" title="只在你已从券商终端确认后填写">
                      合同号、成交与费用必须来自实际证据；缺失费用不能按零入账。核对提交后仍需单独恢复暂停范围。
                    </Notice>
                    <div className="mt-3 grid gap-2 sm:grid-cols-2">
                      <Field label="券商合同号">
                        <input className="input mono" onChange={(event) => update("contractNo", event.target.value)} value={form.contractNo} />
                      </Field>
                      <Field label="原委托日期">
                        <input className="input mono" onChange={(event) => update("tradingDate", event.target.value)} type="date" value={form.tradingDate} />
                      </Field>
                      <Field label="最终状态">
                        <select className="input" onChange={(event) => update("finalStatus", event.target.value)} value={form.finalStatus}>
                          <option value="filled">已成交</option>
                          <option value="cancelled">已撤余量</option>
                          <option value="rejected">已拒绝</option>
                        </select>
                      </Field>
                      <Field label="累计成交数量（股）">
                        <input className="input mono" inputMode="numeric" onChange={(event) => update("filledQuantity", event.target.value)} value={form.filledQuantity} />
                      </Field>
                      <Field label="累计成交金额（元）">
                        <input className="input mono" inputMode="decimal" onChange={(event) => update("filledAmount", event.target.value)} value={form.filledAmount} />
                      </Field>
                      <Field label="累计实际费用（元）">
                        <input className="input mono" inputMode="decimal" onChange={(event) => update("filledFee", event.target.value)} value={form.filledFee} />
                      </Field>
                      <Field label="本池份额（股）">
                        <input className="input mono" inputMode="numeric" onChange={(event) => update("poolQuantity", event.target.value)} value={form.poolQuantity} />
                      </Field>
                      <Field label="独立核对依据">
                        <input className="input" onChange={(event) => update("source", event.target.value)} value={form.source} />
                      </Field>
                    </div>
                    {form.finalStatus === "filled" ? (
                      <details className="mt-2 border-t border-hair pt-2">
                        <summary className="cursor-pointer text-[10px] text-muted">逐笔成交证据（可选）</summary>
                        <div className="mt-2 grid gap-2 sm:grid-cols-2">
                          <Field label="成交编号">
                            <input className="input mono" onChange={(event) => update("tradeId", event.target.value)} value={form.tradeId} />
                          </Field>
                          <Field label="成交日期">
                            <input className="input mono" onChange={(event) => update("fillDate", event.target.value)} type="date" value={form.fillDate} />
                          </Field>
                          <Field label="成交数量（股）">
                            <input className="input mono" onChange={(event) => update("fillQuantity", event.target.value)} value={form.fillQuantity} />
                          </Field>
                          <Field label="成交金额（元）">
                            <input className="input mono" onChange={(event) => update("fillAmount", event.target.value)} value={form.fillAmount} />
                          </Field>
                          <Field label="成交费用（元）">
                            <input className="input mono" onChange={(event) => update("fillFee", event.target.value)} value={form.fillFee} />
                          </Field>
                        </div>
                      </details>
                    ) : null}
                    <div className="mt-3 flex gap-2">
                      <button className="btn btn--primary" disabled={busy} onClick={() => void submit()} type="button">
                        {busy ? "正在保存…" : "保存核对证据"}
                      </button>
                      <button className="btn" onClick={() => { setSelectedId(null); setForm(null); setError(""); setResult(""); }} type="button">
                        取消
                      </button>
                    </div>
                  </div>
                </>
              ) : (
                <Empty title="选择一笔原单进行核对">左侧点击原单；核对只保存证据，不发送新委托。</Empty>
              )}
            </aside>
          </div>

          <section className="sheet mt-3">
            <div className="sheet-heading">
              <h2>逐笔成交</h2>
              <span>{data.fills.length} 笔</span>
            </div>
            {data.fills.length === 0 ? (
              <Empty title="尚无逐笔成交">成交可能分多次发生；缺失费用不会被当作零。</Empty>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>成交日</th>
                    <th>股池</th>
                    <th>代码</th>
                    <th>方向</th>
                    <th>合同号</th>
                    <th>成交编号</th>
                    <th className="num">数量</th>
                    <th className="num">金额</th>
                    <th className="num">费用</th>
                  </tr>
                </thead>
                <tbody>
                  {data.fills.map((fill) => (
                    <tr key={`${fill.trade_id}-${fill.contract_no}`}>
                      <td className="mono text-[10px]">{fill.trading_date}</td>
                      <td className="code">{fill.pool_id}</td>
                      <td className="code">{fill.stock_code}</td>
                      <td className="text-[10px]">{fill.side === "sell" ? "卖出" : "买入"}</td>
                      <td className="code text-[10px]">{fill.contract_no}</td>
                      <td className="code text-[10px]">{fill.trade_id}</td>
                      <td className="num">{number(fill.quantity, 0)}</td>
                      <td className="num">{money(fill.amount_yuan)}</td>
                      <td className="num">{money(fill.fee_yuan)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          {data.reconciliations && data.reconciliations.length > 0 ? (
            <section className="sheet mt-3">
              <div className="sheet-heading">
                <h2>核对审计</h2>
                <span>{data.reconciliations.length} 条</span>
              </div>
              <div className="divide-y divide-hair">
                {data.reconciliations.map((audit) => (
                  <div className="px-4 py-2" key={`${audit.request_id}-${audit.created_at}`}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="code text-[10px]">{audit.request_id}</span>
                      <span className="mono text-[9px] text-muted">{time(audit.created_at)}</span>
                    </div>
                    <p className="mt-1 text-[10px] text-muted">
                      {audit.scope} · {audit.status} · {audit.message}
                    </p>
                  </div>
                ))}
              </div>
            </section>
          ) : null}
        </>
      ) : null}
    </>
  );
}
