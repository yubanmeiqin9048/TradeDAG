import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type PoolConfiguration, type PoolDetail, type PoolListing, type TaskProgress } from "./api";
import { Button } from "./components/ui/button";

const taskStates: Record<string, string> = { queued: "等待执行", running: "执行中", waiting: "等待当天发布", completed: "已完成", blocked: "已阻止", failed: "失败", interrupted: "中断，待核对" };
const fieldNames: Record<keyof PoolConfiguration, string> = { name: "股池名称", source: "选股来源", processing_order: "处理顺序", polling_enabled: "启用轮询", polling_start: "轮询开始", polling_end: "轮询结束", polling_interval_seconds: "轮询频率（秒）", sort: "候选排序" };
const blankConfiguration: PoolConfiguration = { name: "", source: "", processing_order: 1, polling_enabled: false, polling_start: "", polling_end: "", polling_interval_seconds: 30, sort: "source" };
const time = (value: string | null) => value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "—";

export default function Pools() {
  const [listing, setListing] = useState<PoolListing | null>(null);
  const [selected, setSelected] = useState<PoolDetail | null>(null);
  const [poolId, setPoolId] = useState<string>(() => crypto.randomUUID());
  const [draft, setDraft] = useState<PoolConfiguration>(blankConfiguration);
  const [baseline, setBaseline] = useState(JSON.stringify(blankConfiguration));
  const [fields, setFields] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState<"configuration" | "candidates">("configuration");
  const [pending, setPending] = useState<string | null>(null);
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const dirty = JSON.stringify(draft) !== baseline;

  const refresh = useCallback(async () => {
    const next = await api<PoolListing>("/api/pools");
    setListing(next);
    return next;
  }, []);

  function load(pool: PoolDetail | null) {
    const config = pool?.configuration ?? blankConfiguration;
    const id = pool?.pool_id ?? crypto.randomUUID();
    setSelected(pool); setPoolId(id); setDraft(config); setBaseline(JSON.stringify(config));
    setFields([]); setError(""); setFeedback(""); setProgress(null);
    setPending(window.localStorage.getItem(`pending-pool-${id}`));
  }
  useEffect(() => { void refresh().then(next => { if (next.pools.length) load(next.pools[0]); }).catch(reason => setError(reason.message)); }, [refresh]);
  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const followLink = (event: MouseEvent) => {
      if ((event.target as Element).closest("a[href]") && !window.confirm("股池配置有未保存修改，确定离开？")) event.preventDefault();
    };
    window.addEventListener("beforeunload", beforeUnload);
    document.addEventListener("click", followLink);
    return () => { window.removeEventListener("beforeunload", beforeUnload); document.removeEventListener("click", followLink); };
  }, [dirty]);
  useEffect(() => {
    if (!progress || !["queued", "running"].includes(progress.status)) return;
    const timer = window.setInterval(() => { void queryProgress(progress.operation_id); }, 1000);
    return () => window.clearInterval(timer);
  }, [progress]);

  function choose(pool: PoolDetail | null) {
    if (dirty && !window.confirm("股池配置有未保存修改，确定放弃并切换？")) return;
    load(pool);
  }
  function update<K extends keyof PoolConfiguration>(key: K, value: PoolConfiguration[K]) {
    setDraft(previous => ({ ...previous, [key]: value })); setFeedback("");
  }
  async function save() {
    setBusy(true); setError(""); setFields([]);
    try {
      const saved = await api<PoolDetail>(`/api/pools/${poolId}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(draft) });
      setSelected(saved); setDraft(saved.configuration); setBaseline(JSON.stringify(saved.configuration));
      setFeedback(`配置 v${saved.version} 已保存`); await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重试。");
      if (reason instanceof ApiError) {
        setFields(reason.fields.map(field => field.replace(/^body\./, "")));
        window.setTimeout(() => document.querySelector<HTMLElement>("[aria-invalid=true]")?.focus(), 0);
      }
    } finally { setBusy(false); }
  }
  async function queryProgress(operationId: string) {
    try {
      const task = await api<TaskProgress>(`/api/operations/${operationId}`);
      setProgress(task);
      const next = await refresh();
      setSelected(next.pools.find(pool => pool.pool_id === poolId) ?? null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "查询失败，请重试。"); }
  }
  async function pull() {
    const requestId = pending ?? crypto.randomUUID();
    window.localStorage.setItem(`pending-pool-${poolId}`, requestId); setPending(requestId); setBusy(true); setError("");
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "pull_candidates", target_id: poolId }) });
      setProgress(task); setTab("candidates");
      window.localStorage.removeItem(`pending-pool-${poolId}`); setPending(null);
      await queryProgress(task.operation_id);
    } catch { setError("请求结果待核实，请查询原拉取任务；保留原请求标识。"); }
    finally { setBusy(false); }
  }
  const invalid = (key: string) => fields.includes(key);
  const input = (key: "name" | "processing_order" | "polling_start" | "polling_end" | "polling_interval_seconds", type = "text") => <div className="form-field">
    <label htmlFor={`pool-${key}`}>{fieldNames[key]}</label>
    <input id={`pool-${key}`} type={type} value={Number.isNaN(draft[key]) ? "" : draft[key]} aria-invalid={invalid(key)} aria-describedby={invalid(key) ? `error-${key}` : undefined}
      onChange={event => update(key, type === "number" ? Number(event.target.value) : event.target.value)} />
    {invalid(key) && <span className="field-error" id={`error-${key}`}>请检查{fieldNames[key]}。</span>}
  </div>;
  return <div className="pools-surface">
    <header className="page-header"><div><h1>股池</h1><p>配置独立来源与处理顺序，拉取并核验当天完整候选。</p></div><Button variant="outline" onClick={() => choose(null)}>新增股池</Button></header>
    {error && <div role="alert" className="error-banner">{error}<Button variant="outline" onClick={() => void refresh().catch(reason => setError(reason.message))}>刷新股池</Button></div>}
    {!listing ? <p role="status">正在读取股池…</p> : <>
      <section className="section pool-index" aria-label="股池列表">
        {listing.pools.length ? <div className="pool-list">{listing.pools.map(pool => <button type="button" key={pool.pool_id} className={pool.pool_id === poolId ? "selected" : ""} aria-pressed={pool.pool_id === poolId} onClick={() => choose(pool)}><span className="pool-order">{pool.configuration.processing_order}</span><strong>{pool.configuration.name}</strong><span>配置 v{pool.version}</span><small>{pool.stale ? "数据过期" : pool.batch ? `${pool.batch.trading_date} · ${pool.batch.candidates.length} 只` : "尚无候选"}</small></button>)}</div> : <p className="section-description">尚无股池。填写下方配置并保存后，可以拉取当天候选。</p>}
      </section>
      <div className="section-heading pool-title"><div><h2>{selected?.configuration.name ?? "新股池"}</h2><p>{selected ? `配置 v${selected.version} · 保存于 ${time(selected.saved_at)}` : "配置保存后生效"}</p></div><span className={dirty ? "warning" : "neutral"}>{dirty ? "有未保存修改" : "配置已保存"}</span></div>
      <div className="pool-tabs" role="tablist" aria-label="股池详情"><button role="tab" aria-selected={tab === "configuration"} aria-controls="pool-config" id="config-tab" onClick={() => setTab("configuration")}>配置</button><button role="tab" aria-selected={tab === "candidates"} aria-controls="pool-candidates" id="candidates-tab" onClick={() => setTab("candidates")}>候选与任务</button></div>
      <section id="pool-config" role="tabpanel" aria-labelledby="config-tab" hidden={tab !== "configuration"}>
        <form noValidate onSubmit={event => { event.preventDefault(); void save(); }}>
          <div className="pool-form"><h3>来源与顺序</h3><div className="form-grid">{input("name")}
            <div className="form-field"><label htmlFor="pool-source">选股来源</label><select id="pool-source" value={draft.source} aria-invalid={invalid("source")} onChange={event => update("source", event.target.value)}><option value="">请选择来源</option>{listing.sources.map(source => <option key={source.key} value={source.key}>{source.name}</option>)}</select>{invalid("source") && <span className="field-error">请选择有效来源。</span>}</div>
            {input("processing_order", "number")}
            <div className="form-field"><label htmlFor="pool-sort">候选排序</label><select id="pool-sort" value={draft.sort} onChange={event => update("sort", event.target.value)}><option value="source">来源顺序</option><option value="open_rise_asc">开盘涨幅升序</option><option value="open_rise_desc">开盘涨幅降序</option></select></div>
          </div><p className="section-description">同值保留来源顺序；排序字段缺失时阻止该候选。开盘数值可预览，单位与昨收参考价语义待来源验收。</p>
          <h3>轮询安排</h3><label className="checkbox-field"><input type="checkbox" checked={draft.polling_enabled} onChange={event => update("polling_enabled", event.target.checked)} />启用轮询</label>
          <div className="form-grid">{input("polling_start", "time")}{input("polling_end", "time")}{input("polling_interval_seconds", "number")}</div>
          <p className="section-description">北京时间。本页保存轮询安排，自动调度尚未开放；人工拉取可绕过时间安排，仍校验交易日和返回日期。</p></div>
          <div className="save-bar"><Button type="submit" disabled={busy}>{busy ? "正在处理…" : "保存配置"}</Button><span role="status" className="positive">{feedback}</span></div>
        </form>
        {selected && <p className="section-description">{selected.effective_from}</p>}
        {selected && selected.versions.length > 0 && <details className="configuration-history"><summary>配置版本记录</summary>{selected.versions.map(version => <div key={version.version}><strong>v{version.version}</strong> · {time(version.saved_at)}<pre>{JSON.stringify(version.configuration, null, 2)}</pre></div>)}</details>}
      </section>
      <section id="pool-candidates" role="tabpanel" aria-labelledby="candidates-tab" hidden={tab !== "candidates"}>
        <div className="section-heading candidate-heading"><div><h3>当天完整候选</h3><p>{selected?.message ?? "先保存股池配置，再拉取当天候选。"}</p></div><Button disabled={!selected || busy} onClick={() => void pull()}>{pending ? "查询原拉取任务" : "立即拉取候选"}</Button></div>
        {dirty && <p className="warning">本次拉取使用已保存的配置 v{selected?.version ?? "—"}；当前修改尚未保存。</p>}
        {selected?.stale && <p role="status" className="pool-warning">数据过期：保留最近成功结果，仅供查看；不用于当前交易。</p>}
        <p className="section-description">最近成功：{time(selected?.last_success ?? null)} · 最近尝试：{time(selected?.last_attempt ?? null)}</p>
        {selected?.batch ? <><dl className="batch-meta"><div><dt>请求 / 返回日期</dt><dd>{selected.batch.requested_date} / {selected.batch.trading_date} · 日期校验通过</dd></div><div><dt>批次</dt><dd>{selected.batch.batch_id}</dd></div><div><dt>来源 / 获取时间</dt><dd>{selected.batch.source} · {time(selected.batch.fetched_at)}</dd></div><div><dt>批次配置</dt><dd>v{selected.batch.configuration_version}</dd></div></dl>
          <p className="section-description warning">来源数值预览：单位、参考价语义与证券市场映射待验收，相关交易保持阻止。缺失值显示为“—”。</p>
          <div className="candidate-table-wrap"><table className="candidate-table"><thead><tr><th scope="col">来源顺序</th><th scope="col">证券</th><th scope="col">开盘价</th><th scope="col">开盘涨幅</th><th scope="col">数据依据与阻止原因</th></tr></thead><tbody>{selected.batch.candidates.map(candidate => <tr key={candidate.stock_code}><td>{candidate.source_order}</td><td><strong>{candidate.stock_name}</strong><small>{candidate.stock_code}</small></td><td>{candidate.open_price.value ?? "—"}<small>{candidate.open_price.value === null ? "缺失或无效" : "语义待验收"}</small></td><td>{candidate.open_rise.value ?? "—"}<small>{candidate.open_rise.value === null ? "缺失或无效" : "语义待验收"}</small></td><td><span className="warning">{candidate.sort_block_reason ?? candidate.trade_block_reason}</span><details><summary>查看数据依据</summary><p>证券市场映射待验收 · {candidate.trading_date}</p><p>来源：{candidate.source} · {time(candidate.fetched_at)}</p><p>开盘价：{candidate.open_price.message}</p><p>开盘涨幅：{candidate.open_rise.message}</p></details></td></tr>)}</tbody></table></div>
          {selected.batch.candidates.length === 0 && <p className="empty-state">来源成功返回当天完整空股池。</p>}
        </> : <p className="empty-state">尚无成功批次。当日尚未发布会显示等待，不记为零只候选。</p>}
        <section className="section"><h3>拉取任务</h3>{progress && <div className="task-detail" aria-live="polite"><div><h3>{taskStates[progress.status]} · 配置 v{progress.configuration_version}</h3><Button variant="outline" onClick={() => void queryProgress(progress.operation_id)}>查询进度</Button></div><p>{progress.message}</p><p className="operation-id">请求标识：{progress.request_id}</p>{progress.configuration_snapshot && <details><summary>本轮配置快照</summary><pre>{JSON.stringify(progress.configuration_snapshot, null, 2)}</pre></details>}</div>}
        <div className="task-list">{selected?.tasks.map(task => <button className="task-row" key={task.operation_id} onClick={() => void queryProgress(task.operation_id)}><span>拉取候选<small>{time(task.created_at)} · 配置 v{task.configuration_version} · 请求日期 {task.requested_date ?? "—"}</small></span><span>{taskStates[task.status]}</span></button>)}</div>
        {!selected?.tasks.length && <p className="section-description">尚无拉取任务。</p>}</section>
      </section>
    </>}
  </div>;
}
