import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Archive,
  ArrowDownToLine,
  ArrowUpFromLine,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Edit3,
  Gauge,
  History,
  MoreHorizontal,
  PackageOpen,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { Fragment, useMemo, useState } from "react";

import {
  ACCOUNT_TOPICS,
  RESOURCE_TOPICS,
  queryKeys,
  todayAdviceQueryOptions,
} from "@/shared/api/queries";
import {
  api,
  type FeeRule,
  type ReservationSortKey,
  type ReservationStatus,
  type Security,
  type Unit,
  type UnitConfig,
  type UnitConfigInput,
  type UnitPositionSortKey,
} from "@/shared/api/resources";
import { EnvironmentPill } from "@/shared/components/environment-pill";
import { SecurityLabel, securityText } from "@/shared/components/security-label";
import { CountBadge } from "@/shared/ui/count-badge";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { CopyableId } from "@/shared/ui/copy-button";
import { Progress } from "@/shared/ui/progress";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/dropdown-menu";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { RadioGroup, RadioGroupIndicator, RadioGroupItem } from "@/shared/ui/radio-group";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { Skeleton } from "@/shared/ui/skeleton";
import {
  DataTable,
  DataTableBody,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
  SortableHead,
  nextSortState,
  type SortOrder,
} from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { Toggle } from "@/shared/ui/toggle-group";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { useVisibleOnce } from "@/shared/hooks/use-visible-once";
import {
  CENT_DEC,
  DEC,
  DEFAULT_SIMULATION_FEE,
  compareDecimal,
  isNonZeroDecimal,
  isPositiveDecimal,
  multiplyDecimalByInt,
  signedYuan,
  subtractDecimal,
  sumDecimal,
} from "@/shared/lib/decimal";
import { beijingDateTime, decimal, roundDecimal, shares, yuan } from "@/shared/lib/format";
import type { Tone } from "@/shared/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import { SimulationPanel } from "./simulation-panel";
import {
  FEE_FIELDS,
  parseFeeRule,
  Field,
  TableSkeleton,
  formatPositionLimitPct,
  formatSinglePositionPct,
  resolveUnitPositionLimit,
  type BasicQuery,
  type Unassigned,
} from "./shared";

const DAILY_LIMIT_PRESETS: readonly { label: string; ratio: string; pct: number }[] = [
  { label: "0% 仅卖", ratio: "0", pct: 0 },
  { label: "30%", ratio: "0.3", pct: 30 },
  { label: "50%", ratio: "0.5", pct: 50 },
  { label: "80%", ratio: "0.8", pct: 80 },
  { label: "100%", ratio: "1", pct: 100 },
];

const RESERVATION: Record<ReservationStatus, [string, Tone]> = {
  active: ["占用中", "live"],
  released: ["已释放", "mute"],
  consumed: ["已消耗", "ok"],
};

export function UnitConfigDialog({
  copyFrom,
  open,
  onOpenChange,
  initial,
  title,
  description,
  submitLabel,
  action,
  onDone,
}: {
  copyFrom?: Unit;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initial?: UnitConfig;
  title: string;
  description: string;
  submitLabel: string;
  action?: (config: UnitConfigInput) => Promise<Unit>;
  onDone: (unit: Unit) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-lg overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {open && (
          <ConfigForm
            copyFrom={copyFrom}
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
  copyFrom,
  initial,
  submitLabel,
  action,
  onDone,
  onCancel,
}: {
  copyFrom?: Unit;
  initial?: UnitConfig;
  submitLabel: string;
  action?: (config: UnitConfigInput) => Promise<Unit>;
  onDone: (unit: Unit) => void;
  onCancel?: () => void;
}) {
  const base = initial ?? copyFrom?.config;
  const initialPctText =
    base?.max_single_position_pct != null && Number.isFinite(Number(base.max_single_position_pct))
      ? String(Number((Number(base.max_single_position_pct) * 100).toFixed(2)))
      : "";
  const initialBaseLimitText =
    base?.base_position_limit_pct != null && Number.isFinite(Number(base.base_position_limit_pct))
      ? String(Number((Number(base.base_position_limit_pct) * 100).toFixed(2)))
      : "100";
  const [name, setName] = useState(copyFrom ? copyFrom.config.name + " 副本" : initial?.name ?? "");
  const [max, setMax] = useState(String(base?.max_holdings ?? 5));
  const [maxPctText, setMaxPctText] = useState(initialPctText);
  const [baseLimitText, setBaseLimitText] = useState(initialBaseLimitText);
  const [environment, setEnvironment] = useState<Unit["environment"] | "">("");
  const [cash, setCash] = useState("1000000");
  const [feeDraft, setFeeDraft] = useState<FeeRule>(DEFAULT_SIMULATION_FEE);
  const showCreateSimFee = !initial && !copyFrom && environment === "simulated";
  const feeRule = showCreateSimFee ? parseFeeRule(feeDraft) : undefined;
  const feeValid = !showCreateSimFee || !!feeRule;
  const save = useAction(async (config: UnitConfigInput) => {
    if (action) return action(config);
    if (!environment) return;
    const target = { name: config.name, environment, ...(environment === "simulated" && { initial_cash: cash }) };
    if (copyFrom) return api.copyUnit(copyFrom.unit_id, target);
    return api.createUnit({ ...config, ...target, ...(feeRule ? { fee_rule: feeRule } : {}) });
  });
  const ready =
    !!initial || environment === "live" || (environment === "simulated" && CENT_DEC.test(cash) && feeValid);
  const maxN = Number(max);
  const trimmedPct = maxPctText.trim();
  const parsedPct = trimmedPct === "" ? null : Number(trimmedPct);
  const pctValid = parsedPct === null || (Number.isFinite(parsedPct) && parsedPct > 0 && parsedPct <= 100);
  const normalizedPct = parsedPct === null ? null : String(Number((parsedPct / 100).toFixed(4)));
  const trimmedBaseLimit = baseLimitText.trim();
  const parsedBaseLimit = trimmedBaseLimit === "" ? NaN : Number(trimmedBaseLimit);
  const baseLimitValid =
    Number.isFinite(parsedBaseLimit) && parsedBaseLimit >= 0 && parsedBaseLimit <= 100;
  const normalizedBaseLimit = baseLimitValid ? String(Number((parsedBaseLimit / 100).toFixed(4))) : "1";
  const valid =
    name.trim() !== "" && Number.isInteger(maxN) && maxN >= 1 && pctValid && baseLimitValid && feeValid;
  const initialNormalizedPct =
    initial?.max_single_position_pct != null ? String(Number(initial.max_single_position_pct)) : null;
  const initialNormalizedBaseLimit =
    initial?.base_position_limit_pct != null ? String(Number(initial.base_position_limit_pct)) : "1";
  const dirty =
    !initial ||
    name.trim() !== initial.name ||
    maxN !== initial.max_holdings ||
    normalizedPct !== initialNormalizedPct ||
    normalizedBaseLimit !== initialNormalizedBaseLimit;

  return (
    <form
      className="flex flex-col gap-3.5"
      onSubmit={async (e) => {
        e.preventDefault();
        const unit = await save.run({
          name: name.trim(),
          max_holdings: maxN,
          max_single_position_pct: normalizedPct,
          base_position_limit_pct: normalizedBaseLimit,
        });
        if (unit) onDone(unit);
      }}
    >
      {!initial && (
        <RadioGroup aria-label="交易类型" value={environment} onValueChange={setEnvironment} className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {(["live", "simulated"] as const).map((kind) => (
            <RadioGroupItem key={kind} value={kind} className="flex items-center justify-between rounded-lg border p-3 text-xs data-checked:border-info data-checked:bg-muted">
              {kind === "live" ? "实盘" : "虚拟（模拟交易）"}
              <RadioGroupIndicator><Check className="size-4" /></RadioGroupIndicator>
            </RadioGroupItem>
          ))}
        </RadioGroup>
      )}
      {environment === "simulated" && (
        <Field label="初始资金（元）">
          <Input inputMode="decimal" value={cash} onChange={(e) => setCash(e.target.value)} />
        </Field>
      )}
      {showCreateSimFee && (
        <div className="flex flex-col gap-2.5 rounded-lg border border-border-soft bg-inset/40 p-3">
          <div className="flex flex-col gap-0.5">
            <span className="text-xs font-medium text-foreground">虚拟单元初始费用规则</span>
            <p className="text-2xs text-faint">
              场内 ETF 固定免收印花税与过户费，按原单累计成交金额适用 ETF 佣金费率与 ETF 最低佣金。
            </p>
          </div>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            {FEE_FIELDS.map(({ key, compactLabel, example }) => {
              const fieldOk = DEC.test(feeDraft[key].trim());
              return (
                <Field key={key} label={compactLabel}>
                  <Input
                    inputMode="decimal"
                    value={feeDraft[key]}
                    placeholder={example}
                    aria-invalid={!fieldOk || undefined}
                    className="font-mono"
                    onChange={(e) => setFeeDraft({ ...feeDraft, [key]: e.target.value })}
                  />
                </Field>
              );
            })}
          </div>
        </div>
      )}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_112px]">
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
            disabled={!!copyFrom}
            value={max}
            onChange={(e) => setMax(e.target.value)}
            className="font-mono"
            placeholder="5"
          />
        </Field>
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="单股最大仓位上限（%，选填）">
          <Input
            aria-label="单股最大仓位上限"
            inputMode="decimal"
            disabled={!!copyFrom}
            value={maxPctText}
            onChange={(e) => setMaxPctText(e.target.value)}
            placeholder="留空不限，如 30"
            className="font-mono"
          />
          <p className="text-2xs text-faint">仅约束主动增持；资金分配在交易节点设置。</p>
        </Field>
        <Field label="基准总仓位上限（%，0–100）">
          <Input
            aria-label="基准总仓位上限"
            inputMode="decimal"
            disabled={!!copyFrom}
            value={baseLimitText}
            onChange={(e) => setBaseLimitText(e.target.value)}
            placeholder="默认 100"
            className="font-mono"
          />
          <p className="text-2xs text-faint">持久基准上限；0% 表示仅允许卖出，禁止买入或增持。</p>
        </Field>
      </div>

      {!valid && (name !== "" || max !== "" || trimmedPct !== "" || trimmedBaseLimit !== "") && (
        <p className="text-2xs text-body">
          单元名称不能为空，持股名额上限需为大于等于 1 的整数，单股最大仓位需留空或填 0 到 100 之间的数值，基准总仓位上限需填 0 到 100 之间的数值。
        </p>
      )}

      <ErrorBanner error={save.error} />

      <DialogFooter>
        {onCancel && (
          <Button variant="ghost" onClick={onCancel} disabled={save.pending}>
            取消
          </Button>
        )}
        <Button type="submit" variant="primary" disabled={!ready || !valid || !dirty} pending={save.pending} pendingText="保存中…">
          {submitLabel}
        </Button>
      </DialogFooter>
    </form>
  );
}

export function UnitDetail({
  onCopy,
  unit,
  unassigned,
  onChanged,
  onOpenAllocate,
}: {
  onCopy?: () => void;
  unit: Unit;
  unassigned: BasicQuery<Unassigned | null>;
  onChanged: () => void;
  onOpenAllocate: () => void;
}) {
  const id = unit.unit_id;
  const queryClient = useQueryClient();
  const positionsView = useVisibleOnce<HTMLElement>();
  const reservationsView = useVisibleOnce<HTMLElement>();
  const [expandedSecurities, setExpandedSecurities] = useState<Set<string>>(() => new Set());
  const [posSort, setPosSort] = useState<{ sort: UnitPositionSortKey; order: SortOrder }>({
    sort: "default",
    order: "asc",
  });
  const [resSort, setResSort] = useState<{ sort: ReservationSortKey; order: SortOrder }>({
    sort: "default",
    order: "desc",
  });
  const [onlyActiveRes, setOnlyActiveRes] = useState(true);
  const posPaging = usePagination({
    initialPageSize: 50,
    scopeKey: `${id}:${posSort.sort}:${posSort.order}`,
  });
  const resPaging = usePagination({
    initialPageSize: 50,
    scopeKey: `${id}:${onlyActiveRes ? "active" : "all"}:${resSort.sort}:${resSort.order}`,
  });
  const positions = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.units.positions(id, {
        offset: posPaging.offset,
        limit: posPaging.pageSize,
        sort: posSort.sort,
        order: posSort.order,
      }),
      queryFn: (s) =>
        api.positions(
          {
            unit_id: id,
            offset: posPaging.offset,
            limit: posPaging.pageSize,
            sort: posSort.sort,
            order: posSort.order,
          },
          s,
        ),
      topics: ACCOUNT_TOPICS,
      enabled: positionsView.visible,
    }),
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === id ? prev : undefined),
  });
  const reservations = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.units.reservations(id, {
        offset: resPaging.offset,
        limit: resPaging.pageSize,
        status: onlyActiveRes ? "active" : undefined,
        sort: resSort.sort,
        order: resSort.order,
      }),
      queryFn: (s) =>
        api.reservations(
          {
            unit_id: id,
            offset: resPaging.offset,
            limit: resPaging.pageSize,
            status: onlyActiveRes ? "active" : undefined,
            sort: resSort.sort,
            order: resSort.order,
          },
          s,
        ),
      topics: RESOURCE_TOPICS,
      enabled: reservationsView.visible,
    }),
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === id ? prev : undefined),
  });
  const archive = useAction(api.archiveUnit);
  const resumeSim = useAction(api.resumeSimulation);
  const setDailyLimit = useAction((pct: string) => api.setDailyPositionLimit(id, pct));
  const clearDailyLimit = useAction(() => api.clearDailyPositionLimit(id));
  const todayAdvice = useQuery(todayAdviceQueryOptions({ enabled: !unit.archived }));
  const cycleSummary = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.units.cycles(id, 0, 1, "desc"),
      queryFn: (signal) => api.cycles(id, { offset: 0, limit: 1, order: "desc" }, signal),
      topics: ACCOUNT_TOPICS,
      enabled: Boolean(unit.cycle_id),
    }),
  });
  const currentCycle = cycleSummary.data?.items.find((c) => c.cycle_id === unit.cycle_id);

  const [editOpen, setEditOpen] = useState(false);
  const [returnOpen, setReturnOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [simOpen, setSimOpen] = useState(false);
  const [posSearch, setPosSearch] = useState("");
  const [customLimitText, setCustomLimitText] = useState("");

  const limitInfo = resolveUnitPositionLimit(unit);
  const advice = todayAdvice.data;
  const hasCompleteAdvice = Boolean(
    advice?.status?.selected && advice.read_status === "complete" && advice.position_pct != null,
  );
  const parsedCustomLimit = customLimitText.trim() === "" ? NaN : Number(customLimitText.trim());
  const customLimitValid =
    Number.isFinite(parsedCustomLimit) && parsedCustomLimit >= 0 && parsedCustomLimit <= 100;
  const limitBusy = setDailyLimit.pending || clearDailyLimit.pending;

  const applyDailyLimitRatio = async (ratio: string, sourceLabel?: string) => {
    const updated = await setDailyLimit.run(ratio);
    if (updated) {
      setCustomLimitText("");
      toast.success(
        "已更新单日临时总仓位上限",
        `${unit.config.name} · ${formatPositionLimitPct(ratio)}${sourceLabel ? `（${sourceLabel}）` : ""}`,
      );
      onChanged();
    }
  };

  const handleClearDailyLimit = async () => {
    const updated = await clearDailyLimit.run();
    if (updated) {
      toast.success(
        "已恢复持久基准总仓位上限",
        `${unit.config.name} · 持久基准 ${formatPositionLimitPct(updated.config.base_position_limit_pct)}`,
      );
      onChanged();
    }
  };

  const update = (config: UnitConfigInput) => api.updateUnit(id, config);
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
  const posTotal = positions.data?.total ?? 0;
  const filteredPos = useMemo(() => {
    const q = posSearch.trim().toLowerCase();
    if (!q) return posItems;
    return posItems.filter((p) =>
      securityText(p.position.security).toLowerCase().includes(q),
    );
  }, [posItems, posSearch]);

  const resItems = reservations.data?.items ?? [];
  const resTotal = reservations.data?.total ?? 0;
  const shownRes = onlyActiveRes ? resItems.filter((r) => r.status === "active") : resItems;
  const activeResBadgeCount = onlyActiveRes
    ? resItems.length > 0 && shownRes.length === 0
      ? 0
      : resTotal
    : resTotal;

  const toggleSecurityLots = (key: string) => {
    setExpandedSecurities((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const refreshUnitTables = async () => {
    await refetchAll(
      positionsView.visible && positions,
      reservationsView.visible && reservations,
    );
    if (expandedSecurities.size > 0) {
      await queryClient.refetchQueries({ queryKey: ["units", id, "lots"], type: "active" });
    }
  };

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-4">
      <Card className="flex-none overflow-hidden">
        <div className="flex flex-col gap-2 px-[18px] pt-3.5 pb-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <EnvironmentPill environment={unit.environment} full />
              <CopyableId value={id} prefix="U-" label="单元编号" />
              {unit.archived && <Badge>已归档</Badge>}
              {unit.submission_paused && <Badge tone="warn">已暂停提交</Badge>}
              {!!unit.blockers.length && <Badge tone="warn">受阻</Badge>}
            </div>

            <div className="flex flex-none flex-wrap items-center gap-1.5">
              {!unit.archived ? (
                <Popover>
                  <PopoverTrigger
                    render={
                      <Button
                        size="sm"
                        variant="secondary"
                        aria-label={`总仓位上限：${formatPositionLimitPct(limitInfo.effectivePct)}${limitInfo.isDailyOverride ? "（单日临时）" : "（持久基准）"}`}
                        className={cn(
                          "gap-1.5 font-mono tabular-nums",
                          limitInfo.isZero && "border-warn-border bg-warn-surface text-warn-fg hover:bg-warn-surface/80",
                        )}
                      >
                        <Gauge aria-hidden className="size-3.5 opacity-75" />
                        <span className="font-sans">总仓位</span>
                        <span>{formatPositionLimitPct(limitInfo.effectivePct)}</span>
                        {limitInfo.isZero ? (
                          <span className="font-sans text-[10.5px]">仅卖</span>
                        ) : limitInfo.isDailyOverride ? (
                          <span aria-hidden className="size-1.5 rounded-full bg-info" />
                        ) : hasCompleteAdvice ? (
                          <Sparkles aria-hidden className="size-3 text-info-fg" />
                        ) : null}
                        <ChevronDown aria-hidden className="size-3 opacity-60" />
                      </Button>
                    }
                  />
                  <PopoverContent align="end" className="w-[min(372px,calc(100vw-1rem))] p-3.5">
                    <div aria-label="总仓位上限控制" className="flex flex-col gap-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft pb-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-xs font-semibold text-foreground">当前生效总仓位上限</span>
                          <span
                            className={cn(
                              "font-mono text-sm font-semibold tabular-nums",
                              limitInfo.isZero ? "text-warn-fg" : "text-foreground",
                            )}
                          >
                            {formatPositionLimitPct(limitInfo.effectivePct)}
                          </span>
                          {limitInfo.isZero && <Badge tone="warn">仅允许卖出</Badge>}
                        </div>
                        {limitInfo.isDailyOverride && (
                          <Button
                            type="button"
                            size="sm"
                            variant="secondary"
                            className="h-6 px-2 text-2xs"
                            disabled={limitBusy}
                            pending={clearDailyLimit.pending}
                            pendingText="恢复中…"
                            onClick={() => void handleClearDailyLimit()}
                          >
                            {!clearDailyLimit.pending && <RotateCcw className="size-3" />}
                            恢复基准
                          </Button>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                        {limitInfo.isDailyOverride ? (
                          <>
                            <Badge tone="live">
                              单日临时 {formatPositionLimitPct(limitInfo.effectivePct)} · 目标交易日 {limitInfo.dailyDate}
                            </Badge>
                            <span className="text-faint">
                              持久基准 {formatPositionLimitPct(limitInfo.basePct)}
                            </span>
                          </>
                        ) : (
                          <Badge tone="mute">
                            持久基准 {formatPositionLimitPct(limitInfo.basePct)}
                          </Badge>
                        )}
                      </div>

                      <div className="flex flex-col gap-2">
                        <div className="grid grid-cols-5 gap-1" role="group" aria-label="单日总仓位快捷挡位">
                          {DAILY_LIMIT_PRESETS.map((preset) => {
                            const isCurrent =
                              limitInfo.isDailyOverride &&
                              Math.abs(Number(limitInfo.effectivePct) - preset.pct / 100) < 1e-6;
                            return (
                              <Button
                                key={preset.ratio}
                                type="button"
                                size="sm"
                                variant={isCurrent ? "primary" : "secondary"}
                                className="h-7 px-1 font-mono text-[11px]"
                                disabled={limitBusy}
                                onClick={() => void applyDailyLimitRatio(preset.ratio)}
                              >
                                {preset.label}
                              </Button>
                            );
                          })}
                        </div>

                        <form
                          className="flex items-center gap-1.5"
                          onSubmit={(e) => {
                            e.preventDefault();
                            if (!customLimitValid || limitBusy) return;
                            const ratio = String(Number((parsedCustomLimit / 100).toFixed(4)));
                            void applyDailyLimitRatio(ratio);
                          }}
                        >
                          <div className="relative flex-1">
                            <Input
                              aria-label="自定义单日总仓位上限（%）"
                              inputMode="decimal"
                              placeholder="自定义百分比（0–100）"
                              value={customLimitText}
                              onChange={(e) => setCustomLimitText(e.target.value)}
                              className="h-7 bg-card pr-6 font-mono text-2xs tabular-nums"
                            />
                            <span className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 font-mono text-2xs text-faint">
                              %
                            </span>
                          </div>
                          <Button
                            type="submit"
                            size="sm"
                            variant="secondary"
                            className="h-7 flex-none px-2.5 text-2xs"
                            disabled={!customLimitValid || limitBusy}
                            pending={setDailyLimit.pending}
                          >
                            设为单日临时
                          </Button>
                        </form>
                      </div>

                      {hasCompleteAdvice && advice && (
                        <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/50 px-3 py-2 text-2xs">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Sparkles aria-hidden className="size-3.5 text-info-fg" />
                            <span className="font-medium text-foreground">
                              外部仓位建议：{formatPositionLimitPct(advice.position_pct)}
                            </span>
                            {advice.status.plugin_name && (
                              <span className="text-muted-foreground">
                                （{advice.status.plugin_name} · {advice.trading_date}）
                              </span>
                            )}
                          </div>
                          <div>
                            <Button
                              type="button"
                              size="sm"
                              variant="secondary"
                              className="h-6 px-2 text-2xs"
                              disabled={limitBusy}
                              onClick={() => void applyDailyLimitRatio(advice.position_pct!, "外部仓位建议")}
                            >
                              套用为单日临时仓位
                            </Button>
                          </div>
                        </div>
                      )}

                      {(setDailyLimit.error || clearDailyLimit.error) && (
                        <ErrorBanner error={setDailyLimit.error ?? clearDailyLimit.error} />
                      )}
                    </div>
                  </PopoverContent>
                </Popover>
              ) : (
                <Badge tone="mute" className="font-mono">
                  总仓位 {formatPositionLimitPct(limitInfo.effectivePct)}
                </Badge>
              )}

              {unit.cycle_id && (
                <Button size="sm" variant="secondary" onClick={() => setSimOpen(true)}>
                  <History />
                  周期与费率
                </Button>
              )}

              {onCopy && <Button size="sm" variant="secondary" onClick={onCopy}>复制单元</Button>}

              {!unit.archived && (
                <>
                  {unit.environment === "live" && (
                    <>
                      <Button size="sm" variant="secondary" onClick={onOpenAllocate}>
                        <ArrowDownToLine />
                        归属未分配资产
                        {hasUnassigned && <span aria-hidden className="ml-0.5 size-1.5 rounded-full bg-info" />}
                      </Button>
                      <Button size="sm" variant="secondary" disabled={!hasUnreservedCash} onClick={() => setReturnOpen(true)}>
                        <ArrowUpFromLine />
                        转回未分配
                      </Button>
                    </>
                  )}
                  <Button size="sm" variant="secondary" onClick={() => setEditOpen(true)}>
                    <Edit3 />
                    修改配置
                  </Button>
                  <DropdownMenu>
                    <DropdownMenuTrigger
                      render={
                        <Button size="icon" variant="ghost" aria-label="更多单元操作">
                          <MoreHorizontal className="size-4" />
                        </Button>
                      }
                    />
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onClick={() => void refreshUnitTables()}>
                        <RefreshCw />
                        刷新持仓与预占
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem danger disabled={archive.pending} onClick={() => setArchiveOpen(true)}>
                        <Archive />
                        归档交易单元
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                </>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
            <h2 className="truncate text-lg font-semibold text-foreground">{unit.config.name}</h2>
            <p className="flex flex-wrap items-center gap-1.5 text-2xs text-faint">
              <Tip content="单股最大仓位上限仅约束主动买入或加仓；资金分配在交易节点设置。">
                <span className="cursor-default rounded bg-overlay/[.04] px-1.5 py-0.5 font-medium text-muted-foreground">
                  {formatSinglePositionPct(unit.config.max_single_position_pct)}
                </span>
              </Tip>
              <span className="whitespace-nowrap">· 最多持有 {max} 只</span>
            </p>
          </div>
        </div>

        <div
          className={cn(
            "grid grid-cols-1 divide-y divide-border-soft border-t border-border-soft sm:divide-x sm:divide-y-0 [&>div]:px-[18px] [&>div]:py-3.5",
            unit.cycle_id ? "sm:grid-cols-2 @[760px]:grid-cols-4" : "sm:grid-cols-3",
          )}
        >
          <div className="min-w-0">
            <span className="block text-2xs text-faint">单元现金</span>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {yuan(unit.cash)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 font-mono text-[11px] text-faint tabular-nums">
              可动用（未预占）{yuan(unreservedCash)} 元
            </p>
          </div>

          <div className="min-w-0">
            <span className="block text-2xs text-faint">预占现金</span>
            <b
              className={cn(
                "mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums",
                hasReservedCash ? "text-foreground" : "text-muted-foreground",
              )}
            >
              {yuan(unit.reserved_cash)}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
            </b>
            <p className="mt-1.5 text-[11px] text-faint">
              {hasReservedCash ? "在途原单冻结资金" : "当前无在途资金预占"}
            </p>
          </div>

          <div className="min-w-0">
            <div className="flex items-baseline justify-between gap-2">
              <span className="text-2xs text-faint">已用名额</span>
              <span className="font-mono text-2xs font-medium text-muted-foreground tabular-nums">{slotPct}%</span>
            </div>
            <b className="mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums">
              {unit.occupied_holding_quota}/{max}
              <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">只</em>
            </b>
            <div className="mt-2">
              {max <= 20 ? (
                <div
                  className="grid gap-[3px]"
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
                <Progress
                  value={slotPct}
                  aria-label="持股名额占用"
                  className="h-[6px] bg-slot"
                  indicatorClassName={unit.blockers.length ? "bg-warn" : "bg-primary"}
                />
              )}
              <p className="mt-1 font-mono text-[11px] text-faint tabular-nums">
                剩余 {freeSlots} 个名额
              </p>
            </div>
          </div>

          {unit.cycle_id && (
            <div className="min-w-0">
              <span className="block text-2xs text-faint">本周期已实现盈亏</span>
              {cycleSummary.isPending && !currentCycle ? (
                <Skeleton className="mt-1 h-5 w-28" />
              ) : currentCycle ? (
                <>
                  <b
                    className={cn(
                      "mt-0.5 block truncate font-mono text-[16px] font-semibold tabular-nums",
                      isPositiveDecimal(currentCycle.realized_pnl)
                        ? "text-gain-fg"
                        : isNonZeroDecimal(currentCycle.realized_pnl)
                          ? "text-loss-fg"
                          : "text-foreground",
                    )}
                  >
                    {signedYuan(currentCycle.realized_pnl)}
                    <em className="ml-1 font-sans text-2xs font-normal text-faint not-italic">元</em>
                  </b>
                  <p className="mt-1.5 truncate font-mono text-[11px] text-faint tabular-nums">
                    {beijingDateTime(currentCycle.started_at).slice(0, 5)} 起 · 成交 {currentCycle.trades.length} 笔
                  </p>
                </>
              ) : (
                <>
                  <b className="mt-0.5 block font-mono text-[16px] font-semibold text-muted-foreground">—</b>
                  <p className="mt-1.5 text-[11px] text-faint">点击「周期与费率」查看明细</p>
                </>
              )}
            </div>
          )}
        </div>

        {unit.cycle_id && unit.submission_paused && !unit.archived && (
          <Banner
            tone="warn"
            variant="strip"
            className="border-t border-b-0 border-border-soft px-[18px] py-2"
            action={
              <Button
                size="sm"
                variant="primary"
                pending={resumeSim.pending}
                onClick={async () => {
                  if (await resumeSim.run(id, { cycle_id: unit.cycle_id! })) {
                    toast.success("已恢复模拟提交", unit.config.name);
                    onChanged();
                  }
                }}
              >
                恢复模拟提交
              </Button>
            }
          >
            <span className="font-semibold">模拟提交已暂停：</span>
            <span className="text-body">重置周期后默认暂停新委托，准备就绪后点击「恢复模拟提交」。</span>
          </Banner>
        )}

        {!!unit.blockers.length && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0 border-border-soft px-[18px] py-2">
            <span className="font-semibold">单元受阻：</span>
            <span className="text-body">{unit.blockers.map((b) => b.message).join("；")}</span>
          </Banner>
        )}

        {(archive.error || resumeSim.error) && (
          <ErrorBanner error={archive.error ?? resumeSim.error} className="mx-[18px] mb-3" />
        )}
      </Card>

      <div className="grid min-h-[300px] flex-1 grid-cols-1 gap-4 @[860px]:grid-cols-[minmax(0,1.22fr)_minmax(0,1fr)]">
        <Card ref={positionsView.ref} className="flex min-w-0 flex-col overflow-hidden">
          <CardHeader
            title={
              <>
                持仓
                {positions.data && <CountBadge value={posTotal} />}
              </>
            }
            hint="点击行左侧箭头展开买入明细（FIFO 批次）"
          aside={
            <RefreshButton
              tip="刷新持仓与预占"
              aria-label="刷新单元持仓"
              refreshing={positions.isRefetching || reservations.isRefetching}
              onRefresh={refreshUnitTables}
            />
          }
        />

        {(posItems.length > 5 || posSearch !== "") && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-soft bg-inset/50 px-4 py-2">
            <span className="text-2xs text-faint">
              显示 <b className="font-mono font-medium text-body">{filteredPos.length}</b> / {posItems.length} 只持仓
              {posTotal > posItems.length ? ` · 共 ${posTotal} 只` : ""}
            </span>
            <div className="relative w-full sm:w-48">
              <Search
                aria-hidden
                className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-faint"
              />
              <Input
                value={posSearch}
                onChange={(e) => setPosSearch(e.target.value)}
                placeholder="筛选证券名称或代码"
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

        {positions.isPending && !positions.data ? (
          <TableSkeleton rows={3} />
        ) : positions.error && !positions.data ? (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              compact
              tone="warn"
              title="持仓读取失败"
              description={positions.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={() => void positions.refetch()}>
                  <RefreshCw />
                  重试
                </Button>
              }
            />
          </div>
        ) : filteredPos.length > 0 ? (
          <DataTable containerClassName="min-h-0 flex-1 overflow-auto">
            <DataTableHeader>
                <tr>
                  <SortableHead
                    active={posSort.sort === "security"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "security", "asc"))}
                    className="px-2.5 first:pl-3.5 last:pr-3.5"
                  >
                    证券
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "shares"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "shares", "desc"))}
                    className="px-2.5 first:pl-3.5 last:pr-3.5"
                  >
                    持仓（股）
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "sellable_shares"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "sellable_shares", "desc"))}
                    className="px-2.5 first:pl-3.5 last:pr-3.5"
                  >
                    可卖（股）
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "cost_price"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "cost_price", "desc"))}
                    className="px-2.5 first:pl-3.5 last:pr-3.5"
                  >
                    成本价（元）
                  </SortableHead>
                  <DataTableHead numeric className="px-2.5 first:pl-3.5 last:pr-3.5">
                    成本金额（元）
                  </DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {filteredPos.map((p) => {
                  const secKey = `${p.position.security.market}.${p.position.security.code}`;
                  const secLabel = securityText(p.position.security);
                  const expanded = expandedSecurities.has(secKey);
                  const t1Locked = Math.max(0, p.shares - p.sellable_shares - p.reserved_shares);
                  const lockReasons = [
                    t1Locked > 0 ? `T+1 冻结 ${shares(t1Locked)} 股` : null,
                    p.reserved_shares > 0 ? `在途卖单预占 ${shares(p.reserved_shares)} 股` : null,
                  ].filter((item): item is string => item !== null);
                  const roundedCost = roundDecimal(p.cost_price, 3);
                  const exactCost = decimal(p.cost_price, 3);
                  const hasExtraPrecision = exactCost !== roundedCost;
                  const costAmount = multiplyDecimalByInt(p.cost_price, p.shares);
                  return (
                    <Fragment key={secKey}>
                      <DataTableRow
                        className="[&>td]:h-9 [&>td]:px-2.5 [&>td]:text-right [&>td]:whitespace-nowrap [&>td:first-child]:pl-3.5 [&>td:first-child]:text-left [&>td:last-child]:pr-3.5"
                      >
                        <td>
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              type="button"
                              aria-expanded={expanded}
                              aria-label={`${expanded ? "收起" : "展开"} ${secLabel} 买入明细`}
                              onClick={() => toggleSecurityLots(secKey)}
                              className="-ml-1 grid size-5 flex-none cursor-pointer place-items-center rounded text-faint transition-colors hover:bg-overlay/[.06] hover:text-foreground"
                            >
                              <ChevronRight
                                aria-hidden
                                className={cn("size-3.5 transition-transform duration-150", expanded && "rotate-90")}
                              />
                            </button>
                            <SecurityLabel security={p.position.security} />
                          </div>
                        </td>
                        <td>
                          <span className="font-mono font-medium text-foreground">
                            {shares(p.shares)}
                          </span>
                        </td>
                        <td>
                          {lockReasons.length > 0 ? (
                            <Tip content={`不可卖构成：${lockReasons.join("；")}`}>
                              <span className="inline-flex cursor-default items-center gap-1 font-mono text-body">
                                {shares(p.sellable_shares)}
                                {t1Locked > 0 && (
                                  <span className="rounded bg-overlay/[.05] px-1 text-2xs text-faint">T+1</span>
                                )}
                                {p.reserved_shares > 0 && (
                                  <span className="rounded bg-overlay/[.05] px-1 text-2xs text-muted-foreground">
                                    预占 {shares(p.reserved_shares)}
                                  </span>
                                )}
                              </span>
                            </Tip>
                          ) : (
                            <span className="font-mono text-body">
                              {shares(p.sellable_shares)}
                            </span>
                          )}
                        </td>
                        <td>
                          {hasExtraPrecision ? (
                            <Tip content={`含费精确成本价：${exactCost} 元`}>
                              <span className="cursor-default font-mono text-body tabular-nums">
                                {roundedCost}
                              </span>
                            </Tip>
                          ) : (
                            <span className="font-mono text-body tabular-nums">
                              {roundedCost}
                            </span>
                          )}
                        </td>
                        <td>
                          <span className="font-mono font-medium text-foreground tabular-nums">
                            {yuan(costAmount)}
                          </span>
                        </td>
                      </DataTableRow>
                      {expanded && <PositionLotsRow unitId={id} security={p.position.security} />}
                    </Fragment>
                  );
                })}
              </DataTableBody>
            </DataTable>
        ) : posSearch ? (
          <div className="flex flex-1 items-center justify-center">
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
          </div>
        ) : (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              compact
              icon={PackageOpen}
              title="该单元暂无持仓"
              description={
                unit.archived
                  ? "该单元已归档，当前无剩余证券持仓"
                  : "可通过工作流买入"
              }
              action={
                !unit.archived && unit.environment === "live" ? (
                  <Button size="sm" variant="secondary" onClick={onOpenAllocate}>
                    <ArrowDownToLine />
                    归属未分配资产
                  </Button>
                ) : undefined
              }
            />
          </div>
        )}
        {positions.data && (
          <PaginationBar
            density="compact"
            className="mt-auto flex-none"
            page={posPaging.page}
            pageSize={posPaging.pageSize}
            total={posTotal}
            itemCount={posItems.length}
            onPageChange={posPaging.setPage}
            onPageSizeChange={posPaging.setPageSize}
            pageSizeOptions={[20, 50, 100]}
          />
        )}
      </Card>

      <Card ref={reservationsView.ref} className="flex min-w-0 flex-col overflow-hidden">
        <CardHeader
          title={
            <>
              在途预占
              {reservations.data && (
                <CountBadge
                  value={activeResBadgeCount}
                  tone={onlyActiveRes && activeResBadgeCount > 0 ? "live" : undefined}
                />
              )}
            </>
          }
          hint="在途原单占用的现金与股份"
          aside={
            <Toggle
              pressed={!onlyActiveRes}
              onPressedChange={(pressed) => setOnlyActiveRes(!pressed)}
              className="inline-flex h-6 cursor-pointer items-center rounded-md border border-border bg-card px-2 text-2xs font-medium text-muted-foreground transition-colors hover:border-input hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring data-pressed:border-primary data-pressed:bg-primary data-pressed:text-primary-foreground"
            >
              {onlyActiveRes ? "含历史预占" : "仅看占用中"}
            </Toggle>
          }
        />
        {reservations.isPending && !reservations.data ? (
          <TableSkeleton rows={3} />
        ) : reservations.error && !reservations.data ? (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              compact
              tone="warn"
              title="预占记录读取失败"
              description={reservations.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={() => void reservations.refetch()}>
                  重试
                </Button>
              }
            />
          </div>
        ) : shownRes.length > 0 ? (
          <>
            <DataTable containerClassName="min-h-0 flex-1 overflow-auto">
              <DataTableHeader>
                <tr>
                  <DataTableHead className="px-3 first:pl-4 last:pr-4">原单</DataTableHead>
                  <SortableHead
                    numeric
                    active={resSort.sort === "security"}
                    order={resSort.order}
                    onSort={() => setResSort((prev) => nextSortState(prev, "security", "asc"))}
                    className="px-3 first:pl-4 last:pr-4"
                  >
                    证券
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={resSort.sort === "cash"}
                    order={resSort.order}
                    onSort={() => setResSort((prev) => nextSortState(prev, "cash", "desc"))}
                    className="px-3 first:pl-4 last:pr-4"
                  >
                    现金
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={resSort.sort === "shares"}
                    order={resSort.order}
                    onSort={() => setResSort((prev) => nextSortState(prev, "shares", "desc"))}
                    className="px-3 first:pl-4 last:pr-4"
                  >
                    股份
                  </SortableHead>
                  <DataTableHead numeric className="px-3 first:pl-4 last:pr-4">
                    状态
                  </DataTableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {shownRes.map((r) => {
                  const [label, tone] = RESERVATION[r.status];
                  return (
                    <DataTableRow
                      key={r.reservation_id}
                      className="[&>td]:h-9 [&>td]:px-3 [&>td]:text-right [&>td]:whitespace-nowrap [&>td:first-child]:pl-4 [&>td:first-child]:text-left [&>td:last-child]:pr-4"
                    >
                      <td>
                        <CopyableId value={r.order_id} prefix="O-" label="原单编号" />
                      </td>
                      <td>
                        <SecurityLabel security={r.position.security} />
                      </td>
                      <td>
                        <span className="font-mono text-body">
                          {yuan(r.cash)}
                        </span>
                      </td>
                      <td>
                        <span className="font-mono text-body">
                          {shares(r.shares)}
                        </span>
                      </td>
                      <td>
                        <Badge tone={tone} dot={tone === "live"}>
                          {label}
                        </Badge>
                      </td>
                    </DataTableRow>
                  );
                })}
              </DataTableBody>
            </DataTable>
            {reservations.data && (
              <PaginationBar
                density="compact"
                className="mt-auto flex-none"
                page={resPaging.page}
                pageSize={resPaging.pageSize}
                total={resTotal}
                itemCount={resItems.length}
                onPageChange={resPaging.setPage}
                onPageSizeChange={resPaging.setPageSize}
                pageSizeOptions={[20, 50, 100]}
              />
            )}
          </>
        ) : onlyActiveRes ? (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              compact
              icon={Clock}
              title="当前无在途资金或股份预占"
              description="有未终结原单时，其冻结资金或可卖股数会在此实时登记"
              action={
                <Button size="sm" variant="secondary" onClick={() => setOnlyActiveRes(false)}>
                  查看历史预占记录
                </Button>
              }
            />
          </div>
        ) : (
          <div className="flex flex-1 items-center justify-center">
            <EmptyState
              compact
              title="暂无预占记录"
              description="提交交易计划后，原单在途资金与股份会在此登记"
            />
          </div>
        )}
      </Card>
      </div>

      {unit.cycle_id && (
        <Sheet open={simOpen} onOpenChange={setSimOpen}>
          <SheetContent className="w-[min(720px,94vw)] bg-background p-0">
            <SheetHeader className="bg-card px-4 py-3">
              <SheetTitle>模拟周期与费率 · {unit.config.name}</SheetTitle>
              <SheetDescription>管理模拟周期资金增减、周期重置、历史流水与本单元费用规则</SheetDescription>
            </SheetHeader>
            <SheetBody className="bg-inset/40 p-4 dark:bg-background">
              {simOpen && (
                <SimulationPanel
                  unit={unit}
                  cycleId={unit.cycle_id}
                  available={unreservedCash}
                  onChanged={onChanged}
                />
              )}
            </SheetBody>
          </SheetContent>
        </Sheet>
      )}

      <UnitConfigDialog
        open={editOpen}
        onOpenChange={setEditOpen}
        initial={unit.config}
        title={`修改配置 · ${unit.config.name}`}
        description="调整单元名称、持股名额上限或单股最大仓位上限；变更对后续生成的交易计划生效。"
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

      <ConfirmDialog
        open={archiveOpen}
        onOpenChange={setArchiveOpen}
        tone="danger"
        title={`归档交易单元「${unit.config.name}」？`}
        description="归档后该单元将停止生成新计划，既有持仓与历史记录仍可勾选「显示已归档单元」后查阅。"
        details={
          <dl className="grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-2">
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
              <dd className="mt-0.5 font-mono text-xs font-medium text-foreground">{yuan(unreservedCash)} 元</dd>
            </div>
          </dl>
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="return-cash-amount">转回金额（元）</Label>
              <button
                type="button"
                className="text-2xs font-medium text-foreground hover:underline"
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
            <Button type="submit" variant="primary" pending={submit.pending} pendingText="转回中…">
              确认转回
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function PositionLotsRow({
  unitId,
  security,
}: {
  unitId: string;
  security: Security;
}) {
  const lots = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.units.lots(unitId, {
        market: security.market,
        code: security.code,
        offset: 0,
        limit: 100,
        sort: "trading_date",
        order: "asc",
      }),
      queryFn: (signal) =>
        api.lots(
          {
            unit_id: unitId,
            market: security.market,
            code: security.code,
            offset: 0,
            limit: 100,
            sort: "trading_date",
            order: "asc",
          },
          signal,
        ),
      topics: ACCOUNT_TOPICS,
    }),
  );

  const items = lots.data?.items ?? [];
  const total = lots.data?.total ?? 0;
  const totalAmount = useMemo(() => sumDecimal(items.map((l) => l.remaining_amount)), [items]);

  return (
    <tr className="bg-inset/50 hover:bg-inset/50">
      <td colSpan={5} className="p-0">
        <div className="border-t border-border-soft/70 px-4 py-2.5 pl-10 text-2xs">
          <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-faint">
            <span>
              买入明细（按买入日 FIFO 核算）
              {lots.data && <span className="ml-1.5 font-mono text-muted-foreground">共 {total} 批</span>}
            </span>
            {items.length > 0 && (
              <span>
                剩余合计 <b className="font-mono font-medium text-body tabular-nums">{yuan(totalAmount)}</b> 元
              </span>
            )}
          </div>

          {lots.isPending && !lots.data ? (
            <div className="flex flex-col gap-1.5 py-1">
              <Skeleton className="h-5 w-full" />
              <Skeleton className="h-5 w-3/4" />
            </div>
          ) : lots.error && !lots.data ? (
            <div className="flex items-center justify-between gap-2 py-1 text-body">
              <span>买入明细读取失败：{lots.error.problem.message}</span>
              <Button size="sm" variant="secondary" onClick={() => void lots.refetch()}>
                重试
              </Button>
            </div>
          ) : items.length > 0 ? (
            <>
              <table className="w-full text-right">
                <thead>
                  <tr className="border-b border-border-soft/70 text-[11px] text-faint">
                    <th className="py-1 pr-3 text-left font-medium">买入日</th>
                    <th className="px-3 py-1 font-medium">剩余（股）</th>
                    <th className="py-1 pl-3 font-medium">剩余金额（元）</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border-soft/50">
                  {items.map((l) => (
                    <tr key={l.lot_id}>
                      <td className="py-1.5 pr-3 text-left font-mono text-muted-foreground">
                        <span className="inline-flex items-center gap-1.5">
                          <span>{l.trading_date}</span>
                          {l.same_day_sellable && (
                            <span className="rounded bg-overlay/[.05] px-1 text-[10px] text-faint">当日可卖</span>
                          )}
                        </span>
                      </td>
                      <td className="px-3 py-1.5 font-mono text-body tabular-nums">{shares(l.remaining_shares)}</td>
                      <td className="py-1.5 pl-3 font-mono font-medium text-foreground tabular-nums">
                        {yuan(l.remaining_amount)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {total > items.length && (
                <p className="mt-1.5 text-[11px] text-faint">
                  已展示前 {items.length} / {total} 批买入明细
                </p>
              )}
            </>
          ) : (
            <p className="py-1 text-faint">暂无剩余买入明细</p>
          )}
        </div>
      </td>
    </tr>
  );
}
