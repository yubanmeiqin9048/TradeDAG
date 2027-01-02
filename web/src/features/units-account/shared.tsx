import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";

import type { ApiError } from "@/shared/api/client";
import { api, type FeeRule, type Unit } from "@/shared/api/resources";
import { Skeleton } from "@/shared/ui/skeleton";
import { DataTable, DataTableBody, DataTableHead, DataTableHeader, DataTableRow } from "@/shared/ui/table";
import { Label } from "@/shared/ui/label";
import { toast } from "@/shared/ui/toast";
import { DEC, isNonZeroDecimal, signedYuan } from "@/shared/lib/decimal";
import { UNKNOWN, beijingTime } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";

export type Reconciliation = Awaited<ReturnType<typeof api.refreshAccount>>;
export type Account = NonNullable<Awaited<ReturnType<typeof api.account>>>;
export type AccountResources = Awaited<ReturnType<typeof api.accountResources>>;
export type ProjectionBasis = NonNullable<AccountResources["baseline"]>;
export type Unassigned = NonNullable<Awaited<ReturnType<typeof api.unassigned>>>;

export type BasicQuery<T> = Pick<UseQueryResult<T, ApiError>, "data" | "error" | "isPending" | "refetch">;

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

export interface FeeFieldMeta {
  key: keyof FeeRule;
  label: string;
  compactLabel: string;
  hint: string;
  example: string;
  isRate: boolean;
}

export function parseFeeRule(draft: FeeRule): FeeRule | undefined {
  const rule = { ...draft };
  for (const { key } of FEE_FIELDS) {
    rule[key] = draft[key].trim();
    if (!DEC.test(rule[key])) return undefined;
  }
  return rule;
}

export const FEE_FIELDS: readonly FeeFieldMeta[] = [
  {
    key: "commission_rate",
    label: "佣金费率",
    compactLabel: "普通股佣金费率",
    hint: "普通股 · 买卖双向 · 小数",
    example: "如 0.00025",
    isRate: true,
  },
  {
    key: "minimum_commission",
    label: "最低佣金（元）",
    compactLabel: "普通股最低佣金（元）",
    hint: "普通股 · 每笔委托",
    example: "如 5",
    isRate: false,
  },
  {
    key: "transfer_fee_rate",
    label: "过户费率",
    compactLabel: "普通股过户费率",
    hint: "普通股 · 买卖双向 · 小数",
    example: "如 0.00001",
    isRate: true,
  },
  {
    key: "stamp_tax_rate",
    label: "印花税率",
    compactLabel: "普通股印花税率（仅卖出）",
    hint: "普通股 · 仅卖出 · 小数",
    example: "如 0.0005",
    isRate: true,
  },
  {
    key: "etf_commission_rate",
    label: "ETF 佣金费率",
    compactLabel: "ETF 佣金费率",
    hint: "场内 ETF · 买卖双向 · 小数",
    example: "如 0.00025",
    isRate: true,
  },
  {
    key: "etf_minimum_commission",
    label: "ETF 最低佣金（元）",
    compactLabel: "ETF 最低佣金（元）",
    hint: "场内 ETF · 每笔委托",
    example: "如 5",
    isRate: false,
  },
];

export function formatSinglePositionPct(ratio: string | number | null | undefined): string {
  if (ratio == null || ratio === "") return "单股仓位不限";
  const num = Number(ratio);
  if (!Number.isFinite(num) || num <= 0) return "单股仓位不限";
  const pct = Number((num * 100).toFixed(2));
  return `单股上限 ${pct}%`;
}

export function formatPositionLimitPct(ratio: string | number | null | undefined): string {
  if (ratio == null || ratio === "") return "100%";
  const num = Number(ratio);
  if (!Number.isFinite(num)) return "100%";
  const pct = Number((num * 100).toFixed(2));
  return `${pct}%`;
}

export function isZeroPositionLimit(ratio: string | number | null | undefined): boolean {
  if (ratio == null || ratio === "") return false;
  const num = Number(ratio);
  return Number.isFinite(num) && num <= 0;
}

export function resolveUnitPositionLimit(unit: Pick<Unit, "config" | "daily_position_limit_pct" | "daily_limit_date">): {
  basePct: string;
  effectivePct: string;
  isDailyOverride: boolean;
  dailyDate: string | null;
  isZero: boolean;
} {
  const basePct = unit.config.base_position_limit_pct ?? "1";
  const isDailyOverride = unit.daily_position_limit_pct != null && unit.daily_limit_date != null;
  const effectivePct = isDailyOverride ? unit.daily_position_limit_pct! : basePct;
  return {
    basePct,
    effectivePct,
    isDailyOverride,
    dailyDate: isDailyOverride ? unit.daily_limit_date! : null,
    isZero: isZeroPositionLimit(effectivePct),
  };
}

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
    <DataTable containerClassName={cn("overflow-auto", maxHeight)}>
      <DataTableHeader>
        <tr>
          {head.map((h, i) => (
            <DataTableHead key={h} numeric={i > 0} className="px-4 first:pl-4 last:pr-4">
              {h}
            </DataTableHead>
          ))}
        </tr>
      </DataTableHeader>
      <DataTableBody>
        {rows.map((r, i) => (
          <DataTableRow
            key={i}
            className="[&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td]:whitespace-nowrap [&>td:first-child]:text-left"
          >
            {r.map((c, j) => (
              <td key={j}>{c}</td>
            ))}
          </DataTableRow>
        ))}
      </DataTableBody>
    </DataTable>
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
  size = "default",
}: {
  label: string;
  labelAside?: ReactNode;
  value: string;
  unit?: string;
  loading?: boolean;
  emphasis?: "info";
  size?: "default" | "compact";
}) {
  return (
    <div className="min-w-0">
      <div className="flex h-4 items-center gap-1 text-2xs text-faint">
        <span className="truncate">{label}</span>
        {labelAside}
      </div>
      {loading ? (
        <Skeleton className={cn("mt-1 w-24", size === "compact" ? "h-4" : "h-5")} />
      ) : (
        <b
          className={cn(
            "mt-0.5 block truncate font-mono font-semibold tabular-nums",
            size === "compact" ? "text-[13.5px]" : "text-[15px]",
            emphasis === "info" && "text-foreground",
          )}
        >
          {value === UNKNOWN ? "—" : value}
          {unit && <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">{unit}</em>}
        </b>
      )}
    </div>
  );
}
