import { useEffect, useState } from "react";
import { api, type AutomationPreview, type AutomationView } from "./api";
import { Button } from "./components/ui/button";
import { useDurableRequest } from "./durable-request";
import { changed, Freshness, useResource } from "./ui-state";

export default function Automation() {
  const resource = useResource<AutomationView>("/api/automation");
  const [preview, setPreview] = useState<AutomationPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [interval, setInterval] = useState(5);
  const [error, setError] = useState("");
  const request = useDurableRequest("automation-request");
  const data = resource.data;
  useEffect(() => { void resource.refresh(); const update = () => { void resource.refresh(); }; window.addEventListener("trading-updated", update); return () => window.removeEventListener("trading-updated", update); }, [resource.refresh]);
  async function showPreview(side: "buy" | "sell") {
    try { setPreview(await api<AutomationPreview>(`/api/automation/preview/${side}`)); setConfirmed(false); setError(""); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "无法预览，请重试。"); }
  }
  async function saveSettings(orderTracking: boolean) {
    try { await api("/api/automation/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sell_interval_seconds: interval, order_tracking: orderTracking }) }); changed(); setError(""); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "设置未保存。"); }
  }
  const name = preview?.side === "sell" ? "自动卖出" : "自动买入";
  return <section className="section" aria-label="自动运行"><h2>自动运行</h2>
    <p className="section-description">首次及每次重启均关闭。关闭停止新自动委托，不自动撤单；已有委托独立跟踪。</p>
    <Freshness lastSuccess={resource.lastSuccess} error={resource.error} />
    {!data && !resource.error && <div className="loading" aria-label="正在读取自动运行" aria-busy="true"><span /><span /><span /></div>}
    {resource.error && <Button variant="outline" onClick={() => void resource.refresh()}>重试自动运行</Button>}
    <div className="automation-list">{(["buy", "sell"] as const).map(side => <div key={side}><span>{side === "buy" ? "自动买入" : "自动卖出"}</span><strong>{data ? data[side] ? "已开启" : "已关闭" : resource.error ? "状态未知" : "读取中"}</strong><Button variant="outline" disabled={request.busy || !!request.pending || !data || !!resource.error} onClick={() => data?.[side] ? void request.send("/api/automation", { side, enabled: false }) : void showPreview(side)}>{data?.[side] ? "关闭" : "开启"}{side === "buy" ? "自动买入" : "自动卖出"}</Button></div>)}</div>
    <fieldset className="automation-settings" disabled={!data || !!resource.error || request.busy || !!request.pending}><label>卖出检查间隔（秒）<input type="number" min="1" max="86400" value={interval} onChange={event => setInterval(Number(event.target.value))} /></label><Button variant="outline" onClick={() => void saveSettings(data?.order_tracking ?? true)}>保存检查频率</Button><label><input type="checkbox" checked={data?.order_tracking ?? true} onChange={event => void saveSettings(event.target.checked)} />独立跟踪已有委托（每 5 秒）</label><p>当前保存间隔：{data?.sell_interval_seconds ?? "—"} 秒；股池停止轮询不影响持仓卖出。</p></fieldset>
    {preview && <section className="task-detail" aria-label={`${name}启用预览`}><h3>{name}启用预览</h3><p>按以下已保存配置直接检查，可能提交买卖委托。关闭不自动撤单。</p>
      {preview.pools.map(pool => <div className="automation-scope" key={pool.pool_id}><h4>{pool.configuration.name} · {pool.pool_id} · v{pool.version}</h4>{preview.side === "buy" ? <p>预算 {pool.configuration.buying?.budget_yuan ?? "未配置"} 元 · {pool.configuration.buying?.allocation === "slots" ? `${pool.configuration.buying.slots} 个槽位` : "现金均分"} · {pool.configuration.polling_start}–{pool.configuration.polling_end}，每 {pool.configuration.polling_interval_seconds} 秒轮询</p> : <p>系统归属：{pool.positions.map(position => `${position.stock_code} ${position.quantity} 股`).join("；") || "暂无持仓"}</p>}<details><summary>查看完整因子、费用与买卖配置</summary><pre>{JSON.stringify(pool.configuration, null, 2)}</pre></details></div>)}
      {!!preview.blockers.length && <div role="alert"><strong>当前不能启用</strong>{preview.blockers.map(reason => <p key={reason}>{reason}</p>)}</div>}
      {preview.pauses.map(pause => <p key={pause.scope}>{pause.scope}：{pause.message}</p>)}
      <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我已核对上述股池和配置范围</label>
      <div className="form-actions"><Button disabled={!confirmed || !!preview.blockers.length || request.busy || !!request.pending} onClick={() => void request.send("/api/automation", { side: preview.side, enabled: true, preview_token: preview.preview_token, confirmed_pool_ids: preview.pools.map(pool => pool.pool_id) })}>确认开启{name}</Button><Button variant="outline" onClick={() => setPreview(null)}>取消</Button></div>
    </section>}
    {request.pending && <div className="notice"><p>自动设置请求待核实，原范围和配置已保留。</p><Button disabled={request.busy} onClick={() => void request.send(request.pending!.path, request.pending!.payload)}>查询原自动设置请求</Button></div>}
    {(error || resource.error) && <p role="alert" className="error-banner">{error || resource.error}</p>}{request.message && <p role="status">{request.message}</p>}
  </section>;
}
