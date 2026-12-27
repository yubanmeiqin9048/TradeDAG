/**
 * 工作流整图快速控制钩子（暂停/恢复调度 + 整图实盘/模拟提交许可开关）：
 * - 供画布左上角下拉面板与首页总览「工作流快览」共用；
 * - 暂停调度与禁止提交一键生效；允许提交（实盘/模拟）必须经 ConfirmDialog 二次确认，守住安全防线。
 */
import { useState } from "react";

import { api, type TradingEnvironment, type Workflow } from "@/shared/api/resources";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { toast } from "@/shared/ui/toast";
import { ENVIRONMENT_LABEL } from "@/shared/lib/labels";

interface AuthorizeConfirmTarget {
  workflow: Workflow;
  environment: TradingEnvironment;
}

export function useWorkflowQuickControl(onChanged?: () => void) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmTarget, setConfirmTarget] = useState<AuthorizeConfirmTarget | null>(null);

  const toggleSchedule = async (workflow: Workflow) => {
    if (busyId) return;
    const action = workflow.paused ? "resume" : "pause";
    setBusyId(workflow.workflow_id);
    try {
      await api.workflowAction(workflow.workflow_id, action);
      onChanged?.();
      toast.success(action === "pause" ? "已暂停调度" : "已恢复调度", workflow.name);
    } catch (error) {
      const msg = error instanceof Error ? error.message : "操作失败，请重试";
      toast.error(action === "pause" ? "暂停调度失败" : "恢复调度失败", msg);
    } finally {
      setBusyId(null);
    }
  };

  const applyAuthorize = async (workflow: Workflow, environment: TradingEnvironment, next: boolean) => {
    if (busyId) return;
    setBusyId(workflow.workflow_id);
    try {
      await api.authorizeWorkflow(workflow.workflow_id, environment, next);
      onChanged?.();
      const envName = ENVIRONMENT_LABEL[environment];
      toast.success(next ? `已允许全部入口${envName}提交` : `已禁止全部入口${envName}提交`, workflow.name);
    } catch (error) {
      const msg = error instanceof Error ? error.message : "操作失败，请重试";
      toast.error(`修改${ENVIRONMENT_LABEL[environment]}提交许可失败`, msg);
    } finally {
      setBusyId(null);
    }
  };

  const requestAuthorize = (workflow: Workflow, environment: TradingEnvironment, next: boolean) => {
    if (busyId || workflow.archived) return;
    if (next) {
      setConfirmTarget({ workflow, environment });
      return;
    }
    void applyAuthorize(workflow, environment, false);
  };

  const confirmDialog = (
    <ConfirmDialog
      open={Boolean(confirmTarget)}
      onOpenChange={(open) => {
        if (!open) setConfirmTarget(null);
      }}
      tone={confirmTarget?.environment === "live" ? "danger" : "default"}
      title={
        confirmTarget
          ? `允许全部入口${ENVIRONMENT_LABEL[confirmTarget.environment]}提交？`
          : ""
      }
      description={
        confirmTarget
          ? confirmTarget.environment === "live"
            ? `将为「${confirmTarget.workflow.name}」的当前全部触发入口开启实盘提交许可；之后触发的新轮次将允许生成或提交真实证券委托。`
            : `将为「${confirmTarget.workflow.name}」的当前全部触发入口开启模拟提交许可；仅影响虚拟交易单元。`
          : undefined
      }
      confirmLabel={
        confirmTarget
          ? `确认允许${ENVIRONMENT_LABEL[confirmTarget.environment]}提交`
          : "确认"
      }
      pending={Boolean(busyId)}
      onConfirm={async () => {
        if (!confirmTarget) return;
        const target = confirmTarget;
        setConfirmTarget(null);
        await applyAuthorize(target.workflow, target.environment, true);
      }}
    />
  );

  return {
    busyId,
    confirmOpen: Boolean(confirmTarget),
    toggleSchedule,
    requestAuthorize,
    confirmDialog,
  };
}
