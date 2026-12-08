/**
 * 交易单元域共享类型、核对回报提示与表格/数值展示原语。
 */
import type { ReactNode } from "react";

import type { ApiError } from "@/api/client";
import { api, type UnitConfig } from "@/api/resources";
import { Skeleton } from "@/components/ui/skeleton";
import { Label } from "@/components/ui/label";
import { toast } from "@/components/ui/toast";
import { isNonZeroDecimal, signedYuan } from "@/lib/decimal";
import { UNKNOWN, beijingTime } from "@/lib/format";
import { cn } from "@/lib/utils";

export const ACCOUNT_CHANGES = { topics: ["account"] } as const;

export type Reconciliation = Awaited<ReturnType<typeof api.refreshAccount>>;
export type Account = Awaited<ReturnType<typeof api.account>>;
export type AccountResources = Awaited<ReturnType<typeof api.accountResources>>;
export type ProjectionBasis = NonNullable<AccountResources["baseline"]>;
export type Unassigned = Awaited<ReturnType<typeof api.unassigned>>;

export type BasicPoll<T> = {
  data: T | undefined;
  error: ApiError | undefined;
  loading: boolean;
  refreshing?: boolean;
  refresh: () => unknown | Promise<boolean>;
};

export type LotDraft = {
  market: "SH" | "SZ";
  code: string;
  shares: string;
  bought: string;
  amount: string;
  fee: string;
};

export const NEW_LOT: LotDraft = { market: "SH", code: "", shares: "", bought: "", amount: "", fee: "" };

export type AllocationPreset = {
  unitId?: string;
  initialLots?: LotDraft[];
};

export const ALLOCATION_META: Record<UnitConfig["allocation"], { label: string; desc: string }> = {
  equal_batch: {
    label: "同批等额",
    desc: "本批买入标的均分当前可用现金，适合集中建仓",
  },
  remaining_holding_quota: {
    label: "按剩余名额",
    desc: "按剩余持股名额均分单只预算，避免单批用尽全部现金",
  },
};

const RECONCILIATION_LABELS = {
  identity: "账户身份",
  activity: "委托与成交",
  cash: "现金",
  holdings: "持仓",
  freezes: "冻结",
} as const satisfies Record<keyof Reconciliation["checks"], string>;

export function reconciliationIssues(result: Reconciliation): string[] {
  return (Object.keys(RECONCILIATION_LABELS) as (keyof Reconciliation["checks"])[]).flatMap((key) => {
    const check = result.checks[key];
    return check.state === "verified" ? [] : [`${RECONCILIATION_LABELS[key]} · ${check.reason ?? "未核验"}`];
  });
}

export function reportReconciliation(result: Reconciliation) {
  if (result.complete) {
    const parts: string[] = [];
    if (result.snapshot) parts.push(`采集于 ${beijingTime(result.snapshot.received_at)}`);
    if (result.cash_sync && isNonZeroDecimal(result.cash_sync.delta)) {
      parts.push(`现金同步差额 ${signedYuan(result.cash_sync.delta)} 元`);
    }
    toast.success("账户核对完成", parts.join(" · ") || undefined);
  } else {
    toast.warn("账户核对未完成", reconciliationIssues(result).join("；"));
  }
}

export function Table({ head, rows, maxHeight }: { head: string[]; rows: ReactNode[][]; maxHeight?: string }) {
  if (!rows.length) return null;
  return (
    <div className={cn("overflow-auto", maxHeight)}>
      <table className="w-full border-collapse text-xs">
        <thead className="sticky top-0 z-10 bg-card/95 backdrop-blur-[2px]">
          <tr className="text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:bg-overlay/[.018] [&>th]:px-4 [&>th]:text-right [&>th]:font-medium [&>th:first-child]:text-left">
            {head.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr
              key={i}
              className="border-b border-border-soft transition-colors last:border-b-0 hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left"
            >
              {r.map((c, j) => (
                <td key={j}>{c}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function TableSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-2 px-4 py-3">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-8 w-full" />
      ))}
    </div>
  );
}

export function Sec({ m, c }: { m: string; c: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 font-mono text-body">
      <span className="rounded bg-overlay/[.05] px-1 py-0.5 text-2xs font-semibold text-muted-foreground">{m}</span>
      <span className="font-medium text-foreground">{c}</span>
    </span>
  );
}

export function Count({ value, tone }: { value: number; tone?: "live" | "warn" }) {
  return (
    <span
      className={cn(
        "inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border px-1.5 font-mono text-2xs font-medium",
        tone === "live"
          ? "border-info/30 bg-info/10 text-info"
          : tone === "warn"
            ? "border-warn/30 bg-warn/12 text-warn-fg"
            : "border-border bg-overlay/5 text-muted-foreground",
      )}
    >
      {value}
    </span>
  );
}

export function Field({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <Label className={cn("flex flex-col gap-1 font-normal", className)}>
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </Label>
  );
}

export function Figure({
  label,
  labelAside,
  value,
  unit,
  loading,
  emphasis,
}: {
  label: string;
  labelAside?: ReactNode;
  value: string;
  unit?: string;
  loading?: boolean;
  emphasis?: "info";
}) {
  return (
    <div className="min-w-0">
      <div className="flex h-4 items-center gap-1 text-2xs text-faint">
        <span className="truncate">{label}</span>
        {labelAside}
      </div>
      {loading ? (
        <Skeleton className="mt-1 h-5 w-24" />
      ) : (
        <b
          className={cn(
            "mt-0.5 block truncate font-mono text-[15px] font-semibold",
            emphasis === "info" && "text-info",
          )}
        >
          {value === UNKNOWN ? "—" : value}
          {unit && <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">{unit}</em>}
        </b>
      )}
    </div>
  );
}
