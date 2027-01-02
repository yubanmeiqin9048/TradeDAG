import { GitCompareArrows } from "lucide-react";
import { useState } from "react";

import type { BacktestReportSummary } from "@/shared/api/resources";
import { Button } from "@/shared/ui/button";
import { Checkbox } from "@/shared/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";

import { MAX_COMPARE, comparisonId, toggleComparison } from "./helpers";

export function ComparisonPicker({
  reports,
  initialIds,
  label,
  onCompare,
}: {
  reports: readonly BacktestReportSummary[];
  initialIds: readonly string[];
  label: string;
  onCompare: (ids: string[]) => void;
}) {
  const [selection, setSelection] = useState<string[] | null>(null);
  return (
    <>
      <Button
        type="button"
        size="sm"
        variant="secondary"
        className="h-7 gap-1 px-2 text-2xs"
        onClick={() => setSelection(initialIds.slice(0, MAX_COMPARE))}
      >
        <GitCompareArrows className="size-3.5" />
        {label}
      </Button>
      <Dialog open={selection !== null} onOpenChange={(open) => !open && setSelection(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择对比对象</DialogTitle>
            <DialogDescription>选择 2 至 {MAX_COMPARE} 个组合或单元</DialogDescription>
          </DialogHeader>
          {selection && reports.map((report) => (
            <fieldset key={report.report_id} className="min-w-0 space-y-1">
              <legend className="mb-1 text-xs font-semibold">{report.name}</legend>
              {[{ unit_id: "portfolio", name: "组合汇总" }, ...report.units].map((unit) => {
                const id = comparisonId(report.report_id, unit.unit_id);
                const checked = selection.includes(id);
                return (
                  <label key={id} className="flex items-center gap-2 rounded-md px-2 py-1.5 text-xs hover:bg-inset">
                    <Checkbox
                      checked={checked}
                      disabled={!checked && selection.length >= MAX_COMPARE}
                      onCheckedChange={(next) => setSelection(toggleComparison(selection, id, next))}
                    />
                    {unit.name}
                  </label>
                );
              })}
            </fieldset>
          ))}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setSelection(null)}>取消</Button>
            <Button
              type="button"
              variant="primary"
              disabled={!selection || selection.length < 2}
              onClick={() => {
                if (selection) onCompare(selection);
                setSelection(null);
              }}
            >
              开始对比（{selection?.length ?? 0}）
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
