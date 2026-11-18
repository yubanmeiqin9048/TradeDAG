import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type CombinationConfiguration, type FactorConfiguration, type PoolConfiguration, type PoolDetail, type PoolListing, type OrderView, type TaskProgress } from "./api";
import { changed, Freshness, scopeName, useResource } from "./ui-state";
import { Button } from "./components/ui/button";
import { CircleCheck, Database, RefreshCw } from "lucide-react";
import { PlanDirectory, RuleSummary, SelectionAudit, StockWorkspace } from "./PoolWorkspace";

const taskStates: Record<string, string> = { queued: "等待执行", running: "执行中", waiting: "等待当天发布", completed: "已完成", blocked: "已阻止", failed: "失败", interrupted: "中断，待核对" };
const fieldNames: Record<keyof PoolConfiguration, string> = { name: "方案名称", source: "外部策略", processing_order: "处理顺序", polling_enabled: "启用轮询", polling_start: "轮询开始", polling_end: "轮询结束", polling_interval_seconds: "轮询频率（秒）", sort: "候选排序", factors: "因子配置", buying: "预算配置", selling: "卖出规则", selection_plan: "选股方案", combinations: "轮询组合" };
const blankConfiguration: PoolConfiguration = { name: "", source: "", processing_order: 1, polling_enabled: false, polling_start: "", polling_end: "", polling_interval_seconds: 30, sort: "source" };
const time = (value: string | null) => value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "—";
const viewKey = (poolId: string, combo: string | null) => combo === null ? poolId : `${poolId}/${combo}`;
const comboPath = (poolId: string, combo: string, operation?: string) => `/api/pools/${encodeURIComponent(poolId)}/combinations/${encodeURIComponent(combo)}${operation ? `?operation_id=${encodeURIComponent(operation)}` : ""}`;
const legacySortNames: Record<string, string> = { source: "来源顺序", open_rise_asc: "开盘涨幅升序", open_rise_desc: "开盘涨幅降序" };

export default function Pools({ automationBuy }: { automationBuy?: boolean }) {
  const resource = useResource<PoolListing>("/api/pools");
  const listing = resource.data;
  const lifecycle = useResource<OrderView>("/api/orders");
  const activePool = useRef<string | null>(null);
  const [selected, setSelected] = useState<PoolDetail | null>(null);
  const [poolId, setPoolId] = useState<string>(() => crypto.randomUUID());
  const [combinationId, setCombinationId] = useState<string | null>(null);
  const [historyId, setHistoryId] = useState<string>();
  const [draft, setDraft] = useState<PoolConfiguration>(blankConfiguration);
  const [baseline, setBaseline] = useState(JSON.stringify(blankConfiguration));
  const [revision, setRevision] = useState(0);
  const [fields, setFields] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [tab, setTab] = useState<"configuration" | "candidates" | "buying">("candidates");
  const [directoryOpen, setDirectoryOpen] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const [pendingBuy, setPendingBuy] = useState<string | null>(null);
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const dirty = JSON.stringify(draft) !== baseline;
  const targetKey = viewKey(poolId, combinationId);
  const noOperationTarget = !selected || selected.archived || (draft.combinations != null && combinationId === null);
  const buyAuthority = combinationId ? selected?.automatic_buy_enabled : automationBuy;
  const legacyMapping = selected?.legacy_mapping;
  const legacy = legacyMapping?.configuration;
  const needsCombination = legacy && (!draft.combinations?.length || draft.combinations.some(combo => !combo.source || !combo.selection_plan || !combo.polling_start || !combo.polling_end || combo.polling_interval_seconds < 1));

  const refresh = useCallback(async () => { const [next] = await Promise.all([resource.refresh(), lifecycle.refresh()]); return next; }, [resource.refresh, lifecycle.refresh]);

  function load(pool: PoolDetail | null, choice?: string) {
    const config = pool?.configuration ?? blankConfiguration;
    const id = pool?.pool_id ?? crypto.randomUUID();
    const combo = choice ?? config.combinations?.[0]?.combination_id ?? null;
    const key = viewKey(id, combo);
    activePool.current = key;
    setSelected(combo === null ? pool : null); setPoolId(id); setCombinationId(combo); setHistoryId(undefined);
    setDraft(config); setBaseline(JSON.stringify(config)); setRevision(pool?.version ?? 0);
    setFields([]); setError(""); setFeedback(""); setProgress(null);
    setTab(pool && !pool.legacy_mapping ? "candidates" : "configuration"); setDirectoryOpen(false);
    setPending(window.localStorage.getItem(`pending-pool-${key}`));
    setPendingBuy(window.localStorage.getItem(`pending-buy-${key}`));
    const operation = window.localStorage.getItem(`last-pool-operation-${key}`);
    if (operation) void queryProgress(operation, id, combo);
  }
  useEffect(() => { void refresh().then(next => { const available = next ?? listing; if (available) load(available.pools.find(pool => pool.pool_id === new URLSearchParams(window.location.search).get("pool")) ?? available.pools[0] ?? null); }).catch(reason => setError(reason.message)); }, [refresh]);
  useEffect(() => {
    if (combinationId === null) return;
    let current = true;
    let fetching = false;
    const read = async () => {
      if (fetching) return;
      fetching = true;
      try {
        const detail = await api<PoolDetail>(comboPath(poolId, combinationId, historyId));
        if (current && activePool.current === targetKey) setSelected(detail);
      } catch (reason) {
        if (current && activePool.current === targetKey) setError(reason instanceof Error ? reason.message : "读取组合失败。");
      } finally { fetching = false; }
    };
    void read();
    const timer = historyId ? undefined : window.setInterval(() => void read(), 5000);
    return () => { current = false; window.clearInterval(timer); };
  }, [poolId, combinationId, historyId, targetKey, revision]);
  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const followLink = (event: Event) => { if (!window.confirm("方案配置有未保存修改，确定离开？")) event.preventDefault(); };
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("trading-before-navigate", followLink);
    return () => { window.removeEventListener("beforeunload", beforeUnload); window.removeEventListener("trading-before-navigate", followLink); };
  }, [dirty]);
  useEffect(() => {
    if (!progress || !["queued", "running"].includes(progress.status)) return;
    const timer = window.setInterval(() => { void queryProgress(progress.operation_id); }, 1000);
    return () => window.clearInterval(timer);
  }, [progress]);

  function choose(pool: PoolDetail | null, combo?: string) {
    if (pool?.pool_id === poolId && combo === combinationId) return;
    if (dirty && !window.confirm("方案配置有未保存修改，确定放弃并切换？")) return;
    load(pool, combo);
  }
  function update<K extends keyof PoolConfiguration>(key: K, value: PoolConfiguration[K]) {
    setDraft(previous => ({ ...previous, [key]: value })); setFeedback("");
  }
  async function save() {
    setBusy(true); setError(""); setFields([]);
    try {
      const saved = await api<PoolDetail>(`/api/pools/${poolId}`, { method: "PUT", headers: { "Content-Type": "application/json", "If-Match": String(revision) }, body: JSON.stringify(draft) });
      if (activePool.current !== targetKey) return;
      const combo = saved.configuration.combinations?.find(item => item.combination_id === combinationId)?.combination_id
        ?? saved.configuration.combinations?.[0]?.combination_id ?? null;
      if (combo !== combinationId) load(saved, combo ?? undefined);
      else if (combo === null) setSelected(saved);
      if (legacy) setTab("configuration");
      setDraft(saved.configuration); setBaseline(JSON.stringify(saved.configuration)); setRevision(saved.version);
      setFeedback(`配置 v${saved.version} 已保存`); changed(); await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请重试。");
      if (reason instanceof ApiError) {
        setFields(reason.fields.map(field => field.replace(/^body\./, "")));
        window.setTimeout(() => document.querySelector<HTMLElement>("[aria-invalid=true]")?.focus(), 0);
      }
    } finally { setBusy(false); }
  }
  async function queryProgress(operationId: string, targetId = poolId, combo = combinationId, showHistory = false) {
    const key = viewKey(targetId, combo);
    try {
      const task = await api<TaskProgress>(`/api/operations/${operationId}`);
      if (activePool.current !== key) return;
      setProgress(task);
      if (combo !== null) {
        if (showHistory) setHistoryId(task.operation_id);
        else if (!["queued", "running"].includes(task.status)) {
          const detail = await api<PoolDetail>(comboPath(targetId, combo));
          if (activePool.current === key) setSelected(detail);
        }
        return;
      }
      const next = await refresh();
      if (next && activePool.current === key) setSelected(next.pools.find(pool => pool.pool_id === targetId) ?? null);
    } catch (reason) { if (activePool.current === key) setError(reason instanceof Error ? reason.message : "查询失败，请重试。"); }
  }
  async function pullAndScreen() {
    const requestId = pending ?? crypto.randomUUID();
    window.localStorage.setItem(`pending-pool-${targetKey}`, requestId); setPending(requestId); setBusy(true); setError("");
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "pull_and_screen", target_id: poolId, combination_id: combinationId ?? undefined }) });
      window.localStorage.setItem(`last-pool-operation-${targetKey}`, task.operation_id);
      window.localStorage.removeItem(`pending-pool-${targetKey}`);
      if (activePool.current !== targetKey) return;
      setProgress(task); setTab("candidates"); setPending(null); setHistoryId(undefined); changed();
      await queryProgress(task.operation_id);
    } catch { setError("拉取并筛选结果待核实，请查询原请求。"); }
    finally { setBusy(false); }
  }
  async function refreshDraft() {
    if (dirty && !window.confirm("刷新将载入当前配置，确定放弃未保存修改？")) return;
    try {
      const next = await refresh();
      if (next && activePool.current === targetKey) {
        load(next.pools.find(pool => pool.pool_id === poolId) ?? null, combinationId ?? undefined);
        setTab(tab);
      }
    } catch (reason) { setError(reason instanceof Error ? reason.message : "刷新失败，请重试。"); }
  }
  async function buyCheck() {
    const combinationLabel = selected?.combination_id ? ` / ${selected.configuration.source} / ${selected.configuration.selection_plan ?? "configured"}` : "";
    if (!pendingBuy && !window.confirm(`确认对「${selected?.configuration.name ?? poolId}${combinationLabel}」（${poolId}）执行一次买入检查？使用已保存配置 v${selected?.version ?? "—"}；通过约束后可能提交买入委托。终端未验收或暂停时阻止提交。`)) return;
    const requestId = pendingBuy ?? crypto.randomUUID();
    window.localStorage.setItem(`pending-buy-${targetKey}`, requestId); setPendingBuy(requestId); setBusy(true); setError("");
    try {
      const task = await api<TaskProgress>("/api/operations", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id: requestId, action: "buy_check", target_id: poolId, combination_id: combinationId ?? undefined }) });
      window.localStorage.setItem(`last-pool-operation-${targetKey}`, task.operation_id);
      window.localStorage.removeItem(`pending-buy-${targetKey}`);
      if (activePool.current !== targetKey) return;
      setPendingBuy(null); setHistoryId(undefined); changed();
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
  function updateCombination(id: string, change: Partial<CombinationConfiguration>) {
    update("combinations", draft.combinations?.map(item => item.combination_id === id ? { ...item, ...change } : item));
  }
  function addCombination() {
    const { source, polling_enabled, polling_start, polling_end, polling_interval_seconds, selection_plan } = draft;
    const existing = draft.combinations ?? (source ? [{ combination_id: crypto.randomUUID(), source, polling_enabled, polling_start, polling_end, polling_interval_seconds, selection_plan }] : []);
    update("combinations", [...existing, { combination_id: crypto.randomUUID(), source: "", polling_enabled: false, polling_start: "", polling_end: "", polling_interval_seconds: legacy ? 0 : 30, selection_plan: legacy ? "" : "configured" }]);
  }
  const invalid = (key: string) => fields.includes(key);
  const input = (key: "name" | "processing_order" | "polling_start" | "polling_end" | "polling_interval_seconds", type = "text") => <div className="form-field">
    <label htmlFor={`pool-${key}`}>{fieldNames[key]}</label>
    <input id={`pool-${key}`} type={type} value={Number.isNaN(draft[key]) ? "" : draft[key]} aria-invalid={invalid(key)} aria-describedby={invalid(key) ? `error-${key}` : undefined}
      onChange={event => update(key, type === "number" ? Number(event.target.value) : event.target.value)} />
    {invalid(key) && <span className="field-error" id={`error-${key}`}>请检查{fieldNames[key]}。</span>}
  </div>;
  const currentScreening = selected?.screening && selected.screening.batch_id === selected.batch?.batch_id && (combinationId || selected.screening.configuration_version === selected.version) && !selected.stale && !historyId ? selected.screening : null;
  const passedCount = currentScreening?.ordered?.length ?? currentScreening?.results.filter(result => result.status === "passed").length;
  const planId = draft.selection_plan ?? "configured";
  return <div className="pools-surface">
    <div className="selection-topbar"><button type="button" className="directory-toggle" aria-expanded={directoryOpen} aria-controls="plan-directory-container" onClick={() => setDirectoryOpen(!directoryOpen)}>选股方案目录</button><span>北京时间</span><time>{new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(new Date())}</time></div>
    {!listing ? <div className="selection-loading" role="status">正在读取选股方案…{resource.error && <p role="alert">{resource.error}<Button variant="outline" onClick={() => void refresh()}>重试</Button></p>}</div> : <div className="selection-layout">
      <div id="plan-directory-container" className={directoryOpen ? "directory-container directory-open" : "directory-container"}><PlanDirectory listing={listing} selectedId={poolId} selectedCombination={combinationId} onChoose={choose} /></div>
      <div className="plan-workspace">
      <header className="plan-heading"><div><h1>{selected?.configuration.name ?? (revision ? draft.name : "新建选股方案")}</h1><p>gushi / {listing.sources.find(source => source.key === (selected?.configuration.source ?? draft.source))?.name ?? selected?.configuration.source ?? "选择外部策略"}</p></div><div className="pool-actions"><Button variant="outline" onClick={() => setTab(tab === "configuration" ? "candidates" : "configuration")}>{tab === "configuration" ? "返回股票" : "编辑配置"}</Button><Button disabled={noOperationTarget || busy || ["queued", "running"].includes(progress?.status ?? "")} onClick={() => void pullAndScreen()}><RefreshCw size={16} aria-hidden="true" />{pending ? "查询原拉取并筛选" : "拉取并筛选"}</Button></div></header>
      {(error || resource.error) && <div role="alert" className="error-banner">{error || resource.error}<Button variant="outline" onClick={() => void refreshDraft()}>刷新配置</Button></div>}
      {legacyMapping && legacy && <aside className="pool-warning" aria-label="旧配置待确认">
        <strong>旧配置待确认 · 轮询已暂停</strong>
        <p>{legacyMapping.reason}</p>
        <dl className="batch-meta"><div><dt>旧外部策略 ID</dt><dd>{legacy.source}</dd></div><div><dt>旧候选排序</dt><dd>{legacySortNames[legacy.sort] ?? legacy.sort}</dd></div>{legacy.selection_plan && legacy.selection_plan !== "configured" && <div><dt>旧选股方案 ID</dt><dd>{legacy.selection_plan}</dd></div>}<div><dt>旧轮询</dt><dd>{legacy.polling_enabled ? "启用" : "停用"} · {legacy.polling_start}–{legacy.polling_end} · {legacy.polling_interval_seconds} 秒</dd></div></dl>
        {legacy.factors?.length ? <ul>{legacy.factors.map(factor => <li key={factor.factor_id}>{listing.factors?.find(item => item.factor_id === factor.factor_id)?.name ?? factor.factor_id} · {factor.enabled ? "启用" : "停用"}{Object.entries(factor.parameters).map(([key, value]) => ` · ${key}：${value}`)}</li>)}</ul> : null}
      </aside>}
      {dirty && <p className="pool-warning">有未保存修改；执行操作使用已保存配置 v{selected?.version ?? "—"}。</p>}
      {lifecycle.data?.pauses.filter(pause => pause.scope !== "account" && (!pause.scope.startsWith("sell:") || pause.scope.split(":")[1] === poolId)).map(pause => <p key={pause.scope} className="pool-warning"><a href={`/orders?${pause.scope.startsWith("stock:") ? `stock=${pause.scope.slice(6)}` : `pool=${poolId}&stock=${pause.scope.split(":")[2]}`}`}>{scopeName(pause.scope)}</a>：{pause.message}</p>)}
      <div className="pool-tabs" role="tablist" aria-label="方案详情"><button role="tab" aria-selected={tab === "candidates"} aria-controls="pool-candidates" id="candidates-tab" onClick={() => setTab("candidates")}>股票与任务</button><button role="tab" aria-selected={tab === "configuration"} aria-controls="pool-config" id="config-tab" onClick={() => setTab("configuration")}>方案配置</button><button role="tab" aria-selected={tab === "buying"} aria-controls="pool-buying" id="buying-tab" onClick={() => setTab("buying")}>预算与计划</button></div>
      <section id="pool-config" role="tabpanel" aria-labelledby="config-tab" hidden={tab !== "configuration"}>
        <form noValidate onSubmit={event => { event.preventDefault(); void save(); }}>
          <div className="pool-form"><h3>来源与顺序</h3><div className="form-grid">{input("name")}
            {draft.combinations == null && <div className="form-field"><label htmlFor="pool-source">外部策略</label><select id="pool-source" value={draft.source} aria-invalid={invalid("source")} onChange={event => update("source", event.target.value)}><option value="">请选择外部策略</option>{listing.sources.map(source => <option key={source.key} value={source.key}>{source.name}</option>)}</select>{invalid("source") && <span className="field-error">请选择有效外部策略。</span>}</div>}
            {input("processing_order", "number")}
            {draft.combinations == null && <div className="form-field"><label htmlFor="pool-plan">选股方案</label><select id="pool-plan" aria-invalid={invalid("selection_plan")} value={planId} onChange={event => { const selection_plan = event.target.value; setDraft(previous => selection_plan === "configured" ? { ...previous, selection_plan } : { ...previous, selection_plan, factors: [], sort: "source" }); setFeedback(""); }}><option value="configured">按当前筛选配置</option>{planId !== "configured" && !listing.selection_plans?.some(plan => plan.plan_id === planId) && <option value={planId}>{planId}（不可用）</option>}{listing.selection_plans?.filter(plan => plan.plan_id !== "configured").map(plan => <option key={plan.plan_id} value={plan.plan_id}>{plan.name} · v{plan.version}</option>)}</select></div>}
            {(draft.combinations != null || planId === "configured") && <div className="form-field"><label htmlFor="pool-sort">候选排序</label><select id="pool-sort" value={draft.sort} onChange={event => update("sort", event.target.value)}><option value="source">来源顺序</option><option value="open_rise_asc">开盘涨幅升序</option><option value="open_rise_desc">开盘涨幅降序</option></select></div>}
          </div>
          <h3>轮询组合</h3>
          {draft.combinations == null && <><label className="checkbox-field"><input type="checkbox" checked={draft.polling_enabled} onChange={event => update("polling_enabled", event.target.checked)} />启用轮询</label>
          <div className="form-grid">{input("polling_start", "time")}{input("polling_end", "time")}{input("polling_interval_seconds", "number")}</div></>}
          {draft.combinations?.map((combo, index) => {
            const id = combo.combination_id;
            const field = (name: string) => invalid(`combinations.${index}.${name}`);
            return <fieldset className="factor-row" key={id}><legend>组合 {index + 1}</legend>
              <label className="checkbox-field"><input type="checkbox" checked={combo.polling_enabled} onChange={event => updateCombination(id, { polling_enabled: event.target.checked })} />启用轮询</label>
              <div className="form-grid">
                <label className="form-field">外部策略<select value={combo.source} aria-invalid={field("source")} onChange={event => updateCombination(id, { source: event.target.value })}><option value="">请选择外部策略</option>{listing.sources.map(source => <option key={source.key} value={source.key}>{source.name}</option>)}</select></label>
                <label className="form-field">选股方案<select value={combo.selection_plan ?? "configured"} aria-invalid={field("selection_plan")} onChange={event => updateCombination(id, { selection_plan: event.target.value })}>{legacy && <option value="">请选择选股方案</option>}<option value="configured">按当前筛选配置</option>{combo.selection_plan && combo.selection_plan !== "configured" && !listing.selection_plans?.some(plan => plan.plan_id === combo.selection_plan) && <option value={combo.selection_plan}>{combo.selection_plan}（不可用）</option>}{listing.selection_plans?.filter(plan => plan.plan_id !== "configured").map(plan => <option key={plan.plan_id} value={plan.plan_id}>{plan.name} · v{plan.version}</option>)}</select></label>
                {(["polling_start", "polling_end", "polling_interval_seconds"] as const).map(name => <label className="form-field" key={name}>{fieldNames[name]}<input type={name === "polling_interval_seconds" ? "number" : "time"} value={combo[name]} aria-invalid={field(name)} onChange={event => updateCombination(id, name === "polling_interval_seconds" ? { [name]: Number(event.target.value) } : { [name]: event.target.value })} /></label>)}
              </div>
            </fieldset>;
          })}
          <Button type="button" variant="outline" onClick={addCombination}>添加组合</Button>
          <p className="section-description">北京时间。保存轮询安排不会开启自动买入。</p></div>
          <div className="pool-form factor-configuration" hidden={draft.combinations == null && planId !== "configured"}><h3>筛选条件</h3>
            <p className="section-description">按保存的顺序筛选，已淘汰的股票跳过后续步骤。成交额以万元填写，历史指标截至昨日。</p>
            {listing.factor_failures?.map(failure => <p className="warning" key={failure.file}>{failure.file}：{failure.message}</p>)}
            {selected?.configuration_errors?.length ? <p role="alert" className="warning">已保存配置存在错误：{selected.configuration_errors.join("、")}。请修正后保存，当前方案不能买入。</p> : null}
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
          <div className="pool-form"><h3>卖出规则</h3><p className="section-description">各项可选，任一满足只触发一次；未配置条件不会自动卖出。按该方案归属持仓的实际买入均价判断止盈止损，不含手续费。</p><div className="form-grid">
            {([['take_profit_pct', '止盈（%）'], ['stop_loss_pct', '止损（%）'], ['max_holding_days', '最长持有交易日数'], ['sell_slippage_pct', '卖出滑点（%）'], ['auction_discount_pct', '集合竞价昨收下浮（%）']] as const).map(([key, label]) => <div className="form-field" key={key}><label htmlFor={`sell-${key}`}>{label}</label><input id={`sell-${key}`} type="number" min="0" step={key === 'max_holding_days' ? '1' : '0.01'} aria-invalid={invalid(`selling.${key}`)} value={draft.selling?.[key] ?? (key === 'sell_slippage_pct' ? '0' : '')} onChange={event => update('selling', { ...(draft.selling ?? {}), [key]: event.target.value ? key === 'max_holding_days' ? Number(event.target.value) : event.target.value : null })} /></div>)}
            <div className="form-field"><label htmlFor="sell-timed-days">定时卖出：第 N 个交易日</label><input id="sell-timed-days" type="number" min="0" step="1" aria-invalid={invalid('selling.timed.trading_days')} value={draft.selling?.timed?.trading_days ?? ''} onChange={event => update('selling', { ...(draft.selling ?? {}), timed: event.target.value ? { trading_days: Number(event.target.value), submit_time: draft.selling?.timed?.submit_time ?? '' } : null })} /></div>
            <div className="form-field"><label htmlFor="sell-timed-time">定时卖出提交时刻（北京）</label><input id="sell-timed-time" type="time" aria-invalid={invalid('selling.timed.submit_time')} value={draft.selling?.timed?.submit_time ?? ''} onChange={event => update('selling', { ...(draft.selling ?? {}), timed: { trading_days: draft.selling?.timed?.trading_days ?? 0, submit_time: event.target.value } })} /></div>
          </div><p className="section-description">成交日为第 0 日。定时可填 09:20（开盘竞价）、09:30（连续开始）、14:58（收盘竞价）或 09:15–15:00 之前的自定义时刻；到期后遇不可卖会等待，并按恢复时的阶段定价。集合竞价下浮未配置时等待。提交时刻不保证成交价。</p>{fields.some(field => field.startsWith('selling')) && <p role="alert" className="field-error">请检查卖出规则中标出的字段。</p>}</div>
          {fields.length > 0 && <div className="field-error" role="alert"><p>请修正以下字段；本次输入已保留：</p><ul>{fields.map(field => <li key={field}><button type="button" className="field-link" onClick={() => document.querySelector<HTMLElement>(`[aria-invalid=true]`)?.focus()}>{({ "buying.budget_yuan": "本金预算", "buying.allocation": "预算分配", "buying.slots": "槽位数", "buying.commission_rate": "佣金费率", "buying.minimum_commission_yuan": "最低佣金", "buying.transfer_rate": "过户费率", "buying.buy_slippage_pct": "买入滑点", "buying.fee_basis": "费用预估依据" } as Record<string, string>)[field] ?? fieldNames[field as keyof PoolConfiguration] ?? `因子或卖出规则：${field}`}</button></li>)}</ul></div>}
          <div className="save-bar"><Button type="submit" disabled={busy || Boolean(needsCombination)}>{busy ? "正在处理…" : legacy ? "确认并保存组合" : "保存配置"}</Button><span role="status" className="positive">{feedback}</span></div>
        </form>
        {selected && <p className="section-description">{selected.effective_from}</p>}
      </section>
      <section id="pool-buying" role="tabpanel" aria-labelledby="buying-tab" hidden={tab !== "buying"} className="section"><div className="section-heading"><h3>预算占用与买入计划</h3><Button disabled={!selected || busy} onClick={() => void buyCheck()}>{pendingBuy ? "查询原买入检查" : "立即买入检查"}</Button></div>{progress?.action === "buy_check" && <div className="task-detail" aria-live="polite"><strong>{taskStates[progress.status]} · 配置 v{progress.configuration_version}</strong><p>{progress.message}</p><p className="operation-id">请求标识：{progress.request_id}</p><Button variant="outline" onClick={() => void queryProgress(progress.operation_id)}>查询买入进度</Button></div>}{selected?.budget ? <dl className="batch-meta"><div><dt>配置本金预算</dt><dd>{selected.budget.configured_yuan ?? "—"} 元</dd></div><div><dt>持仓本金占用</dt><dd>{selected.budget.position_principal_yuan} 元</dd></div><div><dt>委托本金预占</dt><dd>{selected.budget.reserved_principal_yuan} 元</dd></div><div><dt>费用预占</dt><dd>{selected.budget.reserved_fee_yuan} 元</dd></div><div><dt>剩余本金额度</dt><dd>{selected.budget.remaining_yuan} 元</dd></div><div><dt>账户可用现金</dt><dd>{selected.account?.available_cash_yuan ?? "—"} 元</dd></div></dl> : <p>尚未保存完整预算配置。</p>}{selected?.account?.message && <p className="warning">{selected.account.message}</p>}{selected?.buy_plan && <><p className="section-description">{selected.buy_plan.message}</p><p className="section-description">{selected.buy_plan.trading_date} · 配置 v{selected.buy_plan.configuration_version} · 批次 {selected.buy_plan.batch_id} · 操作 {selected.buy_plan.operation_id}</p><div className="candidate-table-wrap"><table className="candidate-table"><thead><tr><th>证券</th><th>状态</th><th>分配金额</th><th>价格 / 数量</th><th>本金 / 费用</th><th>原因</th></tr></thead><tbody>{selected.buy_plan.items.map(item => <tr key={item.stock_code}><td>{item.stock_code}</td><td>{item.status === "reserved" ? "已预占" : "已跳过"}</td><td>{item.allocation_yuan ?? "—"}</td><td>{item.price_yuan ?? "—"} / {item.quantity ?? "—"}</td><td>{item.principal_yuan ?? "—"} / {item.fee_yuan ?? "—"}</td><td>{item.reason || "—"}</td></tr>)}</tbody></table></div></>}</section>
      <section id="pool-candidates" role="tabpanel" aria-labelledby="candidates-tab" hidden={tab !== "candidates"}>
        {selected ? <>{combinationId && <div className="combination-summary"><p><strong>{selected.configuration.polling_enabled ? "轮询启用" : "轮询已停用"}</strong> · {selected.configuration.polling_start}–{selected.configuration.polling_end} · 每 {selected.configuration.polling_interval_seconds} 秒</p><p>{selected.message || (selected.screening ? "已记录筛选结果" : "尚未取得筛选结果")}</p>{historyId && <Button variant="outline" onClick={() => { setHistoryId(undefined); setProgress(null); }}>返回最新结果</Button>}</div>}<RuleSummary pool={selected} listing={listing} /><StockWorkspace key={`${targetKey}/${selected.selected_operation_id ?? ""}`} pool={selected} progress={progress} /></> : <p className="empty-state" role="status">{combinationId ? "正在读取组合结果…" : "先保存股池和轮询组合，再拉取当天候选。"}</p>}
        <details className="plan-tasks" open={Boolean(progress || pending)}><summary>任务记录</summary>
        <section className="section"><h3>方案任务</h3>{progress && <div className="task-detail" aria-live="polite"><div><h3>{taskStates[progress.status]} · 配置 v{progress.configuration_version}</h3><Button variant="outline" onClick={() => void queryProgress(progress.operation_id)}>查询进度</Button></div><p>{progress.message}</p><p className="operation-id">请求标识：{progress.request_id}</p>{progress.configuration_snapshot && <details><summary>本轮配置快照</summary><pre>{JSON.stringify(progress.configuration_snapshot, null, 2)}</pre></details>}</div>}
        {progress?.selection && <details><summary>本轮选股方案 · v{progress.selection.version}</summary><ul>{progress.selection.rules.map((rule, index) => <li key={index}>{rule}</li>)}</ul></details>}
        {progress?.screening && <details><summary>本轮逐股审计</summary><SelectionAudit round={progress.screening} /></details>}
        <div className="task-list">{selected?.tasks.map(task => <button className="task-row" key={task.operation_id} onClick={() => void queryProgress(task.operation_id, poolId, combinationId, true)}><span>{({ buy_check: "买入检查", screen_candidates: "筛选候选", pull_candidates: "拉取候选", pull_and_screen: "拉取并筛选", pool_poll: "自动轮询", sell_check: "卖出检查" } as Record<string, string>)[task.action] ?? "任务"}<small>{time(task.created_at)} · 配置 v{task.configuration_version} · 请求日期 {task.requested_date ?? "—"}</small></span><span>{taskStates[task.status]}</span></button>)}</div>
        {!selected?.tasks.length && <p className="section-description">尚无任务。</p>}</section></details>
      </section>
      {tab === "candidates" && <footer className="selection-buy-bar"><div className="buy-bar-summary"><p><CircleCheck size={19} aria-hidden="true" />{selected?.screening?.blocked_reason ? "本轮阻断" : passedCount === undefined ? "选股结果待更新" : `入选 ${passedCount} 只`}<span> · 交易约束仍需检查</span></p><p><Database size={17} aria-hidden="true" />预算 {selected?.configuration.buying?.budget_yuan != null ? `¥${Number(selected.configuration.buying.budget_yuan).toLocaleString("zh-CN")}` : "未配置"}{selected?.configuration.buying?.allocation === "slots" ? ` · ${selected.configuration.buying.slots ?? "—"} 个槽位` : ""} · {combinationId ? "本组合" : "全账户"}自动买入：{buyAuthority === undefined ? "待查询" : buyAuthority ? "开启" : "关闭"}</p></div><div className="buy-bar-action"><Button disabled={noOperationTarget || busy} onClick={() => void buyCheck()}>{pendingBuy ? "查询原买入检查" : "执行买入检查"}</Button><small>检查通过后可能提交委托</small></div></footer>}
      <Freshness lastSuccess={resource.lastSuccess} error={resource.error} />
      </div>
    </div>}
  </div>;
}
