import { useQuery } from "@tanstack/react-query";
import { ArrowUpRight, ChevronDown } from "lucide-react";
import { useState, type ReactNode } from "react";

import { backtestDecisionsQueryOptions } from "@/shared/api/queries";
import type {
  BacktestAssumptionsSummary,
  BacktestDecision,
  BacktestReportDetail,
  ListBacktestDecisionsQuery,
} from "@/shared/api/resources";
import { SecurityLabel } from "@/shared/components/security-label";
import { unsignedRatioPercent } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { ErrorBanner } from "@/shared/ui/banner";
import { Card, CardHeader } from "@/shared/ui/card";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";

export type DecisionTrace = {
  detail: BacktestReportDetail;
  onOpenDecision: (decision: BacktestDecision) => void;
};

const labels = {
  today: "当日调整",
  persistent: "长期调整",
  reset: "到期恢复",
  blocked: "仓位拦截",
  skip: "规划跳过",
};

function DecisionRows({
  trace,
  filters,
}: {
  trace: DecisionTrace;
  filters: ListBacktestDecisionsQuery;
}) {
  const { detail, onOpenDecision } = trace;
  const planning = filters.category === "planning";
  const reportId = detail.summary.report_id;
  const page = usePagination({
    scopeKey: JSON.stringify([reportId, filters]),
    initialPageSize: planning ? 5 : 50,
  });
  const query = useQuery(backtestDecisionsQueryOptions(reportId, {
    ...filters,
    offset: page.offset,
    limit: page.pageSize,
  }));
  if (query.isError) return <ErrorBanner error={query.error} />;
  if (!query.data?.items.length) {
    return <p className="p-3 text-xs text-muted-foreground">{query.isPending ? "加载中…" : "暂无记录"}</p>;
  }
  const unitName = (row: BacktestDecision) =>
    detail.locked_config.units.find((unit) => unit.unit_id === row.unit_id)?.name ?? row.unit_id;
  const source = (row: BacktestDecision) => (
    <button
      type="button"
      className="cursor-pointer font-medium text-primary hover:underline"
      onClick={() => onOpenDecision(row)}
    >
      第 {row.source.sequence} 轮<ArrowUpRight className="inline size-3" aria-hidden />
    </button>
  );
  const { items, total } = query.data;
  return (
    <>
      {planning ? (
        <div className="divide-y divide-border-soft border-t border-border-soft">
          {items.map((row, index) => (
            <div key={index} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1.5">
              {source(row)}
              <span className="font-mono text-muted-foreground">{row.trading_date}</span>
              <span>{unitName(row)}</span>
              {row.security && <SecurityLabel security={row.security} />}
              {!filters.entry_id && <span>{row.source.workflow_name} / {row.source.entry_name}</span>}
            </div>
          ))}
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-auto">
          <DataTable aria-label="仓位调整与拦截" containerClassName="overflow-visible" className="max-2xl:[&_td]:px-2 max-2xl:[&_th]:px-2">
            <DataTableHeader>
              <tr>
                {["生效日", "交易单元", "事件", "上限变化 / 证券", "原因", "工作流 / 入口", "来源轮次"].map((label) => (
                  <DataTableHead key={label}>{label}</DataTableHead>
                ))}
              </tr>
            </DataTableHeader>
            <DataTableBody>
              {items.map((row, index) => (
                <DataTableRow key={index}>
                  <DataTableCell>{row.trading_date}</DataTableCell>
                  <DataTableCell>{unitName(row)}</DataTableCell>
                  <DataTableCell className={row.kind === "blocked" ? "text-warn-fg" : undefined}>
                    {labels[row.kind]}
                  </DataTableCell>
                  <DataTableCell>
                    {row.security ? <SecurityLabel security={row.security} /> : (
                      <span className="font-mono tabular-nums">
                        {unsignedRatioPercent(row.previous_limit)} → {unsignedRatioPercent(row.applied_limit)}
                      </span>
                    )}
                  </DataTableCell>
                  <DataTableCell className="max-w-64 whitespace-normal">{row.reason}</DataTableCell>
                  <DataTableCell>{row.source.workflow_name} / {row.source.entry_name}</DataTableCell>
                  <DataTableCell>{source(row)}</DataTableCell>
                </DataTableRow>
              ))}
            </DataTableBody>
          </DataTable>
        </div>
      )}
      {total > page.pageSize && (
        <PaginationBar
          density="compact"
          page={page.page}
          pageSize={page.pageSize}
          total={total}
          onPageChange={page.setPage}
        />
      )}
    </>
  );
}

export function LimitDecisions({
  trace,
  unitId,
  aside,
}: {
  trace: DecisionTrace;
  unitId?: string;
  aside: ReactNode;
}) {
  const [category, setCategory] = useState<"limits" | "changes" | "blocked">("limits");
  return (
    <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            仓位调整与拦截
            <ToggleGroup value={[category]} aria-label="仓位事件筛选" onValueChange={([value]) => {
              if (value === "limits" || value === "changes" || value === "blocked") setCategory(value);
            }}>
              <ToggleGroupItem value="limits" className="h-6 px-2 text-2xs">全部</ToggleGroupItem>
              <ToggleGroupItem value="changes" className="h-6 px-2 text-2xs">调整与恢复</ToggleGroupItem>
              <ToggleGroupItem value="blocked" className="h-6 px-2 text-2xs">仓位拦截</ToggleGroupItem>
            </ToggleGroup>
          </>
        }
        aside={aside}
      />
      <DecisionRows trace={trace} filters={{ category, unit_id: unitId }} />
    </Card>
  );
}

export function PlanningSkips({
  assumptions,
  trace,
}: {
  assumptions: BacktestAssumptionsSummary;
  trace?: DecisionTrace;
}) {
  const [choice, setChoice] = useState("all");
  const [expanded, setExpanded] = useState<string | null>(null);
  const entries = assumptions.entry_activity.filter((row) => row.skips > 0);
  const entry = choice === "all" ? undefined : entries[Number(choice)];
  const reasons = entry?.skip_reasons ?? assumptions.planning_skip_reasons;
  const count = entry?.skips ?? assumptions.planning_skip_count;
  const options: Record<string, string> = { all: "全部入口" };
  entries.forEach((item, index) => {
    options[index] = item.workflow_name + " / " + item.entry_name;
  });
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <span className="font-medium text-warn-fg">规划跳过原因（共 {count} 次）</span>
        {entries.length > 0 && (
          <div className="max-w-full min-w-0 basis-44">
            <Select items={options} value={choice} onValueChange={(value) => {
              setChoice(value ?? "all");
              setExpanded(null);
            }}>
              <SelectTrigger size="sm" aria-label="按入口查看跳过原因"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="all">全部入口</SelectItem>
                {entries.map((_, index) => (
                  <SelectItem key={index} value={String(index)}>{options[index]}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        )}
      </div>
      <ul aria-label="规划跳过原因列表" className="divide-y divide-border-soft/75 rounded-lg border border-warn-border/60 bg-inset/35 px-3 text-2xs text-body">
        {reasons.map((item) => {
          const open = expanded === item.reason;
          const label = (
            <>
              <span className="min-w-0 flex-1 break-words">{item.reason}</span>
              <span className="shrink-0 font-mono text-warn-fg tabular-nums">×{item.count}</span>
            </>
          );
          return (
            <li key={item.reason}>
              {trace ? (
                <button
                  type="button"
                  aria-expanded={open}
                  onClick={() => setExpanded(open ? null : item.reason)}
                  className="flex w-full cursor-pointer items-center gap-2 py-1.5 text-left hover:text-primary"
                >
                  {label}
                  <ChevronDown className={cn("size-3 shrink-0", open && "rotate-180")} aria-hidden />
                </button>
              ) : <div className="flex gap-3 py-1.5">{label}</div>}
              {trace && open && (
                <DecisionRows trace={trace} filters={{
                  category: "planning",
                  workflow_id: entry?.workflow_id,
                  entry_id: entry?.entry_id,
                  reason: item.reason,
                }} />
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
