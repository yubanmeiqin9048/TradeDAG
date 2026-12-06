/**
 * 交易单元：顶部账户概览（账户快照、未分配资产、待核对差异）；
 * 视口锁定双栏工作区：左栏独立滚动单元列表 + 吸底账户级导航（未分配资产、A 股交易费用），
 * 右栏独立滚动详情（单元配置/持仓/批次/预占、未分配资产与人工成交归属、A 股交易费用与实时试算）；
 * 新建/修改单元使用 Dialog，归档单元使用非阻塞 ConfirmDialog，归属未分配资产使用右侧宽屏 Sheet 抽屉。
 */
import {
  AlertTriangle,
  Archive,
  ArrowDownToLine,
  ArrowUpFromLine,
  ArrowUpRight,
  Calculator,
  Check,
  CheckCircle2,
  ChevronDown,
  Copy,
  Edit3,
  Info,
  Layers,
  MoreHorizontal,
  PackageOpen,
  Plus,
  Receipt,
  RefreshCw,
  Search,
  Sparkles,
  Wallet,
  X,
} from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";

import type { ApiError } from "@/api/client";
import {
  api,
  type AllocationView,
  type FeeRule,
  type Unit,
  type UnitConfig,
} from "@/api/workbench";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

type Reconciliation = Awaited<ReturnType<typeof api.refreshAccount>>;
const RECONCILIATION_LABELS = {
  identity: "账户身份",
  activity: "委托与成交",
  cash: "现金",
  holdings: "持仓",
  freezes: "冻结",
} as const satisfies Record<keyof Reconciliation["checks"], string>;

function reconciliationIssues(result: Reconciliation): string[] {
  return (Object.keys(RECONCILIATION_LABELS) as (keyof Reconciliation["checks"])[]).flatMap((key) => {
    const check = result.checks[key];
    return check.state === "verified" ? [] : [`${RECONCILIATION_LABELS[key]} · ${check.reason ?? "未核验"}`];
  });
}

function reportReconciliation(result: Reconciliation) {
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

type Account = Awaited<ReturnType<typeof api.account>>;
type AccountResources = Awaited<ReturnType<typeof api.accountResources>>;
type ProjectionBasis = NonNullable<AccountResources["baseline"]>;
type Unassigned = Awaited<ReturnType<typeof api.unassigned>>;
type Poll<T> = { data: T | undefined; error: ApiError | undefined; loading: boolean; refresh: () => void };

const RESOURCE_ISSUE_SCOPES = {
  all: "全部资源",
  cash: "现金",
  holdings: "持仓",
  security: "证券",
} as const;

function formatResourceIssue(issue: AccountResources["issues"][number]): string {
  const scope = issue.security ? `${issue.security.market}${issue.security.code}` : RESOURCE_ISSUE_SCOPES[issue.scope];
  return `${scope} · ${issue.reason}`;
}

/** 左侧列表里「未分配资产」条目的选中值。 */
const UNASSIGNED = "__unassigned__";
/** 左侧列表里「A 股交易费用」条目的选中值。 */
const FEE = "__fee__";

const ALLOCATION_META: Record<UnitConfig["allocation"], { label: string; desc: string }> = {
  equal_batch: {
    label: "同批等额",
    desc: "本批买入标的均分当前可用现金，适合集中建仓",
  },
  remaining_holding_quota: {
    label: "按剩余名额",
    desc: "按剩余持股名额均分单只预算，避免单批用尽全部现金",
  },
};

const RESERVATION: Record<"active" | "released" | "consumed", [string, "live" | "mute" | "ok"]> = {
  active: ["占用中", "live"],
  released: ["已释放", "mute"],
  consumed: ["已消耗", "ok"],
};

type LotDraft = { market: "SH" | "SZ"; code: string; shares: string; bought: string; amount: string; fee: string };
const NEW_LOT: LotDraft = { market: "SH", code: "", shares: "", bought: "", amount: "", fee: "" };
const DEC = /^\d+(\.\d+)?$/;

type AllocationPreset = {
  unitId?: string;
  initialLots?: LotDraft[];
};

async function copyText(label: string, text: string) {
  try {
    await navigator.clipboard?.writeText(text);
    toast.info(`已复制${label}`, text);
  } catch {
    toast.warn(`无法复制${label}`);
  }
}

/** 将多个十进制金额字符串按 BigInt 精确累加，避免浮点舍入误差。 */
function sumDecimal(values: (string | null | undefined)[], minPlaces = 2): string {
  const parsed: { sign: bigint; int: string; frac: string }[] = [];
  let maxFrac = minPlaces;
  for (const raw of values) {
    if (!raw) continue;
    const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(raw.trim());
    if (!m) continue;
    const frac = m[3] ?? "";
    if (frac.length > maxFrac) maxFrac = frac.length;
    parsed.push({ sign: m[1] === "-" ? -1n : 1n, int: m[2], frac });
  }
  let total = 0n;
  for (const p of parsed) {
    const digits = p.int + p.frac.padEnd(maxFrac, "0");
    total += p.sign * BigInt(digits);
  }
  const neg = total < 0n;
  const abs = (neg ? -total : total).toString().padStart(maxFrac + 1, "0");
  const intPart = abs.slice(0, abs.length - maxFrac);
  const fracPart = maxFrac > 0 ? abs.slice(abs.length - maxFrac) : "";
  return `${neg ? "-" : ""}${intPart}${fracPart ? `.${fracPart}` : ""}`;
}

/** 判断十进制金额字符串是否大于零。 */
function isPositiveDecimal(value: string | null | undefined): boolean {
  if (!value) return false;
  const m = /^(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!m) return false;
  return BigInt(m[1] + (m[2] ?? "")) > 0n;
}

const LARGE_CASH_SYNC_THRESHOLD = "100.00";
const CENT_DEC = /^\d+(?:\.\d{1,2})?$/;

function parseSignedDecimal(value: string | null | undefined): { sign: bigint; int: string; frac: string } | null {
  if (!value) return null;
  const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!m) return null;
  return { sign: m[1] === "-" ? -1n : 1n, int: m[2], frac: m[3] ?? "" };
}

function compareDecimal(a: string, b: string): number {
  const pa = parseSignedDecimal(a);
  const pb = parseSignedDecimal(b);
  if (!pa || !pb) return 0;
  const scale = Math.max(pa.frac.length, pb.frac.length);
  const va = pa.sign * BigInt(pa.int + pa.frac.padEnd(scale, "0"));
  const vb = pb.sign * BigInt(pb.int + pb.frac.padEnd(scale, "0"));
  return va < vb ? -1 : va > vb ? 1 : 0;
}

function subtractDecimal(a: string, b: string): string {
  const pb = parseSignedDecimal(b);
  if (!pb) return a;
  const negated = `${pb.sign < 0n ? "" : "-"}${pb.int}${pb.frac ? `.${pb.frac}` : ""}`;
  return sumDecimal([a, negated]);
}

function isNonZeroDecimal(value: string | null | undefined): boolean {
  const p = parseSignedDecimal(value);
  if (!p) return false;
  return BigInt(p.int + p.frac) !== 0n;
}

function isLargeCashSyncDelta(value: string | null | undefined): boolean {
  const p = parseSignedDecimal(value);
  if (!p) return false;
  const abs = `${p.int}${p.frac ? `.${p.frac}` : ""}`;
  return compareDecimal(abs, LARGE_CASH_SYNC_THRESHOLD) >= 0;
}

function signedYuan(value: string): string {
  const formatted = yuan(value);
  return isPositiveDecimal(value) ? `+${formatted}` : formatted;
}

/** 将小数费率转为可读口语换算（纯十进制字符串移位，无浮点误差）。 */
function formatRateHint(raw: string): string | null {
  const trimmed = raw.trim();
  if (!DEC.test(trimmed)) return null;
  const [intRaw, fracRaw = ""] = trimmed.split(".");
  if (BigInt(intRaw + fracRaw) === 0n) return "免收（0%）";

  const shift = (places: number): string => {
    const paddedFrac = fracRaw.padEnd(places, "0");
    const head = (intRaw + paddedFrac.slice(0, places)).replace(/^0+(?=\d)/, "");
    const tail = paddedFrac.slice(places).replace(/0+$/, "");
    return tail ? `${head}.${tail}` : head;
  };

  const pct = shift(2);
  const wan = shift(4);
  const qian = shift(3);
  if (Number(wan) < 10) return `约 万分之 ${wan}（${pct}%）`;
  if (Number(qian) < 10) return `约 千分之 ${qian}（${pct}%）`;
  return `约 ${pct}%`;
}

/** 按 A 股口径（各项分别四舍五入到分，佣金保底）以精确 BigInt 试算参考费用。 */
function estimateFee(
  amountYuan: number,
  rule: FeeRule,
): {
  buyCommission: string;
  buyMinApplied: boolean;
  transferFee: string;
  stampTax: string;
  buyTotal: string;
  sellTotal: string;
} | null {
  const keys: (keyof FeeRule)[] = ["commission_rate", "minimum_commission", "transfer_fee_rate", "stamp_tax_rate"];
  if (!keys.every((k) => DEC.test(rule[k].trim()))) return null;

  const toScaled = (raw: string): { num: bigint; scale: number } => {
    const [i, f = ""] = raw.trim().split(".");
    return { num: BigInt(i + f), scale: f.length };
  };

  const mulToCents = (yuanVal: number, rateRaw: string): bigint => {
    const { num, scale } = toScaled(rateRaw);
    const amountCents = BigInt(yuanVal) * 100n;
    const denom = 10n ** BigInt(scale);
    const prod = amountCents * num;
    return (prod + denom / 2n) / denom;
  };

  const minToCents = (minRaw: string): bigint => {
    const { num, scale } = toScaled(minRaw);
    if (scale <= 2) return num * 10n ** BigInt(2 - scale);
    const denom = 10n ** BigInt(scale - 2);
    return (num + denom / 2n) / denom;
  };

  const centsToStr = (c: bigint): string => {
    const s = c.toString().padStart(3, "0");
    return `${s.slice(0, -2)}.${s.slice(-2)}`;
  };

  const rawComm = mulToCents(amountYuan, rule.commission_rate);
  const minComm = minToCents(rule.minimum_commission);
  const buyMinApplied = minComm > rawComm;
  const comm = buyMinApplied ? minComm : rawComm;
  const transfer = mulToCents(amountYuan, rule.transfer_fee_rate);
  const stamp = mulToCents(amountYuan, rule.stamp_tax_rate);

  return {
    buyCommission: centsToStr(comm),
    buyMinApplied,
    transferFee: centsToStr(transfer),
    stampTax: centsToStr(stamp),
    buyTotal: centsToStr(comm + transfer),
    sellTotal: centsToStr(comm + transfer + stamp),
  };
}

const ACCOUNT_CHANGES = { topics: ["account"] } as const;

export function UnitsPage() {
  const units = usePoll((s) => api.units({ limit: 200 }, s), [], ACCOUNT_CHANGES);
  const account = usePoll((s) => api.account(s), [], ACCOUNT_CHANGES);
  const unassigned = usePoll((s) => api.unassigned(s), [], ACCOUNT_CHANGES);
  const fee = usePoll((s) => api.feeRule(s), [], ACCOUNT_CHANGES);

  const [selected, setSelected] = useState<string>();
  const [createOpen, setCreateOpen] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [search, setSearch] = useState("");
  const [allocationSheet, setAllocationSheet] = useState<AllocationPreset | null>(null);
  const [allocationEpoch, setAllocationEpoch] = useState(0);

  const all = units.data?.items ?? [];
  const activeUnits = useMemo(() => all.filter((u) => !u.archived), [all]);
  const archivedCount = all.length - activeUnits.length;
  const visible = useMemo(() => all.filter((u) => showArchived || !u.archived), [all, showArchived]);

  const keyword = search.trim().toLowerCase();
  const list = useMemo(() => {
    if (!keyword) return visible;
    return visible.filter((u) => {
      const hay = `${u.config.name} ${u.unit_id} ${shortId(u.unit_id, "U-")}`.toLowerCase();
      return hay.includes(keyword);
    });
  }, [visible, keyword]);

  const viewingUnassigned = selected === UNASSIGNED;
  const viewingFee = selected === FEE;
  const current =
    viewingUnassigned || viewingFee ? undefined : (all.find((u) => u.unit_id === selected) ?? list[0] ?? visible[0]);

  const ua = unassigned.data;
  // 未配置时后端返回 missing_input：给空表单，允许首次配置。
  const feeMissing = !fee.data && fee.error?.problem.code === "missing_input";

  const blockedCount = visible.filter((u) => u.blockers.length > 0).length;
  const totalOccupied = visible.reduce((n, u) => n + u.occupied_holding_quota, 0);
  const totalMax = visible.reduce((n, u) => n + u.config.max_holdings, 0);
  const totalUnitCash = sumDecimal(visible.map((u) => u.cash));

  const openAllocate = (preset: AllocationPreset) => {
    setAllocationSheet(preset);
  };

  return (
    <div className="flex h-full min-h-[600px] flex-col gap-4 overflow-hidden px-6 py-5">
      <AccountStrip
        account={account}
        unassigned={unassigned}
        viewingUnassigned={viewingUnassigned}
        onViewUnassigned={() => setSelected(UNASSIGNED)}
        onRefreshed={() => units.refresh()}
      />

      {/* 视口锁定双栏：左栏独立滚动单元列表 + 吸底账户级导航，右栏独立滚动详情 */}
      <div className="grid min-h-0 flex-1 grid-cols-[336px_minmax(0,1fr)] gap-4 overflow-hidden">
        <Card className="flex h-full min-h-0 flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                交易单元
                <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 font-mono text-2xs font-medium text-muted-foreground">
                  {visible.length}
                </span>
                {blockedCount > 0 && <Badge tone="warn">{blockedCount} 受阻</Badge>}
              </>
            }
            hint="独立核算现金、持仓与持股名额"
            aside={
              <Button size="sm" variant="primary" onClick={() => setCreateOpen(true)}>
                <Plus />
                新建
              </Button>
            }
          />

          {(visible.length > 4 || search !== "") && (
            <div className="flex-none border-b border-border-soft bg-inset/50 px-3 py-2">
              <div className="relative">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索单元名称或编号"
                  aria-label="搜索交易单元"
                  className="h-7 bg-card pr-7 pl-8 text-2xs"
                />
                {search && (
                  <button
                    type="button"
                    aria-label="清空单元搜索"
                    onClick={() => setSearch("")}
                    className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="min-h-0 flex-1 overflow-y-auto">
            {units.loading && !units.data ? (
              <div className="flex flex-col gap-2.5 p-3">
                <Skeleton className="h-[68px] w-full rounded-lg" />
                <Skeleton className="h-[68px] w-full rounded-lg" />
                <Skeleton className="h-[68px] w-full rounded-lg" />
              </div>
            ) : units.error && !units.data ? (
              <EmptyState
                compact
                tone="warn"
                title="交易单元读取失败"
                description={units.error.problem.message}
                action={
                  <Button size="sm" variant="secondary" onClick={units.refresh}>
                    <RefreshCw />
                    重试
                  </Button>
                }
              />
            ) : list.length > 0 ? (
              <ul>
                {list.map((u) => {
                  const active = current?.unit_id === u.unit_id;
                  const ratio = u.config.max_holdings > 0 ? Math.min(1, u.occupied_holding_quota / u.config.max_holdings) : 0;
                  const hasReserved = isPositiveDecimal(u.reserved_cash);
                  return (
                    <li key={u.unit_id}>
                      <button
                        type="button"
                        onClick={() => setSelected(u.unit_id)}
                        aria-current={active || undefined}
                        className={cn(
                          "group block w-full border-b border-border-soft px-4 py-3 text-left transition-colors hover:bg-overlay/[.025]",
                          active && "bg-primary/8 shadow-[inset_3px_0_0_var(--primary)]",
                          u.archived && "opacity-75",
                        )}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="truncate text-xs font-semibold text-foreground">{u.config.name}</span>
                          {u.archived && <Badge>已归档</Badge>}
                          {!!u.blockers.length && (
                            <Tip content={u.blockers.map((b) => b.message).join("；")}>
                              <span>
                                <Badge tone="warn">受阻</Badge>
                              </span>
                            </Tip>
                          )}
                          <span className="ml-auto flex-none font-mono text-2xs text-faint">
                            <b className="font-medium text-body">{u.occupied_holding_quota}</b>/{u.config.max_holdings}
                          </span>
                        </div>
                        <div className="mt-2 h-1 w-full overflow-hidden rounded-full bg-slot">
                          <div
                            className={cn(
                              "h-full rounded-full transition-[width,background-color]",
                              u.archived ? "bg-faint/50" : u.blockers.length ? "bg-warn" : "bg-primary",
                            )}
                            style={{ width: `${Math.round(ratio * 100)}%` }}
                          />
                        </div>
                        <div className="mt-2 flex items-center justify-between text-2xs text-faint">
                          <span>
                            现金 <b className="font-mono font-semibold text-foreground">{yuan(u.cash)}</b>
                          </span>
                          <span>
                            预占{" "}
                            <b
                              className={cn(
                                "font-mono font-medium",
                                hasReserved ? "font-semibold text-info" : "text-muted-foreground",
                              )}
                            >
                              {yuan(u.reserved_cash)}
                            </b>
                          </span>
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : keyword ? (
              <EmptyState
                compact
                icon={Search}
                title="没有匹配的交易单元"
                description="尝试更换单元名称或编号关键字"
                action={
                  <Button size="sm" variant="secondary" onClick={() => setSearch("")}>
                    清空搜索
                  </Button>
                }
              />
            ) : (
              <EmptyState
                compact
                icon={Layers}
                tone="primary"
                title="尚无交易单元"
                description="创建交易单元并归属资金后，工作流即可独立核算仓位"
                action={
                  <Button size="sm" variant="primary" onClick={() => setCreateOpen(true)}>
                    <Plus />
                    创建单元
                  </Button>
                }
              />
            )}
          </div>

          {(visible.length > 0 || archivedCount > 0) && (
            <div className="flex flex-none flex-col gap-1.5 border-t border-border-soft bg-inset/40 px-4 py-2 text-2xs text-faint">
              {visible.length > 0 && (
                <div className="flex items-center justify-between">
                  <span>
                    合计现金 <b className="font-mono font-medium text-body">{yuan(totalUnitCash)}</b> 元
                  </span>
                  <span>
                    名额 <b className="font-mono font-medium text-body">{totalOccupied}/{totalMax}</b>
                  </span>
                </div>
              )}
              {archivedCount > 0 && (
                <Label className="flex cursor-pointer items-center gap-1.5 text-2xs font-normal text-muted-foreground">
                  <Checkbox
                    className="size-3.5"
                    checked={showArchived}
                    onCheckedChange={(v) => setShowArchived(v === true)}
                  />
                  <span>显示已归档单元（{archivedCount}）</span>
                </Label>
              )}
            </div>
          )}

          {/* 吸底账户级导航 */}
          <div className="flex-none border-t bg-inset/60">
            <div className="border-b border-border-soft px-4 py-1.5 text-2xs font-semibold tracking-wider text-faint">
              账户级
            </div>
            <button
              type="button"
              onClick={() => setSelected(UNASSIGNED)}
              aria-current={viewingUnassigned || undefined}
              className={cn(
                "block w-full border-b border-border-soft px-4 py-2.5 text-left transition-colors hover:bg-overlay/[.03]",
                viewingUnassigned && "bg-primary/8 shadow-[inset_3px_0_0_var(--primary)]",
              )}
            >
              <div className="flex items-center gap-2">
                <Wallet
                  aria-hidden
                  className={cn("size-3.5 flex-none text-faint", viewingUnassigned && "text-info")}
                />
                <span className="text-xs font-medium text-body">未分配资产</span>
                {!!ua?.differences.length && <Badge tone="warn">待核对</Badge>}
                <span className="ml-auto text-2xs text-faint">
                  现金 <b className="font-mono font-semibold text-foreground">{ua ? yuan(ua.cash) : "—"}</b>
                  {" · "}
                  <b className="font-mono font-medium text-body">{ua ? ua.holdings.length : "—"}</b> 只
                </span>
              </div>
            </button>
            <button
              type="button"
              onClick={() => setSelected(FEE)}
              aria-current={viewingFee || undefined}
              className={cn(
                "block w-full px-4 py-2.5 text-left transition-colors hover:bg-overlay/[.03]",
                viewingFee && "bg-primary/8 shadow-[inset_3px_0_0_var(--primary)]",
              )}
            >
              <div className="flex items-center gap-2">
                <Receipt aria-hidden className={cn("size-3.5 flex-none text-faint", viewingFee && "text-info")} />
                <span className="text-xs font-medium text-body">A 股交易费用</span>
                {feeMissing && <Badge tone="warn">未配置</Badge>}
                <span className="ml-auto font-mono text-2xs text-faint">
                  {fee.data ? (
                    <>
                      佣金 <b className="font-semibold text-foreground">{fee.data.commission_rate}</b>
                      {" · "}最低 <b className="font-semibold text-foreground">{fee.data.minimum_commission}</b> 元
                    </>
                  ) : (
                    "—"
                  )}
                </span>
              </div>
            </button>
          </div>
        </Card>

        <section className="flex min-h-0 min-w-0 flex-col gap-4 overflow-y-auto pr-0.5">
          {viewingUnassigned ? (
            <>
              <UnassignedDetail
                account={account}
                unassigned={unassigned}
                canAllocate={activeUnits.length > 0}
                onAllocateAll={() => openAllocate({ unitId: activeUnits[0]?.unit_id })}
                onAllocateHolding={(h) =>
                  openAllocate({
                    unitId: activeUnits[0]?.unit_id,
                    initialLots: [
                      {
                        ...NEW_LOT,
                        market: h.security.market as "SH" | "SZ",
                        code: h.security.code,
                        shares: String(h.shares),
                      },
                    ],
                  })
                }
              />
              <ExternalTrades units={all} />
            </>
          ) : viewingFee ? (
            fee.data || feeMissing ? (
              <FeeCard key={JSON.stringify(fee.data ?? null)} rule={fee.data} onSaved={fee.refresh} />
            ) : fee.loading ? (
              <Card className="overflow-hidden">
                <CardHeader title="A 股交易费用" hint="对本账户所有交易单元生效" />
                <div className="grid grid-cols-2 gap-4 p-4">
                  <Skeleton className="h-24 w-full rounded-lg" />
                  <Skeleton className="h-24 w-full rounded-lg" />
                  <Skeleton className="h-24 w-full rounded-lg" />
                  <Skeleton className="h-24 w-full rounded-lg" />
                </div>
              </Card>
            ) : (
              <Card>
                <CardHeader title="A 股交易费用" />
                <EmptyState
                  compact
                  tone="warn"
                  title="A 股交易费用读取失败"
                  description={fee.error?.problem.message ?? "请稍后重试"}
                  action={
                    <Button size="sm" variant="secondary" onClick={fee.refresh}>
                      <RefreshCw />
                      重新读取
                    </Button>
                  }
                />
              </Card>
            )
          ) : current ? (
            <UnitDetail
              key={`${current.unit_id}-${allocationEpoch}`}
              unit={current}
              unassigned={unassigned}
              onChanged={() => {
                units.refresh();
                unassigned.refresh();
              }}
              onOpenAllocate={() => openAllocate({ unitId: current.unit_id })}
            />
          ) : units.loading && !units.data ? (
            <Card className="flex flex-col gap-4 p-5">
              <Skeleton className="h-8 w-52" />
              <div className="grid grid-cols-4 gap-3">
                <Skeleton className="h-16 w-full rounded-lg" />
                <Skeleton className="h-16 w-full rounded-lg" />
                <Skeleton className="h-16 w-full rounded-lg" />
                <Skeleton className="h-16 w-full rounded-lg" />
              </div>
              <Skeleton className="h-44 w-full rounded-lg" />
            </Card>
          ) : (
            <Card className="flex flex-1 items-center justify-center">
              <EmptyState
                icon={Layers}
                tone="primary"
                title="创建第一个交易单元"
                description="为策略分配独立的现金、持仓批次与持股名额上限；创建后即可查看持仓、预占并归属未分配资产。"
                action={
                  <Button variant="primary" onClick={() => setCreateOpen(true)}>
                    <Plus />
                    新建交易单元
                  </Button>
                }
              />
            </Card>
          )}
        </section>
      </div>

      {/* 新建单元模态框 */}
      <UnitConfigDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        title="新建交易单元"
        description="设置单元名称、持股名额上限与买入资金分配方式；创建后可在右侧归属现金与持仓。"
        submitLabel="创建单元"
        action={api.createUnit}
        onDone={(u) => {
          setSelected(u.unit_id);
          units.refresh();
          toast.success("已创建交易单元", u.config.name);
        }}
      />

      {/* 归属未分配资产右侧宽屏抽屉 */}
      <AllocationSheet
        preset={allocationSheet}
        onClose={() => setAllocationSheet(null)}
        activeUnits={activeUnits}
        account={account}
        unassigned={unassigned}
        onConfirmed={() => {
          units.refresh();
          unassigned.refresh();
          setAllocationEpoch((n) => n + 1);
        }}
      />
    </div>
  );
}

/** 账户实测、核对基准和本地推算总览。 */
function AccountStrip({
  account,
  unassigned,
  viewingUnassigned,
  onViewUnassigned,
  onRefreshed,
}: {
  account: Poll<Account>;
  unassigned: Poll<Unassigned>;
  viewingUnassigned: boolean;
  onViewUnassigned: () => void;
  onRefreshed: () => void;
}) {
  const refresh = useAction(api.refreshAccount);
  const reconciliation = usePoll((signal) => api.accountReconciliation(signal), [], ACCOUNT_CHANGES);
  const resources = usePoll((signal) => api.accountResources(signal), [], ACCOUNT_CHANGES);
  const latestCheck = reconciliation.data;
  const projected = resources.data;
  const basis = projected?.baseline;
  const cashSync = projected?.cash_sync ?? latestCheck?.cash_sync ?? null;
  const hasCashSyncDelta = cashSync !== null && isNonZeroDecimal(cashSync.delta);
  const largeCashSyncDelta = hasCashSyncDelta && isLargeCashSyncDelta(cashSync.delta);
  const a = account.data;
  const u = unassigned.data;
  const missing =
    account.error && account.error.problem.code !== "not_found" ? account.error.problem.message : "尚无账户快照";
  const hasUnassignedCash = isPositiveDecimal(u?.cash);
  const hasUnassignedHoldings = (u?.holdings.length ?? 0) > 0;
  const projectedHoldingsUnknown =
    projected?.issues.some((issue) => issue.scope === "all" || issue.scope === "holdings") ?? false;
  const projectedHoldingsCount =
    projected && !projectedHoldingsUnknown ? String(projected.holdings.length) : undefined;

  return (
    <Card className="flex-none overflow-hidden">
      <div className="flex items-stretch">
        <div className="grid min-w-0 flex-1 grid-cols-[minmax(0,1.25fr)_minmax(0,1.15fr)_minmax(0,0.78fr)_minmax(0,1.25fr)_minmax(0,0.82fr)_minmax(0,1.05fr)_minmax(0,0.78fr)] [&>*]:px-3 [&>*]:py-3 [&>*+*]:border-l [&>*+*]:border-border-soft">
          <Figure
            label="实测可用现金"
            value={a ? yuan(a.available_cash) : "—"}
            unit={a ? "元" : undefined}
            loading={account.loading && !a}
          />
          <Figure
            label="实测冻结现金"
            value={a ? yuan(a.frozen_cash) : "—"}
            unit={a ? "元" : undefined}
            loading={account.loading && !a}
          />
          <Figure
            label="实测持仓"
            value={a ? String(a.holdings.length) : "—"}
            unit={a ? "只" : undefined}
            loading={account.loading && !a}
          />
          <Figure
            label="推算可用现金"
            labelAside={basis && <ProjectionBasisPopover basis={basis} />}
            value={yuan(projected?.available_cash)}
            unit={projected?.available_cash != null ? "元" : undefined}
            loading={resources.loading && !projected}
          />
          <Popover>
            <PopoverTrigger asChild>
              <button
                type="button"
                disabled={!projected}
                aria-label="查看账户推算持仓"
                className="group min-w-0 text-left transition-colors hover:bg-overlay/[.025] disabled:cursor-default disabled:hover:bg-transparent"
              >
                <Figure
                  label="推算持仓"
                  labelAside={
                    projected && (
                      <ChevronDown className="size-3 flex-none text-faint transition-colors group-hover:text-foreground" />
                    )
                  }
                  value={projectedHoldingsCount ?? "—"}
                  unit={projectedHoldingsCount != null ? "只" : undefined}
                  loading={resources.loading && !projected}
                />
              </button>
            </PopoverTrigger>
            {projected && (
              <PopoverContent align="start" className="w-80 p-3.5 text-2xs">
                <div className="flex items-center justify-between gap-2 pb-2">
                  <div className="flex items-center gap-1.5">
                    <span className="text-xs font-semibold text-foreground">账户推算持仓</span>
                    {!projectedHoldingsUnknown && <Count value={projected.holdings.length} />}
                  </div>
                  <span className="text-2xs text-faint">本地费用规则</span>
                </div>
                <div className="max-h-64 overflow-y-auto border-t border-border-soft pt-2">
                  {projected.holdings.length ? (
                    <table className="w-full text-right">
                      <thead>
                        <tr className="text-2xs font-medium text-faint">
                          <th className="pb-1.5 text-left font-medium">证券</th>
                          <th className="pb-1.5 font-medium">持有（股）</th>
                          <th className="pb-1.5 font-medium">可卖（股）</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-border-soft">
                        {projected.holdings.map((holding) => (
                          <tr key={`${holding.security.market}${holding.security.code}`}>
                            <td className="py-1.5 text-left">
                              <Sec m={holding.security.market} c={holding.security.code} />
                            </td>
                            <td className="py-1.5 font-mono text-body">
                              {holding.shares != null ? shares(holding.shares) : "—"}
                            </td>
                            <td className="py-1.5 font-mono text-body">
                              {holding.sellable_shares != null ? shares(holding.sellable_shares) : "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : projectedHoldingsUnknown ? (
                    <p className="py-2 text-warn-fg">推算持仓未知</p>
                  ) : (
                    <p className="py-2 text-faint">当前无持仓</p>
                  )}
                </div>
                {basis && (
                  <p className="mt-2 border-t border-border-soft pt-2 text-2xs text-faint">
                    基准实测 {beijingDateTime(basis.snapshot_received_at)} · 覆盖 {basis.covered_from} 至{" "}
                    {basis.covered_through}
                  </p>
                )}
              </PopoverContent>
            )}
          </Popover>
          <button
            type="button"
            onClick={onViewUnassigned}
            className={cn(
              "min-w-0 text-left transition-colors hover:bg-overlay/[.025]",
              viewingUnassigned && "bg-primary/6",
            )}
          >
            <Figure
              label="未分配现金"
              value={u ? yuan(u.cash) : "—"}
              unit={u ? "元" : undefined}
              loading={unassigned.loading && !u}
              emphasis={hasUnassignedCash ? "info" : undefined}
            />
          </button>
          <button
            type="button"
            onClick={onViewUnassigned}
            className={cn(
              "min-w-0 text-left transition-colors hover:bg-overlay/[.025]",
              viewingUnassigned && "bg-primary/6",
            )}
          >
            <Figure
              label="未分配持仓"
              value={u ? String(u.holdings.length) : "—"}
              unit={u ? "只" : undefined}
              loading={unassigned.loading && !u}
              emphasis={hasUnassignedHoldings ? "info" : undefined}
            />
          </button>
        </div>

        <div className="flex flex-none items-center gap-3 border-l border-border-soft bg-inset/35 px-[18px] py-2.5">
          <div className="text-right text-2xs text-faint">
            <div className="flex items-center justify-end gap-1.5">
              <span>下单终端实测</span>
              {a && <SnapshotPopover snapshot={a} />}
            </div>
            <span className="mt-1 block">
              {a ? (
                <span className="font-mono text-body">采集于 {beijingDateTime(a.received_at)}</span>
              ) : account.loading ? (
                <Skeleton className="ml-auto h-3.5 w-32" />
              ) : (
                <span className="text-warn-fg">{missing}</span>
              )}
            </span>
          </div>
          <Tip content="补采委托和成交，核对交易归属、现金、持仓与冻结">
            <Button
              size="sm"
              variant="secondary"
              disabled={refresh.pending}
              onClick={async () => {
                const snap = await refresh.run();
                if (snap) {
                  account.refresh();
                  unassigned.refresh();
                  reconciliation.refresh();
                  resources.refresh();
                  onRefreshed();
                  reportReconciliation(snap);
                }
              }}
            >
              <RefreshCw className={refresh.pending ? "animate-spin" : undefined} />
              {refresh.pending ? "采集中…" : "刷新账户"}
            </Button>
          </Tip>
        </div>
      </div>

      {refresh.error && <ErrorBanner error={refresh.error} className="mx-[18px] mb-3" />}
      {!!projected?.issues.length && (
        <Banner tone="warn" variant="strip" className="border-t border-b-0 border-warn/25 px-[18px] py-2">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="font-semibold">本地推算受限</span>
            <span className="text-body">{projected.issues.map(formatResourceIssue).join("；")}</span>
          </div>
        </Banner>
      )}

      {latestCheck && !latestCheck.complete && (
        <Banner tone="warn" variant="strip" className="border-t border-b-0 border-warn/25 px-[18px] py-2">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="font-semibold">账户核对未完成</span>
            <span className="text-body">{reconciliationIssues(latestCheck).join("；")}</span>
            <span className="font-mono text-muted-foreground">
              ·{" "}
              {latestCheck.snapshot
                ? `本轮实测于 ${beijingDateTime(latestCheck.snapshot.received_at)}`
                : `本轮核对于 ${beijingDateTime(latestCheck.checked_at)}`}
            </span>
          </div>
        </Banner>
      )}

      {cashSync && hasCashSyncDelta && (
        <Banner
          tone={largeCashSyncDelta ? "warn" : "info"}
          variant="strip"
          className={cn(
            "border-t border-b-0 px-[18px] py-2",
            largeCashSyncDelta ? "border-warn/25" : "border-info/25",
          )}
        >
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="font-semibold">
              {largeCashSyncDelta ? "大额现金同步差额提示" : "已按实测现金同步未分配余额"}
            </span>
            <span className="text-body">
              现金同步差额 <span className="font-mono font-medium">{signedYuan(cashSync.delta)} 元</span>
              （同步前未分配 {yuan(cashSync.previous_unassigned_cash)} 元 → 实测总现金{" "}
              {yuan(cashSync.measured_total_cash)} 元，同步后未分配 {yuan(cashSync.unassigned_cash)} 元）
            </span>
            <span className="font-mono text-muted-foreground">
              · 快照 {shortId(cashSync.account_snapshot_id, "A-")} · 同步于 {beijingDateTime(cashSync.synced_at)}
            </span>
          </div>
        </Banner>
      )}

      {!!u?.differences.length && (
        <Banner
          tone="warn"
          variant="strip"
          className="border-t border-b-0 border-warn/25 px-[18px] py-2"
          action={
            <div className="flex items-center gap-1.5">
              {!viewingUnassigned && (
                <Button size="sm" variant="secondary" onClick={onViewUnassigned}>
                  查看未分配资产
                </Button>
              )}
              <a
                href="#/execution"
                className="inline-flex h-7 items-center gap-1 rounded-md border border-warn/30 bg-card px-2.5 text-2xs font-medium text-body hover:bg-accent"
              >
                执行与核对
                <ArrowUpRight className="size-3" />
              </a>
            </div>
          }
        >
          <span className="font-semibold">待核对差异 · 受影响交易不得继续：</span>
          <span className="text-body">{u.differences.join("；")}</span>
        </Banner>
      )}
    </Card>
  );
}

/** 本地推算基准浮层，保留基准实测、核对时间、活动覆盖范围与费用口径。 */
function ProjectionBasisPopover({ basis }: { basis: ProjectionBasis }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="查看推算基准详情"
          className="grid size-4 flex-none place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
        >
          <Info className="size-3" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72 p-3.5 text-2xs">
        <div className="flex items-center justify-between gap-2 pb-2">
          <span className="text-xs font-semibold text-foreground">本地推算基准</span>
        </div>
        <dl className="flex flex-col gap-1.5 border-t border-border-soft pt-2.5 text-muted-foreground">
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">基准实测</dt>
            <dd className="font-mono text-body">{beijingDateTime(basis.snapshot_received_at)}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">核对时间</dt>
            <dd className="font-mono text-body">{beijingDateTime(basis.checked_at)}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">活动覆盖</dt>
            <dd className="font-mono text-body">
              {basis.covered_from} 至 {basis.covered_through}
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">费用口径</dt>
            <dd className="text-body">本地费用规则</dd>
          </div>
        </dl>
      </PopoverContent>
    </Popover>
  );
}

/** 账户快照元数据浮层，保留实测时间及快照身份。 */
function SnapshotPopover({ snapshot }: { snapshot: Account }) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="查看账户快照详情"
          className="grid size-5 place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
        >
          <Info className="size-3.5" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 p-3.5 text-2xs">
        <div className="flex items-center justify-between gap-2 pb-2">
          <span className="text-xs font-semibold text-foreground">账户快照详情</span>
        </div>
        <dl className="flex flex-col gap-1.5 border-t border-border-soft pt-2.5 text-muted-foreground">
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">快照编号</dt>
            <dd>
              <button
                type="button"
                onClick={() => copyText("快照编号", snapshot.account_snapshot_id)}
                className="inline-flex items-center gap-1 font-mono text-body hover:text-info"
              >
                {shortId(snapshot.account_snapshot_id, "AS-")}
                <Copy className="size-3" />
              </button>
            </dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">采集时间</dt>
            <dd className="font-mono text-body">{beijingDateTime(snapshot.received_at)}</dd>
          </div>
          <div className="flex items-center justify-between gap-2">
            <dt className="text-faint">资源版本</dt>
            <dd className="font-mono text-body">#{snapshot.resource_revision}</dd>
          </div>
        </dl>
      </PopoverContent>
    </Popover>
  );
}

/** 新建或修改交易单元配置的模态弹窗。 */
function UnitConfigDialog({
  open,
  onOpenChange,
  initial,
  title,
  description,
  submitLabel,
  action,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initial?: UnitConfig;
  title: string;
  description: string;
  submitLabel: string;
  action: (config: UnitConfig) => Promise<Unit>;
  onDone: (unit: Unit) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {open && (
          <ConfigForm
            initial={initial}
            submitLabel={submitLabel}
            action={action}
            onCancel={() => onOpenChange(false)}
            onDone={(unit) => {
              onOpenChange(false);
              onDone(unit);
            }}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function ConfigForm({
  initial,
  submitLabel,
  action,
  onDone,
  onCancel,
}: {
  initial?: UnitConfig;
  submitLabel: string;
  action: (config: UnitConfig) => Promise<Unit>;
  onDone: (unit: Unit) => void;
  onCancel?: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [max, setMax] = useState(String(initial?.max_holdings ?? 5));
  const [allocation, setAllocation] = useState<UnitConfig["allocation"]>(initial?.allocation ?? "equal_batch");
  const save = useAction(action);
  const maxN = Number(max);
  const valid = name.trim() !== "" && Number.isInteger(maxN) && maxN >= 1;
  const dirty =
    !initial || name.trim() !== initial.name || maxN !== initial.max_holdings || allocation !== initial.allocation;

  return (
    <form
      className="flex flex-col gap-3.5"
      onSubmit={async (e) => {
        e.preventDefault();
        const unit = await save.run({ name: name.trim(), max_holdings: maxN, allocation });
        if (unit) onDone(unit);
      }}
    >
      <div className="grid grid-cols-[1fr_112px] gap-3">
        <Field label="单元名称">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="如 动量波段 A"
            autoFocus={!initial}
          />
        </Field>
        <Field label="持股名额上限">
          <Input
            inputMode="numeric"
            value={max}
            onChange={(e) => setMax(e.target.value)}
            className="font-mono"
            placeholder="5"
          />
        </Field>
      </div>

      <div className="flex flex-col gap-1.5">
        <span className="text-2xs font-medium text-muted-foreground">资金分配方式</span>
        <RadioGroup
          aria-label="资金分配方式"
          value={allocation}
          onValueChange={(next) => setAllocation(next as UnitConfig["allocation"])}
          className="grid grid-cols-2 gap-2.5"
        >
          {(Object.keys(ALLOCATION_META) as UnitConfig["allocation"][]).map((k) => {
            const active = allocation === k;
            const meta = ALLOCATION_META[k];
            return (
              <RadioGroupItem
                key={k}
                value={k}
                className="flex flex-col items-start gap-1 rounded-lg border border-border bg-inset/50 p-3 text-left transition-colors hover:border-input hover:bg-overlay/[.03] data-[state=checked]:border-primary/50 data-[state=checked]:bg-primary/8 data-[state=checked]:shadow-[inset_0_0_0_1px_var(--primary)]"
              >
                <div className="flex w-full items-center justify-between gap-2">
                  <span className={cn("text-xs font-semibold", active ? "text-info" : "text-foreground")}>
                    {meta.label}
                  </span>
                  {active && <Check aria-hidden className="size-3.5 text-info" />}
                </div>
                <span className="text-2xs leading-relaxed text-faint">{meta.desc}</span>
              </RadioGroupItem>
            );
          })}
        </RadioGroup>
      </div>

      {!valid && (name !== "" || max !== "") && (
        <p className="text-2xs text-warn-fg">单元名称不能为空，持股名额上限需为大于等于 1 的整数。</p>
      )}

      <ErrorBanner error={save.error} />

      <DialogFooter>
        {onCancel && (
          <Button variant="ghost" onClick={onCancel} disabled={save.pending}>
            取消
          </Button>
        )}
        <Button type="submit" variant="primary" disabled={!valid || !dirty || save.pending}>
          {save.pending ? "保存中…" : submitLabel}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** 交易单元详情：头卡 + 持仓卡 + 持仓批次与在途预占双卡；配置弹窗、归档确认框与归属抽屉联动。 */
function UnitDetail({
  unit,
  unassigned,
  onChanged,
  onOpenAllocate,
}: {
  unit: Unit;
  unassigned: Poll<Unassigned>;
  onChanged: () => void;
  onOpenAllocate: () => void;
}) {
  const id = unit.unit_id;
  const positions = usePoll((s) => api.positions({ unit_id: id, limit: 200 }, s), [id], ACCOUNT_CHANGES);
  const lots = usePoll((s) => api.lots({ unit_id: id, limit: 200 }, s), [id], ACCOUNT_CHANGES);
  const reservations = usePoll((s) => api.reservations({ unit_id: id, limit: 200 }, s), [id], ACCOUNT_CHANGES);
  const archive = useAction(api.archiveUnit);

  const [editOpen, setEditOpen] = useState(false);
  const [returnOpen, setReturnOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [posSearch, setPosSearch] = useState("");
  const [onlyActiveRes, setOnlyActiveRes] = useState(false);

  const update = (config: UnitConfig) => api.updateUnit(id, config);
  const max = unit.config.max_holdings;
  const freeSlots = Math.max(0, max - unit.occupied_holding_quota);
  const slotPct = max > 0 ? Math.min(100, Math.round((unit.occupied_holding_quota / max) * 100)) : 0;

  const ua = unassigned.data;
  const hasUnassigned = isPositiveDecimal(ua?.cash) || (ua?.holdings.length ?? 0) > 0;
  const hasReservedCash = isPositiveDecimal(unit.reserved_cash);
  const unreservedRaw = subtractDecimal(unit.cash, unit.reserved_cash);
  const unreservedCash = isPositiveDecimal(unreservedRaw) ? unreservedRaw : "0.00";
  const hasUnreservedCash = isPositiveDecimal(unreservedCash);

  const posItems = positions.data?.items ?? [];
  const filteredPos = useMemo(() => {
    const q = posSearch.trim().toLowerCase();
    if (!q) return posItems;
    return posItems.filter((p) =>
      `${p.position.security.market}${p.position.security.code}`.toLowerCase().includes(q),
    );
  }, [posItems, posSearch]);

  const lotItems = lots.data?.items ?? [];
  const totalLotAmount = useMemo(() => sumDecimal(lotItems.map((l) => l.remaining_amount)), [lotItems]);

  const resItems = reservations.data?.items ?? [];
  const activeResCount = resItems.filter((r) => r.status === "active").length;
  const shownRes = onlyActiveRes ? resItems.filter((r) => r.status === "active") : resItems;

  const refreshUnitTables = () => {
    positions.refresh();
    lots.refresh();
    reservations.refresh();
  };

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card className="overflow-hidden">
        <div
          aria-hidden
          className={cn(
            "h-1 w-full",
            unit.archived ? "bg-border" : unit.blockers.length ? "bg-warn" : "bg-primary/80",
          )}
        />
        <div className="flex flex-wrap items-start gap-3 px-[18px] pt-3.5 pb-3.5">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-lg font-semibold">{unit.config.name}</h2>
              <Tip content={`点击复制完整单元编号：${id}`}>
                <button
                  type="button"
                  onClick={() => copyText("单元编号", id)}
                  className="inline-flex h-5 items-center gap-1 rounded border border-border-soft bg-inset px-1.5 font-mono text-2xs text-faint transition-colors hover:border-input hover:text-foreground"
                >
                  {shortId(id, "U-")}
                  <Copy className="size-2.5" />
                </button>
              </Tip>
              {unit.archived && <Badge>已归档</Badge>}
              {!!unit.blockers.length && <Badge tone="warn">受阻</Badge>}
            </div>
            <p className="mt-1 flex flex-wrap items-center gap-1.5 text-2xs text-faint">
              <Tip content={ALLOCATION_META[unit.config.allocation].desc}>
                <span className="cursor-default rounded bg-overlay/[.04] px-1.5 py-0.5 font-medium text-muted-foreground">
                  {ALLOCATION_META[unit.config.allocation].label}
                </span>
              </Tip>
              <span>· 最多持有 {max} 只</span>
              <span>· 剩余 {freeSlots} 个名额</span>
            </p>
          </div>

          {!unit.archived && (
            <div className="flex flex-none items-center gap-2">
              <Button size="sm" variant="primary" onClick={onOpenAllocate}>
                <ArrowDownToLine />
                归属未分配资产
                {hasUnassigned && (
                  <span
                    aria-hidden
                    className="ml-0.5 size-1.5 rounded-full bg-primary-foreground/90"
                  />
                )}
              </Button>
              <Button size="sm" variant="secondary" disabled={!hasUnreservedCash} onClick={() => setReturnOpen(true)}>
                <ArrowUpFromLine />
                转回未分配
              </Button>
              <Button size="sm" variant="secondary" onClick={() => setEditOpen(true)}>
                <Edit3 />
                修改配置
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button size="sm" variant="ghost" aria-label="更多单元操作" className="size-7 px-0">
                    <MoreHorizontal className="size-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={refreshUnitTables}>
                    <RefreshCw />
                    刷新持仓与批次
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => copyText("单元编号", id)}>
                    <Copy />
                    复制完整单元编号
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem danger disabled={archive.pending} onSelect={() => setArchiveOpen(true)}>
                    <Archive />
                    归档交易单元
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
        </div>

        <div className="grid grid-cols-4 border-t border-border-soft [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <Figure label="单元现金" value={yuan(unit.cash)} unit="元" />
          <Figure
            label="预占现金"
            value={yuan(unit.reserved_cash)}
            unit="元"
            emphasis={hasReservedCash ? "info" : undefined}
          />
          <Figure label="已用名额" value={`${unit.occupied_holding_quota}/${max}`} unit={`剩余 ${freeSlots}`} />
          <div className="min-w-0">
            <div className="flex items-center justify-between text-2xs text-faint">
              <span>名额占用</span>
              <span className="font-mono text-muted-foreground">{slotPct}%</span>
            </div>
            {max <= 20 ? (
              <div
                className="mt-2.5 grid gap-[3px]"
                style={{ gridTemplateColumns: `repeat(${Math.max(max, 1)}, 1fr)` }}
              >
                {Array.from({ length: max }, (_, i) => (
                  <i
                    key={i}
                    className={cn(
                      "h-[6px] rounded-[2px] bg-slot transition-colors",
                      i < unit.occupied_holding_quota && (unit.blockers.length ? "bg-warn" : "bg-primary"),
                    )}
                  />
                ))}
              </div>
            ) : (
              <div className="mt-2.5 h-[6px] w-full overflow-hidden rounded-full bg-slot">
                <div
                  className={cn("h-full rounded-full", unit.blockers.length ? "bg-warn" : "bg-primary")}
                  style={{ width: `${slotPct}%` }}
                />
              </div>
            )}
          </div>
        </div>

        {!!unit.blockers.length && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0 border-warn/25 px-[18px] py-2">
            <span className="font-semibold">单元受阻：</span>
            <span className="text-body">{unit.blockers.map((b) => b.message).join("；")}</span>
          </Banner>
        )}

        {archive.error && <ErrorBanner error={archive.error} className="mx-[18px] mb-3" />}
      </Card>

      {/* 持仓卡 */}
      <Card className="overflow-hidden">
        <CardHeader
          title={
            <>
              持仓
              <Count value={posItems.length} />
            </>
          }
          hint="当前单元持仓数量、T+1 可卖股数、在途预占与持仓成本"
          aside={
            <div className="flex items-center gap-2">
              <Tip
                content={
                  positions.data?.refreshed_at
                    ? `上次同步：${beijingDateTime(positions.data.refreshed_at)}`
                    : "等待同步"
                }
              >
                <span className="cursor-default">读取于 {beijingTime(positions.data?.refreshed_at)}</span>
              </Tip>
              <Tip content="刷新持仓、批次与预占">
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="刷新单元持仓"
                  onClick={refreshUnitTables}
                  className="size-7 px-0"
                >
                  <RefreshCw className="size-3.5" />
                </Button>
              </Tip>
            </div>
          }
        />

        {(posItems.length > 5 || posSearch !== "") && (
          <div className="flex items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-4 py-2">
            <span className="text-2xs text-faint">
              显示 <b className="font-mono font-medium text-body">{filteredPos.length}</b> / {posItems.length} 只持仓
            </span>
            <div className="relative w-48">
              <Search
                aria-hidden
                className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
              />
              <Input
                value={posSearch}
                onChange={(e) => setPosSearch(e.target.value)}
                placeholder="筛选证券代码"
                aria-label="筛选持仓证券"
                className="h-7 bg-card pr-7 pl-8 text-2xs"
              />
              {posSearch && (
                <button
                  type="button"
                  aria-label="清空持仓筛选"
                  onClick={() => setPosSearch("")}
                  className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                >
                  <X className="size-3" />
                </button>
              )}
            </div>
          </div>
        )}

        {positions.loading && !positions.data ? (
          <TableSkeleton rows={3} />
        ) : positions.error && !positions.data ? (
          <EmptyState
            compact
            tone="warn"
            title="持仓读取失败"
            description={positions.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={positions.refresh}>
                <RefreshCw />
                重试
              </Button>
            }
          />
        ) : filteredPos.length > 0 ? (
          <Table
            maxHeight="max-h-[340px]"
            head={["证券", "持仓（股）", "可卖（股）", "预占（股）", "成本价（元）"]}
            rows={filteredPos.map((p) => {
              const locked = Math.max(0, p.shares - p.sellable_shares);
              return [
                <Sec key="s" m={p.position.security.market} c={p.position.security.code} />,
                <span key="sh" className="font-mono font-medium text-foreground">
                  {shares(p.shares)}
                </span>,
                locked > 0 ? (
                  <Tip key="se" content={`含 ${shares(locked)} 股 T+1 冻结不可卖`}>
                    <span className="inline-flex cursor-default items-center gap-1 font-mono text-body">
                      {shares(p.sellable_shares)}
                      <span className="rounded bg-overlay/[.05] px-1 text-2xs text-faint">T+1</span>
                    </span>
                  </Tip>
                ) : (
                  <span key="se" className="font-mono text-body">
                    {shares(p.sellable_shares)}
                  </span>
                ),
                <span
                  key="rs"
                  className={cn("font-mono", p.reserved_shares > 0 ? "font-semibold text-info" : "text-faint")}
                >
                  {shares(p.reserved_shares)}
                </span>,
                <span key="cp" className="font-mono text-body">
                  {decimal(p.cost_price, 3)}
                </span>,
              ];
            })}
          />
        ) : posSearch ? (
          <EmptyState
            compact
            icon={Search}
            title="未找到匹配的持仓证券"
            action={
              <Button size="sm" variant="secondary" onClick={() => setPosSearch("")}>
                清空筛选
              </Button>
            }
          />
        ) : (
          <EmptyState
            compact
            icon={PackageOpen}
            title="该单元暂无持仓"
            description={
              unit.archived
                ? "该单元已归档，当前无剩余证券持仓"
                : "可通过工作流自动买入，或从账户未分配资产中归属已有持仓"
            }
            action={
              !unit.archived ? (
                <Button size="sm" variant="secondary" onClick={onOpenAllocate}>
                  <ArrowDownToLine />
                  归属未分配资产
                </Button>
              ) : undefined
            }
          />
        )}
      </Card>

      {/* 持仓批次 + 在途预占 */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                持仓批次
                <Count value={lotItems.length} />
              </>
            }
            hint="按买入成交日分批，决定可卖与成本"
            aside={
              lotItems.length > 0 && (
                <span>
                  剩余合计 <b className="font-mono font-medium text-body">{yuan(totalLotAmount)}</b> 元
                </span>
              )
            }
          />
          {lots.loading && !lots.data ? (
            <TableSkeleton rows={3} />
          ) : lots.error && !lots.data ? (
            <EmptyState
              compact
              tone="warn"
              title="持仓批次读取失败"
              description={lots.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={lots.refresh}>
                  重试
                </Button>
              }
            />
          ) : lotItems.length > 0 ? (
            <Table
              maxHeight="max-h-[300px]"
              head={["证券", "买入日", "剩余（股）", "剩余金额"]}
              rows={lotItems.map((l) => [
                <Sec key="s" m={l.position.security.market} c={l.position.security.code} />,
                <span key="d" className="font-mono text-muted-foreground">
                  {l.trading_date}
                </span>,
                <span key="r" className="font-mono text-body">
                  {shares(l.remaining_shares)}
                </span>,
                <span key="a" className="font-mono font-medium text-foreground">
                  {yuan(l.remaining_amount)}
                </span>,
              ])}
            />
          ) : (
            <EmptyState compact title="暂无持仓批次" description="买入成交入账或归属持仓后按买入日逐批展示" />
          )}
        </Card>

        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                在途预占
                <Count value={activeResCount} tone={activeResCount > 0 ? "live" : undefined} />
              </>
            }
            hint="在途原单占用的现金与股份"
            aside={
              resItems.length > activeResCount && (
                <button
                  type="button"
                  onClick={() => setOnlyActiveRes((v) => !v)}
                  className={cn(
                    "inline-flex h-6 items-center rounded-md border px-2 text-2xs font-medium transition-colors",
                    onlyActiveRes
                      ? "border-primary/35 bg-primary/12 text-info"
                      : "border-border bg-transparent text-muted-foreground hover:text-foreground",
                  )}
                >
                  {onlyActiveRes ? `仅看占用中（${activeResCount}）` : `全部（${resItems.length}）`}
                </button>
              )
            }
          />
          {reservations.loading && !reservations.data ? (
            <TableSkeleton rows={3} />
          ) : reservations.error && !reservations.data ? (
            <EmptyState
              compact
              tone="warn"
              title="预占记录读取失败"
              description={reservations.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={reservations.refresh}>
                  重试
                </Button>
              }
            />
          ) : shownRes.length > 0 ? (
            <Table
              maxHeight="max-h-[300px]"
              head={["原单", "证券", "现金", "股份", "状态"]}
              rows={shownRes.map((r) => {
                const [label, tone] = RESERVATION[r.status];
                return [
                  <Tip key="o" content={`点击复制原单编号：${r.order_id}`}>
                    <button
                      type="button"
                      onClick={() => copyText("原单编号", r.order_id)}
                      className="inline-flex items-center gap-1 font-mono text-body hover:text-info"
                    >
                      {shortId(r.order_id, "O-")}
                    </button>
                  </Tip>,
                  <Sec key="s" m={r.position.security.market} c={r.position.security.code} />,
                  <span key="c" className="font-mono text-body">
                    {yuan(r.cash)}
                  </span>,
                  <span key="sh" className="font-mono text-body">
                    {shares(r.shares)}
                  </span>,
                  <Badge key="b" tone={tone} dot={tone === "live"}>
                    {label}
                  </Badge>,
                ];
              })}
            />
          ) : (
            <EmptyState
              compact
              title={onlyActiveRes ? "当前没有占用中的预占" : "暂无预占记录"}
              description={
                onlyActiveRes ? "可切换为「全部」查看已释放或已消耗的历史预占" : "提交交易计划后，原单在途资金与股份会在此登记"
              }
              action={
                onlyActiveRes ? (
                  <Button size="sm" variant="secondary" onClick={() => setOnlyActiveRes(false)}>
                    查看全部（{resItems.length}）
                  </Button>
                ) : undefined
              }
            />
          )}
        </Card>
      </div>

      {/* 修改配置弹窗 */}
      <UnitConfigDialog
        open={editOpen}
        onOpenChange={setEditOpen}
        initial={unit.config}
        title={`修改配置 · ${unit.config.name}`}
        description="调整单元名称、持股名额上限或资金分配方式；变更对后续生成的交易计划生效。"
        submitLabel="保存配置"
        action={update}
        onDone={(saved) => {
          onChanged();
          toast.success("单元配置已保存", saved.config.name);
        }}
      />

      <ReturnCashDialog
        open={returnOpen}
        onOpenChange={setReturnOpen}
        unit={unit}
        unreservedCash={unreservedCash}
        onDone={(saved, returnedAmount) => {
          onChanged();
          toast.success("已转回未分配现金", `${saved.config.name} 转回 ${yuan(returnedAmount)} 元`);
        }}
      />

      {/* 归档二次确认弹窗（非阻塞 AlertDialog） */}
      <ConfirmDialog
        open={archiveOpen}
        onOpenChange={setArchiveOpen}
        tone="danger"
        title={`归档交易单元「${unit.config.name}」？`}
        description="归档后该单元将停止生成新计划，既有持仓与历史记录仍可勾选「显示已归档单元」后查阅。"
        details={
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1">
            <div className="flex justify-between gap-2">
              <dt className="text-faint">单元编号</dt>
              <dd className="font-mono text-body">{id}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-faint">已用名额</dt>
              <dd className="font-mono text-body">
                {unit.occupied_holding_quota}/{max}
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-faint">当前现金</dt>
              <dd className="font-mono text-body">{yuan(unit.cash)} 元</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="text-faint">预占现金</dt>
              <dd className="font-mono text-body">{yuan(unit.reserved_cash)} 元</dd>
            </div>
          </dl>
        }
        confirmLabel="确认归档"
        cancelLabel="取消"
        pending={archive.pending}
        onConfirm={async () => {
          if (await archive.run(id)) {
            onChanged();
            toast.success("交易单元已归档", unit.config.name);
          }
        }}
      />
    </div>
  );
}

/** 右侧宽屏抽屉：把未分配资产归属到目标交易单元（支持一键带入未分配现金与未分配持仓，固定预览后确认）。 */
function AllocationSheet({
  preset,
  onClose,
  activeUnits,
  account,
  unassigned,
  onConfirmed,
}: {
  preset: AllocationPreset | null;
  onClose: () => void;
  activeUnits: Unit[];
  account: Poll<Account>;
  unassigned: Poll<Unassigned>;
  onConfirmed: () => void;
}) {
  const open = preset !== null;
  const presetKey = preset
    ? `${preset.unitId ?? ""}-${JSON.stringify(preset.initialLots ?? [])}`
    : "closed";

  return (
    <Sheet open={open} onOpenChange={(next) => !next && onClose()}>
      <SheetContent className="w-[min(780px,92vw)]">
        <SheetHeader>
          <SheetTitle>归属未分配资产</SheetTitle>
          <SheetDescription>
            先生成内容固定的归属预览，确认后现金与持仓批次正式计入目标交易单元。
          </SheetDescription>
        </SheetHeader>
        <SheetBody className="p-5">
          {open && (
            <AllocationWorkflow
              key={presetKey}
              preset={preset}
              activeUnits={activeUnits}
              account={account}
              unassigned={unassigned}
              onConfirmed={onConfirmed}
              onClose={onClose}
            />
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  );
}

function AllocationWorkflow({
  preset,
  activeUnits,
  account,
  unassigned,
  onConfirmed,
  onClose,
}: {
  preset: AllocationPreset;
  activeUnits: Unit[];
  account: Poll<Account>;
  unassigned: Poll<Unassigned>;
  onConfirmed: () => void;
  onClose: () => void;
}) {
  const preview = useAction(api.previewAllocation);
  const confirm = useAction(api.confirmAllocation);
  const refreshAccount = useAction(api.refreshAccount);

  const [targetUnitId, setTargetUnitId] = useState(preset.unitId ?? activeUnits[0]?.unit_id ?? "");
  const [cash, setCash] = useState("");
  const [lots, setLots] = useState<LotDraft[]>(preset.initialLots ?? []);
  const [view, setView] = useState<AllocationView>();

  const targetUnit = activeUnits.find((u) => u.unit_id === targetUnitId) ?? activeUnits[0];
  const resolvedUnitId = targetUnit?.unit_id ?? "";
  const ua = unassigned.data;
  const snapshot = ua?.account_snapshot_id;
  const uaCashPositive = isPositiveDecimal(ua?.cash);

  const cashValid = DEC.test(cash.trim() || "0");
  const lotsValid = lots.every(
    (l) =>
      /^\d{6}$/.test(l.code) &&
      /^\d+$/.test(l.shares) &&
      Number(l.shares) > 0 &&
      /^\d{4}-\d{2}-\d{2}$/.test(l.bought) &&
      DEC.test(l.amount) &&
      DEC.test(l.fee),
  );
  const valid =
    !!resolvedUnitId &&
    !!snapshot &&
    cashValid &&
    lotsValid &&
    (isPositiveDecimal(cash) || lots.length > 0);
  const setLot = (i: number, patch: Partial<LotDraft>) =>
    setLots(lots.map((l, j) => (j === i ? { ...l, ...patch } : l)));

  const step = view ? (view.status === "confirmed" ? 3 : 2) : 1;

  return (
    <div className="flex flex-col gap-4">
      {/* 步骤指示条 */}
      <div className="flex items-center gap-2 rounded-lg border bg-inset/50 px-3.5 py-2.5 text-2xs">
        <StepPill index={1} label="填写归属内容" active={step === 1} done={step > 1} />
        <span aria-hidden className="h-px flex-1 bg-border" />
        <StepPill index={2} label="核对固定预览" active={step === 2} done={step > 2} />
        <span aria-hidden className="h-px flex-1 bg-border" />
        <StepPill index={3} label="确认入账" active={step === 3} done={step === 3} />
      </div>

      {/* 目标单元与未分配余额概览 */}
      <div className="grid grid-cols-[1.2fr_1fr] gap-3 rounded-lg border bg-inset/40 p-3.5">
        <Field label="目标交易单元">
          {view ? (
            <div className="flex h-8 items-center gap-2 text-xs font-semibold text-foreground">
              <span>{targetUnit?.config.name ?? resolvedUnitId}</span>
              {targetUnit && (
                <span className="font-mono text-2xs font-normal text-faint">{shortId(targetUnit.unit_id, "U-")}</span>
              )}
            </div>
          ) : (
            <Select value={resolvedUnitId || undefined} onValueChange={setTargetUnitId}>
              <SelectTrigger aria-label="目标交易单元" className="bg-card">
                <SelectValue placeholder="选择目标单元" />
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  {activeUnits.map((u) => (
                    <SelectItem key={u.unit_id} value={u.unit_id}>
                      {u.config.name}（现金 {yuan(u.cash)} 元 · 名额 {u.occupied_holding_quota}/{u.config.max_holdings}）
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          )}
        </Field>
        <div className="flex items-center justify-between gap-2 border-l border-border-soft pl-3">
          <div>
            <span className="block text-2xs text-faint">当前未分配现金</span>
            <b className="mt-0.5 block font-mono text-sm font-semibold text-foreground">
              {ua ? `${yuan(ua.cash)} 元` : "—"}
            </b>
          </div>
          <Tip content="补采委托与成交并核对账户资产">
            <Button
              size="sm"
              variant="ghost"
              disabled={refreshAccount.pending}
              onClick={async () => {
                const result = await refreshAccount.run();
                if (result) {
                  account.refresh();
                  unassigned.refresh();
                  reportReconciliation(result);
                }
              }}
            >
              <RefreshCw className={refreshAccount.pending ? "animate-spin" : undefined} />
              刷新账户
            </Button>
          </Tip>
        </div>
      </div>

      {refreshAccount.error && <ErrorBanner error={refreshAccount.error} />}
      {ua && !view && (
        <Banner tone="info" variant="inline">
          表单使用已保存的账户依据（{beijingDateTime(ua.snapshot_received_at)}）。确认归属时将完整核对账户。
        </Banner>
      )}

      {!activeUnits.length ? (
        <Banner tone="warn" variant="inline">
          尚无活跃的交易单元，请先新建交易单元后再归属未分配资产。
        </Banner>
      ) : view ? (
        <div className="flex flex-col gap-4">
          <Banner tone={view.status === "confirmed" ? "ok" : "warn"} variant="inline">
            {view.status === "confirmed"
              ? "归属已确认并入账，现金与持仓批次已计入目标交易单元。"
              : `预览依据为 ${beijingDateTime(view.snapshot_received_at)} 的已保存记录。确认归属时将核对账户并重新检查可分配资产。`}
          </Banner>

          <div className="rounded-lg border bg-card">
            <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-3">
              <Badge tone={view.status === "confirmed" ? "ok" : "warn"} dot>
                {view.status === "confirmed" ? "已确认" : "预览 · 待确认"}
              </Badge>
              <Tip content={`点击复制归属编号：${view.allocation_id}`}>
                <button
                  type="button"
                  onClick={() => copyText("归属编号", view.allocation_id)}
                  className="inline-flex items-center gap-1 font-mono text-2xs text-faint hover:text-info"
                >
                  {shortId(view.allocation_id, "AL-")}
                  <Copy className="size-3" />
                </button>
              </Tip>
              <span className="ml-auto text-xs text-muted-foreground">
                归属现金 <b className="font-mono font-semibold text-foreground">{yuan(view.allocation.cash)}</b> 元 ·
                批次 <b className="font-mono font-semibold text-foreground">{view.allocation.lots.length}</b> 个
              </span>
            </div>
            {view.allocation.lots.length > 0 ? (
              <Table
                head={["证券", "股数", "买入日", "买入金额", "费用"]}
                rows={view.allocation.lots.map((l) => [
                  <Sec key="s" m={l.security.market} c={l.security.code} />,
                  <span key="sh" className="font-mono">
                    {shares(l.shares)}
                  </span>,
                  <span key="b" className="font-mono text-muted-foreground">
                    {l.bought}
                  </span>,
                  <span key="a" className="font-mono font-medium">
                    {yuan(l.amount)}
                  </span>,
                  <span key="f" className="font-mono text-muted-foreground">
                    {yuan(l.fee)}
                  </span>,
                ])}
              />
            ) : (
              <p className="px-4 py-5 text-center text-2xs text-faint">本次仅归属现金，无持仓批次</p>
            )}
          </div>

          <ErrorBanner error={confirm.error} />

          <div className="flex items-center justify-end gap-2 pt-1">
            {view.status === "preview" ? (
              <>
                <Button variant="ghost" disabled={confirm.pending} onClick={() => (setView(undefined), confirm.reset())}>
                  返回修改
                </Button>
                <Button
                  variant="primary"
                  disabled={confirm.pending}
                  onClick={async () => {
                    const done = await confirm.run(view.allocation_id);
                    if (done) {
                      setView(done);
                      onConfirmed();
                      toast.success(
                        "未分配资产已归属",
                        `${targetUnit?.config.name ?? ""}：现金 ${yuan(done.allocation.cash)} 元，${done.allocation.lots.length} 个批次`,
                      );
                    }
                  }}
                >
                  {confirm.pending ? "核对账户中…" : "确认归属"}
                </Button>
              </>
            ) : (
              <>
                <Button
                  variant="secondary"
                  onClick={() => {
                    setView(undefined);
                    setCash("");
                    setLots([]);
                    preview.reset();
                    confirm.reset();
                  }}
                >
                  再归属一笔
                </Button>
                <Button variant="primary" onClick={onClose}>
                  完成并关闭
                </Button>
              </>
            )}
          </div>
        </div>
      ) : (
        <form
          className="flex flex-col gap-4"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!snapshot) return;
            const result = await preview.run({
              unit_id: resolvedUnitId,
              account_snapshot_id: snapshot,
              cash: cash.trim() || "0",
              lots: lots.map((l) => ({
                security: { market: l.market, code: l.code },
                shares: Number(l.shares),
                bought: l.bought,
                amount: l.amount.trim(),
                fee: l.fee.trim(),
              })),
            });
            if (result) setView(result);
          }}
        >
          {!snapshot && (
            <Banner tone="warn" variant="inline">
              {unassigned.loading ? "正在读取已保存的归属依据…" : "尚无可用于归属预览的保存记录。"}
            </Banner>
          )}
          <div className="rounded-lg border bg-card p-4">
            <div className="flex items-end gap-3">
              <Field label="归属现金（元）" className="w-56">
                <Input
                  inputMode="decimal"
                  className="font-mono"
                  placeholder="0.00"
                  value={cash}
                  onChange={(e) => setCash(e.target.value)}
                />
              </Field>
              {uaCashPositive && ua?.cash && (
                <Button
                  size="sm"
                  variant="secondary"
                  className="h-8"
                  onClick={() => setCash(ua.cash ?? "")}
                >
                  填入全部未分配现金（{yuan(ua.cash)}）
                </Button>
              )}
            </div>
          </div>

          <div className="rounded-lg border bg-card p-4">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h3 className="text-xs font-semibold text-foreground">持仓批次</h3>
                <p className="text-xs text-faint">买入金额与费用需与券商成交记录一致，用于核算成本与 T+1 可卖</p>
              </div>
              <Button size="sm" variant="secondary" onClick={() => setLots([...lots, NEW_LOT])}>
                <Plus />
                添加空批次
              </Button>
            </div>

            {!!ua?.holdings.length && (
              <div className="mt-3 flex flex-wrap items-center gap-1.5 rounded-md border border-border-soft bg-inset/60 px-3 py-2">
                <span className="text-2xs text-faint">从当前未分配持仓一键带入：</span>
                {ua.holdings.map((h) => (
                  <button
                    key={`${h.security.market}${h.security.code}`}
                    type="button"
                    onClick={() =>
                      setLots([
                        ...lots,
                        {
                          ...NEW_LOT,
                          market: h.security.market as "SH" | "SZ",
                          code: h.security.code,
                          shares: String(h.shares),
                        },
                      ])
                    }
                    className="inline-flex h-6 items-center gap-1 rounded-md border border-border bg-card px-2 font-mono text-2xs text-body transition-colors hover:border-primary/40 hover:bg-primary/8 hover:text-info"
                  >
                    <Plus className="size-3" />
                    {h.security.market}
                    {h.security.code} · {shares(h.shares)} 股
                  </button>
                ))}
              </div>
            )}

            {lots.length > 0 ? (
              <div className="mt-3 flex flex-col gap-2.5">
                {lots.map((l, i) => (
                  <div
                    key={i}
                    className="rounded-lg border border-border-soft bg-inset/45 p-3"
                  >
                    <div className="mb-2 flex items-center justify-between text-2xs text-faint">
                      <span className="font-medium text-muted-foreground">批次 #{i + 1}</span>
                      <button
                        type="button"
                        aria-label={`移除批次 ${i + 1}`}
                        onClick={() => setLots(lots.filter((_, j) => j !== i))}
                        className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-faint transition-colors hover:bg-overlay/5 hover:text-fail-fg"
                      >
                        <X className="size-3" />
                        移除
                      </button>
                    </div>
                    <div className="grid grid-cols-3 gap-2">
                      <Field label="市场">
                        <Select
                          value={l.market}
                          onValueChange={(next) => setLot(i, { market: next as LotDraft["market"] })}
                        >
                          <SelectTrigger aria-label="市场" className="bg-card">
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectGroup>
                              <SelectItem value="SH">SH（沪市）</SelectItem>
                              <SelectItem value="SZ">SZ（深市）</SelectItem>
                            </SelectGroup>
                          </SelectContent>
                        </Select>
                      </Field>
                      <Field label="6 位代码">
                        <Input
                          aria-label="代码"
                          placeholder="如 600000"
                          className="bg-card font-mono"
                          value={l.code}
                          onChange={(e) => setLot(i, { code: e.target.value.trim() })}
                        />
                      </Field>
                      <Field label="股数">
                        <Input
                          aria-label="股数"
                          placeholder="如 1000"
                          inputMode="numeric"
                          className="bg-card font-mono"
                          value={l.shares}
                          onChange={(e) => setLot(i, { shares: e.target.value.trim() })}
                        />
                      </Field>
                      <Field label="买入日">
                        <Input
                          aria-label="买入日"
                          type="date"
                          className="bg-card font-mono"
                          value={l.bought}
                          onChange={(e) => setLot(i, { bought: e.target.value })}
                        />
                      </Field>
                      <Field label="买入金额（元）">
                        <Input
                          aria-label="买入金额"
                          placeholder="如 10000.00"
                          inputMode="decimal"
                          className="bg-card font-mono"
                          value={l.amount}
                          onChange={(e) => setLot(i, { amount: e.target.value })}
                        />
                      </Field>
                      <Field label="费用（元）">
                        <Input
                          aria-label="费用"
                          placeholder="如 5.00"
                          inputMode="decimal"
                          className="bg-card font-mono"
                          value={l.fee}
                          onChange={(e) => setLot(i, { fee: e.target.value })}
                        />
                      </Field>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="mt-3 rounded-md border border-dashed border-border-soft py-5 text-center text-2xs text-faint">
                未添加持仓批次；可只归属现金，或点击上方按钮添加持仓批次
              </p>
            )}
          </div>

          <ErrorBanner error={preview.error} />

          <div className="flex items-center justify-end gap-2">
            {!cashValid ? (
              <span className="mr-auto text-2xs text-warn-fg">归属现金需填写非负十进制数</span>
            ) : !lotsValid ? (
              <span className="mr-auto text-2xs text-warn-fg">
                批次需填写 6 位代码、正整数股数、买入日、金额与费用
              </span>
            ) : null}
            <Button variant="ghost" onClick={onClose} disabled={preview.pending}>
              取消
            </Button>
            <Button type="submit" variant="primary" disabled={!valid || preview.pending}>
              {preview.pending ? "生成中…" : "生成预览"}
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

function StepPill({ index, label, active, done }: { index: number; label: string; active: boolean; done: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-1.5 font-medium", active ? "text-info" : done ? "text-ok-fg" : "text-faint")}>
      <span
        className={cn(
          "grid size-4 place-items-center rounded-full font-mono text-2xs",
          active
            ? "bg-primary text-primary-foreground"
            : done
              ? "bg-ok/20 text-ok-fg"
              : "bg-overlay/8 text-faint",
        )}
      >
        {done ? <Check className="size-2.5" /> : index}
      </span>
      {label}
    </span>
  );
}

/** 选中「未分配资产」时的右侧：未分配持仓（支持一键归属）与账户快照持仓。 */
function UnassignedDetail({
  account,
  unassigned,
  canAllocate,
  onAllocateAll,
  onAllocateHolding,
}: {
  account: Poll<Account>;
  unassigned: Poll<Unassigned>;
  canAllocate: boolean;
  onAllocateAll: () => void;
  onAllocateHolding: (holding: Account["holdings"][number]) => void;
}) {
  const a = account.data;
  const u = unassigned.data;
  const hasUnassignedAssets = isPositiveDecimal(u?.cash) || (u?.holdings.length ?? 0) > 0;

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                未分配资产
                <Count value={u?.holdings.length ?? 0} tone={(u?.holdings.length ?? 0) > 0 ? "live" : undefined} />
              </>
            }
            hint="尚未归属到任何交易单元的现金与持仓"
            aside={
              <div className="flex items-center gap-2">
                {u && (
                  <span>
                    现金 <b className="font-mono font-semibold text-foreground">{yuan(u.cash)}</b> 元
                  </span>
                )}
                {canAllocate && hasUnassignedAssets && (
                  <Button size="sm" variant="primary" onClick={onAllocateAll}>
                    <ArrowDownToLine />
                    归属到单元
                  </Button>
                )}
              </div>
            }
          />
          {unassigned.loading && !u ? (
            <TableSkeleton rows={3} />
          ) : unassigned.error && !u ? (
            <EmptyState
              compact
              tone="warn"
              title="未分配资产读取失败"
              description={unassigned.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={unassigned.refresh}>
                  重试
                </Button>
              }
            />
          ) : u && u.holdings.length > 0 ? (
            <Table
              maxHeight="max-h-[300px]"
              head={canAllocate ? ["证券", "持仓（股）", "可卖（股）", "操作"] : ["证券", "持仓（股）", "可卖（股）"]}
              rows={u.holdings.map((h) => {
                const base = [
                  <Sec key="s" m={h.security.market} c={h.security.code} />,
                  <span key="sh" className="font-mono font-medium">
                    {shares(h.shares)}
                  </span>,
                  <span key="se" className="font-mono text-body">
                    {shares(h.sellable_shares)}
                  </span>,
                ];
                if (canAllocate) {
                  base.push(
                    <Button key="op" size="sm" variant="ghost" onClick={() => onAllocateHolding(h)}>
                      归属
                    </Button>,
                  );
                }
                return base;
              })}
            />
          ) : (
            <EmptyState
              compact
              tone="ok"
              icon={CheckCircle2}
              title="没有未分配持仓"
              description={
                isPositiveDecimal(u?.cash)
                  ? `当前仍有未分配现金 ${yuan(u?.cash)} 元，可归属至任意活跃交易单元`
                  : "账户内全部持仓已明确归属到交易单元"
              }
              action={
                canAllocate && isPositiveDecimal(u?.cash) ? (
                  <Button size="sm" variant="secondary" onClick={onAllocateAll}>
                    <ArrowDownToLine />
                    归属未分配现金
                  </Button>
                ) : undefined
              }
            />
          )}
        </Card>

        <Card className="overflow-hidden">
          <CardHeader
            title={
              <>
                账户持仓
                <Count value={a?.holdings.length ?? 0} />
              </>
            }
            hint="下单终端最近一次账户快照"
            aside={a && `收到于 ${beijingDateTime(a.received_at)}`}
          />
          {account.loading && !a ? (
            <TableSkeleton rows={3} />
          ) : account.error && account.error.problem.code !== "not_found" && !a ? (
            <EmptyState
              compact
              tone="warn"
              title="账户快照读取失败"
              description={account.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={account.refresh}>
                  重试
                </Button>
              }
            />
          ) : a && a.holdings.length > 0 ? (
            <Table
              maxHeight="max-h-[300px]"
              head={["证券", "持仓（股）", "可卖（股）"]}
              rows={a.holdings.map((h) => [
                <Sec key="s" m={h.security.market} c={h.security.code} />,
                <span key="sh" className="font-mono font-medium">
                  {shares(h.shares)}
                </span>,
                <span key="se" className="font-mono text-body">
                  {shares(h.sellable_shares)}
                </span>,
              ])}
            />
          ) : (
            <EmptyState
              compact
              icon={a ? PackageOpen : AlertTriangle}
              tone={a ? "mute" : "warn"}
              title={a ? "账户无持仓" : "尚无账户快照"}
              description={a ? "下单终端返回的账户快照中暂无证券持仓" : "点击顶部「刷新账户」从下单终端采集最新快照"}
            />
          )}
        </Card>
      </div>
    </div>
  );
}

/** 人工成交归属记录（带分页与方向语义着色）。 */
function ExternalTrades({ units }: { units: Unit[] }) {
  const [offset, setOffset] = useState(0);
  const trades = usePoll((signal) => api.externalTrades({ offset, limit: 50 }, signal), [offset], ACCOUNT_CHANGES);
  const unitNameById = useMemo(() => new Map(units.map((u) => [u.unit_id, u.config.name])), [units]);
  const items = trades.data?.items ?? [];
  const total = trades.data?.total ?? 0;

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={
          <>
            人工成交归属
            <Count value={total} />
          </>
        }
        hint="费用按账户 A 股交易费用规则累计计算，非券商实际收费；每笔分摊入账后固定"
        aside={
          <div className="flex items-center gap-2">
            <span>读取于 {beijingTime(trades.data?.refreshed_at)}</span>
            <Tip content="刷新人工成交归属记录">
              <Button
                size="sm"
                variant="ghost"
                aria-label="刷新人工成交归属"
                onClick={trades.refresh}
                className="size-7 px-0"
              >
                <RefreshCw className="size-3.5" />
              </Button>
            </Tip>
          </div>
        }
      />

      {trades.loading && !trades.data ? (
        <TableSkeleton rows={4} />
      ) : trades.error && !trades.data ? (
        <EmptyState
          compact
          tone="warn"
          title="人工成交归属读取失败"
          description={trades.error.problem.message}
          action={
            <Button size="sm" variant="secondary" onClick={trades.refresh}>
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <>
          <Table
            maxHeight="max-h-[380px]"
            head={["成交时间 / 编号", "证券 / 方向", "归属", "股数", "金额", "规则计算费用", "现金变化"]}
            rows={items.flatMap((trade) =>
              trade.allocations.map((part) => [
                <div key="t" className="flex items-center gap-1.5 font-mono text-2xs">
                  <span className="text-body">{beijingDateTime(trade.occurred_at)}</span>
                  <span className="text-faint">/</span>
                  <Tip content={`点击复制成交编号：${trade.fill_id}`}>
                    <button
                      type="button"
                      onClick={() => copyText("成交编号", trade.fill_id)}
                      className="text-muted-foreground hover:text-info"
                    >
                      {trade.fill_id}
                    </button>
                  </Tip>
                </div>,
                <div key="sec" className="inline-flex items-center justify-end gap-1.5">
                  <Sec m={trade.security.market} c={trade.security.code} />
                  <span
                    className={cn(
                      "rounded px-1.5 py-0.5 text-2xs font-semibold",
                      trade.side === "buy" ? "bg-buy/12 text-buy-fg" : "bg-sell/12 text-sell-fg",
                    )}
                  >
                    {trade.side === "buy" ? "买入" : "卖出"}
                  </span>
                </div>,
                part.unit_id ? (
                  <span key="u" className="font-medium text-body">
                    {unitNameById.get(part.unit_id) ?? part.unit_id}
                  </span>
                ) : (
                  <Badge key="u">未分配</Badge>
                ),
                <span key="sh" className="font-mono">
                  {shares(part.shares)}
                </span>,
                <span key="am" className="font-mono">
                  {yuan(part.amount)}
                </span>,
                <span key="fe" className="font-mono text-muted-foreground">
                  {yuan(part.calculated_fee)}
                </span>,
                <span
                  key="cd"
                  className={cn(
                    "font-mono font-medium",
                    part.cash_delta.startsWith("-") ? "text-buy-fg" : "text-sell-fg",
                  )}
                >
                  {yuan(part.cash_delta)}
                </span>,
              ]),
            )}
          />
          <div className="flex items-center justify-between border-t border-border-soft bg-inset/40 px-4 py-2.5 text-2xs text-faint">
            <span>
              第 <b className="font-mono font-medium text-body">{offset + 1}</b>–
              <b className="font-mono font-medium text-body">{Math.min(offset + items.length, total)}</b> 条，共{" "}
              <b className="font-mono font-medium text-body">{total}</b> 条
            </span>
            <div className="flex items-center gap-2">
              <Button size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>
                上一页
              </Button>
              <Button
                size="sm"
                disabled={!trades.data || offset + 50 >= trades.data.total}
                onClick={() => setOffset(offset + 50)}
              >
                下一页
              </Button>
            </div>
          </div>
        </>
      ) : (
        <EmptyState compact title="尚无已核对入账的人工成交" description="核对并分摊的终端人工成交会按笔归档于此" />
      )}
    </Card>
  );
}

const FEE_FIELDS: [keyof FeeRule, string, string, string, boolean][] = [
  ["commission_rate", "佣金费率", "买卖双向 · 小数", "如 0.00025", true],
  ["minimum_commission", "最低佣金（元）", "每笔委托", "如 5", false],
  ["transfer_fee_rate", "过户费率", "买卖双向 · 小数", "如 0.00001", true],
  ["stamp_tax_rate", "印花税率", "仅卖出 · 小数", "如 0.0005", true],
];

const EMPTY_FEE: FeeRule = { commission_rate: "", minimum_commission: "", transfer_fee_rate: "", stamp_tax_rate: "" };
const SAMPLE_AMOUNTS = [10000, 50000, 100000] as const;

/** A 股交易费用：账户级，对本账户所有交易单元生效；附带实时口语费率换算与精确费用试算预览。 */
function FeeCard({ rule, onSaved }: { rule: FeeRule | undefined; onSaved: () => void }) {
  const base = rule ?? EMPTY_FEE;
  const [draft, setDraft] = useState<FeeRule>(base);
  const [sampleYuan, setSampleYuan] = useState<number>(50000);
  const save = useAction(api.saveFeeRule);

  const dirty = FEE_FIELDS.some(([k]) => draft[k].trim() !== base[k]);
  const valid = FEE_FIELDS.every(([k]) => DEC.test(draft[k].trim()));
  const estimate = useMemo(() => estimateFee(sampleYuan, draft), [sampleYuan, draft]);

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card className="overflow-hidden">
        <CardHeader
          title="A 股交易费用"
          hint="对本账户所有交易单元生效；用于预估与成交入账，按原单累计成交金额计算、各项分别四舍五入到分"
          aside={
            <div className="flex items-center gap-1.5">
              {!rule && <Badge tone="warn">未配置</Badge>}
              {dirty && <Badge tone="live">未保存</Badge>}
            </div>
          }
        />
        <form
          className="flex flex-col gap-4 p-4"
          onSubmit={async (e) => {
            e.preventDefault();
            const body = Object.fromEntries(FEE_FIELDS.map(([k]) => [k, draft[k].trim()])) as FeeRule;
            if (await save.run(body)) {
              onSaved();
              toast.success("A 股交易费用已保存", "新口径将用于后续计划预估与成交入账");
            }
          }}
        >
          <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
            {FEE_FIELDS.map(([k, label, hint, example, isRate]) => {
              const val = draft[k];
              const fieldValid = val.trim() === "" || DEC.test(val.trim());
              const readable = isRate ? formatRateHint(val) : null;
              return (
                <Label
                  key={k}
                  className={cn(
                    "flex flex-col gap-1.5 rounded-lg border bg-inset/45 p-3.5 font-normal transition-colors focus-within:border-primary/50 focus-within:bg-card",
                    !fieldValid && "border-destructive/50",
                  )}
                >
                  <span className="flex items-center justify-between gap-2 text-xs font-medium text-foreground">
                    <span>{label}</span>
                    <span className="rounded bg-overlay/[.05] px-1.5 py-0.5 text-2xs font-normal text-muted-foreground">
                      {hint}
                    </span>
                  </span>
                  <Input
                    inputMode="decimal"
                    className="h-9 bg-card font-mono text-[13.5px]"
                    placeholder={example}
                    value={val}
                    aria-invalid={!fieldValid || undefined}
                    onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
                  />
                  <span className="min-h-4 text-2xs text-faint">
                    {!fieldValid ? (
                      <span className="text-fail-fg">请输入非负十进制数</span>
                    ) : readable ? (
                      <span className="inline-flex items-center gap-1 text-muted-foreground">
                        <Sparkles aria-hidden className="size-3 text-info" />
                        {readable}
                      </span>
                    ) : isRate ? (
                      "填写按成交金额计算的比例小数"
                    ) : (
                      "单笔委托佣金低于此值时按此值计收"
                    )}
                  </span>
                </Label>
              );
            })}
          </div>

          <ErrorBanner error={save.error} />

          <div className="flex items-center justify-end gap-2 border-t border-border-soft pt-3">
            {!valid && dirty && <span className="mr-auto text-2xs text-warn-fg">四项均需填写非负十进制数</span>}
            <Button variant="ghost" disabled={!dirty || save.pending} onClick={() => setDraft(base)}>
              还原
            </Button>
            <Button type="submit" variant="primary" disabled={!dirty || !valid || save.pending}>
              {save.pending ? "保存中…" : "保存 A 股交易费用"}
            </Button>
          </div>
        </form>
      </Card>

      {/* 实时费用试算参考卡 */}
      <Card className="overflow-hidden">
        <CardHeader
          title={
            <>
              <Calculator aria-hidden className="size-3.5 text-info" />
              费用试算参考
            </>
          }
          hint="按上方当前草稿费率实时试算单笔委托费用，便于核对小数位数"
          aside={
            <ToggleGroup
              type="single"
              aria-label="试算委托金额"
              value={String(sampleYuan)}
              onValueChange={(next) => {
                if (next) setSampleYuan(Number(next));
              }}
              className="gap-1 rounded-md border bg-inset p-0.5"
            >
              {SAMPLE_AMOUNTS.map((amt) => (
                <ToggleGroupItem
                  key={amt}
                  value={String(amt)}
                  className="h-6 rounded px-2 font-mono text-2xs data-[state=on]:font-semibold data-[state=on]:shadow-xs data-[state=on]:ring-0"
                >
                  {amt / 10000} 万元
                </ToggleGroupItem>
              ))}
            </ToggleGroup>
          }
        />
        {estimate ? (
          <div className="grid grid-cols-2 divide-x divide-border-soft">
            <div className="flex flex-col gap-2.5 p-4">
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-buy-fg">
                  <i aria-hidden className="size-1.5 rounded-full bg-buy" />
                  买入 {sampleYuan.toLocaleString("zh-CN")} 元
                </span>
                <span className="font-mono text-sm font-semibold text-foreground">{estimate.buyTotal} 元</span>
              </div>
              <dl className="flex flex-col gap-1 text-2xs text-muted-foreground">
                <div className="flex justify-between">
                  <dt className="text-faint">
                    佣金{estimate.buyMinApplied ? "（触发最低佣金）" : ""}
                  </dt>
                  <dd className="font-mono text-body">{estimate.buyCommission} 元</dd>
                </div>
                <div className="flex justify-between">
                  <dt className="text-faint">过户费</dt>
                  <dd className="font-mono text-body">{estimate.transferFee} 元</dd>
                </div>
                <div className="flex justify-between">
                  <dt className="text-faint">印花税</dt>
                  <dd className="font-mono text-faint">0.00 元</dd>
                </div>
              </dl>
            </div>
            <div className="flex flex-col gap-2.5 p-4">
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-sell-fg">
                  <i aria-hidden className="size-1.5 rounded-full bg-sell" />
                  卖出 {sampleYuan.toLocaleString("zh-CN")} 元
                </span>
                <span className="font-mono text-sm font-semibold text-foreground">{estimate.sellTotal} 元</span>
              </div>
              <dl className="flex flex-col gap-1 text-2xs text-muted-foreground">
                <div className="flex justify-between">
                  <dt className="text-faint">
                    佣金{estimate.buyMinApplied ? "（触发最低佣金）" : ""}
                  </dt>
                  <dd className="font-mono text-body">{estimate.buyCommission} 元</dd>
                </div>
                <div className="flex justify-between">
                  <dt className="text-faint">过户费</dt>
                  <dd className="font-mono text-body">{estimate.transferFee} 元</dd>
                </div>
                <div className="flex justify-between">
                  <dt className="text-faint">印花税</dt>
                  <dd className="font-mono text-body">{estimate.stampTax} 元</dd>
                </div>
              </dl>
            </div>
          </div>
        ) : (
          <p className="px-4 py-5 text-center text-2xs text-faint">补全四项有效费率后即可查看单笔买卖费用试算</p>
        )}
      </Card>
    </div>
  );
}

function ReturnCashDialog({
  open,
  onOpenChange,
  unit,
  unreservedCash,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  unit: Unit;
  unreservedCash: string;
  onDone: (saved: Unit, returnedAmount: string) => void;
}) {
  const [amount, setAmount] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);
  const submit = useAction((value: string) => api.returnUnitCash(unit.unit_id, value));

  const handleOpenChange = (next: boolean) => {
    if (next) {
      setAmount("");
      setValidationError(null);
      submit.reset();
    }
    onOpenChange(next);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = amount.trim();
    if (!CENT_DEC.test(trimmed) || !isPositiveDecimal(trimmed)) {
      setValidationError("请输入大于零且精确到分的金额");
      return;
    }
    if (compareDecimal(trimmed, unreservedCash) > 0) {
      setValidationError(`转回金额不能超过单元未预占现金（${yuan(unreservedCash)} 元）`);
      return;
    }
    setValidationError(null);
    const saved = await submit.run(trimmed);
    if (saved) {
      onDone(saved, trimmed);
      onOpenChange(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>转回未分配现金 · {unit.config.name}</DialogTitle>
          <DialogDescription>
            将单元内未预占现金转回未分配现金，无需等待完整现金核对通过。若当前存在现金亏空，转回对应差额后点击“刷新账户”即可核对恢复。
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="flex flex-col gap-3.5">
          <dl className="grid grid-cols-3 gap-2 rounded-md border border-border-soft bg-inset px-3 py-2.5 text-2xs">
            <div>
              <dt className="text-faint">单元现金</dt>
              <dd className="mt-0.5 font-mono text-xs font-medium text-foreground">{yuan(unit.cash)} 元</dd>
            </div>
            <div>
              <dt className="text-faint">在途预占</dt>
              <dd className="mt-0.5 font-mono text-xs font-medium text-body">{yuan(unit.reserved_cash)} 元</dd>
            </div>
            <div>
              <dt className="text-faint">可转回未预占</dt>
              <dd className="mt-0.5 font-mono text-xs font-medium text-info">{yuan(unreservedCash)} 元</dd>
            </div>
          </dl>
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="return-cash-amount">转回金额（元）</Label>
              <button
                type="button"
                className="text-2xs font-medium text-info hover:underline"
                onClick={() => {
                  setAmount(unreservedCash);
                  setValidationError(null);
                }}
              >
                填入全部可转回
              </button>
            </div>
            <Input
              id="return-cash-amount"
              inputMode="decimal"
              placeholder="例如 1000.00"
              value={amount}
              onChange={(e) => {
                setAmount(e.target.value);
                setValidationError(null);
              }}
              autoFocus
            />
          </div>
          {validationError && (
            <Banner tone="fail" variant="inline">
              {validationError}
            </Banner>
          )}
          {submit.error && <ErrorBanner error={submit.error} />}
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button type="submit" variant="primary" disabled={submit.pending}>
              {submit.pending ? "转回中…" : "确认转回"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function Table({ head, rows, maxHeight }: { head: string[]; rows: ReactNode[][]; maxHeight?: string }) {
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

function TableSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-2 px-4 py-3">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-8 w-full" />
      ))}
    </div>
  );
}

function Sec({ m, c }: { m: string; c: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 font-mono text-body">
      <span className="rounded bg-overlay/[.05] px-1 py-0.5 text-2xs font-semibold text-muted-foreground">{m}</span>
      <span className="font-medium text-foreground">{c}</span>
    </span>
  );
}

function Count({ value, tone }: { value: number; tone?: "live" | "warn" }) {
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

function Field({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <Label className={cn("flex flex-col gap-1 font-normal", className)}>
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </Label>
  );
}

function Figure({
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
