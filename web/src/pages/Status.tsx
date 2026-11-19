import { type AutomationView, type SystemStatus, type TerminalStatus } from "../api";
import { useResource } from "../data";
import { time } from "../format";
import TerminalDiagnostics, { terminalStateView } from "../TerminalDiagnostics";
import { ErrorBanner, Icon, Loading, PageHeader, StatusMark } from "../ui";

const capabilityNames: Record<string, string> = {
  management: "本机管理",
  trading: "终端账户查询",
  sources: "选股来源",
  markets: "交易日历缓存",
};

function capabilityView(
  key: string,
  capability: { available: boolean; message: string },
  terminal: TerminalStatus,
  calendarState?: string,
): { label: string; status: string } {
  if (key === "trading") {
    return terminal.query_available ? { label: "可查询", status: "passed" } : terminalStateView(terminal.state);
  }
  if (key === "markets") {
    return capability.available
      ? { label: "已缓存", status: "passed" }
      : { label: sourceStates[calendarState ?? "empty"] ?? "缓存不可用", status: "waiting" };
  }
  if (key === "sources") {
    return capability.available ? { label: "已配置", status: "passed" } : { label: "未配置", status: "waiting" };
  }
  return capability.available ? { label: "可用", status: "passed" } : { label: "不可用", status: "failed" };
}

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
        meta="终端与数据源诊断；页面刷新只读取本机记录和缓存，不触发终端查询"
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
          <div className="mt-3 grid gap-3 xl:grid-cols-2">
            <section className="sheet">
              <div className="sheet-heading">
                <h2>本机组件</h2>
                <span>4 项</span>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>组件</th>
                    <th>状态</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.capabilities).map(([key, capability]) => {
                    const view = capabilityView(key, capability, data.terminal, data.market_data?.calendar.state);
                    return (
                      <tr key={key}>
                        <td className="name">{capabilityNames[key] ?? key}</td>
                        <td>
                          <StatusMark label={view.label} status={view.status} />
                        </td>
                        <td className="max-w-[32ch] whitespace-normal! break-words text-[10px] text-muted">
                          {capability.message}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                交易日历行只反映本机缓存，不是交易准入；发送与撤单仍按每次操作校验。运行模式：
                {data.deployment.mode === "simulation" ? "模拟" : "生产"}。
              </div>
            </section>

            <TerminalDiagnostics terminal={data.terminal} onSettled={() => void status.refresh()} />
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
