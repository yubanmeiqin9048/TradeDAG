import { useCallback, useEffect, useState } from "react";
import { Activity, ArrowUpRight, CircleCheck, CircleHelp, LayoutDashboard, RefreshCw, Settings2, ShieldAlert } from "lucide-react";
import { api, type Overview, type SystemStatus, type TaskProgress } from "./api";
import Pools from "./Pools";
import Orders from "./Orders";
import Holdings from "./Holdings";
import { Button } from "./components/ui/button";

const taskStates: Record<TaskProgress["status"], string> = {
  queued: "等待执行", running: "执行中", completed: "已完成", blocked: "已阻止",
  failed: "执行失败", interrupted: "已中断，待核对", waiting: "等待当天发布",
};
const actionNames: Record<string, string> = {
  status_check: "检查系统状态", pull_candidates: "拉取候选", screen_candidates: "筛选候选",
  buy_check: "买入检查", sell_check: "卖出检查",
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

export default function App() {
  const isHoldings = window.location.pathname === "/holdings";
  const isOrders = window.location.pathname === "/orders";
  const isPools = window.location.pathname === "/pools";
  const isStatus = window.location.pathname === "/status";
  const [overview, setOverview] = useState<Overview | null>(null);
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [pendingRequest, setPendingRequest] = useState<string | null>(() => window.localStorage.getItem("pending-status-request"));
  const [selectedTask, setSelectedTask] = useState<TaskProgress | null>(null);

  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      const [nextOverview, nextStatus] = await Promise.all([
        api<Overview>("/api/overview"), api<SystemStatus>("/api/status"),
      ]);
      setOverview(nextOverview);
      setStatus(nextStatus);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取状态失败，请重试。");
    } finally { setRefreshing(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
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

  async function queryTask(operationId: string) {
    try {
      setSelectedTask(await api<TaskProgress>(`/api/operations/${operationId}`));
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "任务查询失败，请重试。");
    }
  }

  return <div className="app-shell">
    <a className="skip-link" href="#main">跳至主要内容</a>
    <aside className="sidebar">
      <a href="/" className="brand"><Activity size={22} aria-hidden="true" /><span>本机交易管理</span></a>
      <nav aria-label="主导航">
        <a href="/" aria-current={!isStatus && !isPools && !isOrders && !isHoldings ? "page" : undefined}><LayoutDashboard size={18} aria-hidden="true" />运行总览</a>
        <a href="/pools" aria-current={isPools ? "page" : undefined}><Activity size={18} aria-hidden="true" />股池</a>
        <a href="/holdings" aria-current={isHoldings ? "page" : undefined}><Activity size={18} aria-hidden="true" />持仓</a>
        <a href="/orders" aria-current={isOrders ? "page" : undefined}><Activity size={18} aria-hidden="true" />委托与成交</a>
        <a href="/status" aria-current={isStatus ? "page" : undefined}><Settings2 size={18} aria-hidden="true" />系统状态</a>
      </nav>
      <div className="sidebar-footer"><span className="status-dot" />仅本机访问<small>单账户 · 单核心</small></div>
    </aside>
    <main id="main">
      {isHoldings ? <Holdings /> : isOrders ? <Orders /> : isPools ? <Pools /> : <>
      <header className="page-header">
        <div><h1>{isStatus ? "系统状态" : "运行总览"}</h1><p>{isStatus ? "检查部署配置与能力准入，定位阻止操作的原因。" : "查看自动运行状态、待处理事项与最近任务。"}</p></div>
        <Button variant="outline" disabled={refreshing} onClick={() => void refresh()}><RefreshCw size={16} aria-hidden="true" />{refreshing ? "刷新中…" : "刷新状态"}</Button>
      </header>
      {error && <div role="alert" className="error-banner"><ShieldAlert size={20} aria-hidden="true" /><div><strong>操作未完成</strong><p>{error}</p></div><Button variant="outline" onClick={() => void refresh()}>重新连接</Button></div>}
      {!overview || !status ? <div aria-busy="true" aria-label="正在读取系统状态" className="loading"><div /><div /><div /></div> : <>
        <section className="notice" aria-label="终端能力提醒"><ShieldAlert size={22} aria-hidden="true" /><div><h2>{status.terminal.state === "unavailable" ? "交易终端不可用" : "交易终端待验收"}</h2><p>{status.terminal.message}</p><p className="notice-hint">来源、市场及 Windows 终端验收完成前，依赖它们的买卖操作均被阻止。</p></div>{!isStatus && <a href="/status">查看系统状态<ArrowUpRight size={15} aria-hidden="true" /></a>}</section>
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
            })}<div className="status-row"><span className="row-title">来源验收</span><span className="state warning">未验收</span><p>{status.market_data.acceptance.message}</p></div></div>
            <p className="section-description">价格：元 · 成交量：股 · 成交额：元；不复权日线及 preclose。</p>
          </section>}
          <section className="section"><h2>配置与部署</h2><p className="section-description">环境变量优先于本机配置，业务配置由数据库管理。部署配置修改后需重启核心。</p><dl className="deployment-list"><div><dt>配置校验</dt><dd className="positive">{status.configuration.message}</dd></div><div><dt>监听地址</dt><dd>{status.deployment.host}:{status.deployment.port}</dd></div><div><dt>数据目录</dt><dd className="path-value">{status.deployment.data_dir}</dd></div><div><dt>业务配置版本</dt><dd>v{overview.configuration_version}</dd></div><div><dt>数据库版本</dt><dd>{status.deployment.schema_revision}</dd></div><div><dt>核心 worker</dt><dd>{status.deployment.workers}</dd></div><div><dt>来源凭据</dt><dd>{status.deployment.source_credentials_configured ? "已配置" : "未配置"} · 凭据值不在页面显示</dd></div></dl></section>
        </> : <>
          <section className="section"><h2>自动运行</h2><div className="automation-list">{[["自动买入", overview.automation.buy], ["自动卖出", overview.automation.sell]].map(([name, enabled]) => <div key={String(name)}><span>{name}</span><strong className={enabled ? "positive" : "neutral"}>{enabled ? "已开启" : "已关闭"}</strong></div>)}</div><p className="section-description">首次启动及每次重启后均关闭。人工操作同样遵守交易约束。</p></section>
          <section className="section"><div className="section-heading"><div><h2>最近任务</h2><p>任务接收、券商受理和实际成交分别确认。</p></div><Button disabled={submitting} onClick={() => void checkStatus()}>{submitting ? "正在接收…" : pendingRequest ? "查询原检查任务" : "检查系统状态"}</Button></div>
            {overview.recent_tasks.length === 0 ? <div className="empty-state"><Activity size={28} aria-hidden="true" /><h3>尚无任务记录</h3><p>可以先检查系统状态。后续人工和自动操作的进度都会保存在这里。</p></div> : <div className="task-list">{overview.recent_tasks.map(task => <button key={task.operation_id} onClick={() => void queryTask(task.operation_id)} className="task-row"><span><strong>{actionNames[task.action] ?? task.action}</strong><small>{new Date(task.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })} · 配置 v{task.configuration_version}</small></span><span className={task.status === "completed" ? "positive" : "neutral"}>{taskStates[task.status]}</span></button>)}</div>}
            {selectedTask && <div className="task-detail" aria-live="polite"><div><h3>{actionNames[selectedTask.action] ?? selectedTask.action} · {taskStates[selectedTask.status]}</h3><Button variant="outline" onClick={() => void queryTask(selectedTask.operation_id)}>查询进度</Button></div><p>{selectedTask.message}</p><p className="operation-id">操作标识：{selectedTask.operation_id}</p></div>}
          </section>
        </>}
        <footer className="page-footer">配置 v{overview.configuration_version}<span>本机管理可用 · 交易能力尚未验收</span></footer>
      </>}
      </>}
    </main>
  </div>;
}
