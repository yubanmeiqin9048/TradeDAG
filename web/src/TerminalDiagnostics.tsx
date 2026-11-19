import type { TerminalFeatureStatus, TerminalStatus } from "./api";
import { useOperation } from "./data";
import { money, statusText, time } from "./format";
import { Link } from "./router";
import { ErrorBanner, Icon, Notice, StatusMark } from "./ui";

interface StateView {
  label: string;
  status: string;
}

const stateViews: Record<string, StateView> = {
  available: { label: "观测有效", status: "passed" },
  partial: { label: "查询不完整", status: "uncomputable" },
  not_queried: { label: "待查询", status: "waiting" },
  stale: { label: "观测过期", status: "waiting" },
  busy: { label: "忙碌", status: "pending" },
  unavailable: { label: "查询失败", status: "failed" },
  stopped: { label: "会话停止", status: "failed" },
  unconfigured: { label: "未配置", status: "pending" },
};

export function terminalStateView(state: string): StateView {
  return stateViews[state] ?? { label: state, status: "waiting" };
}

const featureNames: Record<string, string> = {
  buy: "买入",
  sell: "卖出",
  cancel: "撤单",
  funds: "资金",
  positions: "持仓",
  orders: "委托",
  fills: "成交",
  history: "历史",
};

function featureName(feature: string): string {
  return featureNames[feature] ?? feature;
}

function featureView(terminal: TerminalStatus, item: TerminalFeatureStatus): StateView {
  if (!item.supported) return { label: "不支持", status: "pending" };
  if (item.available) return { label: "可用", status: "passed" };
  if (terminal.state === "partial") return { label: "缺证据", status: "uncomputable" };
  if (terminal.state === "available") return { label: "本次未取得", status: "uncomputable" };
  return terminalStateView(terminal.state);
}

/**
 * 账户资金只在最近一次观测仍新鲜时展示，历史成功时间不受观测过期影响。
 */
function accountText(terminal: TerminalStatus): string {
  if (!terminal.account_fresh) {
    return terminal.last_success ? "账户观测已过期，不展示余额" : "尚无完整账户证据，不展示余额";
  }
  return terminal.available_cash_yuan !== null ? money(terminal.available_cash_yuan) : "本次观测未含可用资金";
}

function lastSuccessText(terminal: TerminalStatus): string {
  return terminal.last_success ? time(terminal.last_success) : "尚无成功查询";
}

interface TerminalDiagnosticsProps {
  terminal: TerminalStatus;
  /** full 展示完整查询项表；compact 用于委托页的单行诊断。 */
  mode?: "full" | "compact";
  /** 只读查询任务结束后刷新页面数据；不触发其他终端动作。 */
  onSettled?: () => void;
}

export default function TerminalDiagnostics({ terminal, mode = "full", onSettled }: TerminalDiagnosticsProps) {
  const operation = useOperation(() => onSettled?.());
  const state = terminalStateView(terminal.state);
  const unavailable = terminal.features.filter((item) => item.supported && !item.available);

  function queryAccount() {
    void operation.start("terminal-status-check", { action: "status_check" });
  }

  const queryButton = (
    <button className="btn btn--quiet px-0" disabled={operation.busy} onClick={queryAccount} type="button">
      <Icon name="refresh" size={13} />
      {operation.busy ? "正在查询…" : "查询账户"}
    </button>
  );

  return (
    <div className="min-w-0 space-y-2">
      {operation.error ? <ErrorBanner message={operation.error} onRetry={queryAccount} /> : null}
      {operation.task && !operation.busy ? (
        <Notice tone={operation.task.status === "completed" ? "info" : "warn"} title={`账户查询${statusText(operation.task.status)}`}>
          {operation.task.message}
        </Notice>
      ) : null}
      {mode === "full" ? (
        <section className="sheet">
          <div className="sheet-heading">
            <h2>交易终端</h2>
            <StatusMark label={state.label} status={state.status} />
          </div>
          <div className="border-b border-rule px-4 py-3 text-[11px]">
            <div>{terminal.message}</div>
            <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[10px]">
              <dt className="text-muted">最近成功</dt>
              <dd className="mono">{lastSuccessText(terminal)}</dd>
              <dt className="text-muted">账户可用资金</dt>
              <dd className="mono">{accountText(terminal)}</dd>
            </dl>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              {queryButton}
              <Link className="text-[11px]" href="/settings">
                去设置
              </Link>
              <span className="text-[10px] text-muted">只读查询，不发送委托；页面刷新不触发终端窗口。</span>
            </div>
          </div>
          <table className="data-table">
            <thead>
              <tr>
                <th>能力</th>
                <th>状态</th>
                <th>原因</th>
              </tr>
            </thead>
            <tbody>
              {terminal.features.map((item) => {
                const view = featureView(terminal, item);
                return (
                  <tr key={item.feature}>
                    <td className="name">{featureName(item.feature)}</td>
                    <td>
                      <StatusMark label={view.label} status={view.status} />
                    </td>
                    <td className="max-w-[32ch] whitespace-normal! break-words text-[10px] text-muted">
                      {item.reason || "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
            观测仅在最近五秒内视为当前，最近成功保留历史记录；发送与撤单仍按本次账户、日期和市场规则校验。
          </div>
        </section>
      ) : (
        <div
          className={`border bg-panel px-3 py-2 text-[11px] ${
            terminal.query_available ? "border-rule" : "border-amber text-amber"
          }`}
        >
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <StatusMark label={`终端${state.label}`} status={state.status} />
            <span
              className={`min-w-0 flex-1 ${terminal.query_available ? "text-muted" : ""}`}
              title={terminal.message}
            >
              {terminal.message}
            </span>
            {queryButton}
            <Link className="text-[11px]" href="/settings">
              去设置
            </Link>
          </div>
          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted">
            <span>最近成功 {lastSuccessText(terminal)}</span>
            <span>{accountText(terminal)}</span>
            {unavailable.map((item) => (
              <span key={item.feature} title={item.reason}>
                {featureName(item.feature)} {featureView(terminal, item).label}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
