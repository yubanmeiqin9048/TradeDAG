import type { EntryOverview, ScheduleSkip } from "@/shared/api/resources";
import { ORDER_EVENT_KIND_LABEL, ORDER_EVENT_KIND_SHORT, type Tone } from "./labels";

const BEIJING_PARTS = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

type BeijingDateParts = {
  year: string;
  month: string;
  day: string;
  hour: string;
  minute: string;
  second: string;
};

function getBeijingParts(date: Date): BeijingDateParts | null {
  if (Number.isNaN(date.getTime())) return null;
  const parts = BEIJING_PARTS.formatToParts(date);
  const pick = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((p) => p.type === type)?.value ?? "";
  return {
    year: pick("year"),
    month: pick("month"),
    day: pick("day"),
    hour: pick("hour"),
    minute: pick("minute"),
    second: pick("second"),
  };
}

export function trimZeroSeconds(clock: string): string {
  const trimmed = clock.trim();
  return /^(\d{2}:\d{2}):00$/.test(trimmed) ? trimmed.slice(0, 5) : trimmed;
}

export function uniqueSortedDailyTimes(times: readonly string[]): string[] {
  return [...new Set(times.map((t) => t.trim()).filter(Boolean))].sort();
}

export function formatScheduleCompact(schedule: EntryOverview["schedule"]): string {
  switch (schedule.mode) {
    case "manual":
      return "仅手动";
    case "daily": {
      const unique = uniqueSortedDailyTimes(schedule.times);
      if (unique.length === 0) return "交易日 未设";
      if (unique.length <= 2) return `交易日 ${unique.map(trimZeroSeconds).join("、")}`;
      return `交易日 ${trimZeroSeconds(unique[0]!)} 等 ${unique.length} 时刻`;
    }
    case "interval":
      return `每 ${schedule.seconds} 秒 · ${schedule.windows
        .map((w) => `${trimZeroSeconds(w.start)}–${trimZeroSeconds(w.end)}`)
        .join("、")}`;
    case "watchlist_event": {
      const base = `股票池${schedule.change === "joined" ? "加入" : "移出"}事件`;
      const wins = schedule.windows ?? [];
      return wins.length > 0
        ? `${base} · ${wins.map((w) => `${trimZeroSeconds(w.start)}–${trimZeroSeconds(w.end)}`).join("、")}`
        : base;
    }
    case "order_event": {
      const base = `委托${ORDER_EVENT_KIND_SHORT[schedule.event_kind]}`;
      const wins = schedule.windows ?? [];
      return wins.length > 0
        ? `${base} · ${wins.map((w) => `${trimZeroSeconds(w.start)}–${trimZeroSeconds(w.end)}`).join("、")}`
        : base;
    }
  }
}

export function formatScheduleFull(schedule: EntryOverview["schedule"]): string {
  switch (schedule.mode) {
    case "manual":
      return "仅手动";
    case "daily": {
      const unique = uniqueSortedDailyTimes(schedule.times);
      return `交易日 ${unique.length > 0 ? unique.join("、") : "未设"}`;
    }
    case "interval":
      return `交易日每 ${schedule.seconds} 秒 · ${schedule.windows.map((w) => `${w.start}–${w.end}`).join("、")}`;
    case "watchlist_event": {
      const base = `股票池事件 · ${schedule.change === "joined" ? "成员真实加入" : "成员真实移出"}`;
      const wins = schedule.windows ?? [];
      return wins.length > 0 ? `${base} · ${wins.map((w) => `${w.start}–${w.end}`).join("、")}` : base;
    }
    case "order_event": {
      const scopeText = schedule.scope === "units" ? "指定交易单元" : "本工作流";
      const sideText = schedule.side === "buy" ? " · 仅买入" : schedule.side === "sell" ? " · 仅卖出" : "";
      const wins = schedule.windows ?? [];
      const winText = wins.length > 0 ? ` · ${wins.map((w) => `${w.start}–${w.end}`).join("、")}` : "";
      return `委托事件 · ${ORDER_EVENT_KIND_LABEL[schedule.event_kind]}（${scopeText}${sideText}）${winText}`;
    }
  }
}

export function formatSkipReason(skip: ScheduleSkip): string {
  switch (skip.reason) {
    case "busy":
      return "入口忙";
    case "calendar_unknown":
      return "无法确认交易日历";
    case "check_elapsed":
      return "检查已跨过预定整秒";
  }
}

export interface NextTriggerDisplay {
  short: string;
  full: string;
  isToday: boolean;
  secondKey: number;
}

export function formatNextTrigger(iso: string | null | undefined, now: Date = new Date()): NextTriggerDisplay | null {
  if (!iso) return null;
  const target = new Date(iso);
  const targetParts = getBeijingParts(target);
  const nowParts = getBeijingParts(now);
  if (!targetParts || !nowParts) return null;

  const isToday =
    targetParts.year === nowParts.year &&
    targetParts.month === nowParts.month &&
    targetParts.day === nowParts.day;
  const clock =
    targetParts.second === "00"
      ? `${targetParts.hour}:${targetParts.minute}`
      : `${targetParts.hour}:${targetParts.minute}:${targetParts.second}`;
  const md = `${targetParts.month}/${targetParts.day}`;
  return {
    short: isToday ? clock : `${md} ${clock}`,
    full: isToday ? `今日 ${clock}` : `${md} ${clock}`,
    isToday,
    secondKey: Math.floor(target.getTime() / 1000),
  };
}

export type EntryStatusKind = "running" | "archived" | "paused" | "blocked" | "scheduled" | "manual";

export interface EntryStateDescriptor {
  kind: EntryStatusKind;
  statusLabel: string;
  tone: Tone;
  pulse: boolean;
  scheduleCompact: string;
  triggerLine: string;
  hoverRightText: string;
  next: NextTriggerDisplay | null;
}

export function describeEntryState(
  entry: EntryOverview,
  options: { workflowPaused?: boolean; workflowArchived: boolean; now?: Date },
): EntryStateDescriptor {
  const { workflowArchived, now = new Date() } = options;
  const scheduleCompact = formatScheduleCompact(entry.schedule);
  const next = formatNextTrigger(entry.next_scheduled_at, now);

  if (entry.current_run_id) {
    return {
      kind: "running",
      statusLabel: "运行中",
      tone: "live",
      pulse: true,
      scheduleCompact,
      triggerLine: "当前轮次执行中",
      hoverRightText: "运行中",
      next,
    };
  }
  if (workflowArchived) {
    return {
      kind: "archived",
      statusLabel: "已归档",
      tone: "mute",
      pulse: false,
      scheduleCompact,
      triggerLine: "工作流已归档",
      hoverRightText: "已归档",
      next: null,
    };
  }
  if (entry.paused) {
    return {
      kind: "paused",
      statusLabel: "已暂停",
      tone: "mute",
      pulse: false,
      scheduleCompact,
      triggerLine: "入口已暂停",
      hoverRightText: "已暂停",
      next: null,
    };
  }
  if (entry.schedule.mode === "manual") {
    return {
      kind: "manual",
      statusLabel: "仅手动",
      tone: "mute",
      pulse: false,
      scheduleCompact,
      triggerLine: "等待手动运行",
      hoverRightText: "仅手动",
      next: null,
    };
  }
  if (entry.schedule.mode === "watchlist_event" || entry.schedule.mode === "order_event") {
    const queued = entry.queued_event_count ?? 0;
    const blocked = entry.loop_blocked_event_count ?? 0;
    const detail =
      blocked > 0
        ? `防循环阻断 ${blocked} 条`
        : queued > 0
          ? `排队中 ${queued} 条`
          : "等待事件触发";
    return {
      kind: "scheduled",
      statusLabel: blocked > 0 ? "防循环阻断" : "事件监听",
      tone: blocked > 0 ? "warn" : "ok",
      pulse: false,
      scheduleCompact,
      triggerLine: detail,
      hoverRightText: blocked > 0 ? `阻断 ${blocked}` : queued > 0 ? `排队 ${queued}` : "事件监听",
      next: null,
    };
  }
  if (next) {
    return {
      kind: "scheduled",
      statusLabel: "调度中",
      tone: "ok",
      pulse: false,
      scheduleCompact,
      triggerLine: `下次 ${next.short}`,
      hoverRightText: next.full,
      next,
    };
  }
  return {
    kind: "blocked",
    statusLabel: "受阻",
    tone: "warn",
    pulse: false,
    scheduleCompact,
    triggerLine: entry.schedule_problem ?? "暂无下次预定",
    hoverRightText: "调度受阻",
    next: null,
  };
}

export interface EntrySummaryItem {
  entry: EntryOverview;
  state: EntryStateDescriptor;
  isNextBatch: boolean;
}

export interface WorkflowTriggerSummary {
  capsuleLabel: string;
  tabular: boolean;
  tone: Tone;
  pulse: boolean;
  showPlayIcon: boolean;
  headline: string;
  cautionNote: string | null;
  nextBatchIds: Set<string>;
  items: EntrySummaryItem[];
}

const SORT_PRIORITY: Record<EntryStatusKind, number> = {
  running: 0,
  scheduled: 1,
  blocked: 2,
  manual: 3,
  paused: 4,
  archived: 5,
};

export function summarizeWorkflowEntries(
  entries: readonly EntryOverview[],
  options: {
    workflowPaused?: boolean;
    workflowArchived: boolean;
    loading: boolean;
    error: boolean;
    now?: Date;
  },
): WorkflowTriggerSummary {
  const { workflowArchived, loading, error, now = new Date() } = options;

  if (error && entries.length === 0) {
    return {
      capsuleLabel: "状态未知",
      tabular: false,
      tone: "warn",
      pulse: false,
      showPlayIcon: false,
      headline: "触发入口状态读取失败",
      cautionNote: null,
      nextBatchIds: new Set(),
      items: [],
    };
  }

  if (loading && entries.length === 0) {
    return {
      capsuleLabel: "触发入口",
      tabular: false,
      tone: "mute",
      pulse: false,
      showPlayIcon: true,
      headline: "正在读取触发入口…",
      cautionNote: null,
      nextBatchIds: new Set(),
      items: [],
    };
  }

  if (entries.length === 0) {
    return {
      capsuleLabel: "无入口",
      tabular: false,
      tone: "mute",
      pulse: false,
      showPlayIcon: true,
      headline: "当前修订尚无触发入口",
      cautionNote: null,
      nextBatchIds: new Set(),
      items: [],
    };
  }

  const described = entries.map((entry) => ({
    entry,
    state: describeEntryState(entry, { workflowArchived, now }),
  }));

  const running = described.filter((item) => item.state.kind === "running");
  const scheduled = described.filter((item) => item.state.kind === "scheduled" && item.state.next !== null);
  const blocked = described.filter((item) => item.state.kind === "blocked");
  const paused = described.filter((item) => item.state.kind === "paused");

  let minSecondKey: number | null = null;
  for (const item of scheduled) {
    const key = item.state.next!.secondKey;
    if (minSecondKey === null || key < minSecondKey) minSecondKey = key;
  }
  const nextBatch =
    minSecondKey === null ? [] : scheduled.filter((item) => item.state.next!.secondKey === minSecondKey);
  const nextBatchIds = new Set(nextBatch.map((item) => item.entry.entry_id));

  const sortedItems: EntrySummaryItem[] = [...described]
    .sort((a, b) => {
      const pa = SORT_PRIORITY[a.state.kind];
      const pb = SORT_PRIORITY[b.state.kind];
      if (pa !== pb) return pa - pb;
      if (a.state.next && b.state.next && a.state.next.secondKey !== b.state.next.secondKey) {
        return a.state.next.secondKey - b.state.next.secondKey;
      }
      return a.entry.name.localeCompare(b.entry.name, "zh-CN");
    })
    .map((item) => ({
      ...item,
      isNextBatch: nextBatchIds.has(item.entry.entry_id),
    }));

  const cautionParts: string[] = [];
  if (blocked.length > 0) cautionParts.push(`${blocked.length} 个受阻`);
  if (paused.length > 0 && paused.length < entries.length) {
    cautionParts.push(`${paused.length} 个已暂停`);
  }
  const cautionNote = cautionParts.length > 0 ? cautionParts.join(" · ") : null;

  if (workflowArchived) {
    return {
      capsuleLabel: "已归档",
      tabular: false,
      tone: "mute",
      pulse: false,
      showPlayIcon: false,
      headline: "工作流已归档，不再调度新轮次",
      cautionNote: null,
      nextBatchIds,
      items: sortedItems,
    };
  }

  if (running.length > 0) {
    const batchHint =
      nextBatch.length > 0
        ? ` · 下次 ${nextBatch[0]!.state.next!.full}${nextBatch.length > 1 ? `（×${nextBatch.length}）` : ""}`
        : "";
    return {
      capsuleLabel: running.length > 1 ? `运行中 ×${running.length}` : "运行中",
      tabular: running.length > 1,
      tone: "live",
      pulse: true,
      showPlayIcon: false,
      headline: `${running.length} 个入口执行中${batchHint}`,
      cautionNote,
      nextBatchIds,
      items: sortedItems,
    };
  }

  if (paused.length === entries.length) {
    return {
      capsuleLabel: "已暂停",
      tabular: false,
      tone: "mute",
      pulse: false,
      showPlayIcon: false,
      headline: "全部触发入口均已暂停",
      cautionNote: null,
      nextBatchIds,
      items: sortedItems,
    };
  }

  if (nextBatch.length > 0) {
    const firstNext = nextBatch[0]!.state.next!;
    const batchCount = nextBatch.length;
    return {
      capsuleLabel: batchCount > 1 ? `下次 ${firstNext.short} ×${batchCount}` : `下次 ${firstNext.short}`,
      tabular: true,
      tone: blocked.length > 0 ? "warn" : "ok",
      pulse: false,
      showPlayIcon: false,
      headline:
        batchCount > 1
          ? `下一批触发：${firstNext.full}（${batchCount} 个入口同时触发）`
          : `下次触发：${firstNext.full}`,
      cautionNote,
      nextBatchIds,
      items: sortedItems,
    };
  }

  if (blocked.length > 0) {
    return {
      capsuleLabel: "调度受阻",
      tabular: false,
      tone: "warn",
      pulse: false,
      showPlayIcon: false,
      headline: `${blocked.length} 个入口无法确定下次触发时间`,
      cautionNote,
      nextBatchIds,
      items: sortedItems,
    };
  }

  return {
    capsuleLabel: "仅手动",
    tabular: false,
    tone: "mute",
    pulse: false,
    showPlayIcon: true,
    headline: paused.length > 0 ? `仅手动触发（另有 ${paused.length} 个入口已暂停）` : "仅手动触发，无自动调度",
    cautionNote,
    nextBatchIds,
    items: sortedItems,
  };
}
