/**
 * 待处理首屏共享类型、状态推导与小型视觉组件。
 */
import type { ReactNode } from "react";

import type { Order, Plan, Run, ServiceStatus, TradingEnvironment } from "@/api/resources";
import { beijingDateTime, beijingTime, secondsLeft } from "@/lib/format";
import { ENVIRONMENT_LABEL, SIDE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

export type PlanMode = "pending" | "authorized" | "invalid" | "submitted";
export type QueueFilter = "all" | "pending" | "authorized" | "unknown" | "evidence" | "run" | "invalid";

export type Item =
  | { kind: PlanMode; id: string; plan: Plan }
  | { kind: "unknown" | "evidence"; id: string; order: Order }
  | { kind: "run"; id: string; run: Run };

export type OtherItem = Exclude<Item, { plan: Plan }>;
export type PlanItem = Extract<Item, { plan: Plan }>;

/** 待确认计划剩余时间低于该阈值（秒）时切为紧急高亮，提醒盘中立即决策。 */
export const URGENT_SECONDS = 20;

export const PLAN_ORDER: Record<PlanMode, number> = {
  pending: 0,
  authorized: 1,
  submitted: 2,
  invalid: 3,
};

const PLAN_MODE: Record<PlanMode, [string, Tone, boolean]> = {
  pending: ["待确认计划", "warn", true],
  authorized: ["等待账户证据", "live", true],
  invalid: ["已失效", "mute", false],
  submitted: ["已提交", "ok", false],
};

/** 计划展示状态由服务端状态和本地截止时间共同决定，超时后立即停止提供确认入口。 */
export function planMode(plan: Plan, now: number): PlanMode {
  if (plan.status === "submitted") return "submitted";
  if (plan.status === "authorized") return "authorized";
  if (plan.status === "pending" && secondsLeft(plan.deadline, now) > 0) return "pending";
  return "invalid";
}

/** 等待中的计划只有在服务端写明原因且未到本地截止时间时才显示具体等待原因。 */
export function planBadge(plan: Plan, mode: PlanMode, now: number): [string, Tone, boolean] {
  if (mode === "authorized" && (!plan.reason || secondsLeft(plan.deadline, now) <= 0)) {
    return ["等待结果", "mute", false];
  }
  return PLAN_MODE[mode];
}

export function planNote(plan: Plan, mode: PlanMode, now: number): string {
  if (mode === "invalid") {
    return plan.status === "invalid" ? (plan.reason ?? "计划已失效") : "已到截止时间，等待服务端确认失效";
  }
  if (mode === "authorized") {
    return plan.reason && secondsLeft(plan.deadline, now) > 0 ? plan.reason : "等待服务端返回最新状态";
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

/** 带北京时间日期判断的时刻：与当前同属北京时间同一天时只显示时刻，否则带上月日。 */
export function deadlineText(iso: string, now: number): string {
  return beijingDay(iso) === beijingDay(new Date(now).toISOString()) ? beijingTime(iso) : beijingDateTime(iso);
}

export function EnvironmentPill({
  environment,
  muted,
  full = false,
}: {
  environment: TradingEnvironment;
  muted?: boolean;
  full?: boolean;
}) {
  return (
    <span
      className={cn(
        "inline-flex h-[18px] items-center rounded border px-1.5 text-2xs font-semibold",
        environment === "live"
          ? "border-primary/30 bg-primary/10 text-primary"
          : "border-border-soft bg-inset text-body",
        muted && "opacity-70",
      )}
    >
      {full ? `${ENVIRONMENT_LABEL[environment]}交易` : ENVIRONMENT_LABEL[environment]}
    </span>
  );
}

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
