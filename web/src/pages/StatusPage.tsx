import { useEffect } from "react";
import { api } from "../api/client";
import type { ServiceStatus } from "../api/types";
import { useAsync, useCommand } from "../lib/useAsync";
import { formatDateTime } from "../lib/format";
import {
  SERVICE_LABELS,
  SERVICE_ORDER,
  SERVICE_STATE_LABELS,
  SERVICE_TONES,
} from "../lib/services";
import {
  Button,
  ErrorState,
  Notice,
  StateDot,
  StatusPill,
  TableSkeleton,
  TableWrap,
  useToast,
} from "../components/ui";

export function StatusPage() {
  const toast = useToast();
  const status = useAsync<ServiceStatus[]>(() => api.admin.status(), []);
  const refresh = useCommand();

  useEffect(() => {
    const timer = window.setInterval(() => status.reload(), 30_000);
    return () => window.clearInterval(timer);
  }, [status.reload]);

  const refreshStatus = async () => {
    const result = await refresh.run(() => api.admin.refreshStatus());
    if (result.ok) {
      status.reload();
      toast.push({ tone: "success", title: "服务状态已重新检查" });
    }
  };

  const services = status.data ?? [];
  const byService = new Map(services.map((entry) => [entry.service, entry]));
  const available = services.filter((entry) => entry.state === "available").length;
  const limited = services.filter((entry) => entry.state === "limited").length;
  const failed = services.filter((entry) => entry.state === "failed").length;
  const unknown = services.filter((entry) => entry.state === "unknown").length;
  const calendar = byService.get("calendar");

  return (
    <div className="page status-page">
      <div className="page-head">
        <div>
          <h1>系统状态</h1>
          <p className="page-desc">
            逐服务展示最近一次可验证的证据与脱敏原因；不以系统总门禁代替单项状态。
          </p>
          <div className="page-meta">
            <span>已配置 ≠ 可用</span>
            <span>调度可用 ≠ 交易窗口开放</span>
            <span>授权在运行台单独表达</span>
          </div>
        </div>
        <div className="page-actions">
          <Button
            icon="refresh"
            onClick={refreshStatus}
            loading={refresh.pending}
            disabled={refresh.pending}
          >
            重新检查
          </Button>
        </div>
      </div>

      {refresh.error ? (
        <div className="status-refresh-error">
          <ErrorState error={refresh.error}>
            <Button size="sm" onClick={refresh.clear}>
              关闭
            </Button>
          </ErrorState>
        </div>
      ) : null}

      {status.error && status.data ? (
        <Notice
          tone="warning"
          title="状态可能不是最新"
          actions={
            <Button size="sm" onClick={status.reload}>
              重新读取
            </Button>
          }
        >
          {status.error instanceof Error ? status.error.message : "读取服务状态失败。"}
        </Notice>
      ) : null}

      {status.status === "loading" && !status.data ? (
        <TableSkeleton rows={6} columns={4} />
      ) : status.error && !status.data ? (
        <ErrorState error={status.error} onRetry={status.reload} />
      ) : (
        <>
          <div className="summary-grid status-summary">
            <div className="summary-cell">
              <span>可用</span>
              <b>{available}</b>
            </div>
            <div className="summary-cell">
              <span>受限</span>
              <b className={limited > 0 ? "warning" : undefined}>{limited}</b>
            </div>
            <div className="summary-cell">
              <span>失败</span>
              <b className={failed > 0 ? "danger" : undefined}>{failed}</b>
            </div>
            <div className="summary-cell">
              <span>未知</span>
              <b className={unknown > 0 ? "warning" : undefined}>{unknown}</b>
            </div>
            <div className="summary-cell">
              <span>市场日历</span>
              <b className="status-calendar-value">
                {calendar ? SERVICE_STATE_LABELS[calendar.state] : "未读取"}
              </b>
            </div>
          </div>

          <div className="panel status-table-panel">
            <div className="panel-head">
              <div className="panel-title">
                <h2>服务证据</h2>
                <p>最近检查时间与原因均为脱敏后的记录。</p>
              </div>
              <span className="count-badge">{services.length}</span>
            </div>
            <div className="panel-body is-flush">
              <TableWrap>
                <table className="table">
                  <thead>
                    <tr>
                      <th>服务</th>
                      <th>状态</th>
                      <th>最近检查</th>
                      <th>原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {SERVICE_ORDER.map((name) => {
                      const entry = byService.get(name);
                      return (
                        <tr key={name}>
                          <td>
                            <span className="status-service-name">
                              <StateDot tone={entry ? SERVICE_TONES[entry.state] : "unknown"} />
                              {SERVICE_LABELS[name]}
                              <span className="muted">{name}</span>
                            </span>
                          </td>
                          <td>
                            <StatusPill tone={entry ? SERVICE_TONES[entry.state] : "unknown"}>
                              {entry ? SERVICE_STATE_LABELS[entry.state] : "未读取"}
                            </StatusPill>
                          </td>
                          <td>{entry?.checked_at ? formatDateTime(entry.checked_at) : "未检查"}</td>
                          <td className="status-reason">{entry?.reason ?? "—"}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </TableWrap>
            </div>
          </div>

          <div className="status-footnote">
            状态只说明最近检查看到的事实：来源受限或终端受限时仍可查看本地数据；调度可用不代表当前处于交易窗口；核对可用不代表某张原单已经有足够证据。
          </div>
        </>
      )}
    </div>
  );
}
