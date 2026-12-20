/**
 * 工作流汇总状态的纯展示派生工具：
 * - 统一把后端 Workflow 汇总计数映射为调度状态、实盘/模拟提交许可文案与语义色调；
 * - 供画布左上浮空条、向下弹层、Ctrl+K 面板与首页总览清单复用，确保口径完全一致。
 */
import type { TradingEnvironment, Workflow } from "@/api/resources";
import type { Tone } from "@/lib/labels";

export type SubmissionLevel = "all" | "partial" | "none" | "empty";

export interface SubmissionSummary {
  level: SubmissionLevel;
  allowed: number;
  total: number;
  label: string;
  shortLabel: string;
  tone: Tone;
}

export function workflowScheduleState(w: Workflow): [string, Tone] {
  if (w.archived) return ["已归档", "mute"];
  const state = w.run_state ?? (w.paused ? "paused" : "running");
  if (state === "running") return ["运行中", "ok"];
  if (state === "partial") return ["部分运行", "warn"];
  return ["已暂停", "warn"];
}

export function workflowSubmissionSummary(
  w: Workflow,
  environment: TradingEnvironment,
): SubmissionSummary {
  const total = w.entry_count ?? 0;
  const fallbackAllowed =
    environment === "live"
      ? w.live_authorized
        ? Math.max(total, 1)
        : 0
      : w.simulated_authorized
        ? Math.max(total, 1)
        : 0;
  const allowed =
    environment === "live"
      ? (w.live_authorized_entries ?? fallbackAllowed)
      : (w.simulated_authorized_entries ?? fallbackAllowed);

  if (total === 0) {
    if (allowed > 0) {
      return { level: "all", allowed, total: allowed, label: "全允许", shortLabel: "全", tone: "ok" };
    }
    return { level: "empty", allowed: 0, total: 0, label: "无入口", shortLabel: "无", tone: "mute" };
  }
  if (allowed <= 0) {
    return { level: "none", allowed: 0, total, label: "全禁止", shortLabel: "禁", tone: "mute" };
  }
  if (allowed >= total) {
    return { level: "all", allowed: total, total, label: "全允许", shortLabel: "全", tone: "ok" };
  }
  return {
    level: "partial",
    allowed,
    total,
    label: `部分(${allowed}/${total})`,
    shortLabel: `${allowed}/${total}`,
    tone: "warn",
  };
}

export function workflowTooltipText(w: Workflow): string {
  const [sched] = workflowScheduleState(w);
  if (w.archived) return `${w.name} · ${sched}`;
  const live = workflowSubmissionSummary(w, "live");
  const sim = workflowSubmissionSummary(w, "simulated");
  return `${w.name} · ${sched} · 实盘：${live.label} · 模拟：${sim.label}`;
}
