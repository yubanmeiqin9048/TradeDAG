import { useQuery } from "@tanstack/react-query";
import { GitBranch } from "lucide-react";
import { useRef } from "react";

import { revisionQueryOptions } from "@/shared/api/queries";
import {
  type Batch,
  type NodeResult,
  type Page,
  type Plan,
  type PlanningSkip,
  type Run,
} from "@/shared/api/resources";
import { securityText } from "@/shared/components/security-label";
import { beijingTime, shortId } from "@/shared/lib/format";
import { ENVIRONMENT_LABEL, RUN_STATUS } from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Banner } from "@/shared/ui/banner";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { StatusDot } from "@/shared/ui/status-dot";
import { Tip } from "@/shared/ui/tooltip";

import type { RunBranch } from "@/features/workflow-editor/lib/graph";
import { unitLabel } from "@/features/workflow-editor/lib/node-summary";
import { RunDetail } from "./run-detail";
import type { NodeCatalog } from "./run-stock-trace";
import { resolveEntryLabel, RunSkeleton } from "./workflow-navigation";

const DAY = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** 北京日期分组标题：今天、昨天，其余为 MM-DD。 */
export function dayLabel(iso: string, now = Date.now()): string {
  const key = DAY.format(new Date(iso));
  if (key === DAY.format(new Date(now))) return "今天";
  if (key === DAY.format(new Date(now - 86_400_000))) return "昨天";
  return key.slice(5).replace("/", "-");
}

export function duration(run: Run): string {
  if (!run.ended_at) return run.status === "running" ? "进行中" : "—";
  const s = Math.round(
    (new Date(run.ended_at).getTime() - new Date(run.started_at).getTime()) /
      1000,
  );
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}

export function runTriggerModeLabel(run: Run): string {
  if (run.event_id) return "事件";
  if (run.scheduled_at) return "定时";
  return "手动";
}

export function RunList({
  runs,
  currentId,
  revisionId,
  entryNames,
  onSelect,
}: {
  runs: Run[];
  currentId?: string;
  revisionId: string;
  /** 当前修订的入口名称；找不到时显示入口原身份。 */
  entryNames: Map<string, string>;
  onSelect: (runId: string) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  const groups: { day: string; runs: Run[] }[] = [];
  for (const r of runs) {
    const day = dayLabel(r.started_at);
    const last = groups.at(-1);
    if (last?.day === day) last.runs.push(r);
    else groups.push({ day, runs: [r] });
  }

  const moveByKey = (runId: string, key: string): boolean => {
    const idx = runs.findIndex((item) => item.run_id === runId);
    if (idx < 0) return false;
    let nextIdx = -1;
    if (key === "ArrowDown") nextIdx = Math.min(runs.length - 1, idx + 1);
    else if (key === "ArrowUp") nextIdx = Math.max(0, idx - 1);
    else if (key === "Home") nextIdx = 0;
    else if (key === "End") nextIdx = runs.length - 1;
    if (nextIdx < 0 || nextIdx === idx) return nextIdx === idx;
    const target = runs[nextIdx];
    if (!target) return false;
    onSelect(target.run_id);
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>("[data-run-item-id]");
    buttons?.[nextIdx]?.focus();
    return true;
  };

  return (
    <div ref={listRef} className="min-h-0 flex-1 overflow-y-auto">
      {groups.map((g) => (
        <section key={g.day}>
          <h3 className="sticky top-0 z-10 flex items-center justify-between border-b border-border-soft bg-background/95 px-3.5 py-1 text-2xs font-medium text-faint backdrop-blur-[2px]">
            {g.day}
            <span className="font-mono font-normal tabular-nums">{g.runs.length}</span>
          </h3>
          <ul className="relative p-1.5">
            <span aria-hidden className="pointer-events-none absolute top-4 bottom-4 left-[17px] w-px bg-border-soft" />
            {g.runs.map((r) => {
              const [label, tone] = RUN_STATUS[r.status];
              const on = r.run_id === currentId;
              const current = r.revision_id === revisionId;
              const entryLabel = resolveEntryLabel(entryNames, r.entry_id);
              const calmStatus = r.status === "succeeded";
              const triggerMode = runTriggerModeLabel(r);
              return (
                <li key={r.run_id} className="relative">
                  <Tip
                    side="left"
                    content={`入口 ${entryLabel.label}（${triggerMode}触发）· 轮次 ${r.run_id} · ${current ? "当前修订" : "历史修订"} ${r.revision_id} · ↑/↓ 切换轮次`}
                  >
                    <button
                      type="button"
                      data-run-item-id={r.run_id}
                      onClick={() => onSelect(r.run_id)}
                      onKeyDown={(e) => {
                        if (moveByKey(r.run_id, e.key)) {
                          e.preventDefault();
                        }
                      }}
                      aria-current={on || undefined}
                      className={cn(
                        "relative flex w-full items-center gap-2 rounded-lg py-2 pr-2.5 pl-6 text-left transition-colors hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        on && "bg-inset font-medium shadow-control ring-1 ring-border/85 ring-inset dark:bg-accent/80",
                      )}
                    >
                      <StatusDot
                        tone={tone}
                        pulse={tone === "live"}
                        className={cn(
                          "absolute top-1/2 left-[8px] -translate-y-1/2 ring-2",
                          on ? "ring-inset dark:ring-accent" : "ring-card",
                        )}
                      />
                      <span className="min-w-0 flex-1">
                        <span className="flex items-center justify-between gap-1.5">
                          <span className="flex min-w-0 items-baseline gap-1.5">
                            <span className="font-mono text-xs font-semibold text-foreground tabular-nums">
                              {beijingTime(r.started_at)}
                            </span>
                            <span className="flex-none text-[10.5px] text-muted-foreground">
                              {triggerMode}
                            </span>
                            <span className="font-mono text-2xs text-faint tabular-nums">
                              {duration(r)}
                            </span>
                          </span>
                          {calmStatus ? (
                            <span className="flex-none text-2xs text-faint">{label}</span>
                          ) : (
                            <Badge tone={tone} className="h-4.5 flex-none px-1.5 text-[10px]">
                              {label}
                            </Badge>
                          )}
                        </span>
                        <span className="mt-0.5 flex items-center gap-1.5 text-2xs">
                          <span
                            className={cn(
                              "min-w-0 flex-1 truncate",
                              entryLabel.resolved ? "text-body" : "font-mono text-muted-foreground",
                            )}
                          >
                            {entryLabel.label}
                          </span>
                          <span className="flex-none font-mono text-[10px] text-faint tabular-nums">
                            {shortId(r.run_id, "#")}
                          </span>
                          {!current && (
                            <span className="flex-none rounded border border-border-soft bg-card px-1 py-px font-mono text-[10px] text-muted-foreground tabular-nums">
                              旧 {shortId(r.revision_id, "r-")}
                            </span>
                          )}
                        </span>
                      </span>
                    </button>
                  </Tip>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

export const PLAN_OUTCOME: Record<Plan["status"], string> = {
  preview: "仅预览（未授权）",
  pending: "待人工确认",
  authorized: "已授权待发送",
  invalid: "未提交 · 计划已失效",
  submitted: "已生成原单",
};

export function tradeOutcome(run: Run, result: NodeResult, plans: Plan[]): string {
  if (result.submission_problem) return `未提交 · ${result.submission_problem.message}`;
  if (!result.total) return "无交易意图";
  if (!plans.length) return run.status === "running" ? "尚未生成计划" : "未生成计划";

  const counts = new Map<string, number>();
  for (const plan of plans) {
    const env = ENVIRONMENT_LABEL[plan.environment];
    const base = plan.reason ? `${PLAN_OUTCOME[plan.status]}：${plan.reason}` : PLAN_OUTCOME[plan.status];
    const label = `${env} · ${base}`;
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts].map(([label, count]) => `${label}（${count}）`).join("；");
}

export async function allPages<T>(load: (offset: number) => Promise<Page<T>>): Promise<Page<T>> {
  const items: T[] = [];
  while (true) {
    const page = await load(items.length);
    items.push(...page.items);
    if (!page.items.length || items.length >= page.total) return { ...page, items };
  }
}

export interface RunViewProps {
  run: Run;
  /** 从当前修订节点检视跳转进入轮次时，自动展开对应节点的明细抽屉。 */
  initialNodeId?: string;
  kindName: (k: string) => string;
  catalog: NodeCatalog;
  /** 工作流当前修订；与轮次原修订不同时在上下文条标出，并提供回到当前修订的入口。 */
  currentRevisionId?: string;
  /** 是否自动跟随最新正式轮次；关闭时固定在当前查看轮次。 */
  followLatest?: boolean;
  /** 当前工作流最新轮次标识，供切换跟随模式时定位。 */
  latestRunId?: string;
  /** 切换跟随最新轮次或固定本轮。 */
  onToggleFollowLatest?: (next: boolean) => void;
  /** 退出轮次视图、回到未选轮次的当前修订画布。 */
  onClearRun?: () => void;
}

export function RunHistory(props: RunViewProps) {
  const { workflow_id, revision_id } = props.run;
  const basis = useQuery(revisionQueryOptions(workflow_id, revision_id));
  if (basis.isPending) return <RunSkeleton />;
  if (basis.error || basis.data?.revision_id !== revision_id || basis.data.workflow_id !== workflow_id) {
    return (
      <div className="grid flex-1 place-items-center p-6">
        <Banner tone="fail" variant="inline" role="alert" className="max-w-lg px-4 py-3 text-xs">
          轮次 {props.run.run_id} 的原修订 {revision_id} 无法读取 · {basis.error?.problem.message ?? "修订身份不一致"}
        </Banner>
      </div>
    );
  }
  return <RunDetail key={props.run.run_id} {...props} graph={basis.data.graph} />;
}

export function BranchSelect({
  ariaLabel,
  value,
  branches,
  labelOf,
  onValueChange,
}: {
  ariaLabel: string;
  value: string;
  branches: RunBranch[];
  labelOf: (branch: RunBranch, idx: number) => string;
  onValueChange: (branchId: string) => void;
}) {
  return (
    <Select
      value={value}
      items={branches.map((b, idx) => ({ value: b.id, label: `${labelOf(b, idx)} (${b.nodeIds.length})` }))}
      onValueChange={(next) => {
        if (next) onValueChange(next);
      }}
    >
      <SelectTrigger
        size="sm"
        aria-label={ariaLabel}
        className="h-6.5 w-auto max-w-[148px] gap-1 border-border-soft bg-card px-2 text-2xs text-foreground shadow-none sm:max-w-[224px]"
      >
        <span className="flex min-w-0 items-center gap-1">
          <GitBranch aria-hidden className="size-3 shrink-0 text-faint" />
          <span className="min-w-0 truncate">
            <SelectValue />
          </span>
        </span>
      </SelectTrigger>
      <SelectContent align="start" className="min-w-[196px] max-w-[320px]">
        {branches.map((b, idx) => (
          <SelectItem key={b.id} value={b.id}>
            {labelOf(b, idx)} ({b.nodeIds.length})
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export type NodeSkip = PlanningSkip & Pick<Batch["intents"][number], "position" | "environment">;

export function skipLabel(skip: NodeSkip, catalog: NodeCatalog) {
  return `${unitLabel(skip.position.unit_id, catalog)}（${ENVIRONMENT_LABEL[skip.environment]}）· ${securityText(skip.position)} · 跳过 · ${skip.reason}`;
}

export type RunDrawerState =
  | { mode: "closed" }
  | { mode: "overview"; filter: "all" | "attention" }
  | { mode: "node"; resultId: string; portId?: string };

export function nodeResultsForRun(results: readonly NodeResult[], runId: string): Map<string, NodeResult> {
  return new Map(
    results.filter((r) => r.run_id === runId).map((r) => [r.node_id, r]),
  );
}

export function frozenSnapshotIdsForResults(results: readonly NodeResult[]): string[] {
  return Array.from(new Set(results.flatMap((r) => r.snapshot_ids ?? [])));
}

export function overlayLabelForResult(
  result: NodeResult,
  tradeResultCompleted: boolean,
  count: string | undefined,
  defaultLabel: string,
): string | undefined {
  if (tradeResultCompleted) return "意图已计算";
  return result.status === "succeeded" && count ? undefined : defaultLabel;
}

