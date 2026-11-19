import { type AutomationView, type SystemStatus } from "../api";
import { useResource } from "../data";
import { time } from "../format";
import { ErrorBanner, Icon, Loading, Notice, PageHeader, StatusMark } from "../ui";

const capabilityNames: Record<string, string> = {
  management: "本机管理",
  trading: "交易终端",
  sources: "选股来源",
  markets: "市场准入",
};

const sourceStates: Record<string, string> = {
  valid: "数据有效",
  missing_dates: "缺日，无法确认",
  empty: "尚无缓存",
  stale: "缓存已过期",
  conflict: "日期冲突，待核对",
};

export default function Status() {
  const status = useResource<SystemStatus>("/api/status", { intervalMs: 15000 });
  const automation = useResource<AutomationView>("/api/automation", { intervalMs: 30000 });
  const data = status.data;
  const auto = automation.data;

  return (
    <>
      <PageHeader
        title="系统状态"
        meta="连接诊断与能力准入；页面不刷新原证据时间"
        actions={
          <button className="btn" onClick={() => void Promise.all([status.refresh(), automation.refresh()])} type="button">
            <Icon name="refresh" size={14} />
            刷新
          </button>
        }
      />
      {status.error ? <ErrorBanner message={status.error} onRetry={() => void status.refresh()} /> : null}
      {status.loading && !data ? <Loading label="正在读取系统状态" /> : null}

      {data ? (
        <>
          {data.terminal.state !== "available" ? (
            <Notice tone="warn" title="交易终端当前不可用">
              {data.terminal.message} 缺少连接或能力时，相关发送与撤单会被阻止。
            </Notice>
          ) : null}
          <div className="mt-3 grid gap-3 xl:grid-cols-2">
            <section className="sheet">
              <div className="sheet-heading">
                <h2>能力准入</h2>
                <span>4 项</span>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>能力</th>
                    <th>状态</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.capabilities).map(([key, capability]) => (
                    <tr key={key}>
                      <td className="name">{capabilityNames[key] ?? key}</td>
                      <td>
                        <StatusMark label={capability.available ? "可用" : "未开放"} status={capability.available ? "passed" : "waiting"} />
                      </td>
                      <td className="text-[10px] text-muted">{capability.message}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>

            <section className="sheet">
              <div className="sheet-heading">
                <h2>交易终端</h2>
              </div>
              <div className="px-4 py-3 text-[11px]">
                <div className="flex items-center justify-between gap-2">
                  <span>{data.terminal.message}</span>
                  <StatusMark label={data.terminal.state === "available" ? "可用" : "待查询"} status={data.terminal.state === "available" ? "passed" : "waiting"} />
                </div>
                <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[10px]">
                  <dt className="text-muted">最近成功</dt>
                  <dd className="mono">{data.terminal.last_success ? time(data.terminal.last_success) : "尚未查询"}</dd>
                  <dt className="text-muted">账户可用</dt>
                  <dd className="mono">{data.terminal.available_cash_yuan ? `¥${data.terminal.available_cash_yuan}` : "—"}</dd>
                  <dt className="text-muted">运行模式</dt>
                  <dd>{data.deployment.mode === "simulation" ? "模拟" : "生产"}</dd>
                </dl>
              </div>
            </section>
          </div>

          {data.market_data ? (
            <section className="sheet mt-3">
              <div className="sheet-heading">
                <h2>交易日历与历史行情</h2>
                <span>{data.market_data.calendar_contract}</span>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>数据</th>
                    <th>来源</th>
                    <th>状态</th>
                    <th>覆盖</th>
                    <th className="num">缓存行</th>
                    <th>最近成功</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {(["calendar", "history"] as const).map((key) => {
                    const source = data.market_data?.[key];
                    if (!source) return null;
                    return (
                      <tr key={key}>
                        <td className="name">{key === "calendar" ? "交易日历" : "历史日线"}</td>
                        <td className="code text-[10px]">{source.source}</td>
                        <td>
                          <StatusMark label={sourceStates[source.state] ?? source.state} status={source.state === "valid" || source.state === "cached" ? "passed" : "waiting"} />
                        </td>
                        <td className="mono text-[10px]">
                          {source.coverage_start && source.coverage_end ? `${source.coverage_start} 至 ${source.coverage_end}` : "尚无覆盖"}
                        </td>
                        <td className="num">{source.cached_rows}</td>
                        <td className="mono text-[10px]">{source.last_success ? time(source.last_success) : "尚未成功"}</td>
                        <td className="max-w-[32ch] truncate text-[10px] text-muted" title={source.message}>
                          {source.message}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                价格 {data.market_data.units.price} · 成交量 {data.market_data.units.volume} · 成交额 {data.market_data.units.amount}；不复权日线与 preclose 保留原始证据。
              </div>
            </section>
          ) : null}

          <section className="sheet mt-3">
            <div className="sheet-heading">
              <h2>自动授权</h2>
              <span>{auto ? `${auto.scopes?.filter((scope) => scope.enabled).length ?? 0} 个范围启用` : "读取中"}</span>
            </div>
            {automation.error ? <ErrorBanner message={automation.error} onRetry={() => void automation.refresh()} /> : null}
            {auto ? (
              <>
                <div className="grid gap-3 border-b border-rule px-4 py-3 md:grid-cols-3">
                  <div>
                    <div className="mono text-[9px] text-muted">自动买入</div>
                    <div className="mt-1 text-[15px] font-semibold">{auto.buy ? "开" : "关"}</div>
                  </div>
                  <div>
                    <div className="mono text-[9px] text-muted">自动卖出</div>
                    <div className="mt-1 text-[15px] font-semibold">{auto.sell ? "开" : "关"}</div>
                  </div>
                  <div>
                    <div className="mono text-[9px] text-muted">独立跟踪委托</div>
                    <div className="mt-1 text-[15px] font-semibold">{auto.order_tracking ? "开" : "关"}</div>
                  </div>
                </div>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>侧</th>
                      <th>股池 / 组合</th>
                      <th>选股方案</th>
                      <th>轮询</th>
                      <th>授权</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(auto.scopes ?? []).map((scope) => (
                      <tr key={`${scope.side}-${scope.pool_id}-${scope.combination_id ?? ""}`}>
                        <td>{scope.side === "sell" ? "卖出" : "买入"}</td>
                        <td>
                          <span className="code">{scope.pool_name}</span>
                          {scope.combination_id ? <span className="mono ml-2 text-[9px] text-muted">{scope.combination_id}</span> : null}
                        </td>
                        <td className="text-[10px]">{scope.selection_plan ?? "—"}</td>
                        <td>{scope.polling_enabled ? <StatusMark status="passed" label="参加" /> : <span className="marker">停用</span>}</td>
                        <td>{scope.enabled ? <StatusMark status="passed" label="已授权" /> : <span className="marker">未授权</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                  自动授权在首次、重启及恢复后关闭；开启须预览当前范围并明确确认。关闭自动开关不会自动撤单。
                </div>
              </>
            ) : null}
          </section>
        </>
      ) : null}
    </>
  );
}
