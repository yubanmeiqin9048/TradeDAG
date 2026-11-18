import { useEffect, useState } from "react";
import { api, type AutomationPreview, type AutomationScope, type AutomationView } from "./api";
import { Button } from "./components/ui/button";
import { useDurableRequest } from "./durable-request";
import { Freshness, useResource } from "./ui-state";

export default function Automation() {
  const resource = useResource<AutomationView>("/api/automation");
  const [preview, setPreview] = useState<AutomationPreview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [error, setError] = useState("");
  const request = useDurableRequest("automation-request");
  const data = resource.data;
  useEffect(() => { void resource.refresh(); const update = () => { void resource.refresh(); }; window.addEventListener("trading-updated", update); return () => window.removeEventListener("trading-updated", update); }, [resource.refresh]);
  async function showPreview(side: "buy" | "sell", scope?: AutomationScope) {
    const params = new URLSearchParams();
    if (scope) params.set("pool_id", scope.pool_id);
    if (scope?.combination_id) params.set("combination_id", scope.combination_id);
    setPreview(null); setConfirmed(false); setError(""); setPreviewing(true);
    try { setPreview(await api<AutomationPreview>(`/api/automation/preview/${side}${scope ? `?${params}` : ""}`)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "无法预览，请重试。"); }
    finally { setPreviewing(false); }
  }
  const name = preview?.side === "sell" ? "自动卖出" : "自动买入";
  const busy = previewing || request.busy || !!request.pending || !!resource.error;
  const scopeFields = (scope: { pool_id?: string | null; combination_id?: string | null }) =>
    scope.pool_id ? { pool_id: scope.pool_id, combination_id: scope.combination_id ?? null } : {};
  return <section className="section" aria-label="自动运行"><h2>自动运行</h2>
    <p className="section-description">首次及每次重启均关闭。关闭停止新自动委托，不自动撤单；已有委托独立跟踪。</p>
    <Freshness lastSuccess={resource.lastSuccess} error={resource.error} />
    {!data && !resource.error && <div className="loading" aria-label="正在读取自动运行" aria-busy="true"><span /><span /><span /></div>}
    {resource.error && <Button variant="outline" onClick={() => void resource.refresh()}>重试自动运行</Button>}
    {data?.scopes ? <div className="automation-targets">{(["buy", "sell"] as const).map(side => {
      const title = side === "buy" ? "自动买入" : "自动卖出";
      const scopes = data.scopes?.filter(scope => scope.side === side) ?? [];
      return <div key={side}>
        <h3>{title}</h3>
        {scopes.length === 0 && <p className="section-description">{side === "buy" ? "暂无买入组合" : "暂无股池"}</p>}
        <ul className="automation-target-list">{scopes.map(scope => {
          const label = scope.source ? `${scope.pool_name} · ${scope.source} · ${scope.selection_plan}` : scope.pool_name;
          const action = `${scope.enabled ? "关闭" : "开启"}${title}`;
          return <li key={JSON.stringify([scope.pool_id, scope.combination_id])}>
            <div><strong>{scope.pool_name}</strong>{scope.source && <small>{scope.source} · {scope.selection_plan}</small>}</div>
            <span>{scope.enabled ? "已授权" : scope.polling_enabled === false ? "轮询已停用" : side === "buy" ? "仅轮询" : "未授权"}</span>
            <Button variant="outline" aria-label={`${action}：${label}`} disabled={busy || scope.polling_enabled === false && !scope.enabled} onClick={() => {
              if (scope.enabled) { setPreview(null); void request.send("/api/automation", { side, enabled: false, ...scopeFields(scope) }); }
              else void showPreview(side, scope);
            }}>{action}</Button>
          </li>;
        })}</ul>
      </div>;
    })}</div> : <div className="automation-list">{(["buy", "sell"] as const).map(side => <div key={side}><span>{side === "buy" ? "自动买入" : "自动卖出"}</span><strong>{data ? data[side] ? "已开启" : "已关闭" : resource.error ? "状态未知" : "读取中"}</strong><Button variant="outline" disabled={busy || !data} onClick={() => data?.[side] ? void request.send("/api/automation", { side, enabled: false }) : void showPreview(side)}>{data?.[side] ? "关闭" : "开启"}{side === "buy" ? "自动买入" : "自动卖出"}</Button></div>)}</div>}
    {previewing && <p role="status">正在读取授权范围…</p>}
    {preview && <section className="task-detail" aria-label={`${name}启用预览`}><h3>{name}启用预览</h3><p>按以下已保存配置检查，符合条件时可能提交委托。关闭不自动撤单。</p>
      {preview.pools.map(pool => <div className="automation-scope" key={pool.pool_id}><h4>{pool.configuration.name} · {pool.pool_id} · v{pool.version}</h4>{preview.side === "buy" ? <p>预算 {pool.configuration.buying?.budget_yuan ?? "未配置"} 元 · {pool.configuration.buying?.allocation === "slots" ? `${pool.configuration.buying.slots} 个槽位` : "现金均分"} · {pool.configuration.polling_start}–{pool.configuration.polling_end}，每 {pool.configuration.polling_interval_seconds} 秒轮询</p> : <p>系统归属：{pool.positions.map(position => `${position.stock_code} ${position.quantity} 股`).join("；") || "暂无持仓"}</p>}<details><summary>查看完整因子、费用与买卖配置</summary><pre>{JSON.stringify(pool.configuration, null, 2)}</pre></details></div>)}
      {!!preview.blockers.length && <div role="alert"><strong>当前不能启用</strong>{preview.blockers.map(reason => <p key={reason}>{reason}</p>)}</div>}
      {preview.pauses.map(pause => <p key={pause.scope}>{pause.scope}：{pause.message}</p>)}
      <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />我已核对上述股池和配置范围</label>
      {preview.side === "buy" && preview.combination_id && <p>组合 {preview.combination_id} · {preview.pools[0]?.configuration.source} · {preview.pools[0]?.configuration.selection_plan}。预算、槽位和持仓按股池共享。</p>}
      {preview.side === "buy" && preview.pools[0]?.selection && <details><summary>查看选股规则 · v{preview.pools[0].selection.version}</summary><ul>{preview.pools[0].selection.rules.map(rule => <li key={rule}>{rule}</li>)}</ul></details>}
      <div className="form-actions"><Button disabled={!confirmed || !!preview.blockers.length || busy} onClick={async () => {
        const result = await request.send("/api/automation", { side: preview.side, enabled: true, preview_token: preview.preview_token, confirmed_pool_ids: preview.pools.map(pool => pool.pool_id), ...scopeFields(preview) });
        if (result) setPreview(null);
      }}>确认开启{name}</Button><Button variant="outline" onClick={() => setPreview(null)}>取消</Button></div>
    </section>}
    {request.pending && <div className="notice"><p>自动设置请求待核实，原范围和配置已保留。</p><Button disabled={request.busy} onClick={() => void request.send(request.pending!.path, request.pending!.payload)}>查询原自动设置请求</Button></div>}
    {(error || resource.error) && <p role="alert" className="error-banner">{error || resource.error}</p>}{request.message && <p role="status">{request.message}</p>}
  </section>;
}
