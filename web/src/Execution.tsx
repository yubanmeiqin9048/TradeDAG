import { useEffect, useState } from "react";
import { request } from "./api";
import type { Order, OrderEvidence_Input, Plan } from "./contract.generated";
import { Fields } from "./fields";
import { label } from "./labels";
import { Action, Facts, Jump, List, Resource, Rows, useNav } from "./shared";
export function PlanDetail({ plan, changed }: { plan: Plan; changed: () => void }) {
  const { go } = useNav(),
    [now, tick] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.ceil((Date.parse(plan.deadline) - now) / 1000);
  return (
    <section>
      <h2>固定计划 {plan.plan_id}</h2>
      <Facts value={plan} />
      <p>{seconds > 0 ? `剩余有效期 ${seconds} 秒` : "已到期"} · 服务端重验授权、时段与资源，不改价或缩量。</p>
      <Jump to={{ area: "units", unit_id: plan.position.unit_id }}>查看交易单元</Jump>
      <Jump to={{ area: "execution", batch_id: plan.batch_id }}>追溯交易批次</Jump>
      <Action
        disabled={plan.status !== "pending" || seconds <= 0}
        identity={plan.plan_id}
        warn={`确认计划 ${plan.plan_id}：${plan.position.unit_id} ${plan.position.security.market} ${plan.position.security.code} ${label(plan.side)} ${plan.shares} 股，限价 ${plan.limit_price} 元/股。可能真实发单。`}
        run={async (k) => {
          const o = await request("confirm_plan", { plan_id: plan.plan_id }, undefined, {}, k);
          changed();
          go({ area: "execution", order_id: o.order_id, plan_id: o.plan_id });
        }}
      >
        确认此张计划
      </Action>
    </section>
  );
}
export function OrderDetail({ initial, changed }: { initial: Order; changed: () => void }) {
  const [order, set] = useState(initial),
    [version, refresh] = useState(0),
    ids = { order_id: order.order_id };
  const fresh = (): OrderEvidence_Input => ({
    ...ids,
    evidence_id: crypto.randomUUID(),
    external_order_id: order.external_order_id,
    observed_at: "",
    trading_date: "",
    source_reference: "",
    fact: "unknown",
    cumulative_shares: null,
    cancelled_shares: null,
    fills: [],
  });
  const [evidence, edit] = useState(fresh);
  function update(o: Order) {
    set(o);
    refresh((v) => v + 1);
    changed();
  }
  return (
    <section>
      <h2>原单 {order.order_id}</h2>
      <Facts value={order} />
      <Jump to={{ area: "execution", plan_id: order.plan_id }}>查看固定计划</Jump>
      <Action run={async (k) => update(await request("query_order", ids, undefined, {}, k))}>查询原单</Action>
      <Action
        warn={`请求撤单 ${order.order_id}？请求不代表撤余已确认，不能据此释放预占。`}
        run={async (k) => update(await request("cancel_order", ids, undefined, {}, k))}
      >
        请求撤单
      </Action>
      <List title="原单预占" op="list_reservations" query={ids} version={version}>
        {(rows) => <Rows items={rows} />}
      </List>
      <List title="逐笔成交" op="order_fills" ids={ids} version={version}>
        {(rows) => <Rows items={rows} />}
      </List>
      <List title="历史核对依据" op="order_evidence" ids={ids} version={version}>
        {(rows) => <Rows items={rows} />}
      </List>
      <h3>提交可核验依据</h3>
      <p>仅填写已有券商记录，逐笔成交填券商编号原文（含前导零），不填本地成交身份。未知的累计股数和金额留空。证据不足不会解除占用。</p>
      <Fields model="OrderEvidence-Input" value={evidence} change={edit} omit={["order_id", "evidence_id"]} />
      <Action
        disabled={!evidence.source_reference.trim() || !evidence.observed_at || !evidence.trading_date}
        identity={JSON.stringify(evidence)}
        warn={`将所列证据提交给原单 ${order.order_id} 进行核对？`}
        run={async (k) => {
          update(await request("reconcile_order", ids, evidence, {}, k));
          edit(fresh());
        }}
      >
        提交原单证据
      </Action>
    </section>
  );
}
export function Execution() {
  const { route, go } = useNav();
  const [filter, setFilter] = useState(route.unit_id ?? ""),
    [status, setStatus] = useState(""),
    [rec, setRec] = useState(""),
    [version, refresh] = useState(0),
    changed = () => refresh((v) => v + 1);
  const { run_id = "", batch_id = "", plan_id = "", order_id = "", unit_id = "" } = route;
  return (
    <>
      <h1>计划与原单</h1>
      <label>
        按交易单元筛选
        <input value={filter} onChange={(e) => setFilter(e.target.value)} />
      </label>
      <button onClick={() => go({ area: "execution", unit_id: filter })}>应用单元筛选</button>
      <Jump to={{ area: "execution" }}>清除身份筛选</Jump>
      {order_id && (
        <Resource op="get_order" ids={{ order_id }}>
          {(o) => <OrderDetail key={order_id} initial={o} changed={changed} />}
        </Resource>
      )}
      {plan_id && (
        <Resource op="get_plan" ids={{ plan_id }} version={version}>
          {(p) => <PlanDetail plan={p} changed={changed} />}
        </Resource>
      )}
      {batch_id && (
        <Resource op="get_batch" ids={{ batch_id }}>
          {(b) => (
            <section>
              <h2>批次与意图</h2>
              <Facts value={b} />
              <Jump to={{ area: "workflows", workflow_id: b.workflow_id, run_id: b.run_id }}>
                追溯轮次与节点结果
              </Jump>
            </section>
          )}
        </Resource>
      )}
      <List title="交易批次" op="list_batches" query={{ run_id }}>
        {(rows) =>
          rows.map((b) => (
            <Jump key={b.batch_id} to={{ area: "execution", batch_id: b.batch_id, run_id: b.run_id }}>
              {b.batch_id} · 轮次 {b.run_id}
            </Jump>
          ))
        }
      </List>
      <label>
        计划状态
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          {["", "pending", "authorized", "invalid", "submitted"].map((v) => (
            <option key={v} value={v}>
              {label(v) || "全部"}
            </option>
          ))}
        </select>
      </label>
      <List title="固定计划清单" op="list_plans" query={{ unit_id, batch_id, status }} version={version}>
        {(rows) =>
          rows.map((p) => (
            <Jump key={p.plan_id} to={{ area: "execution", plan_id: p.plan_id, batch_id: p.batch_id }}>
              {p.plan_id} · {p.position.security.code} · {label(p.status)}
            </Jump>
          ))
        }
      </List>
      <label>
        原单核对状态
        <select value={rec} onChange={(e) => setRec(e.target.value)}>
          {["", "tracking", "needs_evidence", "reconciled"].map((v) => (
            <option key={v} value={v}>
              {label(v) || "全部"}
            </option>
          ))}
        </select>
      </label>
      <List title="原单清单" op="list_orders" query={{ unit_id, plan_id, reconciliation: rec }} version={version}>
        {(rows) =>
          rows.map((o) => (
            <Jump key={o.order_id} to={{ area: "execution", order_id: o.order_id, plan_id: o.plan_id }}>
              {o.order_id} · {label(o.reconciliation)}
            </Jump>
          ))
        }
      </List>
    </>
  );
}
