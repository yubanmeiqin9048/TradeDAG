import { GitCompareArrows } from "lucide-react";
import { useState } from "react";

import type { BacktestReportSummary } from "@/shared/api/resources";
import { Badge } from "@/shared/ui/badge";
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
import { cn } from "@/shared/lib/utils";

import { MAX_COMPARE, comparisonId, toggleComparison } from "./helpers";

export function ComparisonPicker({
  reports,
  initialIds,
  label,
  count,
  onCompare,
}: {
  reports: readonly BacktestReportSummary[];
  initialIds: readonly string[];
  label: string;
  count?: number;
  onCompare: (ids: string[]) => void;
}) {
  const [selection, setSelection] = useState<string[] | null>(null);
  const selectedCount = selection?.length ?? 0;

  return (
    <>
      <Button
        type="button"
        size="sm"
        variant="secondary"
        className="h-7 gap-1.5 px-2.5 text-xs"
        onClick={() => setSelection(initialIds.slice(0, MAX_COMPARE))}
      >
        <GitCompareArrows className="size-3.5" />
        <span>{label}</span>
        {count !== undefined && (
          <span className="inline-grid h-4 min-w-4 place-items-center rounded bg-inset px-1 font-mono text-2xs leading-none text-muted-foreground tabular-nums">
            {count}
          </span>
        )}
      </Button>
      <Dialog open={selection !== null} onOpenChange={(open) => !open && setSelection(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>选择对比对象</DialogTitle>
            <DialogDescription>选择 2 至 {MAX_COMPARE} 个组合或单元进行并排对比</DialogDescription>
          </DialogHeader>
          <div className="max-h-[55vh] space-y-3 overflow-y-auto pr-0.5">
            {selection &&
              reports.map((report) => (
                <fieldset
                  key={report.report_id}
                  className="min-w-0 overflow-hidden rounded-lg border border-border-soft bg-inset/35"
                >
                  <legend className="sr-only">{report.name}</legend>
                  <div className="border-b border-border-soft bg-inset/60 px-3 py-2 text-xs font-semibold text-foreground">
                    {report.name}
                  </div>
                  <div className="divide-y divide-border-soft/60 bg-card">
                    {[{ unit_id: "portfolio", name: "组合汇总" }, ...report.units].map((unit) => {
                      const id = comparisonId(report.report_id, unit.unit_id);
                      const checked = selection.includes(id);
                      const disabled = !checked && selection.length >= MAX_COMPARE;
                      return (
                        <label
                          key={id}
                          className={cn(
                            "flex items-center justify-between gap-2.5 px-3 py-2 text-xs select-none transition-colors",
                            disabled
                              ? "cursor-not-allowed opacity-50"
                              : "cursor-pointer hover:bg-accent/50",
                          )}
                        >
                          <span className="flex min-w-0 items-center gap-2.5">
                            <Checkbox
                              checked={checked}
                              disabled={disabled}
                              onCheckedChange={(next) =>
                                setSelection(toggleComparison(selection, id, next))
                              }
                            />
                            <span className="truncate text-foreground">{unit.name}</span>
                          </span>
                          {unit.unit_id === "portfolio" && (
                            <Badge tone="mute" className="shrink-0">
                              组合
                            </Badge>
                          )}
                        </label>
                      );
                    })}
                  </div>
                </fieldset>
              ))}
          </div>
          <DialogFooter className="items-center justify-between border-t border-border-soft pt-3">
            <span className="font-mono text-2xs text-muted-foreground tabular-nums">
              已选 {selectedCount} / {MAX_COMPARE} 项
            </span>
            <div className="flex items-center gap-2">
              <Button type="button" variant="secondary" onClick={() => setSelection(null)}>
                取消
              </Button>
              <Button
                type="button"
                variant="primary"
                disabled={selectedCount < 2}
                onClick={() => {
                  if (selection) onCompare(selection);
                  setSelection(null);
                }}
              >
                <span>开始对比</span>
                <span className="inline-grid h-[18px] min-w-[18px] place-items-center rounded bg-primary-foreground/20 px-1 font-mono text-2xs leading-none font-semibold tabular-nums">
                  {selectedCount}
                </span>
              </Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
