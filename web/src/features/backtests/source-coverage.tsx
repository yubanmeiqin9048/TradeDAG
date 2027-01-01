import { ChevronRight } from "lucide-react";

import type { BacktestReportDetail } from "@/shared/api/resources";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/shared/ui/collapsible";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";

export function SourceCoverage({
  assumptions,
}: {
  assumptions: NonNullable<BacktestReportDetail["assumptions"]>;
}) {
  const rows = assumptions.source_coverage;
  if (rows.length === 0) return null;

  const reads = rows.reduce((sum, row) => sum + row.read_count, 0);
  const missing = rows.reduce((sum, row) => sum + row.missing_count, 0);
  const showApproximate = rows.some((row) => row.approximate_count > 0);

  return (
    <Collapsible className="min-w-0 overflow-hidden rounded-lg border border-border-soft bg-inset/35 text-2xs text-body">
      <CollapsibleTrigger className="group flex w-full cursor-pointer flex-wrap items-center gap-1.5 px-2.5 py-2 text-left hover:bg-overlay/[.025] focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset">
        <ChevronRight aria-hidden className="size-3 shrink-0 transition-transform group-data-panel-open:rotate-90" />
        <span className="font-medium">选股来源</span>
        <span className="text-muted-foreground tabular-nums">读取 {reads} 次（含缓存与重试）</span>
        {missing > 0 && <span className="ml-auto text-fail-fg tabular-nums">历史缺数 {missing}</span>}
      </CollapsibleTrigger>
      <CollapsibleContent className="border-t border-border-soft">
        <DataTable
          aria-label="选股来源读取次数"
          containerClassName="max-h-48 overflow-auto"
          className="text-2xs tabular-nums [&_td]:px-1.5 [&_th]:h-7 [&_th]:px-1.5 [&_tr>:first-child]:pl-2.5 [&_tr>:last-child]:pr-2.5"
        >
          <DataTableHeader>
            <tr>
              <DataTableHead>来源 / 策略</DataTableHead>
              <DataTableHead numeric>读取</DataTableHead>
              <DataTableHead numeric>有结果</DataTableHead>
              <DataTableHead numeric>空名单</DataTableHead>
              <DataTableHead numeric>未发布</DataTableHead>
              <DataTableHead numeric>缺数</DataTableHead>
              <DataTableHead numeric>错误</DataTableHead>
              {showApproximate && <DataTableHead numeric>近似</DataTableHead>}
            </tr>
          </DataTableHeader>
          <DataTableBody>
            {rows.map((row) => {
              const source = `${row.plugin_id}/${row.strategy_id}`;
              return (
                <DataTableRow key={source}>
                  <DataTableCell title={`${row.strategy_name} · ${source}`}>
                    <div className="max-w-28 truncate">{row.strategy_name}</div>
                    <div className="max-w-28 truncate text-faint">{source}</div>
                  </DataTableCell>
                  <DataTableCell numeric>{row.read_count}</DataTableCell>
                  <DataTableCell numeric>{row.result_count}</DataTableCell>
                  <DataTableCell numeric>{row.empty_count}</DataTableCell>
                  <DataTableCell numeric>{row.pending_count}</DataTableCell>
                  <DataTableCell numeric className={row.missing_count ? "text-fail-fg" : undefined}>
                    {row.missing_count}
                  </DataTableCell>
                  <DataTableCell numeric className={row.error_count ? "text-fail-fg" : undefined}>
                    {row.error_count}
                  </DataTableCell>
                  {showApproximate && <DataTableCell numeric>{row.approximate_count}</DataTableCell>}
                </DataTableRow>
              );
            })}
          </DataTableBody>
        </DataTable>
      </CollapsibleContent>
    </Collapsible>
  );
}
