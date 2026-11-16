import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type FactorConfiguration, type PoolConfiguration, type PoolDetail, type PoolListing, type OrderView, type TaskProgress } from "./api";
import { changed, Freshness, scopeName, useResource } from "./ui-state";
import { Button } from "./components/ui/button";

const taskStates: Record<string, string> = { queued: "等待执行", running: "执行中", waiting: "等待当天发布", completed: "已完成", blocked: "已阻止", failed: "失败", interrupted: "中断，待核对" };
const fieldNames: Record<keyof PoolConfiguration, string> = { name: "股池名称", source: "选股来源", processing_order: "处理顺序", polling_enabled: "启用轮询", polling_start: "轮询开始", polling_end: "轮询结束", polling_interval_seconds: "轮询频率（秒）", sort: "候选排序", factors: "因子配置", buying: "预算配置", selling: "卖出规则" };
const blankConfiguration: PoolConfiguration = { name: "", source: "", processing_order: 1, polling_enabled: false, polling_start: "", polling_end: "", polling_interval_seconds: 30, sort: "source" };
const factorStates: Record<string, string> = { passed: "通过", rejected: "淘汰", uncomputable: "不可计算" };
const time = (value: string | null) => value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "—";

export default function Pools() {
  const resource = useResource<PoolListing>("/api/pools");
  const listing = resource.data;
  const lifecycle = useResource<OrderView>("/api/orders");
  const chaining = useRef(false);
  const [selected, setSelected] = useState<PoolDetail | null>(null);
  const [poolId, setPoolId] = useState<string>(() => crypto.randomUUID());
  const [draft, setDraft] = useState<PoolConfiguration>(blankConfiguration);
  const [baseline, setBaseline] = useState(JSON.stringify(blankConfiguration));
  const [fields, setFields] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState<"configuration" | "candidates" | "buying">("configuration");
  const [pending, setPending] = useState<string | null>(null);
  const [pendingBuy, setPendingBuy] = useState<string | null>(null);
  const [pendingScreen, setPendingScreen] = useState<string | null>(null);
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const dirty = JSON.stringify(draft) !== baseline;

  const refresh = useCallback(async () => { const [next] = await Promise.all([resource.refresh(), lifecycle.refresh()]); return next; }, [resource.refresh, lifecycle.refresh]);

  function load(pool: PoolDetail | null) {
    const config = pool?.configuration ?? blankConfiguration;
    const id = pool?.pool_id ?? crypto.randomUUID();
    setSelected(pool); setPoolId(id); setDraft(config); setBaseline(JSON.stringify(config));
    setFields([]); setError(""); setFeedback(""); setProgress(null);
    setPending(window.localStorage.getItem(`pending-pool-${id}`));
    setPendingScreen(window.localStorage.getItem(`pending-screen-${id}`));
    setPendingBuy(window.localStorage.getItem(`pending-buy-${id}`));
    const operation = window.localStorage.getItem(`last-pool-operation-${id}`);
    if (operation) void queryProgress(operation, id);
  }
  useEffect(() => { void refresh().then(next => { const available = next ?? listing; if (available?.pools.length) load(available.pools.find(pool => pool.pool_id === new URLSearchParams(window.location.search).get("pool")) ?? available.pools[0]); }).catch(reason => setError(reason.message)); }, [refresh]);
  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const followLink = (event: Event) => { if (!window.confirm("股池配置有未保存修改，确定离开？")) event.preventDefault(); };
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("trading-before-navigate", followLink);
    return () => { window.removeEventListener("beforeunload", beforeUnload); window.removeEventListener("trading-before-navigate", followLink); };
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
      setFeedback(`配置 v${saved.version} 已保存`); changed(); await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重试。");
      if (reason instanceof ApiError) {
        setFields(reason.fields.map(field => field.replace(/^body\./, "")));
        window.setTimeout(() => document.querySelector<HTMLElement>("[aria-invalid=true]")?.focus(), 0);
      }
    } finally { setBusy(false); }
  }
  async function queryProgress(operationId: string, targetId = poolId) {
    try {
      const task = await api<TaskProgress>(`/api/operations/${operationId}`);
      setProgress(task); window.localStorage.setItem(`last-pool-operation-${targetId}`, task.operation_id); changed();
      const next = await refresh();
      if (next) setSelected(next.pools.find(pool => pool.pool_id === targetId) ?? null);
      if (task.action === "pull_candidates" && task.status === "completed" && window.localStorage.getItem(`pull-screen-${targetId}`) && !chaining.current) {
        chaining.current = true;
        try {
          const requestId = window.localStorage.getItem(`pending-screen-${targetId}`) ?? crypto.randomUUID();
          window.localStorage.setItem(`pending-screen-${targetId}`, requestId); setPendingScreen(requestId);
          const screened = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "screen_candidates", target_id: targetId }) });
          window.localStorage.setItem(`last-pool-operation-${targetId}`, screened.operation_id);
          window.localStorage.removeItem(`pull-screen-${targetId}`); window.localStorage.removeItem(`pending-screen-${targetId}`); setPendingScreen(null);
          await queryProgress(screened.operation_id, targetId);
        } finally { chaining.current = false; }
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : "查询失败，请重试。"); }
  }
  async function pull(combined = false) {
    const originalOperation = window.localStorage.getItem(`last-pool-operation-${poolId}`);
    if (combined && window.localStorage.getItem(`pull-screen-${poolId}`) && originalOperation && !pending) {
      setBusy(true); try { await queryProgress(originalOperation); } finally { setBusy(false); } return;
    }
    if (combined) window.localStorage.setItem(`pull-screen-${poolId}`, "true");
    const requestId = pending ?? crypto.randomUUID();
    window.localStorage.setItem(`pending-pool-${poolId}`, requestId); setPending(requestId); setBusy(true); setError("");
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "pull_candidates", target_id: poolId }) });
      setProgress(task); window.localStorage.setItem(`last-pool-operation-${poolId}`, task.operation_id); setTab("candidates");
      window.localStorage.removeItem(`pending-pool-${poolId}`); setPending(null);
      await queryProgress(task.operation_id);
    } catch { setError("请求结果待核实，请查询原拉取任务；保留原请求标识。"); }
    finally { setBusy(false); }
  }
  async function screenCandidates() {
    const requestId = pendingScreen ?? crypto.randomUUID();
    window.localStorage.setItem(`pending-screen-${poolId}`, requestId); setPendingScreen(requestId); setBusy(true); setError("");
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "screen_candidates", target_id: poolId }) });
      window.localStorage.setItem(`last-pool-operation-${poolId}`, task.operation_id);
      window.localStorage.removeItem(`pull-screen-${poolId}`);
      window.localStorage.removeItem(`pending-screen-${poolId}`); setPendingScreen(null);
      await queryProgress(task.operation_id);
    } catch { setError("筛选请求结果待核实，请查询原筛选任务；保留原请求标识。"); }
    finally { setBusy(false); }
  }
  async function buyCheck() {
    if (!pendingBuy && !window.confirm(`确认对股池「${selected?.configuration.name ?? poolId}」（${poolId}）执行一次买入检查？使用已保存配置 v${selected?.version ?? "—"}；通过约束后可能提交买入委托。终端未验收或暂停时阻止提交。`)) return;
    const requestId = pendingBuy ?? crypto.randomUUID();
    window.localStorage.setItem(`pending-buy-${poolId}`, requestId); setPendingBuy(requestId); setBusy(true); setError("");
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "buy_check", target_id: poolId }) });
      window.localStorage.setItem(`last-pool-operation-${poolId}`, task.operation_id);
      window.localStorage.removeItem(`pending-buy-${poolId}`); setPendingBuy(null);
      await queryProgress(task.operation_id);
    } catch { setError("买入检查结果待核实，请查询原任务；保留原请求标识。"); }
    finally { setBusy(false); }
  }
  function updateFactor(factorId: string, change: Partial<FactorConfiguration>) {
    const factors = [...(draft.factors ?? [])];
    const index = factors.findIndex(factor => factor.factor_id === factorId);
    if (index < 0) factors.push({ factor_id: factorId, enabled: false, parameters: {}, ...change });
    else factors[index] = { ...factors[index], ...change };
    update("factors", factors);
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
    {(error || resource.error) && <div role="alert" className="error-banner">{error || resource.error}<Button variant="outline" onClick={() => void refresh().catch(reason => setError(reason.message))}>刷新股池</Button></div>}
    <Freshness lastSuccess={resource.lastSuccess} error={resource.error} />
    {!listing ? <p role="status">正在读取股池…</p> : <>
      <section className="section pool-index" aria-label="股池列表">
        {listing.pools.length ? <div className="pool-list">{listing.pools.map(pool => <button type="button" key={pool.pool_id} className={pool.pool_id === poolId ? "selected" : ""} aria-pressed={pool.pool_id === poolId} onClick={() => choose(pool)}><span className="pool-order">{pool.configuration.processing_order}</span><strong>{pool.configuration.name}</strong><span>配置 v{pool.version}</span><small>{pool.stale ? "数据过期" : pool.batch ? `${pool.batch.trading_date} · ${pool.batch.candidates.length} 只` : "尚无候选"}</small></button>)}</div> : <p className="section-description">尚无股池。填写下方配置并保存后，可以拉取当天候选。</p>}
      </section>
      <div className="section-heading pool-title"><div><h2>{selected?.configuration.name ?? "新股池"}</h2><p>{selected ? `配置 v${selected.version} · 保存于 ${time(selected.saved_at)}` : "配置保存后生效"}</p></div><span className={dirty ? "warning" : "neutral"}>{dirty ? "有未保存修改" : "配置已保存"}</span></div>
      {lifecycle.data?.pauses.filter(pause => pause.scope !== "account" && (!pause.scope.startsWith("sell:") || pause.scope.split(":")[1] === poolId)).map(pause => <p key={pause.scope} className="pool-warning"><a href={`/orders?${pause.scope.startsWith("stock:") ? `stock=${pause.scope.slice(6)}` : `pool=${poolId}&stock=${pause.scope.split(":")[2]}`}`}>{scopeName(pause.scope)}</a>：{pause.message}</p>)}
      <div className="pool-tabs" role="tablist" aria-label="股池详情"><button role="tab" aria-selected={tab === "configuration"} aria-controls="pool-config" id="config-tab" onClick={() => setTab("configuration")}>配置</button><button role="tab" aria-selected={tab === "buying"} aria-controls="pool-buying" id="buying-tab" onClick={() => setTab("buying")}>预算与计划</button><button role="tab" aria-selected={tab === "candidates"} aria-controls="pool-candidates" id="candidates-tab" onClick={() => setTab("candidates")}>候选与任务</button></div>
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
          <div className="pool-form factor-configuration"><h3>买入筛选因子</h3>
            <p className="section-description">全部启用项按 AND 组合，依启用配置顺序全部计算；无启用项时不额外过滤。参数无默认值。成交额以万元填写，历史指标截至昨日；调整后变化不表示实际持有收益。</p>
            {listing.factor_failures?.map(failure => <p className="warning" key={failure.file}>{failure.file}：{failure.message}</p>)}
            {selected?.configuration_errors?.length ? <p role="alert" className="warning">已保存配置存在错误：{selected.configuration_errors.join("、")}。请修正后保存，当前股池不能买入。</p> : null}
            {(draft.factors ?? []).filter(factor => !(listing.factors ?? []).some(definition => definition.factor_id === factor.factor_id)).map(factor => <div className="factor-row" key={factor.factor_id}><span className="warning">{factor.factor_id}：因子不存在或加载失败。</span><Button type="button" variant="outline" onClick={() => update("factors", draft.factors?.filter(item => item !== factor))}>移除此项</Button></div>)}
            {(listing.factors ?? []).map(definition => {
              const factor = draft.factors?.find(item => item.factor_id === definition.factor_id);
              const index = draft.factors?.findIndex(item => item.factor_id === definition.factor_id) ?? -1;
              return <fieldset className="factor-row" key={definition.factor_id}><legend>{definition.name}{definition.custom ? " · 可信本地" : ""}</legend>
                <label className="checkbox-field"><input type="checkbox" checked={factor?.enabled ?? false} onChange={event => updateFactor(definition.factor_id, { enabled: event.target.checked })} />启用{definition.name}</label>
                <div className="form-grid">{Object.entries(definition.parameters.properties ?? {}).map(([key, schema]) => {
                  const unit = definition.factor_id === "average_amount" ? "万元" : definition.factor_id === "volume_ratio" ? "倍" : "%";
                  const label = `${definition.name} · ${key === "period" ? "交易日数 N" : key === "threshold" ? `阈值（${unit}）` : key === "lower" ? `下限（${unit}）` : key === "upper" ? `上限（${unit}）` : schema.title ?? key}`;
                  const path = `factors.${index}.parameters.${key}`;
                  return <div className="form-field" key={key}><label htmlFor={`${definition.factor_id}-${key}`}>{label}</label>
                    <input id={`${definition.factor_id}-${key}`} type={schema.type === "number" || schema.type === "integer" ? "number" : "text"} step={schema.type === "integer" ? "1" : "any"} disabled={!factor?.enabled} value={String(factor?.parameters[key] ?? "")} aria-invalid={invalid(path)}
                      onChange={event => { const value = event.target.value; const parameters = { ...factor?.parameters }; if (value === "") delete parameters[key]; else parameters[key] = schema.type === "number" || schema.type === "integer" ? Number(value) : value; updateFactor(definition.factor_id, { parameters }); }} />
                    {invalid(path) && <span className="field-error">请填写有效的{label}。</span>}</div>;
                })}</div>
                {(invalid(`factors.${index}.factor_id`) || invalid(`factors.${index}.parameters`)) && <p className="field-error">请检查因子标识及参数范围。</p>}
              </fieldset>;
            })}
            <p className="section-description">自定义因子由本地数据目录 factors 中的可信 Python 代码在启动时加载，修改后重启生效。</p>
          </div>
          <div className="pool-form"><h3>预算与费用预估</h3><p className="section-description">本金预算持续使用；费用仅为预估，不能扩大本金预算。没有完整预算和费用依据时不能生成买入计划。</p><div className="form-grid">
            <div className="form-field"><label htmlFor="pool-budget">本金预算（元）</label><input id="pool-budget" aria-invalid={invalid("buying.budget_yuan")} type="number" min="0.01" step="0.01" value={draft.buying?.budget_yuan ?? ""} onChange={event => update("buying", { ...(draft.buying ?? { allocation: "equal_cash", slots: null, commission_rate: "", minimum_commission_yuan: "", transfer_rate: "", fee_basis: "", buy_slippage_pct: "0" }), budget_yuan: event.target.value })} /></div>
            <div className="form-field"><label htmlFor="pool-allocation">预算分配</label><select id="pool-allocation" aria-invalid={invalid("buying.allocation")} value={draft.buying?.allocation ?? "equal_cash"} onChange={event => update("buying", { ...(draft.buying ?? {}), allocation: event.target.value as "equal_cash" | "slots" })}><option value="equal_cash">现金均分</option><option value="slots">槽位分配</option></select></div>
            <div className="form-field"><label htmlFor="pool-slots">槽位数</label><input id="pool-slots" aria-invalid={invalid("buying.slots")} type="number" min="1" step="1" value={draft.buying?.slots ?? ""} disabled={draft.buying?.allocation !== "slots"} onChange={event => update("buying", { ...(draft.buying ?? {}), slots: event.target.value ? Number(event.target.value) : null })} /></div>
            <div className="form-field"><label htmlFor="pool-commission">佣金费率</label><input id="pool-commission" aria-invalid={invalid("buying.commission_rate")} type="number" min="0" step="0.000001" value={draft.buying?.commission_rate ?? ""} onChange={event => update("buying", { ...(draft.buying ?? {}), commission_rate: event.target.value })} /></div>
            <div className="form-field"><label htmlFor="pool-minimum-commission">最低佣金（元）</label><input id="pool-minimum-commission" aria-invalid={invalid("buying.minimum_commission_yuan")} type="number" min="0" step="0.01" value={draft.buying?.minimum_commission_yuan ?? ""} onChange={event => update("buying", { ...(draft.buying ?? {}), minimum_commission_yuan: event.target.value })} /></div>
            <div className="form-field"><label htmlFor="pool-transfer">过户费率</label><input id="pool-transfer" aria-invalid={invalid("buying.transfer_rate")} type="number" min="0" step="0.000001" value={draft.buying?.transfer_rate ?? ""} onChange={event => update("buying", { ...(draft.buying ?? {}), transfer_rate: event.target.value })} /></div>
            <div className="form-field"><label htmlFor="pool-slip">买入滑点（%）</label><input id="pool-slip" aria-invalid={invalid("buying.buy_slippage_pct")} type="number" min="0" step="0.01" value={draft.buying?.buy_slippage_pct ?? "0"} onChange={event => update("buying", { ...(draft.buying ?? {}), buy_slippage_pct: event.target.value })} /></div>
            <div className="form-field form-field-wide"><label htmlFor="pool-fee-basis">费用预估依据</label><input id="pool-fee-basis" aria-invalid={invalid("buying.fee_basis")} value={draft.buying?.fee_basis ?? ""} onChange={event => update("buying", { ...(draft.buying ?? {}), fee_basis: event.target.value })} /></div>
          </div>{fields.some(field => field.startsWith("buying")) && <p role="alert" className="field-error">请检查预算和费用配置中标出的字段；费率须显式填写。</p>}</div>
          <div className="pool-form"><h3>卖出规则</h3><p className="section-description">各项可选，任一满足只触发一次；未配置条件不会自动卖出。按该股池实际买入均价判断止盈止损，不含手续费。</p><div className="form-grid">
            {([['take_profit_pct', '止盈（%）'], ['stop_loss_pct', '止损（%）'], ['max_holding_days', '最长持有交易日数'], ['sell_slippage_pct', '卖出滑点（%）'], ['auction_discount_pct', '集合竞价昨收下浮（%）']] as const).map(([key, label]) => <div className="form-field" key={key}><label htmlFor={`sell-${key}`}>{label}</label><input id={`sell-${key}`} type="number" min="0" step={key === 'max_holding_days' ? '1' : '0.01'} aria-invalid={invalid(`selling.${key}`)} value={draft.selling?.[key] ?? (key === 'sell_slippage_pct' ? '0' : '')} onChange={event => update('selling', { ...(draft.selling ?? {}), [key]: event.target.value ? key === 'max_holding_days' ? Number(event.target.value) : event.target.value : null })} /></div>)}
            <div className="form-field"><label htmlFor="sell-timed-days">定时卖出：第 N 个交易日</label><input id="sell-timed-days" type="number" min="0" step="1" aria-invalid={invalid('selling.timed.trading_days')} value={draft.selling?.timed?.trading_days ?? ''} onChange={event => update('selling', { ...(draft.selling ?? {}), timed: event.target.value ? { trading_days: Number(event.target.value), submit_time: draft.selling?.timed?.submit_time ?? '' } : null })} /></div>
            <div className="form-field"><label htmlFor="sell-timed-time">定时卖出提交时刻（北京）</label><input id="sell-timed-time" type="time" aria-invalid={invalid('selling.timed.submit_time')} value={draft.selling?.timed?.submit_time ?? ''} onChange={event => update('selling', { ...(draft.selling ?? {}), timed: { trading_days: draft.selling?.timed?.trading_days ?? 0, submit_time: event.target.value } })} /></div>
          </div><p className="section-description">成交日为第 0 日。定时可填 09:20（开盘竞价）、09:30（连续开始）、14:58（收盘竞价）或 09:15–15:00 之前的自定义时刻；到期后遇不可卖会等待，并按恢复时的阶段定价。集合竞价下浮未配置时等待。提交时刻不保证成交价。</p>{fields.some(field => field.startsWith('selling')) && <p role="alert" className="field-error">请检查卖出规则中标出的字段。</p>}</div>
          {fields.length > 0 && <div className="field-error" role="alert"><p>请修正以下字段；本次输入已保留：</p><ul>{fields.map(field => <li key={field}><button type="button" className="field-link" onClick={() => document.querySelector<HTMLElement>(`[aria-invalid=true]`)?.focus()}>{({ "buying.budget_yuan": "本金预算", "buying.allocation": "预算分配", "buying.slots": "槽位数", "buying.commission_rate": "佣金费率", "buying.minimum_commission_yuan": "最低佣金", "buying.transfer_rate": "过户费率", "buying.buy_slippage_pct": "买入滑点", "buying.fee_basis": "费用预估依据" } as Record<string, string>)[field] ?? fieldNames[field as keyof PoolConfiguration] ?? `因子或卖出规则：${field}`}</button></li>)}</ul></div>}
          <div className="save-bar"><Button type="submit" disabled={busy}>{busy ? "正在处理…" : "保存配置"}</Button><span role="status" className="positive">{feedback}</span></div>
        </form>
        {selected && <p className="section-description">{selected.effective_from}</p>}
        {selected && selected.versions.length > 0 && <details className="configuration-history"><summary>配置版本记录</summary>{selected.versions.map(version => <div key={version.version}><strong>v{version.version}</strong> · {time(version.saved_at)}<pre>{JSON.stringify(version.configuration, null, 2)}</pre></div>)}</details>}
      </section>
      <section id="pool-buying" role="tabpanel" aria-labelledby="buying-tab" hidden={tab !== "buying"} className="section"><div className="section-heading"><h3>预算占用与买入计划</h3><Button disabled={!selected || busy} onClick={() => void buyCheck()}>{pendingBuy ? "查询原买入检查" : "立即买入检查"}</Button></div>{progress?.action === "buy_check" && <div className="task-detail" aria-live="polite"><strong>{taskStates[progress.status]} · 配置 v{progress.configuration_version}</strong><p>{progress.message}</p><p className="operation-id">请求标识：{progress.request_id}</p><Button variant="outline" onClick={() => void queryProgress(progress.operation_id)}>查询买入进度</Button></div>}{selected?.budget ? <dl className="batch-meta"><div><dt>配置本金预算</dt><dd>{selected.budget.configured_yuan ?? "—"} 元</dd></div><div><dt>持仓本金占用</dt><dd>{selected.budget.position_principal_yuan} 元</dd></div><div><dt>委托本金预占</dt><dd>{selected.budget.reserved_principal_yuan} 元</dd></div><div><dt>费用预占</dt><dd>{selected.budget.reserved_fee_yuan} 元</dd></div><div><dt>剩余本金额度</dt><dd>{selected.budget.remaining_yuan} 元</dd></div><div><dt>账户可用现金</dt><dd>{selected.account?.available_cash_yuan ?? "—"} 元</dd></div></dl> : <p>尚未保存完整预算配置。</p>}{selected?.account?.message && <p className="warning">{selected.account.message}</p>}{selected?.buy_plan && <><p className="section-description">{selected.buy_plan.message}</p><p className="section-description">{selected.buy_plan.trading_date} · 配置 v{selected.buy_plan.configuration_version} · 批次 {selected.buy_plan.batch_id} · 操作 {selected.buy_plan.operation_id}</p><div className="candidate-table-wrap"><table className="candidate-table"><thead><tr><th>证券</th><th>状态</th><th>分配金额</th><th>价格 / 数量</th><th>本金 / 费用</th><th>原因</th></tr></thead><tbody>{selected.buy_plan.items.map(item => <tr key={item.stock_code}><td>{item.stock_code}</td><td>{item.status === "reserved" ? "已预占" : "已跳过"}</td><td>{item.allocation_yuan ?? "—"}</td><td>{item.price_yuan ?? "—"} / {item.quantity ?? "—"}</td><td>{item.principal_yuan ?? "—"} / {item.fee_yuan ?? "—"}</td><td>{item.reason || "—"}</td></tr>)}</tbody></table></div></>}</section>
      <section id="pool-candidates" role="tabpanel" aria-labelledby="candidates-tab" hidden={tab !== "candidates"}>
        <div className="section-heading candidate-heading"><div><h3>当天完整候选</h3><p>{selected?.message ?? "先保存股池配置，再拉取当天候选。"}</p></div><div className="pool-actions"><Button variant="outline" disabled={!selected || busy} onClick={() => void screenCandidates()}>{pendingScreen ? "查询原筛选任务" : "立即筛选候选"}</Button><Button disabled={!selected || busy} onClick={() => void pull(true)}>{pending || window.localStorage.getItem(`pull-screen-${poolId}`) ? "查询原拉取并筛选" : "立即拉取并筛选"}</Button><Button variant="outline" disabled={!selected || busy} onClick={() => void pull()}>{pending ? "查询原拉取任务" : "立即拉取候选"}</Button></div></div>
        {dirty && <p className="warning">本次拉取使用已保存的配置 v{selected?.version ?? "—"}；当前修改尚未保存。</p>}
        {selected?.stale && <p role="status" className="pool-warning">数据过期：保留最近成功结果，仅供查看；不用于当前交易。</p>}
        <p className="section-description">最近成功：{time(selected?.last_success ?? null)} · 最近尝试：{time(selected?.last_attempt ?? null)}</p>
        {selected?.batch ? <><dl className="batch-meta"><div><dt>请求 / 返回日期</dt><dd>{selected.batch.requested_date} / {selected.batch.trading_date} · 日期校验通过</dd></div><div><dt>批次</dt><dd>{selected.batch.batch_id}</dd></div><div><dt>来源 / 获取时间</dt><dd>{selected.batch.source} · {time(selected.batch.fetched_at)}</dd></div><div><dt>批次配置</dt><dd>v{selected.batch.configuration_version}</dd></div></dl>
          <p className="section-description warning">来源数值预览：单位、参考价语义与证券市场映射待验收，相关交易保持阻止。缺失值显示为“—”。</p>
          <div className="candidate-table-wrap"><table className="candidate-table"><thead><tr><th scope="col">来源顺序</th><th scope="col">证券</th><th scope="col">开盘价</th><th scope="col">开盘涨幅</th><th scope="col">数据依据与阻止原因</th></tr></thead><tbody>{selected.batch.candidates.map(candidate => <tr key={candidate.stock_code}><td>{candidate.source_order}</td><td><strong>{candidate.stock_name}</strong><small>{candidate.stock_code}</small></td><td>{candidate.open_price.value ?? "—"}<small>{candidate.open_price.value === null ? "缺失或无效" : "语义待验收"}</small></td><td>{candidate.open_rise.value ?? "—"}<small>{candidate.open_rise.value === null ? "缺失或无效" : "语义待验收"}</small></td><td><span className="warning">{candidate.sort_block_reason ?? candidate.trade_block_reason}</span><details><summary>查看数据依据</summary><p>证券市场映射待验收 · {candidate.trading_date}</p><p>来源：{candidate.source} · {time(candidate.fetched_at)}</p><p>开盘价：{candidate.open_price.message}</p><p>开盘涨幅：{candidate.open_rise.message}</p></details></td></tr>)}</tbody></table></div>
          {selected.batch.candidates.length === 0 && <p className="empty-state">来源成功返回当天完整空股池。</p>}
        </> : <p className="empty-state">尚无成功批次。当日尚未发布会显示等待，不记为零只候选。</p>}
        {selected?.screening && <section className="section screening-results"><h3>筛选结果与解释</h3>
          <p className="section-description">{selected.screening.trading_date} · 配置 v{selected.screening.configuration_version} · {time(selected.screening.created_at)} · 批次 {selected.screening.batch_id}</p>
          {(selected.screening.configuration_version !== selected.version || selected.screening.batch_id !== selected.batch?.batch_id || selected.stale) && <p className="warning">筛选结果与当前配置或候选状态不同，仅供核对；请重新筛选。</p>}
          {selected.screening.results.map(result => <details key={result.stock_code} className="factor-explanation"><summary>{result.stock_code} · {factorStates[result.status] ?? result.status}</summary>
            {!result.factors.length && <p>无启用因子，不额外过滤；交易约束仍需校验。</p>}
            {result.factors.map(factor => <div className="factor-result" key={factor.factor_id}><h4>{factor.name} · {factorStates[factor.status] ?? factor.status}</h4>
              <dl className="batch-meta"><div><dt>指标值</dt><dd>{factor.value === null ? "—" : factor.factor_id === "average_amount" ? `${Number(factor.value) / 10000} 万元` : factor.value}</dd></div><div><dt>比较条件</dt><dd>{factor.condition}</dd></div><div><dt>原因</dt><dd>{factor.reason}</dd></div><div><dt>参数</dt><dd>{JSON.stringify(factor.parameters)}</dd></div><div><dt>输入日期</dt><dd>{factor.input_dates.join("、") || "—"}</dd></div><div><dt>来源 / 获取时间</dt><dd>{factor.sources.join("、") || "—"} · {factor.fetched_at.map(time).join("、") || "—"}</dd></div></dl>
            </div>)}
          </details>)}
          {!selected.screening.results.length && <p>当天完整空股池，无候选需要筛选。</p>}
        </section>}
        <section className="section"><h3>股池任务</h3>{progress && <div className="task-detail" aria-live="polite"><div><h3>{taskStates[progress.status]} · 配置 v{progress.configuration_version}</h3><Button variant="outline" onClick={() => void queryProgress(progress.operation_id)}>查询进度</Button></div><p>{progress.message}</p><p className="operation-id">请求标识：{progress.request_id}</p>{progress.configuration_snapshot && <details><summary>本轮配置快照</summary><pre>{JSON.stringify(progress.configuration_snapshot, null, 2)}</pre></details>}</div>}
        <div className="task-list">{selected?.tasks.map(task => <button className="task-row" key={task.operation_id} onClick={() => void queryProgress(task.operation_id)}><span>{task.action === "buy_check" ? "买入检查" : task.action === "screen_candidates" ? "筛选候选" : "拉取候选"}<small>{time(task.created_at)} · 配置 v{task.configuration_version} · 请求日期 {task.requested_date ?? "—"}</small></span><span>{taskStates[task.status]}</span></button>)}</div>
        {!selected?.tasks.length && <p className="section-description">尚无拉取任务。</p>}</section>
      </section>
    </>}
  </div>;
}
