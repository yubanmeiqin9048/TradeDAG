/**
 * 执行与核对页面共用的常量、状态映射和加载占位组件。
 */
import { CheckCircle2, Clock, FileSearch, Layers, Send, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import type { EvidenceInput, Order, SimulatedMatch } from "@/api/resources";
import { Card } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import type { Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

export type FilterKey = Order["reconciliation"] | "open" | "all";

export const PLAN_CHANGES = { topics: ["plans"] } as const;
export const ORDER_CHANGES = { topics: ["orders"] } as const;

export const RECON: Record<Order["reconciliation"], [string, Tone]> = {
  tracking: ["跟踪中", "live"],
  needs_evidence: ["需补证据", "warn"],
  reconciled: ["已核对", "ok"],
};

export const TERMINATION: Record<Order["termination"], string> = {
  unknown: "未知",
  open: "未终结",
  filled: "全部成交",
  remainder_cancelled: "余量已撤",
  rejected: "已拒绝",
  not_sent: "未发送",
};

export const CANCEL: Record<Order["cancel_state"], string> = {
  none: "未请求",
  requested: "已请求",
  unknown: "结果未知",
  confirmed: "已确认",
  rejected: "被拒绝",
};

export const FACT_META: Record<EvidenceInput["fact"], { label: string; tone: Tone; desc: string }> = {
  filled: { label: "全部成交", tone: "ok", desc: "委托已完全成交并终结" },
  remainder_cancelled: { label: "余量已撤", tone: "warn", desc: "余量已撤，未再挂单" },
  accepted: { label: "已受理", tone: "live", desc: "券商已受理，尚未终结" },
  rejected: { label: "已拒绝", tone: "fail", desc: "券商拒绝该笔委托" },
  terminal_received: { label: "终端已接收", tone: "live", desc: "终端已收单，受理待确认" },
  not_sent: { label: "未发送", tone: "mute", desc: "确认委托从未发往券商" },
  unknown: { label: "未知", tone: "mute", desc: "当前凭证无法判定终态" },
};

export const FACT_ORDER: EvidenceInput["fact"][] = [
  "filled",
  "remainder_cancelled",
  "accepted",
  "rejected",
  "terminal_received",
  "not_sent",
  "unknown",
];

export const SIM_MATCH_MODE: Record<SimulatedMatch["mode"], string> = {
  continuous: "连续竞价",
  open_auction: "开盘集合竞价",
  close_auction: "收盘集合竞价",
};

export const SIM_MATCH_OUTCOME: Record<SimulatedMatch["outcome"], [string, Tone]> = {
  filled: ["全部成交", "ok"],
  partial: ["部分成交", "live"],
  waiting: ["继续等待", "warn"],
  skipped: ["已跳过", "mute"],
};

/** 区分模拟委托人工撤余（cancel_state=confirmed）与日终/跨日自动释放余量（cancel_state=none）。 */
export function orderTerminationLabel(order: Order): string {
  if (order.environment === "simulated" && order.termination === "remainder_cancelled") {
    return order.cancel_state === "confirmed" ? "已手动撤余" : "日终释放余量";
  }
  return TERMINATION[order.termination];
}

export const SOURCE_PRESETS = ["交割单", "券商成交回报", "终端委托截图"] as const;

export const FILTERS: FilterKey[] = ["all", "open", "needs_evidence", "tracking", "reconciled"];

export const FILTER_META: Record<FilterKey, { label: string; icon: LucideIcon; hint: string }> = {
  open: { label: "未完成", icon: Clock, hint: "尚未核清终结的全部原单（跟踪中加需补证据）" },
  needs_evidence: { label: "需补证据", icon: FileSearch, hint: "待录入券商回报或交割凭证" },
  tracking: { label: "跟踪中", icon: Send, hint: "等待终端回报或终态确认" },
  reconciled: { label: "已核对", icon: CheckCircle2, hint: "已确认终态并完成持仓资金入账" },
  all: { label: "全部", icon: Layers, hint: "含跟踪中、需补证据与已核对的全部原单" },
};

export function sendTone(s: Order["send_state"]): Tone {
  if (s === "terminal_received") return "ok";
  if (s === "possibly_sent") return "warn";
  return "mute";
}

export function acceptanceTone(a: Order["acceptance"]): Tone {
  if (a === "accepted") return "ok";
  if (a === "rejected") return "fail";
  return "mute";
}

export function terminationTone(t: Order["termination"], s: Order["send_state"]): Tone {
  if (t === "filled") return "ok";
  if (t === "open") return "live";
  if (t === "remainder_cancelled") return "warn";
  if (t === "rejected") return "fail";
  if (t === "unknown" && s !== "not_sent") return "warn";
  return "mute";
}

export function cancelTone(c: Order["cancel_state"]): Tone {
  if (c === "confirmed") return "ok";
  if (c === "requested") return "live";
  if (c === "unknown") return "warn";
  if (c === "rejected") return "fail";
  return "mute";
}

/** 不可撤单时直接说明原因，避免原因只藏在悬浮提示里。 */
export function nonCancellableReason(order: Order): string | null {
  if (order.termination !== "open") {
    return `当前终态为「${orderTerminationLabel(order)}」，仅未终结原单支持撤单`;
  }
  if (order.cancel_state === "requested") return "撤单请求在途中，等待终端或券商回报";
  if (order.cancel_state === "unknown") return "上次撤单结果未知，请先按原身份查询或补录证据";
  if (order.cancel_state === "confirmed") return "余量撤单已确认，无需重复撤单";
  return null;
}

export function Field({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <Label className={cn("flex min-w-0 flex-col gap-1 font-normal", className)}>
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </Label>
  );
}


export function OrderListSkeleton() {
  return (
    <div className="divide-y divide-border-soft">
      {Array.from({ length: 5 }).map((_, i) => (
        <div key={i} className="space-y-2 px-3.5 py-3">
          <div className="flex items-center justify-between gap-2">
            <Skeleton className="h-4 w-20" />
            <Skeleton className="h-5 w-14" />
          </div>
          <Skeleton className="h-3 w-36" />
          <div className="flex items-center justify-between gap-2">
            <Skeleton className="h-3 w-16" />
            <Skeleton className="h-3 w-20" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function OrderDetailSkeleton() {
  return (
    <div className="flex flex-1 flex-col gap-4">
      <Card className="p-5">
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-2.5">
            <div className="flex items-center gap-2">
              <Skeleton className="h-5 w-16" />
              <Skeleton className="h-4 w-14" />
            </div>
            <Skeleton className="h-6 w-56" />
            <Skeleton className="h-3.5 w-44" />
          </div>
          <div className="flex gap-2">
            <Skeleton className="h-7 w-24" />
            <Skeleton className="h-7 w-20" />
          </div>
        </div>
        <div className="mt-5 grid grid-cols-4 gap-4 border-t pt-4">
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
          <Skeleton className="h-10 w-full" />
        </div>
        <div className="mt-4 grid grid-cols-3 gap-4 border-t pt-4">
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      </Card>
      <div className="grid min-h-[280px] flex-1 grid-cols-1 gap-4 xl:grid-cols-2">
        <Card className="p-4">
          <Skeleton className="h-5 w-28" />
          <div className="mt-4 space-y-2">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-3/4" />
          </div>
        </Card>
        <Card className="p-4">
          <Skeleton className="h-5 w-28" />
          <div className="mt-4 space-y-2">
            <Skeleton className="h-16 w-full" />
            <Skeleton className="h-16 w-full" />
          </div>
        </Card>
      </div>
    </div>
  );
}
