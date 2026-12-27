import { useEffect, useState } from "react";

import { api, type BacktestReportSummary } from "@/api/resources";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { toast } from "@/components/ui/toast";
import { useAction } from "@/hooks/use-command";

export interface EditBacktestDialogProps {
  report: BacktestReportSummary | null;
  onClose: () => void;
  onSaved: (updated: BacktestReportSummary) => void;
}

export function EditBacktestDialog({ report, onClose, onSaved }: EditBacktestDialogProps) {
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");

  useEffect(() => {
    if (report) {
      setName(report.name);
      setNotes(report.notes);
    }
  }, [report]);

  const updateAction = useAction(
    async (payload: { reportId: string; name: string; notes: string }) =>
      api.updateBacktestReport(payload.reportId, {
        name: payload.name,
        notes: payload.notes,
      }),
  );

  const handleSave = async () => {
    if (!report || !name.trim()) return;
    const updated = await updateAction.run({
      reportId: report.report_id,
      name: name.trim(),
      notes: notes.trim(),
    });
    if (updated) {
      toast.success("已更新回测报告信息");
      onSaved(updated);
      onClose();
    }
  };

  return (
    <Dialog
      open={Boolean(report)}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>编辑回测报告信息</DialogTitle>
          <DialogDescription>
            修改展示名称与实验备注说明，不影响已锁定的历史回测配置与账本结果。
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 text-xs">
          {updateAction.error && <ErrorBanner error={updateAction.error} />}
          <div className="flex flex-col gap-1">
            <span className="text-2xs font-medium text-muted-foreground">报告名称</span>
            <Input
              aria-label="报告名称"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="输入回测报告名称"
            />
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-2xs font-medium text-muted-foreground">报告备注</span>
            <Input
              aria-label="报告备注"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="可选记录参数说明或结论…"
            />
          </div>
        </div>

        <DialogFooter>
          <Button type="button" variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button
            type="button"
            variant="primary"
            disabled={!name.trim() || updateAction.pending}
            pending={updateAction.pending}
            pendingText="保存中…"
            onClick={() => void handleSave()}
          >
            保存修改
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
