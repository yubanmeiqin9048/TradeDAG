import { useMatch } from "@tanstack/react-router";
import { GitCompareArrows, X } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Tip } from "@/components/ui/tooltip";

import { BacktestCompareView } from "./backtests/compare-view";
import { BacktestReportDetailView } from "./backtests/report-detail";
import { BacktestReportListView } from "./backtests/report-list";

const MIN_COMPARE = 2;
const MAX_COMPARE = 5;

export function BacktestsPage() {
  const reportMatch = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const reportId = reportMatch?.params.reportId;

  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [comparingIds, setComparingIds] = useState<string[] | null>(null);

  if (reportId) {
    return <BacktestReportDetailView reportId={reportId} />;
  }

  if (comparingIds && comparingIds.length >= MIN_COMPARE) {
    return (
      <BacktestCompareView
        reportIds={comparingIds}
        onBack={() => setComparingIds(null)}
      />
    );
  }

  const canCompare = selectedIds.length >= MIN_COMPARE && selectedIds.length <= MAX_COMPARE;
  const compareLabel =
    selectedIds.length === 0
      ? "多报告对比（选 2–5 份）"
      : selectedIds.length < MIN_COMPARE
        ? `多报告对比（已选 ${selectedIds.length}/2–5）`
        : `多报告对比（${selectedIds.length}）`;

  const toggleReportSelection = (id: string, checked: boolean) => {
    setSelectedIds((prev) => {
      if (checked) {
        if (prev.includes(id) || prev.length >= MAX_COMPARE) return prev;
        return [...prev, id];
      }
      return prev.filter((item) => item !== id);
    });
  };

  return (
    <BacktestReportListView
      onReportDeleted={(deletedId) =>
        setSelectedIds((prev) => prev.filter((item) => item !== deletedId))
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
                ? "并排比对所选报告的配置差异、叠加净值基准曲线与核心绩效指标"
                : "请勾选 2 至 5 份已完成的回测报告进入并排对比"
            }
          >
            <span>
              <Button
                type="button"
                size="sm"
                variant={canCompare ? "primary" : "secondary"}
                disabled={!canCompare}
                onClick={() => setComparingIds([...selectedIds])}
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
      renderSelectionCell={(report) => {
        const isChecked = selectedIds.includes(report.report_id);
        const notCompleted = report.status !== "completed";
        const atLimit = !isChecked && selectedIds.length >= MAX_COMPARE;
        const disabled = notCompleted || atLimit;

        const checkbox = (
          <Checkbox
            aria-label={`勾选对比报告 ${report.name}`}
            checked={isChecked}
            disabled={disabled}
            onCheckedChange={(checked) => toggleReportSelection(report.report_id, checked)}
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
            <Tip content="最多同时勾选 5 份回测报告进行并排对比">
              <span className="inline-flex">{checkbox}</span>
            </Tip>
          );
        }
        return checkbox;
      }}
    />
  );
}
