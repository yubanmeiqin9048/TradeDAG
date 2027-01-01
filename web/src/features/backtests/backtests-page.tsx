import { useLocation, useMatch, useNavigate } from "@tanstack/react-router";
import { GitCompareArrows, X } from "lucide-react";
import { useState } from "react";

import { Button } from "@/shared/ui/button";
import { Checkbox } from "@/shared/ui/checkbox";
import { Tip } from "@/shared/ui/tooltip";

import { BacktestCompareView } from "./compare-view";
import { MAX_COMPARE, comparisonId, comparisonTarget, toggleComparison } from "./helpers";
import { BacktestReportDetailView } from "./report-detail";
import { BacktestReportListView } from "./report-list";

const MIN_COMPARE = 2;

function parseCompareIds(raw: string | undefined): string[] {
  if (!raw) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of raw.split(",")) {
    const id = part.trim();
    if (id && !seen.has(id) && out.length < MAX_COMPARE) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

export function BacktestsPage() {
  const navigate = useNavigate();
  const reportMatch = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const compareMatch = useMatch({ from: "/backtests/compare", shouldThrow: false });
  const restoredIds = useLocation({
    select: (l) => {
      const raw = (l.state as unknown as Record<string, unknown> | undefined)?.compareIds;
      return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : [];
    },
  });
  const reportId = reportMatch?.params.reportId;

  const [selectedIds, setSelectedIds] = useState<string[]>(restoredIds);

  if (compareMatch) {
    const compareIds = parseCompareIds(compareMatch.search.ids);
    return (
      <BacktestCompareView
        key={compareIds.join(",")}
        comparisonIds={compareIds}
        initialBenchmark={compareMatch.search.benchmark}
        activeTab={compareMatch.search.tab ?? "performance"}
        onBack={() => {
          setSelectedIds(compareIds);
          void navigate({
            to: "/backtests",
            state: ((prev: Record<string, unknown>) => ({ ...prev, compareIds })) as never,
          });
        }}
      />
    );
  }

  if (reportId) {
    return <BacktestReportDetailView reportId={reportId} />;
  }

  const canCompare = selectedIds.length >= MIN_COMPARE && selectedIds.length <= MAX_COMPARE;
  const compareLabel = selectedIds.length ? `并排对比（${selectedIds.length}）` : "并排对比（选 2–5 项）";

  return (
    <BacktestReportListView
      initialExpanded={selectedIds.filter((id) => id.includes(":")).map((id) => comparisonTarget(id).report_id)}
      onReportDeleted={(deletedId) =>
        setSelectedIds((prev) => prev.filter((id) => comparisonTarget(id).report_id !== deletedId))
      }
      headerActionsExtra={
        <>
          {selectedIds.length > 0 && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => setSelectedIds([])}
              className="gap-1 text-muted-foreground"
            >
              <X className="size-3.5" />
              清空勾选
            </Button>
          )}
          <Tip
            content={
              canCompare
                ? "对比收益、回撤、配置和成交差异"
                : "勾选 2 至 5 个组合或单元，展开已完成报告可选单元"
            }
          >
            <span>
              <Button
                type="button"
                size="sm"
                variant={canCompare ? "primary" : "secondary"}
                disabled={!canCompare}
                onClick={() =>
                  void navigate({
                    to: "/backtests/compare",
                    search: { ids: selectedIds.join(",") },
                  })
                }
                className="gap-1.5"
              >
                <GitCompareArrows className="size-3.5" />
                {compareLabel}
              </Button>
            </span>
          </Tip>
        </>
      }
      renderSelectionHead={() => <span className="text-2xs text-faint">对比</span>}
      renderSelectionCell={(report, unit) => {
        const id = comparisonId(report.report_id, unit?.unit_id);
        const isChecked = selectedIds.includes(id);
        const notCompleted = report.status !== "completed";
        const atLimit = !isChecked && selectedIds.length >= MAX_COMPARE;
        const disabled = notCompleted || atLimit;

        const checkbox = (
          <Checkbox
            aria-label={unit ? `勾选对比单元 ${report.name} · ${unit.name}` : `勾选对比报告 ${report.name}`}
            checked={isChecked}
            disabled={disabled}
            onCheckedChange={(checked) => setSelectedIds((prev) => toggleComparison(prev, id, checked))}
          />
        );

        if (notCompleted) {
          return (
            <Tip content="仅已完成的回测报告可参与并排对比">
              <span className="inline-flex">{checkbox}</span>
            </Tip>
          );
        }
        if (atLimit) {
          return (
            <Tip content="最多同时勾选 5 个组合或单元">
              <span className="inline-flex">{checkbox}</span>
            </Tip>
          );
        }
        return checkbox;
      }}
    />
  );
}
