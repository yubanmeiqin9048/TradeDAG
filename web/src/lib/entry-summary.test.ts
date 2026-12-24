// @vitest-environment node
import { describe, expect, it } from "vitest";

import type { EntryOverview, Workflow } from "@/api/resources";
import { workflowScheduleState } from "./workflow-summary";
import {
  describeEntryState,
  formatNextTrigger,
  formatScheduleCompact,
  summarizeWorkflowEntries,
  trimZeroSeconds,
} from "./entry-summary";

function makeEntry(overrides: Partial<EntryOverview> = {}): EntryOverview {
  return {
    entry_id: "trg-1",
    name: "买入入口",
    paused: false,
    live_authorized: false,
    simulated_authorized: false,
    schedule: { mode: "daily", times: ["09:26:00"] },
    next_scheduled_at: "2026-12-21T09:26:00+08:00",
    schedule_problem: null,
    current_run_id: null,
    latest_skip: null,
    skip_count: 0,
    queued_event_count: 0,
    loop_blocked_event_count: 0,
    ...overrides,
  };
}

describe("entry-summary 时间与调度格式", () => {
  it("整分省略 :00，非整分保留秒精度", () => {
    expect(trimZeroSeconds("09:26:00")).toBe("09:26");
    expect(trimZeroSeconds("09:25:30")).toBe("09:25:30");
    expect(formatScheduleCompact({ mode: "daily", times: ["09:26:00"] })).toBe("交易日 09:26");
    expect(formatScheduleCompact({ mode: "daily", times: ["09:25:30"] })).toBe("交易日 09:25:30");
    expect(formatScheduleCompact({ mode: "daily", times: ["14:50:00", "09:26:00", "09:26:00"] })).toBe(
      "交易日 09:26、14:50",
    );
    expect(formatScheduleCompact({ mode: "daily", times: ["09:26:00", "12:00:00", "14:50:00"] })).toBe(
      "交易日 09:26 等 3 时刻",
    );
    expect(
      formatScheduleCompact({
        mode: "interval",
        seconds: 60,
        windows: [{ start: "09:30:00", end: "11:30:00" }],
      }),
    ).toBe("每 60 秒 · 09:30–11:30");
    expect(formatScheduleCompact({ mode: "manual" })).toBe("仅手动");
  });

  it("按北京时间区分今日与跨日显示", () => {
    const now = new Date("2026-12-21T09:00:00+08:00");
    const today = formatNextTrigger("2026-12-21T09:26:00+08:00", now);
    expect(today).toMatchObject({ short: "09:26", full: "今日 09:26", isToday: true });

    const todayWithSec = formatNextTrigger("2026-12-21T09:25:30+08:00", now);
    expect(todayWithSec).toMatchObject({ short: "09:25:30", full: "今日 09:25:30", isToday: true });

    const nextDay = formatNextTrigger("2026-12-22T09:26:00+08:00", now);
    expect(nextDay).toMatchObject({ short: "12/22 09:26", full: "12/22 09:26", isToday: false });
  });
});

describe("summarizeWorkflowEntries 同批并发与多态聚合", () => {
  const now = new Date("2026-12-21T09:00:00+08:00");

  it("同一时刻多个入口触发时用 ×N 明确标出并发数并高亮同批入口", () => {
    const e1 = makeEntry({
      entry_id: "buy-1",
      name: "买入入口",
      next_scheduled_at: "2026-12-21T09:26:00+08:00",
    });
    const e2 = makeEntry({
      entry_id: "buy-2",
      name: "补仓入口",
      next_scheduled_at: "2026-12-21T01:26:00Z",
    });
    const e3 = makeEntry({
      entry_id: "sell-1",
      name: "T+1 卖出",
      schedule: { mode: "daily", times: ["14:55:00"] },
      next_scheduled_at: "2026-12-21T14:55:00+08:00",
    });

    const summary = summarizeWorkflowEntries([e3, e1, e2], {
      workflowPaused: false,
      workflowArchived: false,
      loading: false,
      error: false,
      now,
    });

    expect(summary.capsuleLabel).toBe("下次 09:26 ×2");
    expect(summary.tone).toBe("ok");
    expect(summary.headline).toBe("下一批触发：今日 09:26（2 个入口同时触发）");
    expect([...summary.nextBatchIds].sort()).toEqual(["buy-1", "buy-2"]);
    expect(summary.items.map((item) => item.entry.entry_id)).toEqual(["buy-2", "buy-1", "sell-1"]);
    expect(summary.items[0]!.isNextBatch).toBe(true);
    expect(summary.items[1]!.isNextBatch).toBe(true);
    expect(summary.items[2]!.isNextBatch).toBe(false);
  });

  it("相差 30 秒的两个入口不合并，只取最早时刻", () => {
    const e1 = makeEntry({
      entry_id: "a",
      next_scheduled_at: "2026-12-21T09:26:00+08:00",
    });
    const e2 = makeEntry({
      entry_id: "b",
      next_scheduled_at: "2026-12-21T09:26:30+08:00",
    });

    const summary = summarizeWorkflowEntries([e2, e1], {
      workflowPaused: false,
      workflowArchived: false,
      loading: false,
      error: false,
      now,
    });

    expect(summary.capsuleLabel).toBe("下次 09:26");
    expect(summary.nextBatchIds.size).toBe(1);
    expect(summary.nextBatchIds.has("a")).toBe(true);
  });

  it("存在部分暂停或受阻入口时保留最近触发时间并提升圆点为 warn", () => {
    const active = makeEntry({
      entry_id: "active",
      next_scheduled_at: "2026-12-21T09:26:00+08:00",
    });
    const paused = makeEntry({
      entry_id: "paused",
      name: "卖出入口",
      paused: true,
      next_scheduled_at: null,
    });

    const summary = summarizeWorkflowEntries([active, paused], {
      workflowPaused: false,
      workflowArchived: false,
      loading: false,
      error: false,
      now,
    });

    expect(summary.capsuleLabel).toBe("下次 09:26");
    expect(summary.tone).toBe("warn");
    expect(summary.cautionNote).toBe("1 个已暂停");
  });

  it("运行中优先级高于下次调度，多入口并发运行时标 ×N", () => {
    const r1 = makeEntry({ entry_id: "r1", current_run_id: "run-1" });
    const r2 = makeEntry({ entry_id: "r2", current_run_id: "run-2" });

    const summary = summarizeWorkflowEntries([r1, r2], {
      workflowPaused: false,
      workflowArchived: false,
      loading: false,
      error: false,
      now,
    });

    expect(summary.capsuleLabel).toBe("运行中 ×2");
    expect(summary.tone).toBe("live");
    expect(summary.pulse).toBe(true);
  });

  it("读取失败、全暂停、调度受阻与仅手动各返回准确语义", () => {
    const errSummary = summarizeWorkflowEntries([], {
      workflowPaused: false,
      workflowArchived: false,
      loading: false,
      error: true,
      now,
    });
    expect(errSummary.capsuleLabel).toBe("状态未知");
    expect(errSummary.tone).toBe("warn");

    const allPaused = summarizeWorkflowEntries([makeEntry({ paused: true, next_scheduled_at: null })], {
      workflowPaused: false,
      workflowArchived: false,
      loading: false,
      error: false,
      now,
    });
    expect(allPaused.capsuleLabel).toBe("已暂停");
    expect(allPaused.tone).toBe("warn");

    const blocked = summarizeWorkflowEntries(
      [makeEntry({ next_scheduled_at: null, schedule_problem: "缺少交易日历" })],
      { workflowPaused: false, workflowArchived: false, loading: false, error: false, now },
    );
    expect(blocked.capsuleLabel).toBe("调度受阻");
    expect(blocked.tone).toBe("warn");

    const manual = summarizeWorkflowEntries(
      [makeEntry({ schedule: { mode: "manual" }, next_scheduled_at: null })],
      { workflowPaused: false, workflowArchived: false, loading: false, error: false, now },
    );
    expect(manual.capsuleLabel).toBe("仅手动");
    expect(manual.showPlayIcon).toBe(true);
  });

  it("describeEntryState 仅按入口自身暂停状态判定，不再叠加整图第二层暂停", () => {
    const runningEntry = describeEntryState(makeEntry({ paused: false }), {
      workflowPaused: true,
      workflowArchived: false,
      now,
    });
    expect(runningEntry.kind).toBe("scheduled");

    const pausedEntry = describeEntryState(makeEntry({ paused: true, next_scheduled_at: null }), {
      workflowPaused: false,
      workflowArchived: false,
      now,
    });
    expect(pausedEntry.kind).toBe("paused");
    expect(pausedEntry.triggerLine).toBe("入口已暂停");
  });

  it("workflowScheduleState 按 run_state 汇总为运行中、部分运行、已暂停与已归档", () => {
    const base: Workflow = {
      workflow_id: "w1",
      name: "汇总测试",
      revision_id: "r1",
      paused: false,
      live_authorized: false,
      simulated_authorized: false,
      archived: false,
      entry_count: 2,
      live_authorized_entries: 0,
      simulated_authorized_entries: 0,
      running_entries: 2,
      run_state: "running",
      has_draft: false,
    };
    expect(workflowScheduleState(base)).toEqual(["运行中", "live"]);
    expect(workflowScheduleState({ ...base, running_entries: 1, run_state: "partial" })).toEqual(["部分运行", "warn"]);
    expect(workflowScheduleState({ ...base, paused: true, running_entries: 0, run_state: "paused" })).toEqual([
      "已暂停",
      "warn",
    ]);
    expect(workflowScheduleState({ ...base, archived: true })).toEqual(["已归档", "mute"]);
  });
});
