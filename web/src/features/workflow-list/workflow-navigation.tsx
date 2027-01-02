import { linkOptions, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";

import type { EntryOverview, Run, TradingEnvironment } from "@/shared/api/resources";
import { Skeleton } from "@/shared/ui/skeleton";

export function useWorkflowNavigation() {
  const navigate = useNavigate();
  return (workflowId: string, runId?: string, runsTab = false, nodeId?: string) => {
    const search = (prev: Record<string, unknown>) => ({ ...prev, node: nodeId });
    if (runId) {
      void navigate({ to: "/workflows/$workflowId/runs/$runId", params: { workflowId, runId }, search });
    } else if (runsTab) {
      void navigate({ to: "/workflows/$workflowId/runs", params: { workflowId }, search });
    } else {
      void navigate({ to: "/workflows/$workflowId", params: { workflowId }, search });
    }
  };
}

export function blockingTarget(id: string, plan: boolean) {
  return plan ? linkOptions({ to: "/plans/$planId", params: { planId: id } })
    : linkOptions({ to: "/execution/orders/$orderId", params: { orderId: id } });
}

export type SubmissionScopeLevel = "none" | "partial" | "all";

export function submissionState(
  entries: EntryOverview[],
  environment: TradingEnvironment,
): { label: string; level: SubmissionScopeLevel; authorized: boolean } {
  const allowed = entries.filter((entry) =>
    environment === "live" ? entry.live_authorized : entry.simulated_authorized,
  ).length;
  if (!allowed) return { label: "全禁止", level: "none", authorized: false };
  return allowed === entries.length
    ? { label: "全允许", level: "all", authorized: true }
    : { label: "部分允许", level: "partial", authorized: true };
}

export function resolveEntryLabel(
  entryNamesById: ReadonlyMap<string, string>,
  entryId: string,
): { label: string; resolved: boolean } {
  const name = entryNamesById.get(entryId);
  return name ? { label: name, resolved: true } : { label: entryId, resolved: false };
}


export function Studio({ children }: { children: ReactNode }) {
  return (
    <div className="@container flex h-full min-h-0 flex-col bg-inset">
      {children}
    </div>
  );
}

export function StudioBodySkeleton() {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-9 flex-none items-center gap-3 border-b border-border-soft bg-background px-4">
        <Skeleton className="h-3.5 w-32" />
        <Skeleton className="h-3.5 w-24" />
      </div>
      <div className="flex flex-1 items-center justify-center gap-6 p-8">
        <Skeleton className="h-14 w-44 rounded-xl" />
        <Skeleton className="h-0.5 w-10" />
        <Skeleton className="h-14 w-44 rounded-xl" />
        <Skeleton className="h-0.5 w-10" />
        <Skeleton className="h-14 w-44 rounded-xl" />
      </div>
    </div>
  );
}

export function resolveDeepLinkedRun(
  runId: string | undefined,
  listedRun: Run | undefined,
  fetchedRun: Run | undefined,
  workflowId: string,
): Run | undefined {
  if (!runId) return undefined;
  if (listedRun) return listedRun;
  return fetchedRun?.run_id === runId && fetchedRun.workflow_id === workflowId ? fetchedRun : undefined;
}

export function ContextStrip({ children }: { children: ReactNode }) {
  return (
    <div className="@container flex min-h-9 flex-none flex-wrap items-center gap-x-3 gap-y-1 border-b border-border-soft bg-inset px-3 py-1.5 sm:px-4">
      {children}
    </div>
  );
}

export function RunSkeleton() {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-11 flex-none items-center gap-3 border-b bg-inset/60 px-4">
        <Skeleton className="h-4 w-36" />
        <Skeleton className="h-4 w-48" />
        <Skeleton className="ml-auto h-4 w-24" />
      </div>
      <div className="flex flex-1 items-center justify-center gap-6 p-8">
        <Skeleton className="h-16 w-40 rounded-lg" />
        <Skeleton className="h-0.5 w-8" />
        <Skeleton className="h-16 w-40 rounded-lg" />
      </div>
      <div className="flex h-11 flex-none items-center gap-3 border-t border-border-soft bg-card px-4">
        <Skeleton className="h-6 w-24 rounded-md" />
        <Skeleton className="h-6 w-20 rounded-md" />
        <Skeleton className="h-6 w-20 rounded-md" />
      </div>
    </div>
  );
}
