import { useCallback, useEffect, useState } from "react";
import { Activity, BriefcaseBusiness, ClipboardList, TrendingUp, ArrowUpRight, CircleCheck, CircleHelp, LayoutDashboard, RefreshCw, Settings2, ShieldAlert } from "lucide-react";
import { api, type HoldingsView, type Overview, type SystemStatus, type TaskProgress } from "./api";
import Pools from "./Pools";
import Automation from "./Automation";
import Acceptance from "./Acceptance";
import TimeRecovery from "./TimeRecovery";
import Orders from "./Orders";
import Holdings from "./Holdings";
import { Freshness, ResourceProvider, scopeName, useResource } from "./ui-state";
import { useTaskProgress } from "./task-progress";
import { Button } from "./components/ui/button";

const taskStates: Record<TaskProgress["status"], string> = {
  queued: "等待执行", running: "执行中", completed: "已完成", blocked: "已阻止",
  failed: "执行失败", interrupted: "已中断，待核对", waiting: "等待当天发布",
};
const actionNames: Record<string, string> = {
  status_check: "检查系统状态", pull_candidates: "拉取候选", screen_candidates: "筛选候选",
  buy_check: "买入检查", sell_check: "卖出检查", order_query: "查询委托证据", order_cancel: "撤销余量", order_retry: "买入重新尝试", sell_resume: "恢复卖出检查",
};
const capabilityNames: Record<string, string> = {
  management: "本机管理", trading: "交易终端", sources: "选股来源", markets: "市场准入",
};

const sourceStates: Record<string, string> = {
  valid: "数据有效", cached: "使用有效缓存", missing_dates: "缺日，无法确认",
  stale: "缓存已过期", source_failure: "来源请求失败", timeout: "来源请求超时",
  invalid_response: "来源响应无效", invalid_data: "日线数据无效",
  quota_exhausted: "今日额度耗尽", suspended: "窗口包含停牌", conflict: "日期冲突，待核对",
};
const sourceErrors: Record<string, string> = { ...sourceStates, missing_dates: "响应缺日" };

export default function App() { return <ResourceProvider><Application /></ResourceProvider>; }

function Application() {
  const [route, setRoute] = useState(window.location.pathname + window.location.search);
  const isHoldings = route.split("?")[0] === "/holdings";
  const isOrders = route.split("?")[0] === "/orders";
  const isPools = route.split("?")[0] === "/pools";
  const isStatus = route.split("?")[0] === "/status";
  const overviewResource = useResource<Overview>("/api/overview");
  const statusResource = useResource<SystemStatus>("/api/status");
  const overview = overviewResource.data;
  const status = statusResource.data;
  const accountResource = useResource<HoldingsView>("/api/holdings");
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [pendingRequest, setPendingRequest] = useState<string | null>(() => window.localStorage.getItem("pending-status-request"));


  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      await Promise.all([overviewResource.refresh(), statusResource.refresh(), accountResource.refresh()]);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取状态失败，请重试。");
    } finally { setRefreshing(false); }
  }, [overviewResource.refresh, statusResource.refresh, accountResource.refresh]);

  const { progress: selectedTask, remember: setSelectedTask, query: queryTask } = useTaskProgress("last-status-operation", refresh, setError);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    const navigate = (event: MouseEvent) => {
      const anchor = (event.target as Element).closest<HTMLAnchorElement>("a[href]");
      if (event.defaultPrevented || !anchor || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || anchor.target || anchor.origin !== window.location.origin || anchor.hash) return;
      if (!["/", "/pools", "/holdings", "/orders", "/status"].includes(anchor.pathname)) return;
      if (!window.dispatchEvent(new Event("trading-before-navigate", { cancelable: true }))) { event.preventDefault(); return; }
      event.preventDefault(); window.history.pushState({}, "", anchor.href); setRoute(anchor.pathname + anchor.search);
      document.getElementById("main")?.focus();
    };
    const pop = () => { if (window.dispatchEvent(new Event("trading-before-navigate", { cancelable: true }))) setRoute(window.location.pathname + window.location.search); else window.history.pushState({}, "", route); };
    const update = () => { void refresh(); };
    window.addEventListener("click", navigate); window.addEventListener("popstate", pop); window.addEventListener("trading-updated", update);
    return () => { window.removeEventListener("click", navigate); window.removeEventListener("popstate", pop); window.removeEventListener("trading-updated", update); };
  }, [refresh, route]);
  useEffect(() => { const timer = window.setInterval(() => { void refresh(); }, 10000); return () => window.clearInterval(timer); }, [refresh]);
  useEffect(() => {
    if (!overview?.recent_tasks.some(task => task.status === "queued" || task.status === "running")) return;
    const timer = window.setInterval(() => { void refresh(); }, 1500);
    return () => window.clearInterval(timer);
  }, [overview, refresh]);

  async function checkStatus() {
    const requestId = pendingRequest ?? crypto.randomUUID();
    window.localStorage.setItem("pending-status-request", requestId);
    setPendingRequest(requestId);
    setSubmitting(true);
    try {
      const task = await api<TaskProgress>("/api/operations", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: requestId, action: "status_check" }),
      });
      setSelectedTask(task);
      window.localStorage.removeItem("pending-status-request");
      setPendingRequest(null);
      await refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "操作未完成，请重试查询原任务。");
    } finally { setSubmitting(false); }
  }


  return <div className={`app-shell ${isPools ? "selection-shell" : ""}`}>
    <a className="skip-link" href="#main">跳至主要内容</a>
    <aside className="sidebar">
      <a href="/" className="brand"><Activity size={22} aria-hidden="true" /><span>本机交易管理</span></a>
      <nav aria-label="主导航">
        <a href="/" aria-current={!isStatus && !isPools && !isOrders && !isHoldings ? "page" : undefined}><LayoutDashboard size={18} aria-hidden="true" />运行总览</a>
        <a href="/pools" aria-current={isPools ? "page" : undefined}><TrendingUp size={18} aria-hidden="true" />策略选股</a>
        <a href="/holdings" aria-current={isHoldings ? "page" : undefined}><BriefcaseBusiness size={18} aria-hidden="true" />持仓</a>
        <a href="/orders" aria-current={isOrders ? "page" : undefined}><ClipboardList size={18} aria-hidden="true" />委托与成交</a>
        <a href="/status" aria-current={isStatus ? "page" : undefined}><Settings2 size={18} aria-hidden="true" />系统状态</a>
      </nav>
      <div className="sidebar-footer"><span className="status-dot" />仅本机访问<small>单账户 · 单核心</small></div>
    </aside>
    <main id="main" tabIndex={-1}>
      {overview?.trading_pauses?.filter(pause => pause.scope === "account").map(pause => <section className="notice global-pause" aria-label="全账户暂停" key={pause.scope}><ShieldAlert size={22} aria-hidden="true" /><div><h2>全账户暂停新买卖</h2><p>{pause.message}</p><p>查询、查看记录及符合条件的撤单仍可用；核对通过后须明确恢复。</p><a href="/orders">处理委托与核对</a></div></section>)}
      {overviewResource.error && <p role="alert" className="error-banner">{overviewResource.error}</p>}
      {(!isHoldings && !isOrders && !isPools || overviewResource.error) && <Freshness lastSuccess={isStatus ? statusResource.lastSuccess : overviewResource.lastSuccess} error={isStatus ? statusResource.error : overviewResource.error} />}
      {isHoldings ? <Holdings key={route} /> : isOrders ? <Orders key={route} /> : isPools ? <Pools key={route} automationBuy={overviewResource.error ? undefined : overview?.automation.buy} /> : <>
      <header className="page-header">
        <div><h1>{isStatus ? "系统状态" : "运行总览"}</h1><p>{isStatus ? "检查部署配置与能力准入，定位阻止操作的原因。" : "查看自动运行状态、待处理事项与最近任务。"}</p></div>
        <Button variant="outline" disabled={refreshing} onClick={() => void refresh()}><RefreshCw size={16} aria-hidden="true" />{refreshing ? "刷新中…" : "刷新状态"}</Button>
      </header>
      {(error || statusResource.error) && <div role="alert" className="error-banner"><ShieldAlert size={20} aria-hidden="true" /><div><strong>操作未完成</strong><p>{error || statusResource.error}</p></div><Button variant="outline" onClick={() => void refresh()}>重新连接</Button></div>}
      {!overview || !status ? <div aria-busy="true" aria-label="正在读取系统状态" className="loading"><div /><div /><div /></div> : <>
        <section className="notice" aria-label="终端能力提醒"><ShieldAlert size={22} aria-hidden="true" /><div><h2>{status.terminal.state === "available" ? "交易终端查询正常" : status.terminal.state === "unavailable" ? "交易终端不可用" : "交易终端待查询"}</h2><p>{status.terminal.message}</p>{status.terminal.available_cash_yuan != null && <p>账户可用资金 {status.terminal.available_cash_yuan} 元{status.terminal.last_success && ` · 查询于 ${new Date(status.terminal.last_success).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}`}</p>}<p className="notice-hint">每笔交易分别检查账户、行情、交易日与时段；提交回显不代表成交。</p></div>{!isStatus && <a href="/status">查看系统状态<ArrowUpRight size={15} aria-hidden="true" /></a>}</section>
        {isStatus ? <>
          <section className="section"><h2>能力准入</h2><div className="row-list">{Object.entries(status.capabilities).map(([key, capability]) => <div className="status-row" key={key}><span className="row-title">{capabilityNames[key] ?? key}</span><span className={`state ${capability.available ? "positive" : "warning"}`}>{capability.available ? <CircleCheck size={15} aria-hidden="true" /> : <CircleHelp size={15} aria-hidden="true" />}{capability.available ? "可用" : "未开放"}</span><p>{capability.message}</p></div>)}</div></section>
          {status.market_data && <section className="section"><h2>日历与历史数据</h2>
            <p className="section-description">{status.market_data.calendar_contract}</p>
            <div className="row-list">{(["calendar", "history"] as const).map(key => {
              const source = status.market_data![key];
              return <div className="status-row" key={key}><span className="row-title">{key === "calendar" ? "交易日历" : "历史日线"}<small className="source-label">{source.source}</small></span>
                <span className={`state ${source.state === "valid" ? "positive" : "warning"}`}>{sourceStates[source.state] ?? source.state}</span>
                <div className="source-detail"><p>{source.message}</p>
                  <p>{source.coverage_start && source.coverage_end ? `${source.coverage_start} 至 ${source.coverage_end} · ${source.cached_rows} 条缓存` : "尚无缓存覆盖"}</p>
                  <p>最近成功：{source.last_success ? new Date(source.last_success).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "尚未成功获取"}</p>
                  {source.error_code && <p className="warning">{sourceErrors[source.error_code] ?? "来源异常"}</p>}
                </div></div>;
            })}<div className="status-row"><span className="row-title">来源验收</span><span className={`state ${status.market_data.acceptance.available ? "positive" : "warning"}`}>{status.market_data.acceptance.available ? "已通过" : "待核验"}</span><p>{status.market_data.acceptance.message}</p></div></div>
            <p className="section-description">价格：元 · 成交量：股 · 成交额：元；不复权日线及 preclose。</p>
          </section>}
          <Acceptance />
          <TimeRecovery scopes={(overview.trading_pauses ?? []).map(pause => pause.scope).filter(scope => scope === "clock" || scope === "calendar")} />
          <section className="section"><h2>脱敏运行记录</h2><p className="section-description">记录任务原因与配置版本；凭据及终端路径不在页面编辑。</p>{overview.recent_tasks.length ? <div className="task-list">{overview.recent_tasks.map(task => <button className="task-row" key={task.operation_id} onClick={() => void queryTask(task.operation_id)}><span><strong>{actionNames[task.action] ?? task.action}</strong><small>{task.message} · 配置 v{task.configuration_version}</small></span><span>{taskStates[task.status]}</span></button>)}</div> : <p>— 尚无运行记录</p>}<a href="/orders">查看委托核对与恢复审计</a>{selectedTask && <div className="task-detail"><h3>{taskStates[selectedTask.status]} · 配置 v{selectedTask.configuration_version}</h3><p>{selectedTask.message}</p>{selectedTask.configuration_snapshot && <details><summary>本轮配置快照</summary><pre>{JSON.stringify(selectedTask.configuration_snapshot, null, 2)}</pre></details>}</div>}</section>
          <section className="section"><h2>配置与部署</h2><p className="section-description">环境变量优先于本机配置，业务配置由数据库管理。部署配置修改后需重启核心。</p><dl className="deployment-list"><div><dt>配置校验</dt><dd className={status.configuration.valid ? "positive" : "warning"}>{status.configuration.message}</dd></div><div><dt>监听地址</dt><dd>{status.deployment.host}:{status.deployment.port}</dd></div><div><dt>数据目录</dt><dd className="path-value">{status.deployment.data_dir}</dd></div><div><dt>业务配置版本</dt><dd>v{overview.configuration_version}</dd></div><div><dt>数据库版本</dt><dd>{status.deployment.schema_revision}</dd></div><div><dt>核心 worker</dt><dd>{status.deployment.workers}</dd></div><div><dt>来源凭据</dt><dd>{status.deployment.source_credentials_configured ? "已配置" : "未配置"} · 凭据值不在页面显示</dd></div></dl></section>
        </> : <>
          <Automation />
          <section className="section"><h2>账户与来源</h2><div className="row-list"><div className="status-row"><strong>账户查询</strong><span className={`state ${accountResource.error || !accountResource.data?.account_positions.length ? "warning" : "neutral"}`}>{accountResource.error ? "查询失败，数据过期" : accountResource.data?.account_positions.length ? "已有账户持仓证据" : "— 尚无可靠账户快照"}</span><a href="/holdings">查看账户与股池持仓</a></div><div className="status-row"><strong>来源与终端</strong><span className="state warning">{status.market_data ? sourceStates[status.market_data.calendar.state] ?? status.market_data.calendar.state : "— 来源待查询"} · {status.capabilities.trading?.available ? "查看执行条件" : "交易受阻"}</span><a href="/status">查看连接、市场与数据验收</a></div></div></section>
          {!!overview.trading_pauses?.length && <section className="section"><h2>待处理事项</h2><div className="row-list">{overview.trading_pauses.map(pause => <div className="status-row" key={pause.scope}><a href={pause.scope.startsWith("stock:") ? `/orders?stock=${pause.scope.slice(6)}` : pause.scope.startsWith("sell:") ? `/orders?pool=${pause.scope.split(":")[1]}&stock=${pause.scope.split(":")[2]}` : "/orders"}>{scopeName(pause.scope)}</a><span className="state warning">新委托暂停</span><p>{pause.message}</p></div>)}</div></section>}
          <section className="section"><div className="section-heading"><div><h2>最近任务</h2><p>任务接收、券商受理和实际成交分别确认。</p></div><Button disabled={submitting} onClick={() => void checkStatus()}>{submitting ? "正在接收…" : pendingRequest ? "查询原检查任务" : "检查系统状态"}</Button></div>
            {overview.recent_tasks.length === 0 ? <div className="empty-state"><Activity size={28} aria-hidden="true" /><h3>尚无任务记录</h3><p>可以先检查系统状态。后续人工和自动操作的进度都会保存在这里。</p></div> : <div className="task-list">{overview.recent_tasks.map(task => <button key={task.operation_id} onClick={() => void queryTask(task.operation_id)} className="task-row"><span><strong>{actionNames[task.action] ?? task.action}</strong><small>{new Date(task.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })} · 配置 v{task.configuration_version}</small></span><span className={task.status === "completed" ? "positive" : "neutral"}>{taskStates[task.status]}</span></button>)}</div>}
            {selectedTask && <div className="task-detail" aria-live="polite"><div><h3>{actionNames[selectedTask.action] ?? selectedTask.action} · {taskStates[selectedTask.status]}</h3><Button variant="outline" onClick={() => void queryTask(selectedTask.operation_id)}>查询进度</Button></div><p>{selectedTask.message}</p><p className="operation-id">操作标识：{selectedTask.operation_id}</p></div>}
          </section>
        </>}
        <footer className="page-footer">配置 v{overview.configuration_version}<span>本机管理可用 · {status.terminal.state === "available" ? "账户查询正常" : "查看终端查询状态"}</span></footer>
      </>}
      </>}
    </main>
  </div>;
}
