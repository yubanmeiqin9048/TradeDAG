import { ChevronRight, Search, X } from "lucide-react";
import { Fragment, useMemo, useState } from "react";

import type { ComparedBacktestReport } from "@/shared/api/resources";
import { SecurityLabel } from "@/shared/components/security-label";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Input } from "@/shared/ui/input";
import { PaginationBar, paginateItems, usePagination } from "@/shared/ui/pagination";
import { Switch } from "@/shared/ui/switch";
import {
  DataTable,
  DataTableBody,
  DataTableCell,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
} from "@/shared/ui/table";
import { ToggleGroup, ToggleGroupItem } from "@/shared/ui/toggle-group";
import { formatPrice, roundDecimal, shares, yuan } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { SidePill } from "@/features/trading-desk/plans/helpers";
import { isEtfSecurity } from "@/features/workflow-editor/lib/graph";

import {
  buildDailyFillComparison,
  classifyFillComparison,
  presentTargetCount,
  type CommonPeriod,
  type DailyFillGroup,
  type FillComparisonItem,
  type FillDiffScope,
  type FillSideFilter,
} from "./fill-comparison-model";

export interface SeriesDotPaletteItem {
  readonly dotClass: string;
}

const FILL_DIFFERENCE_LABELS = {
  presence: "部分对象无成交",
  shares: "成交量",
  amount: "成交额",
  weighted_price: "加权均价",
  fees: "费用",
  order_count: "原单数",
  fill_count: "成交笔数",
} satisfies Record<FillComparisonItem["differences"][number], string>;

function differenceLabels(item: FillComparisonItem): string {
  return item.differences.map((key) => FILL_DIFFERENCE_LABELS[key]).join("、");
}

function comparisonName(report: ComparedBacktestReport): string {
  return report.scope_id === "portfolio"
    ? report.summary.name
    : `${report.scope_name} · ${report.summary.name}`;
}

function sideEmptyLabel(side: FillSideFilter): string {
  if (side === "buy") return "买入";
  if (side === "sell") return "卖出";
  return "";
}

function StockChip({
  item,
  reportId,
  reportIds,
  showSide,
}: {
  item: FillComparisonItem;
  reportId: string;
  reportIds: readonly string[];
  showSide: boolean;
}) {
  const aggregate = item.values[reportId];
  if (!aggregate) return null;

  const category = classifyFillComparison(item);
  const presentCount = presentTargetCount(item, reportIds);
  const unitText = isEtfSecurity(item.security) ? "份" : "股";

  const surfaceClass =
    category === "presence"
      ? "border-warn-border bg-warn-surface/65"
      : category === "value"
        ? "border-border bg-card"
        : category === "split"
          ? "border-border-soft bg-inset/50"
          : "border-border-soft/80 bg-inset/35";

  let marker = null;
  if (category === "presence") {
    marker = (
      <span className="shrink-0 font-mono text-2xs font-medium text-warn-fg tabular-nums">
        {presentCount === 1 ? "独有" : `${presentCount}/${reportIds.length}`}
      </span>
    );
  } else if (category === "value") {
    marker = <span className="shrink-0 text-2xs text-muted-foreground">量价差</span>;
  } else if (category === "split") {
    marker = <span className="shrink-0 text-2xs text-faint">仅拆分</span>;
  }

  return (
    <div
      data-diff-category={category}
      className={cn("rounded-md border px-2 py-1 text-xs leading-tight", surfaceClass)}
    >
      <div className="flex items-center justify-between gap-1.5">
        <span className="inline-flex min-w-0 items-center gap-1.5 truncate text-foreground">
          <SecurityLabel security={item.security} />
          {showSide && <SidePill side={item.side} />}
        </span>
        {marker}
      </div>
      <div className="mt-0.5 flex items-center justify-between gap-2 font-mono text-2xs text-muted-foreground tabular-nums">
        <span>
          {shares(aggregate.shares)} {unitText}
        </span>
        <span>均价 {formatPrice(aggregate.weighted_price, item.security)}</span>
      </div>
    </div>
  );
}

function DayDetailTable({
  group,
  reports,
  labels,
  palette,
}: {
  group: DailyFillGroup;
  reports: readonly ComparedBacktestReport[];
  labels: readonly string[];
  palette: readonly SeriesDotPaletteItem[];
}) {
  return (
    <div className="border-t border-border-soft bg-inset/35 px-4 py-2.5">
      <DataTable containerClassName="rounded-lg border border-border-soft bg-card overflow-x-auto" className="[&_td]:h-8">
        <DataTableHeader>
          <tr>
            <DataTableHead>证券 / 方向</DataTableHead>
            <DataTableHead>差异项</DataTableHead>
            <DataTableHead>对比对象</DataTableHead>
            <DataTableHead numeric>成交量</DataTableHead>
            <DataTableHead numeric>成交额（元）</DataTableHead>
            <DataTableHead numeric>加权均价（元）</DataTableHead>
            <DataTableHead numeric>费用（元）</DataTableHead>
            <DataTableHead numeric>原单数</DataTableHead>
            <DataTableHead numeric>成交笔数</DataTableHead>
          </tr>
        </DataTableHeader>
        {group.visibleItems.map((item) => {
          const category = classifyFillComparison(item);
          return (
            <DataTableBody
              key={[item.trading_date, item.unit_id, item.security.market, item.security.code, item.side].join(":")}
              className="border-b border-border last:border-b-0"
            >
              {reports.map((report, index) => {
                const value = item.values[report.comparison_id];
                return (
                  <DataTableRow key={report.comparison_id}>
                    {index === 0 && (
                      <>
                        <DataTableCell rowSpan={reports.length} className="py-2 align-top text-xs">
                          <div className="inline-flex items-center gap-1.5">
                            <SecurityLabel security={item.security} />
                            <SidePill side={item.side} />
                          </div>
                        </DataTableCell>
                        <DataTableCell rowSpan={reports.length} className="py-2 align-top text-xs">
                          {category === "identical" ? (
                            <Badge tone="mute">完全一致</Badge>
                          ) : item.split_only ? (
                            <Badge tone="mute">仅拆分不同 · {differenceLabels(item)}</Badge>
                          ) : category === "presence" ? (
                            <div className="max-w-44 whitespace-normal leading-snug font-medium text-warn-fg">
                              {differenceLabels(item)}
                            </div>
                          ) : (
                            <div className="max-w-44 whitespace-normal leading-snug text-muted-foreground">
                              {differenceLabels(item)}
                            </div>
                          )}
                        </DataTableCell>
                      </>
                    )}
                    <DataTableCell className="max-w-64 text-xs first:pl-3.5" title={comparisonName(report)}>
                      <span className="inline-flex max-w-full items-center gap-1.5">
                        <i
                          aria-hidden
                          className={cn("size-2 flex-none rounded-full", palette[index % palette.length]!.dotClass)}
                        />
                        <span className="truncate">{labels[index]}</span>
                      </span>
                    </DataTableCell>
                    {value ? (
                      <>
                        <DataTableCell numeric className="text-xs">
                          {shares(value.shares)}
                        </DataTableCell>
                        <DataTableCell numeric className="text-xs">
                          {yuan(value.amount)}
                        </DataTableCell>
                        <DataTableCell numeric className="text-xs">
                          {roundDecimal(value.weighted_price, 6)}
                        </DataTableCell>
                        <DataTableCell numeric className="text-xs">
                          {yuan(value.fees)}
                        </DataTableCell>
                        <DataTableCell numeric className="text-xs">
                          {value.order_count}
                        </DataTableCell>
                        <DataTableCell numeric className="text-xs">
                          {value.fill_count}
                        </DataTableCell>
                      </>
                    ) : (
                      <DataTableCell colSpan={6} className="text-center text-xs text-faint">
                        无成交
                      </DataTableCell>
                    )}
                  </DataTableRow>
                );
              })}
            </DataTableBody>
          );
        })}
      </DataTable>
    </div>
  );
}

export function FillComparisonSection({
  reports,
  labels,
  period,
  range,
  palette,
}: {
  reports: readonly ComparedBacktestReport[];
  labels: readonly string[];
  period: CommonPeriod;
  range: string;
  palette: readonly SeriesDotPaletteItem[];
}) {
  const [sideFilter, setSideFilter] = useState<FillSideFilter>("buy");
  const [onlyDiffs, setOnlyDiffs] = useState(false);
  const [diffScope, setDiffScope] = useState<FillDiffScope>("presence");
  const [symbolQuery, setSymbolQuery] = useState("");
  const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(() => new Set());

  const reportIds = useMemo(() => reports.map((report) => report.comparison_id), [reports]);
  const comparison = useMemo(
    () =>
      buildDailyFillComparison(period.fill_comparisons, reportIds, {
        side: sideFilter,
        onlyDiffs,
        diffScope,
        query: symbolQuery,
      }),
    [diffScope, onlyDiffs, period.fill_comparisons, reportIds, sideFilter, symbolQuery],
  );

  const pagination = usePagination({
    initialPageSize: 20,
    resetDeps: [reports, sideFilter, onlyDiffs, diffScope, symbolQuery],
  });
  const rows = paginateItems(comparison.groups, pagination.page, pagination.pageSize);
  const unitNames = useMemo(
    () => new Map(reports[0]?.locked_config.units.map((u) => [u.unit_id, u.name])),
    [reports],
  );
  const byScope = reports.some((report) => report.scope_id !== "portfolio");
  const outside = reports.flatMap(({ comparison_id }, index) =>
    period.outside_periods[comparison_id].map((segment) => ({ ...segment, comparison_id, index })),
  );
  const excluded = byScope
    ? []
    : reports.flatMap((report) =>
        report.locked_config.units
          .filter((unit) => !period.comparable_unit_ids.includes(unit.unit_id))
          .map((unit) => `${report.summary.name} · ${unit.name}`),
      );

  const allCurrentPageExpanded = rows.length > 0 && rows.every((row) => expandedKeys.has(row.key));

  const toggleExpand = (key: string) => {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const toggleExpandPage = () => {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (allCurrentPageExpanded) {
        for (const row of rows) next.delete(row.key);
      } else {
        for (const row of rows) next.add(row.key);
      }
      return next;
    });
  };

  let emptyMessage: string | null = null;
  if (rows.length === 0) {
    if (!byScope && period.comparable_unit_ids.length === 0) {
      emptyMessage = "所选报告没有标识相同的回测单元，无法比较成交。";
    } else if (period.fill_comparisons.length === 0) {
      emptyMessage = "共同完整区间内，所选对象均无成交记录。";
    } else if (comparison.totalItemsInSide === 0) {
      emptyMessage = `共同完整区间内无${sideEmptyLabel(sideFilter)}成交记录。`;
    } else if (symbolQuery.trim() && comparison.matchedItemsBeforeDiffFilter === 0) {
      emptyMessage = `未找到匹配「${symbolQuery.trim()}」的${sideEmptyLabel(sideFilter)}成交记录。`;
    } else if (onlyDiffs && diffScope === "presence") {
      emptyMessage =
        comparison.valueOrSplitDiffItems > 0
          ? `所选条件下各对象每日成交标的完全一致（另有 ${comparison.valueOrSplitDiffItems} 项同股量价或拆分差异，可切换至「含同股量价」查看）。`
          : "所选条件下各对象每日成交标的与明细完全一致。";
    } else {
      emptyMessage = "所选条件下各对象每日成交完全一致，无差异项。";
    }
  }

  return (
    <section aria-label="成交差异对比" className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <CardHeader
          title="成交差异对比"
          aside={
            <div className="flex flex-wrap items-center justify-end gap-2">
              {comparison.totalDays > 0 && (
                <>
                  <span className="font-mono text-2xs text-muted-foreground tabular-nums">
                    共 {comparison.totalDays} {byScope ? "日" : "组"}
                  </span>
                  {comparison.presenceDiffDays > 0 ? (
                    <Badge tone="warn" className="font-mono tabular-nums">
                      标的差异 {comparison.presenceDiffDays} {byScope ? "日" : "组"}
                    </Badge>
                  ) : (
                    <Badge tone="ok">标的完全一致</Badge>
                  )}
                  {comparison.valueOrSplitDiffItems > 0 && (
                    <Badge tone="mute" className="font-mono tabular-nums">
                      同股量价/拆分差 {comparison.valueOrSplitDiffItems} 项
                    </Badge>
                  )}
                  <span aria-hidden className="hidden h-3.5 w-px bg-border-soft sm:inline-block" />
                </>
              )}
              <span className="font-mono text-2xs tabular-nums">共同完整区间 {range}</span>
            </div>
          }
          className="min-h-10 py-1.5"
        />

        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/35 px-4 py-1.5">
          <div className="flex flex-wrap items-center gap-2.5">
            <ToggleGroup
              aria-label="成交方向筛选"
              value={[sideFilter]}
              onValueChange={(next) => {
                const picked = next[0];
                if (picked === "buy" || picked === "sell" || picked === "all") {
                  setSideFilter(picked);
                }
              }}
            >
              <ToggleGroupItem value="buy">买入</ToggleGroupItem>
              <ToggleGroupItem value="sell">卖出</ToggleGroupItem>
              <ToggleGroupItem value="all">全部</ToggleGroupItem>
            </ToggleGroup>

            <span aria-hidden className="h-4 w-px bg-border-soft" />

            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
              <span>仅差异</span>
              <Switch
                size="sm"
                aria-label="仅看成交差异"
                checked={onlyDiffs}
                onCheckedChange={setOnlyDiffs}
              />
            </label>

            {onlyDiffs && (
              <ToggleGroup
                aria-label="差异口径"
                value={[diffScope]}
                onValueChange={(next) => {
                  const picked = next[0];
                  if (picked === "presence" || picked === "any") {
                    setDiffScope(picked);
                  }
                }}
              >
                <ToggleGroupItem value="presence">仅标的差异</ToggleGroupItem>
                <ToggleGroupItem value="any">含同股量价</ToggleGroupItem>
              </ToggleGroup>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-faint" />
              <Input
                aria-label="按证券代码或简称筛选成交"
                value={symbolQuery}
                onChange={(e) => setSymbolQuery(e.target.value)}
                placeholder="筛选代码或简称"
                className="h-7 w-40 pr-6 pl-7 text-xs"
              />
              {symbolQuery && (
                <button
                  type="button"
                  aria-label="清空证券筛选"
                  onClick={() => setSymbolQuery("")}
                  className="absolute top-1/2 right-1.5 -translate-y-1/2 cursor-pointer rounded p-0.5 text-faint hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              )}
            </div>

            {rows.length > 0 && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={toggleExpandPage}
                className="h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
              >
                {allCurrentPageExpanded ? "收起本页明细" : "展开本页明细"}
              </Button>
            )}
          </div>
        </div>

        {outside.length > 0 && (
          <div className="flex flex-none flex-wrap items-center gap-x-5 gap-y-1 border-b border-border-soft bg-inset/45 px-4 py-1.5 text-2xs text-muted-foreground tabular-nums">
            <span className="text-xs font-medium text-foreground">共同区间外</span>
            {outside.map(({ comparison_id, index, trading_dates, order_count, fill_count }) => (
              <span key={comparison_id + trading_dates[0]} className="inline-flex flex-wrap items-center gap-1.5">
                <i
                  aria-hidden
                  className={cn("size-2 rounded-full", palette[index % palette.length]!.dotClass)}
                />
                <span className="max-w-48 truncate" title={comparisonName(reports[index]!)}>
                  {labels[index]}
                </span>
                <span className="border-l border-border pl-1.5 font-mono" title={trading_dates.join("、")}>
                  {trading_dates[0]}
                  {trading_dates.length > 1 && (
                    <>
                      {" "}
                      ~ {trading_dates.at(-1)}（{trading_dates.length} 日）
                    </>
                  )}
                </span>
                · 提交 {order_count} 单 · 成交 {fill_count} 笔
              </span>
            ))}
          </div>
        )}

        {excluded.length > 0 && (
          <p className="flex-none border-b border-border-soft px-4 py-2 text-xs text-muted-foreground">
            以下单元在部分报告中缺失，成交不可比。{excluded.join("、")}
          </p>
        )}

        {emptyMessage ? (
          <p className="px-4 py-8 text-center text-xs text-muted-foreground">{emptyMessage}</p>
        ) : (
          <>
            <div className="min-h-0 flex-1 overflow-auto">
              <DataTable containerClassName="overflow-visible" className="[&_td]:h-auto">
                <DataTableHeader>
                  <tr>
                    <DataTableHead className="sticky left-0 z-10 w-44 bg-table-head">
                      {byScope ? "交易日" : "交易日 / 单元"}
                    </DataTableHead>
                    {reports.map((report, index) => (
                      <DataTableHead key={report.comparison_id} className="min-w-[220px]">
                        <span
                          className="inline-flex max-w-full items-center gap-1.5"
                          title={comparisonName(report)}
                        >
                          <i
                            aria-hidden
                            className={cn(
                              "size-2 flex-none rounded-full",
                              palette[index % palette.length]!.dotClass,
                            )}
                          />
                          <span className="truncate font-sans text-foreground">{labels[index]}</span>
                        </span>
                      </DataTableHead>
                    ))}
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {rows.map((row) => {
                    const isExpanded = expandedKeys.has(row.key);
                    const unitLabel = row.unitId ? (unitNames.get(row.unitId) ?? row.unitId) : null;
                    return (
                      <Fragment key={row.key}>
                        <DataTableRow className="align-top">
                          <DataTableCell className="sticky left-0 z-10 bg-card py-2.5 align-top text-xs">
                            <button
                              type="button"
                              aria-expanded={isExpanded}
                              aria-label={`${isExpanded ? "收起" : "展开"} ${row.tradingDate}${unitLabel ? ` ${unitLabel}` : ""} 成交明细`}
                              onClick={() => toggleExpand(row.key)}
                              className="group flex w-full cursor-pointer items-start gap-1.5 text-left outline-none focus-visible:ring-1 focus-visible:ring-ring"
                            >
                              <ChevronRight
                                className={cn(
                                  "mt-0.5 size-3.5 flex-none text-faint transition-transform duration-150 group-hover:text-foreground",
                                  isExpanded && "rotate-90 text-foreground",
                                )}
                              />
                              <div className="min-w-0 flex-1">
                                <div className="font-mono font-medium text-foreground tabular-nums">
                                  {row.tradingDate}
                                </div>
                                {unitLabel && (
                                  <div className="mt-0.5 truncate text-2xs text-muted-foreground" title={row.unitId ?? undefined}>
                                    {unitLabel}
                                  </div>
                                )}
                                <div className="mt-1 flex flex-wrap items-center gap-1">
                                  {row.presenceDiffCount > 0 ? (
                                    <Badge tone="warn" className="h-[18px] px-1.5 font-mono tabular-nums">
                                      标的差异 {row.presenceDiffCount}
                                    </Badge>
                                  ) : row.valueDiffCount > 0 ? (
                                    <Badge tone="mute" className="h-[18px] px-1.5 font-mono tabular-nums">
                                      量价差 {row.valueDiffCount}
                                    </Badge>
                                  ) : row.splitOnlyCount > 0 ? (
                                    <Badge tone="mute" className="h-[18px] px-1.5 font-mono tabular-nums">
                                      仅拆分 {row.splitOnlyCount}
                                    </Badge>
                                  ) : (
                                    <span className="text-2xs text-faint">完全一致</span>
                                  )}
                                  {row.hiddenCount > 0 && (
                                    <span className="text-2xs text-faint tabular-nums">
                                      另有 {row.hiddenCount} 项{diffScope === "presence" ? "同标的" : "一致"}
                                    </span>
                                  )}
                                </div>
                              </div>
                            </button>
                          </DataTableCell>

                          {reports.map((report) => {
                            const cellItems = row.itemsByReport[report.comparison_id] ?? [];
                            return (
                              <DataTableCell
                                key={report.comparison_id}
                                className="py-2 align-top text-xs whitespace-normal"
                              >
                                {cellItems.length === 0 ? (
                                  <span className="inline-block py-1 text-xs text-faint">无成交</span>
                                ) : (
                                  <div className="flex flex-col gap-1.5">
                                    {cellItems.map((item) => (
                                      <StockChip
                                        key={`${item.security.market}${item.security.code}:${item.side}`}
                                        item={item}
                                        reportId={report.comparison_id}
                                        reportIds={reportIds}
                                        showSide={sideFilter === "all"}
                                      />
                                    ))}
                                  </div>
                                )}
                              </DataTableCell>
                            );
                          })}
                        </DataTableRow>

                        {isExpanded && (
                          <tr className="border-b border-border">
                            <td colSpan={reports.length + 1} className="p-0">
                              <DayDetailTable
                                group={row}
                                reports={reports}
                                labels={labels}
                                palette={palette}
                              />
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </DataTableBody>
              </DataTable>
            </div>
            <PaginationBar
              className="flex-none"
              density="compact"
              page={pagination.page}
              pageSize={pagination.pageSize}
              total={comparison.groups.length}
              itemCount={rows.length}
              unitLabel={byScope ? "日" : "组"}
              onPageChange={pagination.setPage}
              onPageSizeChange={pagination.setPageSize}
            />
          </>
        )}
      </Card>
    </section>
  );
}
