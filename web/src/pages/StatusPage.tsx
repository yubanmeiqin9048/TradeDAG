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
  Page,
  PageHeader,
  Panel,
  StateDot,
  StatusPill,
  TableSkeleton,
  TableWrap,
  useToast,
} from "../components/ui";
import { countBadgeClass, cx, summaryCellClass, summaryLabelClass, summaryValueClass, tableClass } from "../lib/styles";

// 汇总格沿用旧 .summary-cell：浅底、细边框、标签 10px、数值 19px 等宽数字。
const SUMMARY_VALUE_CLASS = cx(summaryValueClass, "text-[19px]");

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
    <Page>
      <PageHeader
        title="系统状态"
        description="逐服务展示最近一次可验证的证据与脱敏原因；不以系统总门禁代替单项状态。"
        meta={
          <>
            <span>已配置 ≠ 可用</span>
            <span>调度可用 ≠ 交易窗口开放</span>
            <span>授权在运行台单独表达</span>
          </>
        }
        actions={
          <Button
            icon="refresh"
            onClick={refreshStatus}
            loading={refresh.pending}
            disabled={refresh.pending}
          >
            重新检查
          </Button>
        }
      />

      {refresh.error ? (
        <div className="mb-3.5">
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
          <div className="mb-4 grid grid-cols-5 gap-2 max-[1199px]:grid-cols-3">
            <div className={summaryCellClass}>
              <span className={summaryLabelClass}>可用</span>
              <b className={SUMMARY_VALUE_CLASS}>{available}</b>
            </div>
            <div className={summaryCellClass}>
              <span className={summaryLabelClass}>受限</span>
              <b className={cx(SUMMARY_VALUE_CLASS, limited > 0 && "text-warning")}>{limited}</b>
            </div>
            <div className={summaryCellClass}>
              <span className={summaryLabelClass}>失败</span>
              <b className={cx(SUMMARY_VALUE_CLASS, failed > 0 && "text-danger")}>{failed}</b>
            </div>
            <div className={summaryCellClass}>
              <span className={summaryLabelClass}>未知</span>
              <b className={cx(SUMMARY_VALUE_CLASS, unknown > 0 && "text-warning")}>{unknown}</b>
            </div>
            <div className={summaryCellClass}>
              <span className={summaryLabelClass}>市场日历</span>
              <b className="block mt-px font-num text-[16px] font-semibold tracking-[-0.02em] tabular-nums">
                {calendar ? SERVICE_STATE_LABELS[calendar.state] : "未读取"}
              </b>
            </div>
          </div>

          <Panel
            title="服务证据"
            subtitle="最近检查时间与原因均为脱敏后的记录。"
            actions={<span className={countBadgeClass}>{services.length}</span>}
            flush
            className="min-w-0"
          >
            <TableWrap>
              <table className={tableClass}>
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
                          <span className="flex items-center gap-1.5 font-semibold">
                            <StateDot tone={entry ? SERVICE_TONES[entry.state] : "unknown"} />
                            {SERVICE_LABELS[name]}
                            <span className="font-code text-micro font-normal text-muted">{name}</span>
                          </span>
                        </td>
                        <td>
                          <StatusPill tone={entry ? SERVICE_TONES[entry.state] : "unknown"}>
                            {entry ? SERVICE_STATE_LABELS[entry.state] : "未读取"}
                          </StatusPill>
                        </td>
                        <td>{entry?.checked_at ? formatDateTime(entry.checked_at) : "未检查"}</td>
                        <td className="max-w-[60ch] text-meta text-muted">{entry?.reason ?? "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </TableWrap>
          </Panel>

          <div className="mt-3 max-w-[90ch] text-micro leading-[1.6] text-muted">
            状态只说明最近检查看到的事实：来源受限或终端受限时仍可查看本地数据；调度可用不代表当前处于交易窗口；核对可用不代表某张原单已经有足够证据。
          </div>
        </>
      )}
    </Page>
  );
}
