import { useState } from "react";

import type { BacktestScopePerformance } from "@/shared/api/resources";
import { SecurityLabel } from "@/shared/components/security-label";
import { shares, unsignedRatioPercent } from "@/shared/lib/format";
import { PaginationBar, paginateItems, usePagination } from "@/shared/ui/pagination";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";

const views = {
  security: "分证券",
  asset: "分品种",
  impediments: "阻因排名",
};

type View = keyof typeof views;
type ExecutionRow =
  | BacktestScopePerformance["analysis"]["execution_by_security"][number]
  | { asset: string; execution: BacktestScopePerformance["analysis"]["execution"] };

export function ExecutionBreakdown({ scope }: { scope: BacktestScopePerformance }) {
  const [view, setView] = useState<View>("security");
  const { execution_by_security, execution_by_asset, impediments } = scope.analysis;
  const rows: ExecutionRow[] = view === "asset"
    ? Object.entries(execution_by_asset).map(([asset, execution]) => ({ asset, execution }))
    : execution_by_security;
  const ranking = view === "impediments";
  const total = ranking ? impediments.length : rows.length;
  const scopeKey = scope.scope_id + ":" + view;
  const { page, pageSize, setPage } = usePagination({
    initialPageSize: 15,
    scopeKey,
    resetDeps: [total],
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="flex flex-none items-center gap-3 px-3 py-1.5">
        <ToggleGroup<View>
          aria-label="成交质量分组"
          value={[view]}
          onValueChange={([next]) => {
            if (next) setView(next);
          }}
        >
          {Object.entries(views).map(([value, label]) => (
            <ToggleGroupItem key={value} value={value} className="h-6 px-2.5 text-2xs">
              {label}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        {ranking && <span className="text-2xs text-muted-foreground">仅计有未成交余量的原单</span>}
      </div>
      <div key={scopeKey + ":" + page} className="min-h-0 flex-1 overflow-auto">
        {total === 0 ? (
          <p className="px-4 py-3 text-xs text-muted-foreground">
            {ranking ? "无未成交余量" : "暂无委托记录"}
          </p>
        ) : (
          <DataTable
            aria-label={ranking ? "阻因排名" : views[view] + "成交质量"}
            containerClassName="overflow-visible"
            className="[&_td]:h-8 [&_td]:px-2 [&_th]:px-2"
          >
            {ranking ? (
              <>
                <DataTableHeader>
                  <tr>
                    <DataTableHead>末次阻因</DataTableHead>
                    <DataTableHead numeric>原单数</DataTableHead>
                    <DataTableHead numeric>其中部分成交</DataTableHead>
                    <DataTableHead numeric>未成交数量（股/份）</DataTableHead>
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {paginateItems(impediments, page, pageSize).map((row) => (
                    <DataTableRow key={row.reason ?? "unknown"}>
                      <DataTableCell>{row.reason ?? "缺乏证据"}</DataTableCell>
                      <DataTableCell numeric>{row.order_count}</DataTableCell>
                      <DataTableCell numeric>{row.partial_count}</DataTableCell>
                      <DataTableCell numeric>{shares(row.unfilled_shares)}</DataTableCell>
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </>
            ) : (
              <>
                <DataTableHeader>
                  <tr>
                    <DataTableHead>{view === "asset" ? "品种" : "证券"}</DataTableHead>
                    <DataTableHead numeric>原单</DataTableHead>
                    <DataTableHead numeric>全成</DataTableHead>
                    <DataTableHead numeric>部分成交</DataTableHead>
                    <DataTableHead numeric>零成交</DataTableHead>
                    <DataTableHead numeric>数量成交率</DataTableHead>
                    <DataTableHead numeric>原单有成交率</DataTableHead>
                    <DataTableHead numeric>平均完成度</DataTableHead>
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {paginateItems(rows, page, pageSize).map((row) => {
                    const { execution } = row;
                    const key = "security" in row ? row.security.market + row.security.code : row.asset;
                    return (
                      <DataTableRow key={key}>
                        <DataTableCell>
                          {"security" in row ? (
                            <SecurityLabel security={row.security} />
                          ) : row.asset === "etf" ? "场内 ETF" : "普通股票"}
                        </DataTableCell>
                        <DataTableCell numeric>{execution.submitted_order_count}</DataTableCell>
                        <DataTableCell numeric>{execution.fully_filled_count}</DataTableCell>
                        <DataTableCell numeric>{execution.partial_count}</DataTableCell>
                        <DataTableCell numeric>{execution.unfilled_count}</DataTableCell>
                        <DataTableCell numeric>{unsignedRatioPercent(execution.fill_rate)}</DataTableCell>
                        <DataTableCell numeric>{unsignedRatioPercent(execution.order_fill_rate)}</DataTableCell>
                        <DataTableCell numeric>{unsignedRatioPercent(execution.mean_completion_rate)}</DataTableCell>
                      </DataTableRow>
                    );
                  })}
                </DataTableBody>
              </>
            )}
          </DataTable>
        )}
      </div>
      {total > pageSize && (
        <PaginationBar
          className="flex-none"
          density="compact"
          page={page}
          pageSize={pageSize}
          total={total}
          onPageChange={setPage}
        />
      )}
    </div>
  );
}
