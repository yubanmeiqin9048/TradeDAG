import { Clock, Plus, Trash2, Zap } from "lucide-react";
import { useState } from "react";

import { getNodeTemplates } from "@/shared/lib/field-catalog";
import { shortId } from "@/shared/lib/format";
import { ORDER_EVENT_KIND_LABEL, ORDER_EVENT_KIND_SHORT } from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/button";
import { NumberInput } from "@/shared/ui/number-input";
import { Tip } from "@/shared/ui/tooltip";

import { defaultSchedule, ENTRY_DURATIONS } from "../lib/graph";
import type { NodeSummaryLines, SummaryCatalog } from "../lib/node-summary-helpers";
import { CollapsibleSection, Field, HelpTip, Section, Segmented, Select } from "../inspector-primitives";
import type { EditorContext } from "../value-spec-editor";
import { ClockField } from "./shared";
import type { AnyNodeConfigOf, Catalog, NodeConfigOf, NodeDescriptor, NodeInspectorProps } from "./types";

const ORDER_EVENT_KIND_OPTIONS: [
  Extract<NodeConfigOf<"trigger">["schedule"], { mode: "order_event" }>["event_kind"],
  string,
][] = Object.entries(ORDER_EVENT_KIND_LABEL) as [
  Extract<NodeConfigOf<"trigger">["schedule"], { mode: "order_event" }>["event_kind"],
  string,
][];

function scheduleSummary(schedule: NodeConfigOf<"trigger">["schedule"]): string {
  switch (schedule.mode) {
    case "manual":
      return "仅手动";
    case "daily": {
      const unique = [...new Set(schedule.times.map((t) => t.trim()).filter(Boolean))].sort();
      if (unique.length === 0) return "每日 未设";
      if (unique.length === 1) return `每日 ${unique[0]}`;
      return `每日 ${unique[0]} 等 ${unique.length} 时刻`;
    }
    case "interval":
      return `每 ${schedule.seconds || "?"}s · ${schedule.windows.length} 个窗口`;
    case "watchlist_event": {
      const base = `股票池${schedule.change === "joined" ? "加入" : "移出"}`;
      const winCount = schedule.windows?.length ?? 0;
      return winCount > 0 ? `${base} · ${winCount} 个窗口` : base;
    }
    case "order_event": {
      const base = `委托·${ORDER_EVENT_KIND_LABEL[schedule.event_kind]}`;
      const winCount = schedule.windows?.length ?? 0;
      return winCount > 0 ? `${base} · ${winCount} 个窗口` : base;
    }
  }
}

function scheduleShortLabel(
  schedule: AnyNodeConfigOf<"trigger">["schedule"],
  catalog?: SummaryCatalog,
): string {
  if (schedule.mode === "manual") return "手动触发";
  if (schedule.mode === "daily") {
    const first = schedule.times[0]?.slice(0, 5) ?? "";
    const extra = schedule.times.length > 1 ? ` 等 ${schedule.times.length} 个时刻` : "";
    return first ? `每日 ${first}${extra}` : "每日定时";
  }
  if (schedule.mode === "watchlist_event") {
    const wlName = schedule.watchlist_id
      ? catalog?.watchlists?.find((w) => w.watchlist_id === schedule.watchlist_id)?.name ?? shortId(schedule.watchlist_id)
      : "未选股票池";
    const win = schedule.windows?.length ? `（${schedule.windows.length} 时段）` : "";
    return `${wlName} ${schedule.change === "joined" ? "加入" : "移出"}${win}`;
  }
  if (schedule.mode === "order_event") {
    const kind = ORDER_EVENT_KIND_SHORT[schedule.event_kind] ?? schedule.event_kind;
    const side = schedule.side === "buy" ? "买入" : schedule.side === "sell" ? "卖出" : "";
    const win = schedule.windows?.length ? `（${schedule.windows.length} 时段）` : "";
    return `委托${side}${kind}${win}`;
  }
  const win = schedule.windows?.length ? `（${schedule.windows.length} 时段）` : "";
  return `每 ${schedule.seconds}s${win}`;
}

type WindowItem = { start: string; end: string };

function ScheduleWindowsEditor({
  windows,
  minWindows,
  label,
  emptyHint,
  defaultWindow,
  onChange,
}: {
  windows: readonly WindowItem[];
  minWindows: number;
  label: string;
  emptyHint?: string;
  defaultWindow: WindowItem;
  onChange: (next: WindowItem[]) => void;
}) {
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between">
        <span className="flex items-center gap-1 text-2xs font-medium text-muted-foreground">
          <Clock aria-hidden className="size-3 text-faint" />
          {label}
        </span>
        <Button
          size="sm"
          variant="ghost"
          className="h-6 px-2"
          onClick={() =>
            onChange([...windows, windows.length === 0 ? defaultWindow : { start: "", end: "" }])
          }
        >
          <Plus />
          添加窗口
        </Button>
      </div>
      {windows.length === 0 && emptyHint ? (
        <p className="text-2xs text-muted-foreground">{emptyHint}</p>
      ) : (
        <div className="flex flex-col gap-1.5">
          {windows.map((win, idx) => (
            <div
              key={idx}
              className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)_28px] items-center gap-1.5"
            >
              <ClockField
                compact
                label={`窗口 ${idx + 1} 开始`}
                value={win.start}
                change={(v) =>
                  onChange(windows.map((w, i) => (i === idx ? { ...w, start: v } : w)))
                }
              />
              <span className="text-2xs text-faint">–</span>
              <ClockField
                compact
                label={`窗口 ${idx + 1} 结束`}
                value={win.end}
                change={(v) =>
                  onChange(windows.map((w, i) => (i === idx ? { ...w, end: v } : w)))
                }
              />
              <Tip content={windows.length <= minWindows ? `至少保留 ${minWindows} 个窗口` : "删除窗口"}>
                <button
                  type="button"
                  aria-label="删除窗口"
                  disabled={windows.length <= minWindows}
                  onClick={() => onChange(windows.filter((_, i) => i !== idx))}
                  className="grid size-7 place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-fail-fg disabled:pointer-events-none disabled:opacity-35"
                >
                  <Trash2 className="size-3.5" />
                </button>
              </Tip>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ScheduleForm({
  schedule,
  change,
  catalog,
  editorContext,
}: {
  schedule: NodeConfigOf<"trigger">["schedule"];
  change: (schedule: NodeConfigOf<"trigger">["schedule"]) => void;
  catalog: Catalog;
  editorContext?: EditorContext;
}) {
  const watchlists = catalog.watchlists ?? [];
  const activeUnits = catalog.units.filter((u) => !u.archived);
  const tradeNodes = (editorContext?.graph?.nodes ?? []).filter((n) => n.config.kind === "trade");
  return (
    <Section title="触发调度" aside={scheduleSummary(schedule)}>
      <Field label="调度模式">
        <Select
          ariaLabel="调度模式"
          value={schedule.mode}
          options={[
            ["manual", "仅手动"],
            ["daily", "交易日指定时刻"],
            ["interval", "交易日窗口内固定间隔"],
            ["watchlist_event", "股票池变化事件"],
            ["order_event", "委托事件"],
          ]}
          onChange={(mode) => {
            const next = defaultSchedule(mode);
            if (next.mode === "watchlist_event" && !next.watchlist_id) {
              change({ ...next, watchlist_id: watchlists[0]?.watchlist_id ?? "" });
            } else {
              change(next);
            }
          }}
        />
      </Field>

      {schedule.mode === "daily" && (
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-1 text-2xs font-medium text-muted-foreground">
              <Clock aria-hidden className="size-3 text-faint" />
              每日指定时刻（北京时间）
            </span>
            <Button
              size="sm"
              variant="ghost"
              className="h-6 px-2"
              onClick={() => {
                const candidate = schedule.times.includes("14:50:00") ? "09:30:00" : "14:50:00";
                change({ ...schedule, times: [...schedule.times, candidate] });
              }}
            >
              <Plus />
              添加时刻
            </Button>
          </div>
          <div className="flex flex-col gap-1.5">
            {schedule.times.map((at, index) => (
              <div
                key={index}
                className="grid grid-cols-[24px_minmax(0,1fr)_28px] items-center gap-1.5"
              >
                <span className="font-mono text-2xs text-faint tabular-nums">#{index + 1}</span>
                <div className="min-w-0">
                  <ClockField
                    compact
                    label={`每日指定时刻 ${index + 1}`}
                    value={at}
                    change={(value) => {
                      const next = schedule.times.map((item, idx) => (idx === index ? value : item));
                      change({ ...schedule, times: next });
                    }}
                  />
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={`删除时刻 ${index + 1}`}
                  disabled={schedule.times.length <= 1}
                  className="size-7 p-0 text-faint hover:text-fail-fg"
                  onClick={() =>
                    change({
                      ...schedule,
                      times: schedule.times.filter((_, idx) => idx !== index),
                    })
                  }
                >
                  <Trash2 className="size-3.5" />
                </Button>
              </div>
            ))}
          </div>
          {new Set(schedule.times).size < schedule.times.length && (
            <p className="text-2xs text-muted-foreground">重复时刻按精确到秒去重，仅触发一次。</p>
          )}
        </div>
      )}

      {schedule.mode === "interval" && (
        <>
          <Field label="间隔秒数" tip="从各窗口开始对齐，结束时刻不触发，不截断已接纳轮次。">
            <div className="w-32">
              <NumberInput
                aria-label="间隔秒数"
                integer
                value={schedule.seconds}
                onChange={(seconds) => change({ ...schedule, seconds })}
              />
            </div>
          </Field>

          <ScheduleWindowsEditor
            windows={schedule.windows}
            minWindows={1}
            label="运行时间窗口"
            defaultWindow={{ start: "09:30:00", end: "11:30:00" }}
            onChange={(windows) => change({ ...schedule, windows })}
          />
        </>
      )}

      {schedule.mode === "watchlist_event" && (
        <>
          <Field label="监听股票池" tip="手工维护和工作流写入均按实际成员变化触发，仅更新快照不触发。">
            <Select
              ariaLabel="监听股票池"
              value={schedule.watchlist_id}
              placeholder="选择目标股票池"
              options={watchlists.map((w) => [w.watchlist_id, w.name])}
              onChange={(watchlist_id) => change({ ...schedule, watchlist_id })}
            />
          </Field>
          <Field label="变化方向">
            <Segmented
              label="股票池变化方向"
              value={schedule.change}
              options={[
                ["joined", "成员加入"],
                ["removed", "成员移出"],
              ]}
              onChange={(nextChange) => change({ ...schedule, change: nextChange })}
            />
          </Field>
          <ScheduleWindowsEditor
            windows={schedule.windows ?? []}
            minWindows={0}
            label="触发时间窗口（可选）"
            emptyHint="不限时段，事件到达即响应；设置窗口后仅在窗口内触发，窗口外事件不补发。"
            defaultWindow={{ start: "09:30:00", end: "14:57:00" }}
            onChange={(windows) => change({ ...schedule, windows })}
          />
        </>
      )}

      {schedule.mode === "order_event" && (
        <>
          <Field label="委托事件类型" tip="逐笔成交提供本笔价量；终结事件提供累计股数、金额与成交均价。">
            <Select
              ariaLabel="委托事件类型"
              value={schedule.event_kind}
              options={ORDER_EVENT_KIND_OPTIONS}
              onChange={(event_kind) => change({ ...schedule, event_kind })}
            />
          </Field>
          <Field label="监听范围">
            <Segmented
              label="委托监听范围"
              value={schedule.scope ?? "current_workflow"}
              options={[
                ["current_workflow", "本工作流"],
                ["units", "指定交易单元"],
              ]}
              onChange={(scope) =>
                change({
                  ...schedule,
                  scope,
                  node_ids: scope === "units" ? [] : (schedule.node_ids ?? []),
                })
              }
            />
          </Field>
          {(schedule.scope ?? "current_workflow") === "current_workflow" && tradeNodes.length > 0 && (
            <Field label="来源交易节点" tip="不选表示监听本工作流全部交易节点。">
              <div className="flex flex-wrap gap-1.5">
                {tradeNodes.map((tn) => {
                  const selected = (schedule.node_ids ?? []).includes(tn.node_id);
                  const label = tn.name?.trim() || (tn.config.kind === "trade" ? tn.config.action : tn.node_id);
                  return (
                    <button
                      key={tn.node_id}
                      type="button"
                      onClick={() => {
                        const prev = schedule.node_ids ?? [];
                        const next = selected ? prev.filter((id) => id !== tn.node_id) : [...prev, tn.node_id];
                        change({ ...schedule, node_ids: next });
                      }}
                      className={cn(
                        "rounded-md border px-2 py-1 text-2xs transition-colors",
                        selected
                          ? "border-primary bg-primary/10 font-medium text-foreground"
                          : "border-border-soft bg-card text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            </Field>
          )}
          <Field
            label={(schedule.scope ?? "current_workflow") === "units" ? "监听交易单元" : "交易单元"}
            tip={(schedule.scope ?? "current_workflow") === "units" ? undefined : "不选表示不限交易单元。"}
          >
            <div className="flex flex-wrap gap-1.5">
              {activeUnits.map((u) => {
                const selected = (schedule.unit_ids ?? []).includes(u.unit_id);
                return (
                  <button
                    key={u.unit_id}
                    type="button"
                    onClick={() => {
                      const prev = schedule.unit_ids ?? [];
                      const next = selected ? prev.filter((id) => id !== u.unit_id) : [...prev, u.unit_id];
                      change({ ...schedule, unit_ids: next });
                    }}
                    className={cn(
                      "rounded-md border px-2 py-1 text-2xs transition-colors",
                      selected
                        ? "border-primary bg-primary/10 font-medium text-foreground"
                        : "border-border-soft bg-card text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {u.config.name}
                  </button>
                );
              })}
            </div>
          </Field>
          <Field label="买卖方向筛选">
            <Segmented
              label="委托方向筛选"
              value={schedule.side ?? "all"}
              options={[
                ["all", "全部"],
                ["buy", "仅买入"],
                ["sell", "仅卖出"],
              ]}
              onChange={(val) => change({ ...schedule, side: val === "all" ? null : val })}
            />
          </Field>
          <ScheduleWindowsEditor
            windows={schedule.windows ?? []}
            minWindows={0}
            label="触发时间窗口（可选）"
            emptyHint="不限时段，事件到达即响应；设置窗口后仅在窗口内触发，窗口外事件不补发。"
            defaultWindow={{ start: "09:30:00", end: "14:57:00" }}
            onChange={(windows) => change({ ...schedule, windows })}
          />
        </>
      )}
    </Section>
  );
}

function TriggerInspector({
  config: c,
  onChange,
  catalog,
  editorContext,
  hasTradePath = true,
}: NodeInspectorProps<"trigger">) {
  const [deadlinesOpen, setDeadlinesOpen] = useState(false);
  const visibleDurations = hasTradePath
    ? ENTRY_DURATIONS
    : ENTRY_DURATIONS.filter((item) => item.key !== "plan_seconds");
  const deadlineAside = hasTradePath
    ? `${c.run_seconds}s / ${c.result_seconds}s / ${c.plan_seconds}s`
    : `${c.run_seconds}s / ${c.result_seconds}s`;

  return (
    <>
      <ScheduleForm
        schedule={c.schedule}
        change={(schedule) => onChange({ ...c, schedule })}
        catalog={catalog}
        editorContext={editorContext}
      />

      <CollapsibleSection
        title="执行期限"
        summary={deadlineAside}
        open={deadlinesOpen}
        onOpenChange={setDeadlinesOpen}
        triggerAriaLabel="展开或收起执行期限"
      >
        <div className="flex flex-col gap-2">
          {visibleDurations.map(({ key, label, hint }) => (
            <div
              key={key}
              className="grid grid-cols-[minmax(0,1fr)_96px] items-center gap-2"
            >
              <span className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground">
                <span className="truncate">{label}</span>
                <HelpTip content={hint} label={`${label}说明`} />
              </span>
              <NumberInput
                aria-label={`${label}（秒）`}
                integer
                className="text-right"
                value={c[key]}
                onChange={(v) => onChange({ ...c, [key]: v })}
              />
            </div>
          ))}
        </div>
      </CollapsibleSection>
    </>
  );
}

export const triggerDescriptor: NodeDescriptor<"trigger"> = {
  kind: "trigger",
  visual: {
    icon: Zap,
    tone: "bg-node-trigger-bg text-node-trigger-fg ring-node-trigger-ring",
  },
  summary(c, catalog) {
    const parts = [scheduleShortLabel(c.schedule, catalog)];
    const defaults = getNodeTemplates().trigger_defaults;
    if (
      c.run_seconds !== defaults.run_seconds ||
      c.result_seconds !== defaults.result_seconds ||
      c.plan_seconds !== defaults.plan_seconds
    ) {
      parts.push(`期限 ${c.run_seconds}/${c.result_seconds}/${c.plan_seconds}s`);
    }
    return parts.join(" · ");
  },
  summaryLines(c, catalog): NodeSummaryLines {
    const primary = scheduleShortLabel(c.schedule, catalog);
    const defaults = getNodeTemplates().trigger_defaults;
    const customTimeout =
      c.run_seconds !== defaults.run_seconds ||
      c.result_seconds !== defaults.result_seconds ||
      c.plan_seconds !== defaults.plan_seconds;
    const secondary = customTimeout
      ? `轮次 ${c.run_seconds}s · 有效 ${c.result_seconds}s · 计划 ${c.plan_seconds}s`
      : c.schedule.mode === "interval" && c.schedule.windows?.length
        ? c.schedule.windows.map((w) => `${w.start.slice(0, 5)}-${w.end.slice(0, 5)}`).join(" / ")
        : undefined;
    return { primary, secondary, unconfigured: primary.includes("未选") };
  },
  Inspector: TriggerInspector,
};
