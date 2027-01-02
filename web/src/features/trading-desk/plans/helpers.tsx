import type { ReactNode } from "react";

import type { Plan, PlanStatus, ServiceStatus } from "@/shared/api/resources";
import { beijingDateTime, beijingTime, secondsLeft } from "@/shared/lib/format";
import { SIDE, type Tone } from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";

export type PlanMode = PlanStatus;
export type PlanFilter = "active" | "pending" | "authorized" | "invalid";

export interface PlanItem {
  kind: PlanMode;
  id: string;
  plan: Plan;
}

export const URGENT_SECONDS = 20;

export const PLAN_ORDER: Record<PlanMode, number> = {
  pending: 0,
  authorized: 1,
  submitted: 2,
  preview: 3,
  invalid: 4,
};

const PLAN_MODE: Record<PlanMode, [string, Tone, boolean]> = {
  pending: ["待确认计划", "warn", true],
  authorized: ["等待账户证据", "live", true],
  submitted: ["已提交", "ok", false],
  preview: ["仅预览", "mute", false],
  invalid: ["已失效", "mute", false],
};

export function planMode(plan: Plan, now: number): PlanMode {
  if (plan.status === "submitted") return "submitted";
  if (plan.status === "authorized") return "authorized";
  if (plan.status === "preview") return "preview";
  if (plan.status === "pending" && secondsLeft(plan.deadline, now) > 0) return "pending";
  return "invalid";
}

function isAwaitingAccountEvidence(plan: Plan, now: number): boolean {
  return Boolean(plan.reason) && secondsLeft(plan.deadline, now) > 0;
}

export function planBadge(plan: Plan, mode: PlanMode, now: number): [string, Tone, boolean] {
  if (mode === "authorized" && !isAwaitingAccountEvidence(plan, now)) {
    return ["等待结果", "mute", false];
  }
  return PLAN_MODE[mode];
}

export function planNote(plan: Plan, mode: PlanMode, now: number): string {
  if (mode === "invalid") {
    return plan.status === "invalid" ? (plan.reason ?? "计划已失效") : "已到截止时间，等待服务端确认失效";
  }
  if (mode === "authorized") {
    return isAwaitingAccountEvidence(plan, now) ? plan.reason! : "等待服务端返回最新状态";
  }
  if (mode === "preview") {
    return plan.reason ?? "预览计划未获提交授权，不会发送委托";
  }
  return mode === "submitted" ? "计划已提交，等待原单核对" : "";
}

export function isServiceBlocked(s: ServiceStatus): boolean {
  return s.state !== "available" && s.state !== "open" && s.state !== "idle";
}

export function beijingDay(iso: string): string {
  return new Date(iso).toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" });
}

export function countdown(s: number): string {
  return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`;
}

export function deadlineText(iso: string, now: number): string {
  return beijingDay(iso) === beijingDay(new Date(now).toISOString()) ? beijingTime(iso) : beijingDateTime(iso);
}

export { EnvironmentPill } from "@/shared/components/environment-pill";

export function SidePill({ side, muted }: { side: Plan["side"]; muted?: boolean }) {
  return (
    <span
      className={cn(
        "inline-flex h-[18px] items-center rounded border px-1.5 text-2xs font-semibold",
        side === "buy"
          ? "border-buy/25 bg-buy/10 text-buy-fg"
          : "border-sell/25 bg-sell/10 text-sell-fg",
        muted && "opacity-70",
      )}
    >
      {SIDE[side]}
    </span>
  );
}

export function SectionTitle({ children }: { children: ReactNode }) {
  return (
    <div className="mb-2 flex items-center justify-between">
      <span className="text-xs font-semibold text-body">{children}</span>
    </div>
  );
}
