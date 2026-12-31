/**
 * 公式库辅助模块：工作流引用卡片与结构化报错横幅。
 */
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowUpRight, GitBranch, RefreshCw } from "lucide-react";
import { useState, type ReactNode } from "react";

import { type ApiError } from "@/shared/api/client";
import { queryKeys, workflowsPageQueryOptions } from "@/shared/api/queries";
import { api, type Definition, type Reference } from "@/shared/api/resources";
import { CountBadge } from "@/shared/ui/count-badge";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { EmptyState } from "@/shared/ui/empty-state";
import { Label as FormLabel } from "@/shared/ui/label";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Skeleton } from "@/shared/ui/skeleton";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { Tip } from "@/shared/ui/tooltip";
import { useVisibleOnce } from "@/shared/hooks/use-visible-once";
import { shortId } from "@/shared/lib/format";
import { resolveDefinitionInputRequirement } from "@/features/workflow-editor/lib/graph";
import { INPUT_PERIOD_LABEL } from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";

export { resolveDefinitionInputRequirement };


export function Field({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <FormLabel className="flex min-w-0 flex-col gap-1 font-normal">
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </FormLabel>
  );
}

export function FormulaErrorBanner({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  if (error.problem.code === "commit_unknown") {
    return <ErrorBanner error={error} className={className} />;
  }
  const where = [
    error.problem.line && `第 ${error.problem.line} 行`,
    error.problem.column && `第 ${error.problem.column} 列`,
  ]
    .filter(Boolean)
    .join("");
  const conflictWorkflowId =
    error.problem.code === "reference_conflict" ? error.problem.workflow_id : undefined;
  return (
    <Banner
      tone="fail"
      variant="inline"
      role="alert"
      className={className}
      action={
        conflictWorkflowId ? (
          <Link
            to="/workflows/$workflowId"
            params={{ workflowId: conflictWorkflowId }}
            className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-medium text-foreground hover:bg-overlay/5 hover:underline"
          >
            查看工作流
            <ArrowUpRight className="size-3" />
          </Link>
        ) : undefined
      }
    >
      {where ? `${where}：` : ""}
      {error.problem.message}
    </Banner>
  );
}

export function ReferencesCard({ formulaId, definition }: { formulaId: string; definition?: Definition }) {
  const [order, setOrder] = useState<SortOrder>("asc");
  const { page, pageSize, offset, setPage, setPageSize } = usePagination({
    initialPageSize: 20,
    scopeKey: `${formulaId}:${order}`,
  });
  const { ref, visible } = useVisibleOnce<HTMLElement>();
  const refs = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.formulas.references(formulaId, { offset, limit: pageSize, order }),
      queryFn: (s) => api.references(formulaId, { offset, limit: pageSize, order }, s),
      enabled: visible,
      topics: ["formulas", "workflows"],
    }),
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === formulaId ? prev : undefined),
  });
  const list: Reference[] = refs.data?.items ?? [];
  const total = refs.data?.total ?? 0;
  const workflows = useQuery(workflowsPageQueryOptions({ limit: 200 }, { enabled: list.length > 0 }));
  const wfName = (id: string) => workflows.data?.items.find((w) => w.workflow_id === id)?.name ?? shortId(id, "W-");

  return (
    <Card ref={ref} className="flex flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            工作流引用
            <CountBadge value={refs.data ? refs.data.total : "—"} />
          </>
        }
        hint="哪些工作流修订的节点正在使用此公式"
        aside={
          <SortOrderToggle
            size="xs"
            order={order}
            onChange={setOrder}
            ascLabel="顺序"
            descLabel="倒序"
          />
        }
      />
      <div className="flex-1">
        {refs.isPending && !refs.data ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
          </div>
        ) : refs.error && list.length === 0 ? (
          <EmptyState
            compact
            tone="warn"
            title="引用列表读取失败"
            description={refs.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={() => void refs.refetch()}>
                <RefreshCw />
                重试
              </Button>
            }
          />
        ) : list.length > 0 ? (
          <ul>
            {list.map((r, i) => {
              const req = definition
                ? resolveDefinitionInputRequirement(definition, r.use.outputs.length > 0 ? r.use.outputs : undefined)
                : undefined;
              const periodLabel =
                !r.use.inputs || req?.mode === "none"
                  ? null
                  : req?.mode === "closed_day" &&
                      r.use.inputs.period === "day" &&
                      !r.use.inputs.include_in_progress
                    ? "已收盘日线"
                    : INPUT_PERIOD_LABEL[r.use.inputs.period ?? "day"];
              return (
                <li
                  key={`${r.workflow_id}-${r.revision_id}-${r.node_id}-${i}`}
                  className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-b border-border-soft px-4 py-2.5 text-xs last:border-b-0"
                >
                  <Link
                    to="/workflows/$workflowId" params={{ workflowId: r.workflow_id }}
                    className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
                  >
                    {wfName(r.workflow_id)}
                    <ArrowUpRight className="size-3" />
                  </Link>
                  <Tip content={`修订 ${r.revision_id} · 节点 ${r.node_id}`}>
                    <span className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-faint">
                      {shortId(r.revision_id, "r-")} · {r.node_id}
                    </span>
                  </Tip>
                  <div className="ml-auto flex items-center gap-1.5 text-2xs text-muted-foreground">
                    <Badge>
                      {r.context === "candidate" ? "候选" : "持仓"}
                    </Badge>
                    <span className="font-mono">
                      {r.use.outputs.join("、") || "仅筛选"}
                      {periodLabel ? ` · ${periodLabel}` : ""}
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <EmptyState
            compact
            icon={GitBranch}
            title="暂无工作流引用"
            description="在工作流图编辑器的筛选或排序节点中选择此公式后，引用关系会显示在这里"
          />
        )}
      </div>
      {refs.data && (
        <PaginationBar
          density="compact"
          page={page}
          pageSize={pageSize}
          total={total}
          itemCount={list.length}
          onPageChange={setPage}
          onPageSizeChange={setPageSize}
          pageSizeOptions={[20, 50, 100]}
        />
      )}
    </Card>
  );
}
