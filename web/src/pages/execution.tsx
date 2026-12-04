/**
 * 执行与核对：顶部核对状态概览条 + 视口锁定双栏工作区；
 * 左栏独立滚动原单列表（状态切页、关键字检索、手动刷新），
 * 右栏独立滚动原单详情（四阶段执行状态管线、成交进度与费用对照、已入账成交粘性表头与券商证据时间线）；
 * 撤单使用非阻塞 ConfirmDialog 二次确认，补录券商证据使用右侧宽屏 Sheet 抽屉并保持单次意图幂等身份。
 */
import {
  ArrowUpRight,
  Check,
  CheckCircle2,
  ClipboardCheck,
  Copy,
  FileSearch,
  FileText,
  Layers,
  Plus,
  Receipt,
  RefreshCw,
  Search,
  Send,
  ShieldAlert,
  Sparkles,
  X,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";

import { newCommandKey } from "@/api/client";
import { api, type BookedFill, type Evidence, type EvidenceInput, type Order, type Plan, type Unit } from "@/api/workbench";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useCommand } from "@/hooks/use-command";
import { usePoll, type Poll } from "@/hooks/use-poll";
import { UNKNOWN, beijingDateTime, beijingTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { ACCEPTANCE, SEND_STATE, SIDE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

type FilterKey = Order["reconciliation"] | "all";

const RECON: Record<Order["reconciliation"], [string, Tone]> = {
  tracking: ["跟踪中", "live"],
  needs_evidence: ["需补证据", "warn"],
  reconciled: ["已核对", "ok"],
};

const TERMINATION: Record<Order["termination"], string> = {
  unknown: "未知",
  open: "未终结",
  filled: "全部成交",
  remainder_cancelled: "余量已撤",
  rejected: "已拒绝",
  not_sent: "未发送",
};

const CANCEL: Record<Order["cancel_state"], string> = {
  none: "未请求",
  requested: "已请求",
  unknown: "结果未知",
  confirmed: "已确认",
  rejected: "被拒绝",
};

const FACT_META: Record<EvidenceInput["fact"], { label: string; tone: Tone; desc: string }> = {
  filled: { label: "全部成交", tone: "ok", desc: "委托已完全成交并终结" },
  remainder_cancelled: { label: "余量已撤", tone: "warn", desc: "余量已撤，未再挂单" },
  accepted: { label: "已受理", tone: "live", desc: "券商已受理，尚未终结" },
  rejected: { label: "已拒绝", tone: "fail", desc: "券商拒绝该笔委托" },
  terminal_received: { label: "终端已接收", tone: "live", desc: "终端已收单，受理待确认" },
  not_sent: { label: "未发送", tone: "mute", desc: "确认委托从未发往券商" },
  unknown: { label: "未知", tone: "mute", desc: "当前凭证无法判定终态" },
};

const FACT_ORDER: EvidenceInput["fact"][] = [
  "filled",
  "remainder_cancelled",
  "accepted",
  "rejected",
  "terminal_received",
  "not_sent",
  "unknown",
];

const SOURCE_PRESETS = ["交割单", "券商成交回报", "终端委托截图"] as const;

const FILTERS: FilterKey[] = ["needs_evidence", "tracking", "reconciled", "all"];

const TONE_DOT: Record<Tone, string> = {
  live: "bg-info",
  ok: "bg-ok",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
};

/** 订阅服务端变更主题：连接可用时由事件触发重读，连接不可用时退回原有轮询。 */
const PLAN_CHANGES = { topics: ["plans"] } as const;
const ORDER_CHANGES = { topics: ["orders"] } as const;

function linkedOrder(): string | undefined {
  const match = /^#\/execution\/orders\/([^/]+)$/.exec(window.location.hash);
  if (!match) return undefined;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return undefined;
  }
}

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

/** 用 BigInt 精确计算成交均价（保留 2~3 位小数，不经过浮点转换）。 */
function avgFillPrice(amount: string | null | undefined, filledShares: number): string | null {
  if (!amount || filledShares <= 0) return null;
  const m = /^(\d+)(?:\.(\d+))?$/.exec(amount.trim());
  if (!m) return null;
  const scale = (m[2] ?? "").length;
  const scaled = BigInt(m[1] + (m[2] ?? ""));
  const targetScale = 3;
  const numerator = scaled * 10n ** BigInt(targetScale);
  const denom = BigInt(filledShares) * 10n ** BigInt(scale);
  const rounded = (numerator + denom / 2n) / denom;
  const s = rounded.toString().padStart(targetScale + 1, "0");
  const intPart = s.slice(0, -targetScale);
  let fracPart = s.slice(-targetScale);
  if (fracPart.endsWith("0")) fracPart = fracPart.slice(0, 2);
  return `${intPart}.${fracPart}`;
}

function sendTone(s: Order["send_state"]): Tone {
  if (s === "terminal_received") return "ok";
  if (s === "possibly_sent") return "warn";
  return "mute";
}

function acceptanceTone(a: Order["acceptance"]): Tone {
  if (a === "accepted") return "ok";
  if (a === "rejected") return "fail";
  return "mute";
}

function terminationTone(t: Order["termination"], s: Order["send_state"]): Tone {
  if (t === "filled") return "ok";
  if (t === "open") return "live";
  if (t === "remainder_cancelled") return "warn";
  if (t === "rejected") return "fail";
  if (t === "unknown" && s !== "not_sent") return "warn";
  return "mute";
}

function cancelTone(c: Order["cancel_state"]): Tone {
  if (c === "confirmed") return "ok";
  if (c === "requested") return "live";
  if (c === "unknown") return "warn";
  if (c === "rejected") return "fail";
  return "mute";
}

/** 不可撤单时直接说明原因，避免原因只藏在悬浮提示里。 */
function nonCancellableReason(order: Order): string | null {
  if (order.termination !== "open") {
    return `当前终态为「${TERMINATION[order.termination]}」，仅未终结原单支持撤单`;
  }
  if (order.cancel_state === "requested") return "撤单请求在途中，等待终端或券商回报";
  if (order.cancel_state === "unknown") return "上次撤单结果未知，请先按原身份查询或补录证据";
  if (order.cancel_state === "confirmed") return "余量撤单已确认，无需重复撤单";
  return null;
}

export function ExecutionPage() {
  const [selected, setSelected] = useState(linkedOrder);
  useEffect(() => {
    const onChange = () => setSelected(linkedOrder());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);

  const [filter, setFilter] = useState<FilterKey>(selected ? "all" : "needs_evidence");
  const [search, setSearch] = useState("");

  const orders = usePoll(
    (s) => api.orders({ reconciliation: filter === "all" ? undefined : filter, limit: 200 }, s),
    [filter],
    ORDER_CHANGES,
  );
  const needsSummary = usePoll(
    (s) => api.orders({ reconciliation: "needs_evidence", limit: 1 }, s),
    [],
    ORDER_CHANGES,
  );
  const trackingSummary = usePoll(
    (s) => api.orders({ reconciliation: "tracking", limit: 200 }, s),
    [],
    ORDER_CHANGES,
  );
  const reconciledSummary = usePoll(
    (s) => api.orders({ reconciliation: "reconciled", limit: 1 }, s),
    [],
    ORDER_CHANGES,
  );
  const units = usePoll((s) => api.units({ limit: 200 }, s), []);
  const detail = usePoll(
    (signal) => (selected ? api.order(selected, signal) : Promise.resolve(undefined)),
    [selected],
    ORDER_CHANGES,
  );

  const unitMap = useMemo(() => new Map<string, Unit>((units.data?.items ?? []).map((u) => [u.unit_id, u])), [units.data]);

  const list = orders.data?.items ?? [];
  const keyword = search.trim().toLowerCase();
  const visibleList = useMemo(() => {
    if (!keyword) return list;
    return list.filter((o) => {
      const hay = `${o.order_id} ${shortId(o.order_id, "O-")} ${o.plan_id} ${shortId(o.plan_id, "P-")} ${o.external_order_id ?? ""}`.toLowerCase();
      return hay.includes(keyword);
    });
  }, [list, keyword]);

  const current = selected
    ? detail.data?.order_id === selected
      ? detail.data
      : list.find((o) => o.order_id === selected)
    : (visibleList[0] ?? list[0]);

  const offList = !!selected && !!current && !list.some((o) => o.order_id === current.order_id);

  const needsTotal = filter === "needs_evidence" ? (orders.data?.total ?? needsSummary.data?.total) : needsSummary.data?.total;
  const trackingTotal = filter === "tracking" ? (orders.data?.total ?? trackingSummary.data?.total) : trackingSummary.data?.total;
  const reconciledTotal =
    filter === "reconciled" ? (orders.data?.total ?? reconciledSummary.data?.total) : reconciledSummary.data?.total;
  const allTotal =
    filter === "all" && orders.data
      ? orders.data.total
      : needsTotal !== undefined && trackingTotal !== undefined && reconciledTotal !== undefined
        ? needsTotal + trackingTotal + reconciledTotal
        : undefined;
  const possiblySentCount = (trackingSummary.data?.items ?? []).filter((o) => o.send_state === "possibly_sent").length;

  const counts: Record<FilterKey, number | undefined> = {
    needs_evidence: needsTotal,
    tracking: trackingTotal,
    reconciled: reconciledTotal,
    all: allTotal,
  };

  const refreshAll = () => {
    orders.refresh();
    needsSummary.refresh();
    trackingSummary.refresh();
    reconciledSummary.refresh();
    detail.refresh();
  };

  const selectFilter = (next: FilterKey) => {
    setFilter(next);
    setSelected(undefined);
    window.location.hash = "#/execution";
  };

  const selectOrder = (orderId: string) => {
    setSelected(orderId);
    window.location.hash = `#/execution/orders/${encodeURIComponent(orderId)}`;
  };

  const initialLoading = orders.loading && !orders.data;

  return (
    <div className="flex h-full min-h-[600px] flex-col gap-4 overflow-hidden px-6 py-5">
      {/* 顶部核对概览条：一键切换状态视角，直视需补证据与结果未知数量 */}
      <ExecutionStrip
        filter={filter}
        counts={counts}
        possiblySentCount={possiblySentCount}
        loading={needsSummary.loading && !needsSummary.data && orders.loading && !orders.data}
        refreshedAt={orders.data?.refreshed_at}
        onSelectFilter={selectFilter}
        onRefresh={refreshAll}
      />

      {orders.error && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          action={
            <Button size="sm" variant="secondary" onClick={refreshAll}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          原单列表读取失败（{orders.error.problem.message}），当前显示上次成功数据；请勿将空白列表视为无待核对原单。
        </Banner>
      )}

      {/* 视口锁定双栏：左栏独立滚动原单列表，右栏独立滚动详情与核对明细 */}
      <div className="grid min-h-0 flex-1 grid-cols-[340px_minmax(0,1fr)] gap-4 overflow-hidden">
        <Card className="flex h-full min-h-0 flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                原单
                <Count n={orders.data?.total ?? 0} />
              </>
            }
            hint="结果未知不重发，只按原身份查询"
            aside={
              <div className="flex items-center gap-1.5">
                {orders.data && <span className="font-mono text-2xs text-faint">读取于 {beijingTime(orders.data.refreshed_at)}</span>}
                <Tip content="刷新原单列表">
                  <button
                    type="button"
                    aria-label="刷新原单列表"
                    onClick={refreshAll}
                    className="grid size-6 place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
                  >
                    <RefreshCw className="size-3.5" />
                  </button>
                </Tip>
              </div>
            }
          />

          <div className="flex-none border-b border-border-soft p-2">
            <div className="grid grid-cols-4 gap-1" role="tablist" aria-label="原单核对状态筛选">
              {FILTERS.map((f) => {
                const active = filter === f;
                const c = counts[f];
                return (
                  <button
                    key={f}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    aria-pressed={active}
                    onClick={() => selectFilter(f)}
                    className={cn(
                      "flex h-7 items-center justify-center gap-1 rounded-[5px] px-1 text-2xs text-muted-foreground transition-colors hover:text-foreground",
                      active && "bg-secondary font-medium text-foreground shadow-[inset_0_0_0_1px_var(--input)]",
                    )}
                  >
                    <span>{f === "all" ? "全部" : RECON[f][0]}</span>
                    {c !== undefined && c > 0 && (
                      <span
                        className={cn(
                          "font-mono text-[10px]",
                          f === "needs_evidence" && !active
                            ? "font-semibold text-warn-fg"
                            : active
                              ? "text-muted-foreground"
                              : "text-faint",
                        )}
                      >
                        {c}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>

            {(list.length > 0 || search !== "") && (
              <div className="relative mt-2">
                <Search
                  aria-hidden
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
                />
                <Input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="搜索原单号、计划号或券商编号"
                  aria-label="搜索原单"
                  className="h-7 bg-inset/60 pr-7 pl-8 text-2xs"
                />
                {search && (
                  <button
                    type="button"
                    aria-label="清空原单搜索"
                    onClick={() => setSearch("")}
                    className="absolute top-1/2 right-1.5 grid size-5 -translate-y-1/2 place-items-center rounded text-faint hover:bg-overlay/5 hover:text-foreground"
                  >
                    <X className="size-3" />
                  </button>
                )}
              </div>
            )}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {initialLoading ? (
              <OrderListSkeleton />
            ) : visibleList.length > 0 ? (
              <ul>
                {visibleList.map((o) => {
                  const [label, tone] = RECON[o.reconciliation];
                  const on = current?.order_id === o.order_id;
                  const uncertainSend = o.send_state === "possibly_sent";
                  return (
                    <li key={o.order_id}>
                      <button
                        type="button"
                        onClick={() => selectOrder(o.order_id)}
                        aria-current={on || undefined}
                        className={cn(
                          "block w-full border-b border-border-soft px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                          on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                        )}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono text-xs font-semibold text-foreground">
                            {shortId(o.order_id, "O-")}
                          </span>
                          {o.external_order_id && (
                            <span className="truncate rounded bg-inset px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                              #{o.external_order_id}
                            </span>
                          )}
                          <Badge tone={tone} dot={o.reconciliation !== "reconciled"} className="ml-auto">
                            {label}
                          </Badge>
                        </div>

                        <div className="mt-1.5 flex items-center justify-between gap-2 text-2xs">
                          <span className={cn("truncate", uncertainSend ? "font-medium text-warn-fg" : "text-muted-foreground")}>
                            {SEND_STATE[o.send_state]} · {TERMINATION[o.termination]}
                          </span>
                          {o.cancel_state !== "none" && (
                            <span className="flex-none text-[10px] text-faint">撤单 {CANCEL[o.cancel_state]}</span>
                          )}
                        </div>

                        <div className="mt-1 flex items-center justify-between text-2xs text-faint">
                          <span className="font-mono">计划 {shortId(o.plan_id, "P-")}</span>
                          <span className="font-mono">
                            成交 <b className="font-semibold text-foreground">{shares(o.filled_shares)}</b> 股
                            {o.filled_shares > 0 && (
                              <span className="ml-1 text-muted-foreground">· {yuan(o.filled_amount)}</span>
                            )}
                          </span>
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : orders.error ? (
              <EmptyState
                compact
                tone="warn"
                title="原单列表读取失败"
                description={orders.error.problem.message}
                action={
                  <Button size="sm" variant="secondary" onClick={refreshAll}>
                    <RefreshCw />
                    重试
                  </Button>
                }
              />
            ) : keyword ? (
              <EmptyState
                compact
                icon={Search}
                title="没有匹配的原单"
                description={`未找到包含「${search.trim()}」的原单编号、计划编号或券商编号`}
                action={
                  <Button size="sm" variant="secondary" onClick={() => setSearch("")}>
                    清空搜索
                  </Button>
                }
              />
            ) : (
              <EmptyState
                compact
                tone={filter === "needs_evidence" ? "ok" : "mute"}
                icon={filter === "needs_evidence" ? CheckCircle2 : ClipboardCheck}
                title={filter === "all" ? "尚无原单" : `没有${RECON[filter][0]}的原单`}
                description={
                  filter === "needs_evidence"
                    ? "当前没有需要人工补录券商证据的原单"
                    : filter === "all"
                      ? "在待处理页面确认交易计划生成原单后，将在此持续跟踪与核对"
                      : "可切换至「全部」浏览历史与在途原单"
                }
                action={
                  filter !== "all" ? (
                    <Button size="sm" variant="secondary" onClick={() => selectFilter("all")}>
                      查看全部原单
                    </Button>
                  ) : (
                    <a
                      href="#/pending"
                      className="inline-flex h-7 items-center gap-1 rounded-md border border-border bg-secondary px-2.5 text-2xs font-medium text-body hover:bg-accent"
                    >
                      前往待处理
                      <ArrowUpRight className="size-3" />
                    </a>
                  )
                }
              />
            )}
          </div>
        </Card>

        <div className="flex h-full min-h-0 min-w-0 flex-col overflow-y-auto pr-0.5">
          {current ? (
            <OrderDetail
              key={current.order_id}
              order={current}
              unitMap={unitMap}
              offList={offList}
              onBackToList={() => selectFilter("all")}
              onChanged={refreshAll}
            />
          ) : selected && detail.loading ? (
            <OrderDetailSkeleton />
          ) : selected && detail.error ? (
            <Card className="flex flex-1 items-center justify-center">
              <EmptyState
                tone="warn"
                title={`无法读取原单 ${shortId(selected, "O-")}`}
                description={detail.error.problem.message}
                action={
                  <div className="flex items-center gap-2">
                    <Button size="sm" variant="secondary" onClick={() => detail.refresh()}>
                      <RefreshCw />
                      重试读取
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => selectFilter("all")}>
                      浏览全部原单
                    </Button>
                  </div>
                }
              />
            </Card>
          ) : initialLoading ? (
            <OrderDetailSkeleton />
          ) : (
            <Card className="flex flex-1 items-center justify-center">
              <EmptyState
                icon={ClipboardCheck}
                title="选择一个原单查看执行与核对明细"
                description="确认交易计划生成原单后，可在此跟踪终端回报、按原身份查询、请求撤单或补录券商证据"
                action={
                  <a
                    href="#/pending"
                    className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border bg-secondary px-3 text-xs font-medium text-body hover:bg-accent"
                  >
                    前往待处理队列
                    <ArrowUpRight className="size-3.5" />
                  </a>
                }
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

function ExecutionStrip({
  filter,
  counts,
  possiblySentCount,
  loading,
  refreshedAt,
  onSelectFilter,
  onRefresh,
}: {
  filter: FilterKey;
  counts: Record<FilterKey, number | undefined>;
  possiblySentCount: number;
  loading: boolean;
  refreshedAt?: string;
  onSelectFilter: (next: FilterKey) => void;
  onRefresh: () => void;
}) {
  const tiles: {
    key: FilterKey;
    label: string;
    hint: string;
    tone: Tone;
    icon: LucideIcon;
    badge?: string;
  }[] = [
    {
      key: "needs_evidence",
      label: "需补证据",
      hint: "待录入券商回报或交割凭证",
      tone: (counts.needs_evidence ?? 0) > 0 ? "warn" : "mute",
      icon: FileSearch,
    },
    {
      key: "tracking",
      label: "跟踪中",
      hint: possiblySentCount > 0 ? `其中 ${possiblySentCount} 笔发送结果未知` : "等待终端回报或终态确认",
      tone: possiblySentCount > 0 ? "warn" : (counts.tracking ?? 0) > 0 ? "live" : "mute",
      icon: Send,
      badge: possiblySentCount > 0 ? `${possiblySentCount} 结果未知` : undefined,
    },
    {
      key: "reconciled",
      label: "已核对",
      hint: "已确认终态并完成持仓资金入账",
      tone: "ok",
      icon: CheckCircle2,
    },
    {
      key: "all",
      label: "全部原单",
      hint: refreshedAt ? `读取于 ${beijingTime(refreshedAt)}` : "含跟踪中、需补证据与已核对",
      tone: "mute",
      icon: Layers,
    },
  ];

  return (
    <div className="grid flex-none grid-cols-4 gap-3">
      {tiles.map((t) => {
        const active = filter === t.key;
        const Icon = t.icon;
        const value = counts[t.key];
        return (
          <div
            key={t.key}
            className={cn(
              "group relative flex items-start justify-between rounded-[9px] border bg-card px-4 py-3 transition-colors",
              active
                ? "border-primary/45 bg-primary/[.04] ring-1 ring-primary/20 ring-inset"
                : "border-border hover:border-input hover:bg-overlay/[.015]",
            )}
          >
            <button
              type="button"
              onClick={() => onSelectFilter(t.key)}
              aria-pressed={active}
              className="flex min-w-0 flex-1 flex-col text-left focus-visible:outline-none"
            >
              <div className="flex items-center gap-1.5">
                <Icon
                  aria-hidden
                  className={cn(
                    "size-3.5",
                    t.tone === "warn" && "text-warn-fg",
                    t.tone === "live" && "text-info",
                    t.tone === "ok" && "text-ok-fg",
                    t.tone === "mute" && "text-faint",
                  )}
                />
                <span className="text-2xs font-medium text-muted-foreground">{t.label}</span>
                {t.badge && (
                  <Badge tone="warn" className="ml-1 h-4 px-1 text-[10px]">
                    {t.badge}
                  </Badge>
                )}
              </div>
              <div className="mt-1.5 flex items-baseline gap-2">
                {loading && value === undefined ? (
                  <Skeleton className="h-6 w-10" />
                ) : (
                  <b
                    className={cn(
                      "font-mono text-xl leading-none font-semibold tabular-nums",
                      t.tone === "warn" && (value ?? 0) > 0 && "text-warn-fg",
                      t.tone === "live" && (value ?? 0) > 0 && "text-info",
                      t.tone === "ok" && "text-foreground",
                      t.tone === "mute" && "text-foreground",
                    )}
                  >
                    {value ?? "—"}
                  </b>
                )}
                <span className="truncate text-2xs text-faint">{t.hint}</span>
              </div>
            </button>

            {t.key === "all" && (
              <Tip content="刷新全部核对状态">
                <button
                  type="button"
                  aria-label="刷新全部核对状态"
                  onClick={onRefresh}
                  className="grid size-6 flex-none place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
                >
                  <RefreshCw className="size-3.5" />
                </button>
              </Tip>
            )}
          </div>
        );
      })}
    </div>
  );
}

function OrderDetail({
  order,
  unitMap,
  offList,
  onBackToList,
  onChanged,
}: {
  order: Order;
  unitMap: Map<string, Unit>;
  offList: boolean;
  onBackToList: () => void;
  onChanged: () => void;
}) {
  const id = order.order_id;
  const plan = usePoll((s) => api.plan(order.plan_id, s), [order.plan_id], PLAN_CHANGES);
  const fills = usePoll((s) => api.fills(id, { limit: 200 }, s), [id], ORDER_CHANGES);
  const evidence = usePoll((s) => api.evidence(id, { limit: 200 }, s), [id], ORDER_CHANGES);
  const query = useCommand(api.queryOrder);
  const cancel = useCommand(api.cancelOrder);

  const [cancelOpen, setCancelOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceSession, setEvidenceSession] = useState(0);

  const [label, tone] = RECON[order.reconciliation];
  const p = plan.data;
  const unitName = p ? (unitMap.get(p.position.unit_id)?.config.name ?? shortId(p.position.unit_id, "U-")) : undefined;
  const fillItems = fills.data?.items ?? [];
  const evidenceItems = evidence.data?.items ?? [];
  const cancellable = order.termination === "open" && (order.cancel_state === "none" || order.cancel_state === "rejected");
  const cancelDisabledReason = cancellable ? null : nonCancellableReason(order);

  const changed = () => {
    onChanged();
    fills.refresh();
    evidence.refresh();
  };

  const openEvidence = () => {
    setEvidenceOpen(true);
  };

  const handleQuery = async () => {
    const updated = await query.run(id);
    if (updated) {
      changed();
      const [nextLabel] = RECON[updated.reconciliation];
      toast.success(
        "已按原身份查询最新状态",
        `${shortId(id, "O-")} · ${nextLabel}（${TERMINATION[updated.termination]}，成交 ${shares(updated.filled_shares)} 股）`,
      );
    }
  };

  const handleCancel = async () => {
    const updated = await cancel.run(id);
    if (updated) {
      changed();
      toast.success("撤单请求已提交", `${shortId(id, "O-")} · 撤单状态：${CANCEL[updated.cancel_state]}`);
    }
  };

  const plannedShares = p?.shares ?? 0;
  const fillRatio = plannedShares > 0 ? Math.min(100, Math.round((order.filled_shares / plannedShares) * 100)) : null;
  const remainingShares = plannedShares > 0 ? Math.max(0, plannedShares - order.filled_shares) : null;
  const avgPrice = avgFillPrice(order.filled_amount, order.filled_shares);

  const accentBarClass =
    order.reconciliation === "needs_evidence" || order.send_state === "possibly_sent"
      ? "bg-warn"
      : p?.side === "buy"
        ? "bg-buy"
        : p?.side === "sell"
          ? "bg-sell"
          : order.reconciliation === "reconciled"
            ? "bg-ok"
            : "bg-primary";

  const needsActionPrimary = order.reconciliation === "needs_evidence" || order.send_state === "possibly_sent";

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4">
      {offList && (
        <Banner
          tone="info"
          variant="inline"
          action={
            <Button size="sm" variant="secondary" onClick={onBackToList}>
              切换至全部列表
            </Button>
          }
        >
          正在通过直达链接查看原单 <span className="font-mono font-medium">{shortId(id, "O-")}</span>（当前不在左侧筛选队列中）。
        </Banner>
      )}

      {/* 原单核心摘要卡 */}
      <Card className="flex-none overflow-hidden">
        <div aria-hidden className={cn("h-[3px] w-full", accentBarClass)} />

        <div className="flex flex-wrap items-start justify-between gap-4 px-[18px] pt-4 pb-3.5">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={tone} dot>
                {label}
              </Badge>
              <Tip content={`完整原单编号：${id}（点击复制）`}>
                <button
                  type="button"
                  onClick={() => void copyText("原单编号", id)}
                  className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground transition-colors hover:bg-overlay/5 hover:text-foreground"
                >
                  {shortId(id, "O-")}
                  <Copy className="size-2.5 opacity-60" />
                </button>
              </Tip>
              {unitName && (
                <span className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 text-2xs text-muted-foreground">
                  <Layers className="size-2.5 text-faint" />
                  {unitName}
                </span>
              )}
            </div>

            <h2 className="mt-2 flex flex-wrap items-baseline gap-x-2 gap-y-1 text-lg font-semibold">
              {p ? (
                <>
                  <span className={p.side === "buy" ? "text-buy" : "text-sell"}>{SIDE[p.side]}</span>
                  <span className="font-mono text-[16px] text-foreground">
                    {p.position.security.market}
                    {p.position.security.code}
                  </span>
                  <span className="text-xs font-normal text-muted-foreground">
                    计划 {shares(p.shares)} 股 · 限价 <span className="font-mono text-body">{decimal(p.limit_price)}</span> 元
                  </span>
                </>
              ) : (
                <span>原单 {shortId(id, "O-")}</span>
              )}
            </h2>

            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-faint">
              <Tip content={`完整计划编号：${order.plan_id}`}>
                <a
                  href={`#/pending/plans/${encodeURIComponent(order.plan_id)}`}
                  className="inline-flex items-center gap-0.5 font-mono text-muted-foreground transition-colors hover:text-info"
                >
                  计划 {shortId(order.plan_id, "P-")}
                  <ArrowUpRight className="size-3" />
                </a>
              </Tip>
              <span aria-hidden className="text-border">
                ·
              </span>
              {order.external_order_id ? (
                <Tip content="点击复制券商委托编号">
                  <button
                    type="button"
                    onClick={() => void copyText("券商委托编号", order.external_order_id!)}
                    className="inline-flex items-center gap-1 font-mono text-muted-foreground transition-colors hover:text-foreground"
                  >
                    券商编号 {order.external_order_id}
                    <Copy className="size-2.5 opacity-60" />
                  </button>
                </Tip>
              ) : (
                <span className="font-mono">券商编号 {UNKNOWN}</span>
              )}
            </div>
          </div>

          <div className="flex flex-none flex-wrap items-center gap-2">
            <Button size="sm" variant="secondary" disabled={query.pending} onClick={() => void handleQuery()}>
              <RefreshCw className={cn(query.pending && "animate-spin")} />
              {query.pending ? "查询中…" : query.uncertain ? "按原身份重试查询" : "按原身份查询"}
            </Button>
            <Button size="sm" variant={needsActionPrimary ? "primary" : "secondary"} onClick={openEvidence}>
              <Plus />
              补录证据
            </Button>
            <Button
              size="sm"
              variant="ghost"
              disabled={!cancellable || cancel.pending}
              onClick={() => setCancelOpen(true)}
            >
              <XCircle />
              {cancel.pending ? "请求中…" : cancel.uncertain ? "重试撤单" : "撤单"}
            </Button>
          </div>
        </div>

        {/* 强语义风险/待办横幅 */}
        {order.send_state === "possibly_sent" && (
          <Banner
            tone="warn"
            variant="strip"
            className="border-t border-b-0"
            action={
              <div className="flex items-center gap-1.5">
                <Button size="sm" variant="secondary" disabled={query.pending} onClick={() => void handleQuery()}>
                  按原身份查询
                </Button>
                <Button size="sm" variant="primary" onClick={openEvidence}>
                  补录证据
                </Button>
              </div>
            }
          >
            原单可能已发送、结果未知：系统绝不会重发。请按原身份查询终端，或依据券商凭证补录证据。
          </Banner>
        )}
        {order.send_state !== "possibly_sent" && order.reconciliation === "needs_evidence" && (
          <Banner
            tone="warn"
            variant="strip"
            className="border-t border-b-0"
            action={
              <Button size="sm" variant="primary" onClick={openEvidence}>
                立即补录证据
              </Button>
            }
          >
            当前缺少终态或成交凭证，需补录券商证据后方可完成核对并入账至单元持仓与资金。
          </Banner>
        )}

        {/* 四阶段执行状态管线 */}
        <div className="grid grid-cols-4 border-t border-border-soft bg-inset/35 [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <StageCell step="1" label="发送" value={SEND_STATE[order.send_state]} tone={sendTone(order.send_state)} />
          <StageCell step="2" label="受理" value={ACCEPTANCE[order.acceptance]} tone={acceptanceTone(order.acceptance)} />
          <StageCell
            step="3"
            label="终态"
            value={TERMINATION[order.termination]}
            tone={terminationTone(order.termination, order.send_state)}
          />
          <StageCell step="4" label="撤单" value={CANCEL[order.cancel_state]} tone={cancelTone(order.cancel_state)} />
        </div>

        {/* 成交进度与费用指标 */}
        <div className="grid grid-cols-3 border-t border-border-soft [&>div]:px-[18px] [&>div]:py-3.5 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <div className="min-w-0">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-2xs text-faint">已成交</span>
              {fillRatio !== null && (
                <span className="font-mono text-2xs font-medium text-muted-foreground">{fillRatio}%</span>
              )}
            </div>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {shares(order.filled_shares)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">股</em>
            </b>
            {p && (
              <div className="mt-2">
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-overlay/[.07]">
                  <div
                    className={cn(
                      "h-full rounded-full transition-all",
                      order.filled_shares >= p.shares
                        ? "bg-ok"
                        : p.side === "buy"
                          ? "bg-buy"
                          : "bg-sell",
                    )}
                    style={{ width: `${fillRatio ?? 0}%` }}
                  />
                </div>
                <p className="mt-1 font-mono text-[11px] text-faint">
                  计划 {shares(p.shares)} 股
                  {remainingShares !== null && remainingShares > 0 && ` · 未成 ${shares(remainingShares)} 股`}
                </p>
              </div>
            )}
          </div>

          <div className="min-w-0">
            <span className="block text-2xs text-faint">成交金额</span>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {yuan(order.filled_amount)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 font-mono text-[11px] text-faint">
              {avgPrice ? `成交均价 ${avgPrice} 元` : p ? `委托限价 ${decimal(p.limit_price)} 元` : "暂无成交均价"}
            </p>
          </div>

          <div className="min-w-0">
            <span className="block text-2xs text-faint">计算费用</span>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {yuan(order.calculated_fee)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 font-mono text-[11px] text-faint">
              {p ? `计划预估 ${yuan(p.estimated_fee)} 元` : "按当前 A 股费用规则核算"}
            </p>
          </div>
        </div>

        {/* 按钮禁用原因与内联命令错误（遵循 DESIGN.md：不可点原因直接写在卡片内） */}
        {(cancelDisabledReason || query.error || cancel.error) && (
          <div className="flex flex-col gap-2 border-t border-border-soft bg-inset/25 px-[18px] py-2.5">
            {cancelDisabledReason && (
              <p className="flex items-center gap-1.5 text-2xs text-faint">
                <ShieldAlert aria-hidden className="size-3 flex-none" />
                <span>撤单不可用：{cancelDisabledReason}</span>
              </p>
            )}
            <ErrorBanner error={query.error} />
            <ErrorBanner error={cancel.error} />
          </div>
        )}
      </Card>

      {/* 下半部：已入账成交 + 券商证据双栏明细卡（自适应填满剩余视口高度且各自独立滚动） */}
      <div className="grid min-h-[320px] flex-1 grid-cols-2 gap-4">
        <BookedFillsCard fills={fills} items={fillItems} />
        <EvidenceCard
          evidence={evidence}
          items={evidenceItems}
          needsEvidence={order.reconciliation === "needs_evidence"}
          onAdd={openEvidence}
        />
      </div>

      {/* 非阻塞撤单二次确认弹窗 */}
      <ConfirmDialog
        open={cancelOpen}
        onOpenChange={setCancelOpen}
        tone="warn"
        title="确认请求撤单"
        description="将向交易终端发出撤单请求，仅撤销该原单尚未成交的余量；已经成交的部分不受影响。"
        confirmLabel="确认撤单"
        cancelLabel="暂不撤单"
        pending={cancel.pending}
        details={
          <dl className="grid grid-cols-[72px_minmax(0,1fr)] gap-y-1.5">
            <dt className="text-faint">原单编号</dt>
            <dd className="truncate font-mono">{id}</dd>
            {p && (
              <>
                <dt className="text-faint">委托标的</dt>
                <dd className="font-mono">
                  <span className={cn("mr-1.5 font-sans font-medium", p.side === "buy" ? "text-buy" : "text-sell")}>
                    {SIDE[p.side]}
                  </span>
                  {p.position.security.market}
                  {p.position.security.code} · 限价 {decimal(p.limit_price)} 元
                </dd>
              </>
            )}
            <dt className="text-faint">券商编号</dt>
            <dd className="font-mono">{order.external_order_id ?? UNKNOWN}</dd>
            <dt className="text-faint">成交进度</dt>
            <dd className="font-mono">
              已成 {shares(order.filled_shares)} 股
              {p ? ` / 计划 ${shares(p.shares)} 股` : ""}
            </dd>
          </dl>
        }
        onConfirm={handleCancel}
      />

      {/* 右侧宽屏抽屉：补录券商证据（单次补录意图独立生成 evidence_id，重试沿用） */}
      <EvidenceSheet
        key={`${order.order_id}-${evidenceSession}`}
        open={evidenceOpen}
        onOpenChange={setEvidenceOpen}
        order={order}
        plan={p}
        onDone={() => {
          setEvidenceOpen(false);
          setEvidenceSession((n) => n + 1);
          changed();
        }}
      />
    </div>
  );
}

function StageCell({ step, label, value, tone }: { step: string; label: string; value: string; tone: Tone }) {
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-1.5 text-2xs text-faint">
        <span className="font-mono text-[10px] opacity-70">{step}</span>
        <span>{label}</span>
      </div>
      <div className="mt-1 flex items-center gap-1.5">
        <i aria-hidden className={cn("size-1.5 flex-none rounded-full", TONE_DOT[tone])} />
        <b
          className={cn(
            "truncate text-xs font-semibold",
            tone === "warn" && "text-warn-fg",
            tone === "fail" && "text-fail-fg",
            tone === "ok" && "text-ok-fg",
            tone === "live" && "text-info",
            tone === "mute" && "text-body",
          )}
        >
          {value}
        </b>
      </div>
    </div>
  );
}

function BookedFillsCard({
  fills,
  items,
}: {
  fills: Poll<{ items: BookedFill[]; total: number; refreshed_at: string }>;
  items: BookedFill[];
}) {
  const totalShares = useMemo(() => items.reduce((n, f) => n + f.shares, 0), [items]);
  const totalAmount = useMemo(() => sumDecimal(items.map((f) => f.amount)), [items]);

  return (
    <Card className="flex min-h-0 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            已入账成交
            <Count n={fills.data?.total ?? 0} />
          </>
        }
        hint="核对后计入单元持仓与资金"
        aside={
          items.length > 0 && (
            <span className="font-mono text-2xs text-muted-foreground">
              {shares(totalShares)} 股 · {yuan(totalAmount)} 元
            </span>
          )
        }
      />

      {fills.loading && !fills.data ? (
        <div className="flex flex-col gap-2 p-4">
          <Skeleton className="h-7 w-full" />
          <Skeleton className="h-7 w-full" />
          <Skeleton className="h-7 w-5/6" />
        </div>
      ) : fills.error && items.length === 0 ? (
        <EmptyState
          compact
          tone="warn"
          title="入账成交读取失败"
          description={fills.error.problem.message}
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={() => fills.refresh()}>
              <RefreshCw />
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <table className="w-full text-xs">
            <thead className="sticky top-0 z-10 bg-card shadow-[inset_0_-1px_0_var(--border)]">
              <tr className="text-2xs text-faint [&>th]:h-8 [&>th]:bg-overlay/[.02] [&>th]:px-4 [&>th]:text-right [&>th]:font-medium [&>th:first-child]:text-left">
                <th>成交编号</th>
                <th>交易日</th>
                <th>股数</th>
                <th>成交金额（元）</th>
              </tr>
            </thead>
            <tbody>
              {items.map((f) => (
                <tr
                  key={f.fill_id}
                  className="border-b border-border-soft transition-colors last:border-b-0 hover:bg-overlay/[.02] [&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left"
                >
                  <td>
                    <Tip content={`本地编号：${f.fill_id}（点击复制）`}>
                      <button
                        type="button"
                        onClick={() => void copyText("成交编号", f.broker_fill_id ?? f.fill_id)}
                        className="inline-flex items-center gap-1 font-mono text-body transition-colors hover:text-foreground"
                      >
                        {f.broker_fill_id ?? shortId(f.fill_id, "F-")}
                        <Copy className="size-2.5 text-faint opacity-60" />
                      </button>
                    </Tip>
                  </td>
                  <td className="font-mono text-muted-foreground">{f.trading_date}</td>
                  <td className="font-mono tabular-nums">{shares(f.shares)}</td>
                  <td className="font-mono font-medium tabular-nums">{yuan(f.amount)}</td>
                </tr>
              ))}
            </tbody>
            {items.length > 1 && (
              <tfoot className="sticky bottom-0 bg-card shadow-[inset_0_1px_0_var(--border)]">
                <tr className="bg-overlay/[.02] text-2xs font-semibold [&>td]:h-8 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left">
                  <td colSpan={2} className="text-muted-foreground">
                    合计（{items.length} 笔）
                  </td>
                  <td className="font-mono tabular-nums">{shares(totalShares)}</td>
                  <td className="font-mono tabular-nums">{yuan(totalAmount)}</td>
                </tr>
              </tfoot>
            )}
          </table>
        </div>
      ) : (
        <EmptyState
          compact
          icon={Receipt}
          title="尚无入账成交"
          description="补录券商证据并核对后，成交会出现在这里"
          className="min-h-0 flex-1"
        />
      )}
    </Card>
  );
}

function EvidenceCard({
  evidence,
  items,
  needsEvidence,
  onAdd,
}: {
  evidence: Poll<{ items: Evidence[]; total: number; refreshed_at: string }>;
  items: Evidence[];
  needsEvidence: boolean;
  onAdd: () => void;
}) {
  return (
    <Card className="flex min-h-0 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            券商证据
            <Count n={evidence.data?.total ?? 0} />
          </>
        }
        hint="券商回报、交割单与终端截图等观察记录"
        aside={
          <Button size="sm" variant={needsEvidence ? "primary" : "secondary"} onClick={onAdd}>
            <Plus />
            补录证据
          </Button>
        }
      />

      {evidence.loading && !evidence.data ? (
        <div className="flex flex-col gap-3 p-4">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : evidence.error && items.length === 0 ? (
        <EmptyState
          compact
          tone="warn"
          title="证据列表读取失败"
          description={evidence.error.problem.message}
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant="secondary" onClick={() => evidence.refresh()}>
              <RefreshCw />
              重试
            </Button>
          }
        />
      ) : items.length > 0 ? (
        <ul className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
          {items.map((e) => (
            <EvidenceLine key={e.evidence_id} e={e} />
          ))}
        </ul>
      ) : (
        <EmptyState
          compact
          icon={FileSearch}
          title="尚无券商证据"
          description="点击「补录证据」记录券商成交回报、交割单或终端委托截图"
          className="min-h-0 flex-1"
          action={
            <Button size="sm" variant={needsEvidence ? "primary" : "secondary"} onClick={onAdd}>
              <Plus />
              补录证据
            </Button>
          }
        />
      )}
    </Card>
  );
}

function EvidenceLine({ e }: { e: Evidence }) {
  const meta = FACT_META[e.fact];
  return (
    <li className="px-4 py-3 transition-colors hover:bg-overlay/[.015]">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Badge tone={meta.tone}>{meta.label}</Badge>
        <span className="font-mono text-2xs text-muted-foreground">{e.trading_date}</span>
        <Tip content={`完整证据编号：${e.evidence_id}（点击复制）`}>
          <button
            type="button"
            onClick={() => void copyText("证据编号", e.evidence_id)}
            className="inline-flex items-center gap-0.5 font-mono text-[10px] text-faint hover:text-foreground"
          >
            {shortId(e.evidence_id, "E-")}
            <Copy className="size-2.5 opacity-60" />
          </button>
        </Tip>
        <span className="ml-auto font-mono text-2xs text-faint">观察于 {beijingDateTime(e.observed_at)}</span>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-body">
        <span className="font-mono">
          累计 <b className="font-semibold">{e.cumulative_shares ?? UNKNOWN}</b> 股
        </span>
        <span className="font-mono text-muted-foreground">
          {e.cumulative_amount ? `${yuan(e.cumulative_amount)} 元` : "金额未知"}
        </span>
        {e.cancelled_shares !== null && e.cancelled_shares > 0 && (
          <span className="font-mono text-warn-fg">已撤 {shares(e.cancelled_shares)} 股</span>
        )}
        {e.external_order_id && <span className="font-mono text-faint">券商号 {e.external_order_id}</span>}
        <span className="font-mono text-faint">明细 {e.fills.length} 笔</span>
      </div>

      <p className="mt-1.5 flex items-start gap-1.5 text-2xs leading-relaxed text-muted-foreground">
        <FileText aria-hidden className="mt-0.5 size-3 flex-none text-faint" />
        <span className="min-w-0 break-words">{e.source_reference}</span>
      </p>

      {e.fills.length > 0 && (
        <div className="mt-2 rounded-md border border-border-soft bg-inset/60 px-2.5 py-1.5">
          <div className="flex flex-col gap-1">
            {e.fills.map((f) => (
              <div key={f.fill_id} className="flex items-center justify-between gap-2 font-mono text-[11px]">
                <span className="truncate text-muted-foreground">{f.fill_id}</span>
                <span className="flex-none text-body">
                  {shares(f.shares)} 股 · {yuan(f.amount)} 元
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </li>
  );
}

type FillDraft = { fill_id: string; shares: string; amount: string };
const DEC = /^\d+(\.\d+)?$/;
const INT = /^\d+$/;

function today(): string {
  return new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
}

function EvidenceSheet({
  open,
  onOpenChange,
  order,
  plan,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  order: Order;
  plan?: Plan;
  onDone: () => void;
}) {
  // 一次补录意图一个证据身份：失败重试沿用，成功后由父组件递增 session 重建。
  const [evidenceId] = useState(newCommandKey);
  const [fact, setFact] = useState<EvidenceInput["fact"]>("filled");
  const [external, setExternal] = useState(order.external_order_id ?? "");
  const [date, setDate] = useState(today);
  const [source, setSource] = useState("");
  const [cumShares, setCumShares] = useState("");
  const [cumAmount, setCumAmount] = useState("");
  const [cancelled, setCancelled] = useState("");
  const [fills, setFills] = useState<FillDraft[]>([]);
  const save = useCommand(api.addEvidence);

  const optInt = (v: string) => v.trim() === "" || INT.test(v.trim());
  const fillsValid = fills.every(
    (f) => f.fill_id.trim() !== "" && INT.test(f.shares) && Number(f.shares) > 0 && DEC.test(f.amount.trim()),
  );
  const needExternal = fills.length > 0;
  const dateValid = /^\d{4}-\d{2}-\d{2}$/.test(date);
  const cumValid = optInt(cumShares) && optInt(cancelled) && (cumAmount.trim() === "" || DEC.test(cumAmount.trim()));

  const valid =
    source.trim() !== "" && dateValid && cumValid && fillsValid && (!needExternal || external.trim() !== "");

  const validationHint =
    !source.trim()
      ? "请填写凭证来源（如交割单行号或终端截图说明）"
      : !dateValid
        ? "请选择有效的交易日"
        : needExternal && !external.trim()
          ? "填写逐笔成交时需要券商委托编号"
          : !cumValid
            ? "累计成交股数、已撤股数须为整数，累计金额须为有效数字"
            : !fillsValid
              ? "请完善每笔成交的编号原文、正整数股数与有效金额"
              : null;

  const setFill = (i: number, patch: Partial<FillDraft>) =>
    setFills(fills.map((f, j) => (j === i ? { ...f, ...patch } : f)));
  const intOrNull = (v: string) => (v.trim() === "" ? null : Number(v.trim()));

  const fillsSummary = useMemo(() => {
    if (!fills.length || !fillsValid) return null;
    const totalShares = fills.reduce((n, f) => n + Number(f.shares), 0);
    const totalAmount = sumDecimal(fills.map((f) => f.amount));
    return { totalShares, totalAmount };
  }, [fills, fillsValid]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || save.pending) return;
    const ext = external.trim() || null;
    const body: EvidenceInput = {
      evidence_id: evidenceId,
      order_id: order.order_id,
      external_order_id: ext,
      observed_at: new Date().toISOString(),
      trading_date: date,
      source_reference: source.trim(),
      fact,
      cumulative_shares: intOrNull(cumShares),
      cancelled_shares: intOrNull(cancelled),
      cumulative_amount: cumAmount.trim() || null,
      fills: fills.map((f) => ({
        fill_id: f.fill_id.trim(),
        order_id: order.order_id,
        external_order_id: ext ?? "",
        trading_date: date,
        shares: Number(f.shares),
        amount: f.amount.trim(),
      })),
    };
    const updated = await save.run(order.order_id, body);
    if (updated) {
      toast.success(
        "券商证据已记录",
        `${shortId(order.order_id, "O-")} · ${FACT_META[fact].label}（核对状态：${RECON[updated.reconciliation][0]}）`,
      );
      onDone();
    }
  };

  return (
    <Sheet open={open} onOpenChange={(next) => !save.pending && onOpenChange(next)}>
      <SheetContent className="w-[min(680px,90vw)]">
        <SheetHeader>
          <div className="flex items-center gap-2">
            <SheetTitle>补录券商证据</SheetTitle>
            <Tip content={`本次补录幂等身份：${evidenceId}（失败重试沿用同一身份，点击复制）`}>
              <button
                type="button"
                onClick={() => void copyText("证据身份", evidenceId)}
                className="inline-flex items-center gap-1 rounded bg-inset px-1.5 py-0.5 font-mono text-[10px] text-faint hover:text-foreground"
              >
                {shortId(evidenceId, "E-")}
                <Copy className="size-2.5 opacity-60" />
              </button>
            </Tip>
          </div>
          <SheetDescription>按券商凭证原文填写；成交编号须保留前导零，未确认项留空即可</SheetDescription>
        </SheetHeader>

        <form onSubmit={(e) => void handleSubmit(e)} className="flex min-h-0 flex-1 flex-col">
          <SheetBody className="flex flex-col gap-4 bg-background/40 p-5">
            {/* 当前原单上下文条 */}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card px-4 py-3 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono font-semibold text-foreground">{shortId(order.order_id, "O-")}</span>
                {plan && (
                  <>
                    <span className={plan.side === "buy" ? "font-semibold text-buy" : "font-semibold text-sell"}>
                      {SIDE[plan.side]}
                    </span>
                    <span className="font-mono text-body">
                      {plan.position.security.market}
                      {plan.position.security.code}
                    </span>
                    <span className="text-2xs text-muted-foreground">
                      计划 {shares(plan.shares)} 股 · 限价 {decimal(plan.limit_price)}
                    </span>
                  </>
                )}
              </div>
              <span className="font-mono text-2xs text-faint">
                当前已入账 {shares(order.filled_shares)} 股 · 券商号 {order.external_order_id ?? UNKNOWN}
              </span>
            </div>

            {/* 区块 1：券商凭证事实 */}
            <div className="rounded-lg border bg-card p-4">
              <div className="mb-2.5">
                <h3 className="text-xs font-semibold text-foreground">1. 凭证事实</h3>
                <p className="text-2xs text-faint">选择本次券商回报、交割单或终端截图所证明的委托状态</p>
              </div>
              <div className="grid grid-cols-3 gap-2" role="group" aria-label="凭证事实">
                {FACT_ORDER.map((k) => {
                  const meta = FACT_META[k];
                  const active = fact === k;
                  return (
                    <button
                      key={k}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setFact(k)}
                      className={cn(
                        "flex flex-col rounded-md border px-3 py-2 text-left transition-colors",
                        active
                          ? "border-primary bg-primary/8 ring-1 ring-primary/20 ring-inset"
                          : "border-border-soft bg-inset/40 hover:border-input hover:bg-overlay/[.02]",
                      )}
                    >
                      <div className="flex items-center gap-1.5">
                        <i aria-hidden className={cn("size-1.5 rounded-full", TONE_DOT[meta.tone])} />
                        <span className={cn("text-xs font-medium", active ? "text-foreground" : "text-body")}>
                          {meta.label}
                        </span>
                        {active && <Check aria-hidden className="ml-auto size-3.5 text-info" />}
                      </div>
                      <span className="mt-0.5 text-[11px] leading-snug text-faint">{meta.desc}</span>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* 区块 2：凭证基础信息 */}
            <div className="rounded-lg border bg-card p-4">
              <div className="mb-3">
                <h3 className="text-xs font-semibold text-foreground">2. 凭证信息与来源</h3>
                <p className="text-2xs text-faint">来源用于审计追溯；若录入逐笔成交明细，必须提供券商委托编号</p>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <Field label={needExternal ? "券商委托编号（必填）" : "券商委托编号"}>
                  <Input
                    aria-label="券商委托编号"
                    className="font-mono"
                    value={external}
                    onChange={(e) => setExternal(e.target.value)}
                    placeholder="未知留空，保留前导零"
                  />
                </Field>
                <Field label="交易日">
                  <Input aria-label="交易日" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
                </Field>
              </div>
              <div className="mt-3">
                <Field label="凭证来源（必填）">
                  <Input
                    aria-label="凭证来源"
                    value={source}
                    onChange={(e) => setSource(e.target.value)}
                    placeholder="如 交割单 2026-11-24 第 3 行 / 终端委托截图"
                  />
                </Field>
                <div className="mt-2 flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-faint">快捷前缀：</span>
                  {SOURCE_PRESETS.map((preset) => (
                    <button
                      key={preset}
                      type="button"
                      onClick={() => setSource((prev) => (prev.trim() ? prev : `${preset} ${date} `))}
                      className="rounded border border-border-soft bg-inset px-2 py-0.5 text-[11px] text-muted-foreground transition-colors hover:border-input hover:text-foreground"
                    >
                      + {preset}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* 区块 3：累计数量与金额 */}
            <div className="rounded-lg border bg-card p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-semibold text-foreground">3. 累计数量与金额</h3>
                  <p className="text-2xs text-faint">按券商累计口径填写，未知项保持空白</p>
                </div>
                <div className="flex items-center gap-1.5">
                  {plan && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setCumShares(String(plan.shares))}
                    >
                      <Sparkles />
                      填入计划 {shares(plan.shares)} 股
                    </Button>
                  )}
                  {fillsSummary && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setCumShares(String(fillsSummary.totalShares));
                        setCumAmount(fillsSummary.totalAmount);
                      }}
                    >
                      按逐笔汇总填入
                    </Button>
                  )}
                </div>
              </div>
              <div className="grid grid-cols-3 gap-3">
                <Field label="累计成交（股）">
                  <Input
                    aria-label="累计成交（股）"
                    inputMode="numeric"
                    className="font-mono"
                    value={cumShares}
                    onChange={(e) => setCumShares(e.target.value)}
                    placeholder="未知留空"
                  />
                </Field>
                <Field label="累计成交金额（元）">
                  <Input
                    aria-label="累计成交金额（元）"
                    inputMode="decimal"
                    className="font-mono"
                    value={cumAmount}
                    onChange={(e) => setCumAmount(e.target.value)}
                    placeholder="未知留空"
                  />
                </Field>
                <Field label="已撤（股）">
                  <Input
                    aria-label="已撤（股）"
                    inputMode="numeric"
                    className="font-mono"
                    value={cancelled}
                    onChange={(e) => setCancelled(e.target.value)}
                    placeholder="未知留空"
                  />
                </Field>
              </div>
            </div>

            {/* 区块 4：逐笔成交明细 */}
            <div className="rounded-lg border bg-card p-4">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-semibold text-foreground">4. 逐笔成交明细（可选）</h3>
                  <p className="text-2xs text-faint">核对通过后将按明细入账；成交编号务必保留券商原文前导零</p>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => setFills([...fills, { fill_id: "", shares: "", amount: "" }])}
                >
                  <Plus />
                  添加成交
                </Button>
              </div>

              {fills.length > 0 ? (
                <div className="mt-3 flex flex-col gap-2">
                  <div className="grid grid-cols-[1fr_110px_140px_28px] gap-2 px-1 text-[11px] text-faint">
                    <span>成交编号（原文）</span>
                    <span>股数</span>
                    <span>成交金额（元）</span>
                    <span />
                  </div>
                  {fills.map((f, i) => (
                    <div key={i} className="grid grid-cols-[1fr_110px_140px_28px] items-center gap-2">
                      <Input
                        aria-label="成交编号"
                        placeholder="如 000412"
                        className="font-mono"
                        value={f.fill_id}
                        onChange={(e) => setFill(i, { fill_id: e.target.value })}
                      />
                      <Input
                        aria-label="股数"
                        placeholder="股数"
                        inputMode="numeric"
                        className="font-mono"
                        value={f.shares}
                        onChange={(e) => setFill(i, { shares: e.target.value.trim() })}
                      />
                      <Input
                        aria-label="金额"
                        placeholder="金额（元）"
                        inputMode="decimal"
                        className="font-mono"
                        value={f.amount}
                        onChange={(e) => setFill(i, { amount: e.target.value })}
                      />
                      <button
                        type="button"
                        aria-label="移除成交"
                        className="grid size-7 place-items-center rounded-md text-faint transition-colors hover:bg-overlay/5 hover:text-fail-fg"
                        onClick={() => setFills(fills.filter((_, j) => j !== i))}
                      >
                        <X className="size-3.5" />
                      </button>
                    </div>
                  ))}
                  {fillsSummary && (
                    <div className="mt-1 flex items-center justify-between rounded-md border border-border-soft bg-inset/60 px-3 py-1.5 text-2xs">
                      <span className="text-muted-foreground">已录入 {fills.length} 笔成交明细</span>
                      <span className="font-mono font-medium text-foreground">
                        合计 {shares(fillsSummary.totalShares)} 股 · {yuan(fillsSummary.totalAmount)} 元
                      </span>
                    </div>
                  )}
                </div>
              ) : (
                <p className="mt-3 rounded-md border border-dashed border-border-soft bg-inset/35 px-3 py-3 text-center text-2xs text-faint">
                  暂未添加逐笔成交明细；若仅补录受理、拒绝或撤单状态，可直接提交。
                </p>
              )}
            </div>

            <ErrorBanner error={save.error} />
          </SheetBody>

          {/* 吸底操作栏 */}
          <div className="flex flex-none items-center justify-between gap-3 border-t bg-card px-5 py-3.5">
            <div className="min-w-0 flex-1 text-2xs">
              {validationHint ? (
                <span className="text-warn-fg">{validationHint}</span>
              ) : save.uncertain ? (
                <span className="text-warn-fg">上次提交结果未知，再次提交将沿用同一证据身份</span>
              ) : (
                <span className="text-faint">提交后将立即触发原单核对与状态刷新</span>
              )}
            </div>
            <div className="flex flex-none items-center gap-2">
              <Button variant="ghost" disabled={save.pending} onClick={() => onOpenChange(false)}>
                取消
              </Button>
              <Button type="submit" variant="primary" disabled={!valid || save.pending}>
                {save.pending ? "提交中…" : save.uncertain ? "按原身份重试" : "提交证据"}
              </Button>
            </div>
          </div>
        </form>
      </SheetContent>
    </Sheet>
  );
}

function Field({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <label className={cn("flex min-w-0 flex-col gap-1", className)}>
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </label>
  );
}

/** 卡片头里的条目数，与交易单元、待处理队列的计数样式一致。 */
function Count({ n }: { n: number }) {
  return (
    <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 font-mono text-2xs font-medium text-muted-foreground">
      {n}
    </span>
  );
}

function OrderListSkeleton() {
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

function OrderDetailSkeleton() {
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
      <div className="grid min-h-[280px] flex-1 grid-cols-2 gap-4">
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
