/**
 * 策略工作室工作区（低频策略构建与历史轮次深度复盘）：
 * - 将「工作流画布（运行复盘 / 图编辑）」与「公式库（通达信公式子集定义 / 试算 / 预设 / 引用）」收归同一研发工作室；
 * - 顶栏提供紧凑的工作室视图切换条（共享全站 `UnsavedGuard` 未保存草稿保护），
 *   并在图编辑器的筛选/排序节点内支持侧抽屉原位新建与编辑公式，彻底消除画图与写公式之间的跨路由折返。
 */
import { Sigma, Workflow } from "lucide-react";
import { useEffect, useState } from "react";

import { navigateHash, routeHref, type StudioTab } from "@/hooks/use-route";
import { cn } from "@/lib/utils";

import { FormulasPage } from "./formulas";
import { WorkflowsPage } from "./workflows";

export function StudioPage({
  tab = "workflows",
  workflowId,
  runId,
  workflowEdit = false,
  formulaId,
}: {
  tab?: StudioTab;
  workflowId?: string;
  runId?: string;
  workflowEdit?: boolean;
  formulaId?: string;
}) {
  const [activeTab, setActiveTab] = useState<StudioTab>(tab);
  useEffect(() => {
    setActiveTab(tab);
  }, [tab]);

  const switchTab = (next: StudioTab) => {
    if (next === activeTab) return;
    const nextHref =
      next === "workflows"
        ? routeHref.workflow(workflowId, { runId, edit: workflowEdit })
        : routeHref.formula(formulaId);
    navigateHash(nextHref, () => setActiveTab(next));
  };

  return (
    <div className="flex h-full min-h-[600px] flex-col overflow-hidden">
      <div
        role="toolbar"
        aria-label="策略工作室视图切换"
        className="flex h-10 flex-none items-center justify-between gap-3 border-b border-border-soft bg-card/80 px-4"
      >
        <div className="flex items-center gap-1 rounded-md border border-border-soft bg-inset/60 p-0.5">
          <button
            type="button"
            aria-pressed={activeTab === "workflows"}
            onClick={() => switchTab("workflows")}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-[5px] px-2.5 text-2xs font-medium transition-colors",
              activeTab === "workflows"
                ? "border border-border bg-card text-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Workflow className={cn("size-3.5", activeTab === "workflows" ? "text-info" : "text-faint")} />
            <span>工作流画布</span>
          </button>

          <button
            type="button"
            aria-pressed={activeTab === "formulas"}
            onClick={() => switchTab("formulas")}
            className={cn(
              "inline-flex h-7 items-center gap-1.5 rounded-[5px] px-2.5 text-2xs font-medium transition-colors",
              activeTab === "formulas"
                ? "border border-border bg-card text-foreground"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Sigma className={cn("size-3.5", activeTab === "formulas" ? "text-info" : "text-faint")} />
            <span>公式库</span>
          </button>
        </div>

        <span className="hidden truncate text-2xs text-faint sm:inline">
          {activeTab === "workflows"
            ? "在「编辑图」中点选筛选或排序节点，可直接滑出抽屉新建或编辑公式"
            : "定义通达信公式子集信号与指标 · 新轮次按最新已保存定义固定快照"}
        </span>
      </div>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {activeTab === "formulas" ? (
          <FormulasPage formulaId={formulaId} embedded />
        ) : (
          <WorkflowsPage workflowId={workflowId} runId={runId} editing={workflowEdit} embedded />
        )}
      </div>
    </div>
  );
}
