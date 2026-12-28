import { useQuery } from "@tanstack/react-query";
import { useMatch, useNavigate, useSearch } from "@tanstack/react-router";
import { ArrowLeft, Workflow as WorkflowIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { allWorkflowsQueryOptions } from "@/shared/api/queries";
import { api, type Workflow } from "@/shared/api/resources";
import { refetchAll } from "@/shared/lib/query";
import { useWorkflowPrefs } from "@/shared/lib/workflow-prefs";
import { Button } from "@/shared/ui/button";
import { EmptyState } from "@/shared/ui/empty-state";
import { toast } from "@/shared/ui/toast";

import { type LeaveGuard } from "@/features/workflow-editor";
import { RunDetail } from "./run-detail";
import type { NodeCatalog } from "./run-stock-trace";
import { WorkflowFormDialog } from "./workflow-dialogs";
import { WorkflowListPage } from "./workflow-list-page";
import { Studio, StudioBodySkeleton, useWorkflowNavigation } from "./workflow-navigation";
import { WorkflowStudio } from "./workflow-studio";

export { RunDetail, type NodeCatalog };

export function WorkflowsPage() {
  const go = useWorkflowNavigation();
  const navigate = useNavigate();
  const { recordVisit } = useWorkflowPrefs();
  const workflows = useQuery(allWorkflowsQueryOptions());
  const workflowMatch = useMatch({ from: "/workflows/$workflowId", shouldThrow: false });
  const runsMatch = useMatch({ from: "/workflows/$workflowId/runs", shouldThrow: false });
  const runMatch = useMatch({ from: "/workflows/$workflowId/runs/$runId", shouldThrow: false });
  const workflowId = workflowMatch?.params.workflowId;
  const runId = runMatch?.params.runId;
  const studioTab: "orchestrate" | "runs" = runsMatch || runMatch ? "runs" : "orchestrate";
  const { status: statusFilter, node: initialNodeId } = useSearch({ from: "/workflows" });

  const [createOpen, setCreateOpen] = useState(false);
  const [listRenameTarget, setListRenameTarget] = useState<Workflow | null>(null);
  const [listCopyTarget, setListCopyTarget] = useState<Workflow | null>(null);
  const editorLeaveGuard = useRef<LeaveGuard | null>(null);

  const all = workflows.data?.items ?? [];
  const current = workflowId ? all.find((w) => w.workflow_id === workflowId) : undefined;

  useEffect(() => {
    if (current?.workflow_id) recordVisit(current.workflow_id);
  }, [current?.workflow_id, recordVisit]);

  const leaveEditorThen = (proceed: () => void) => {
    const guard = editorLeaveGuard.current;
    if (guard) guard(proceed);
    else proceed();
  };

  const listDialogs = (
    <>
      <WorkflowFormDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        title="新建工作流"
        description="创建后直接进入全屏编排工作室，可添加触发入口、条件分流与交易节点。"
        submitLabel="创建工作流"
        action={api.createWorkflow}
        onDone={(w) => {
          void workflows.refetch();
          toast.success("已创建工作流", w.name);
          go(w.workflow_id);
        }}
      />
      <WorkflowFormDialog
        open={Boolean(listRenameTarget)}
        onOpenChange={(open) => !open && setListRenameTarget(null)}
        title="重命名工作流"
        description="仅修改显示名称，不会产生新修订，也不影响现有调度或提交许可。"
        submitLabel="保存名称"
        initial={listRenameTarget?.name ?? ""}
        action={(name) => api.renameWorkflow(listRenameTarget!.workflow_id, name)}
        onDone={(w) => {
          void workflows.refetch();
          toast.success("已更新工作流名称", w.name);
        }}
      />
      <WorkflowFormDialog
        open={Boolean(listCopyTarget)}
        onOpenChange={(open) => !open && setListCopyTarget(null)}
        title="复制为新工作流"
        description="副本会复制当前修订的节点图与触发设置；所有入口默认暂停且禁止提交，不继承轮次历史。"
        submitLabel="创建副本"
        initial={listCopyTarget ? `${listCopyTarget.name} 副本` : ""}
        action={(name) => api.copyWorkflow(listCopyTarget!.workflow_id, name)}
        onDone={(w) => {
          void workflows.refetch();
          toast.success("已创建工作流副本", w.name);
          go(w.workflow_id);
        }}
      />
    </>
  );

  if (!workflowId) {
    return (
      <>
        <WorkflowListPage
          workflows={all}
          loading={workflows.isPending}
          refreshing={workflows.isRefetching}
          error={workflows.error}
          initialFilter={statusFilter}
          onRefresh={() => refetchAll(workflows)}
          onChanged={() => void workflows.refetch()}
          onCreate={() => setCreateOpen(true)}
          onRename={setListRenameTarget}
          onCopy={setListCopyTarget}
        />
        {listDialogs}
      </>
    );
  }

  if (current) {
    return (
      <>
        <WorkflowStudio
          key={current.workflow_id}
          wf={current}
          allWorkflows={all}
          tab={studioTab}
          runId={runId}
          initialNodeId={initialNodeId}
          onChanged={() => void workflows.refetch()}
          onBackToList={() => leaveEditorThen(() => void navigate({ to: "/workflows" }))}
          onSelectWorkflow={(w) => leaveEditorThen(() => go(w.workflow_id))}
          onCreateWorkflow={() => setCreateOpen(true)}
          leaveGuard={editorLeaveGuard}
        />
        {listDialogs}
      </>
    );
  }

  return (
    <>
      <Studio>
        <header className="flex h-12 flex-none items-center gap-2 border-b border-border bg-card px-4">
          <Button size="sm" variant="ghost" onClick={() => void navigate({ to: "/workflows" })}>
            <ArrowLeft />
            工作流列表
          </Button>
        </header>
        {workflows.isPending ? (
          <StudioBodySkeleton />
        ) : (
          <div className="grid flex-1 place-items-center p-6">
            <EmptyState
              icon={WorkflowIcon}
              tone={workflows.error ? "warn" : "mute"}
              title={workflows.error ? "工作流列表读取失败" : "未找到该工作流"}
              description={workflows.error?.problem.message ?? `工作流 ${workflowId} 不存在或已被移除。`}
              action={
                <Button size="sm" variant="secondary" onClick={() => void navigate({ to: "/workflows" })}>
                  返回工作流列表
                </Button>
              }
            />
          </div>
        )}
      </Studio>
      {listDialogs}
    </>
  );
}

