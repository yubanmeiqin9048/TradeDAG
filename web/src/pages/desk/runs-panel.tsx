/**
 * 今日盯盘 · 今日轮次与管线漏斗巡检视图：
 * - 在盯盘台内实时查看当日与最近工作流轮次、节点计算漏斗及生成批次，无需切去策略工作室画布即可判断「跑了没、卡在哪、筛剩几只」；
 * - 需要深查逐节点成员或对照原修订节点图时，一键直达策略工作室对应轮次深链。
 */
import { Activity, ArrowUpRight, RefreshCw, Workflow as WorkflowIcon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { api, type Run, type Workflow } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CopyableId } from "@/components/ui/copy-button";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Skeleton } from "@/components/ui/skeleton";
import { useNow } from "@/hooks/use-now";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, routeHref } from "@/hooks/use-route";
import { beijingDateTime, beijingTime, shortId } from "@/lib/format";
import type { NodeKind } from "@/lib/graph";
import { RESULT_STATUS, resultCountText, RUN_STATUS } from "@/lib/labels";
import { cn } from "@/lib/utils";

import { beijingDay } from "../pending/helpers";

export function DeskRunsPanel({
  runId,
  workflows,
  seedRuns,
}: {
  runId?: string;
  workflows: Workflow[];
  seedRuns: Run[];
}) {
  const now = useNow();
  const runs = usePoll((s) => api.runs({ limit: 50 }, s), [], { topics: ["runs"] });
  const [selectedId, setSelectedId] = useState<string | undefined>(runId);
  const [todayOnly, setTodayOnly] = useState(true);

  useEffect(() => {
    if (runId) setSelectedId(runId);
  }, [runId]);

  const wfName = useMemo(() => {
    const map = new Map(workflows.map((w) => [w.workflow_id, w.name]));
    return (id: string) => map.get(id) ?? shortId(id, "W-");
  }, [workflows]);

  const merged = useMemo(() => {
    const byId = new Map<string, Run>();
    for (const r of runs.data?.items ?? []) byId.set(r.run_id, r);
    for (const r of seedRuns) if (!byId.has(r.run_id)) byId.set(r.run_id, r);
    return [...byId.values()].sort((a, b) => b.started_at.localeCompare(a.started_at));
  }, [runs.data, seedRuns]);

  const todayKey = beijingDay(new Date(now).toISOString());
  const todayList = useMemo(() => merged.filter((r) => beijingDay(r.started_at) === todayKey), [merged, todayKey]);
  const visible = todayOnly ? todayList : merged;

  const current =
    merged.find((r) => r.run_id === selectedId) ?? visible[0];

  const selectRun = (id: string) => {
    setSelectedId(id);
    navigateHash(routeHref.deskRun(id));
  };

  const initialLoading = runs.loading && !runs.data && seedRuns.length === 0;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden">
      {runs.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={() => void runs.reload()}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          轮次列表读取失败（{runs.error.problem.message}），当前显示已有缓存结果。
        </Banner>
      )}

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto lg:grid-cols-[340px_minmax(0,1fr)] lg:overflow-hidden">
        <Card className="flex min-h-[260px] flex-col overflow-hidden lg:h-full lg:min-h-0">
          <CardHeader
            title={
              <>
                <span>{todayOnly ? "今日轮次" : "最近轮次"}</span>
                <CountBadge value={visible.length} />
              </>
            }
            hint="按触发启动时间倒序"
            aside={
              <div className="flex items-center gap-1.5">
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-7 px-2 text-2xs"
                  onClick={() => setTodayOnly((v) => !v)}
                >
                  {todayOnly ? `查看最近 (${merged.length})` : `仅看今日 (${todayList.length})`}
                </Button>
                <RefreshButton
                  tip="刷新轮次列表"
                  aria-label="刷新轮次列表"
                  refreshing={runs.refreshing}
                  onRefresh={() => runs.reload()}
                />
              </div>
            }
          />

          <div className="min-h-0 flex-1 overflow-y-auto">
            {initialLoading ? (
              <div className="space-y-2.5 p-3.5">
                <Skeleton className="h-14 w-full rounded-lg" />
                <Skeleton className="h-14 w-full rounded-lg" />
                <Skeleton className="h-14 w-full rounded-lg" />
              </div>
            ) : visible.length > 0 ? (
              <ul>
                {visible.map((r) => {
                  const [stLabel, stTone] = RUN_STATUS[r.status];
                  const on = current?.run_id === r.run_id;
                  return (
                    <li key={r.run_id}>
                      <button
                        type="button"
                        onClick={() => selectRun(r.run_id)}
                        aria-current={on || undefined}
                        className={cn(
                          "block w-full border-b border-border-soft px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                          on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                        )}
                      >
                        <div className="flex items-center gap-2">
                          <span className="min-w-0 truncate text-xs font-semibold text-foreground">
                            {wfName(r.workflow_id)}
                          </span>
                          <Badge tone={stTone} dot={r.status === "running"} className="ml-auto flex-none">
                            {stLabel}
                          </Badge>
                        </div>
                        <div className="mt-1.5 flex items-center justify-between text-2xs text-faint">
                          <span className="font-mono">{shortId(r.run_id, "R-")}</span>
                          <span className="font-mono">
                            {todayOnly ? beijingTime(r.started_at) : beijingDateTime(r.started_at)}
                          </span>
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <EmptyState
                compact
                icon={Activity}
                title={todayOnly ? "今日尚无触发轮次" : "尚无历史轮次"}
                description={
                  todayOnly
                    ? "定时触发节点到点或手动点击「入口与授权 → 运行」后，轮次进度会实时出现在这里"
                    : "在策略工作室配置触发节点后即可按排期或手动启动轮次"
                }
                action={
                  todayOnly && merged.length > 0 ? (
                    <Button size="sm" variant="secondary" onClick={() => setTodayOnly(false)}>
                      查看最近历史轮次（{merged.length}）
                    </Button>
                  ) : (
                    <a
                      href={routeHref.studio("workflows")}
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-secondary px-2.5 text-2xs font-medium text-body hover:bg-accent"
                    >
                      前往策略工作室
                      <ArrowUpRight className="size-3" />
                    </a>
                  )
                }
              />
            )}
          </div>
        </Card>

        <div className="flex min-h-0 min-w-0 flex-col lg:h-full lg:overflow-y-auto">
          {current ? (
            <RunFunnelCard key={current.run_id} run={current} workflowName={wfName(current.workflow_id)} />
          ) : (
            <Card className="flex flex-1 items-center justify-center">
              <EmptyState
                icon={WorkflowIcon}
                title="选择一个轮次查看节点计算漏斗"
                description="可快速核对每个节点的通过数量、耗时与交易批次交接状态"
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

function RunFunnelCard({ run, workflowName }: { run: Run; workflowName: string }) {
  const results = usePoll((s) => api.runResults(run.run_id, { limit: 100 }, s), [run.run_id], { topics: ["runs"] });
  const revision = usePoll(
    (s) => api.revision(run.workflow_id, run.revision_id, s),
    [run.workflow_id, run.revision_id],
  );
  const batches = usePoll((s) => api.batches({ run_id: run.run_id, limit: 20 }, s), [run.run_id], {
    topics: ["runs", "plans"],
  });

  const kindByNodeId = useMemo(() => {
    const map = new Map<string, NodeKind>();
    for (const n of revision.data?.graph.nodes ?? []) {
      map.set(n.node_id, n.config.kind as NodeKind);
    }
    return map;
  }, [revision.data]);

  const [stLabel, stTone] = RUN_STATUS[run.status];
  const nodeResults = results.data?.items ?? [];
  const batchList = batches.data?.items ?? [];

  return (
    <Card className="flex flex-col overflow-hidden">
      <CardHeader
        title={
          <div className="flex min-w-0 items-center gap-2">
            <span className="truncate">{workflowName}</span>
            <Badge tone={stTone} dot={run.status === "running"}>
              {stLabel}
            </Badge>
            <CopyableId value={run.run_id} label="轮次编号" display={shortId(run.run_id, "R-")} />
          </div>
        }
        hint={`启动 ${beijingDateTime(run.started_at)}${run.ended_at ? ` · 结束 ${beijingTime(run.ended_at)}` : " · 计算进行中"}`}
        aside={
          <a
            href={routeHref.workflow(run.workflow_id, { runId: run.run_id })}
            className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-secondary px-2.5 text-2xs font-medium text-body hover:bg-accent"
          >
            在画布中深查成员
            <ArrowUpRight className="size-3" />
          </a>
        }
      />

      <div className="flex flex-col gap-4 p-4">
        <dl className="grid grid-cols-2 gap-3 rounded-lg border border-border-soft bg-inset/45 p-3 text-xs sm:grid-cols-4">
          <div>
            <dt className="text-2xs text-faint">触发入口</dt>
            <dd className="mt-0.5 truncate font-mono font-medium text-foreground">{run.entry_id}</dd>
          </div>
          <div>
            <dt className="text-2xs text-faint">依据修订</dt>
            <dd className="mt-0.5 font-mono font-medium text-foreground">{shortId(run.revision_id, "r-")}</dd>
          </div>
          <div>
            <dt className="text-2xs text-faint">覆盖节点</dt>
            <dd className="mt-0.5 font-mono font-medium text-foreground">{run.node_ids.length} 个</dd>
          </div>
          <div>
            <dt className="text-2xs text-faint">生成交易批次</dt>
            <dd className="mt-0.5 font-mono font-medium text-foreground">
              {batches.data ? `${batchList.length} 批` : "—"}
            </dd>
          </div>
        </dl>

        <div>
          <h3 className="mb-2 text-xs font-semibold text-body">节点执行漏斗</h3>
          {results.loading && !results.data ? (
            <div className="space-y-2">
              <Skeleton className="h-9 w-full rounded-md" />
              <Skeleton className="h-9 w-full rounded-md" />
              <Skeleton className="h-9 w-full rounded-md" />
            </div>
          ) : results.error ? (
            <Banner tone="warn" variant="inline">
              节点结果读取失败：{results.error.problem.message}
            </Banner>
          ) : nodeResults.length === 0 ? (
            <p className="rounded-lg border border-dashed border-border-soft bg-inset/35 px-3 py-4 text-center text-2xs text-faint">
              暂无已记录的节点结果
            </p>
          ) : (
            <div className="overflow-hidden rounded-lg border border-border-soft">
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-border-soft bg-inset/50 text-left text-2xs text-faint [&>th]:px-3 [&>th]:py-2 [&>th]:font-medium">
                    <th>节点</th>
                    <th>类型</th>
                    <th>状态</th>
                    <th>结果规模</th>
                    <th>原因 / 备注</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-soft">
                  {nodeResults.map((nr) => {
                    const [rLabel, rTone] = RESULT_STATUS[nr.status];
                    const nodeKind = kindByNodeId.get(nr.node_id);
                    const countKnown = nr.status === "succeeded" || nr.status === "partial";
                    const scaleText =
                      countKnown && nodeKind
                        ? resultCountText(nodeKind, nr)
                        : countKnown
                          ? `共 ${nr.total}`
                          : "—";
                    return (
                      <tr key={nr.result_id} className="hover:bg-overlay/[.02]">
                        <td className="px-3 py-2 font-mono text-2xs font-medium text-foreground">{nr.node_id}</td>
                        <td className="px-3 py-2 text-2xs text-muted-foreground">{nodeKind ?? "—"}</td>
                        <td className="px-3 py-2">
                          <Badge tone={rTone}>{rLabel}</Badge>
                        </td>
                        <td className="px-3 py-2 font-mono text-2xs text-body">{scaleText}</td>
                        <td className="px-3 py-2 text-2xs text-faint">{nr.problem?.message ?? "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}
