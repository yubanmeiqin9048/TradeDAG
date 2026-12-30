import { useQuery } from "@tanstack/react-query";
import {
  Archive,
  ArrowDownToLine,
  ArrowUpFromLine,
  Check,
  Edit3,
  Gauge,
  MoreHorizontal,
  PackageOpen,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import {
  ACCOUNT_TOPICS,
  RESOURCE_TOPICS,
  queryKeys,
  todayAdviceQueryOptions,
} from "@/shared/api/queries";
import {
  api,
  type FeeRule,
  type LotSortKey,
  type ReservationSortKey,
  type ReservationStatus,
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
import { RadioGroup, RadioGroupIndicator, RadioGroupItem } from "@/shared/ui/radio-group";
import { RefreshButton } from "@/shared/ui/refresh-button";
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
  isPositiveDecimal,
  subtractDecimal,
  sumDecimal,
} from "@/shared/lib/decimal";
import { decimal, shares, yuan } from "@/shared/lib/format";
import type { Tone } from "@/shared/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

import { SimulationPanel } from "./simulation-panel";
import {
  FEE_FIELDS,
  parseFeeRule,
  Field,
  Figure,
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
  unassigned: BasicQuery<Unassigned>;
  onChanged: () => void;
  onOpenAllocate: () => void;
}) {
  const id = unit.unit_id;
  const positionsView = useVisibleOnce<HTMLElement>();
  const lotsView = useVisibleOnce<HTMLElement>();
  const reservationsView = useVisibleOnce<HTMLElement>();
  const [posSort, setPosSort] = useState<{ sort: UnitPositionSortKey; order: SortOrder }>({
    sort: "default",
    order: "asc",
  });
  const [lotSort, setLotSort] = useState<{ sort: LotSortKey; order: SortOrder }>({
    sort: "trading_date",
    order: "asc",
  });
  const [resSort, setResSort] = useState<{ sort: ReservationSortKey; order: SortOrder }>({
    sort: "default",
    order: "asc",
  });
  const posPaging = usePagination({
    initialPageSize: 50,
    scopeKey: `${id}:${posSort.sort}:${posSort.order}`,
  });
  const lotPaging = usePagination({
    initialPageSize: 50,
    scopeKey: `${id}:${lotSort.sort}:${lotSort.order}`,
  });
  const resPaging = usePagination({
    initialPageSize: 50,
    scopeKey: `${id}:${resSort.sort}:${resSort.order}`,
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
  const lots = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.units.lots(id, {
        offset: lotPaging.offset,
        limit: lotPaging.pageSize,
        sort: lotSort.sort,
        order: lotSort.order,
      }),
      queryFn: (s) =>
        api.lots(
          {
            unit_id: id,
            offset: lotPaging.offset,
            limit: lotPaging.pageSize,
            sort: lotSort.sort,
            order: lotSort.order,
          },
          s,
        ),
      topics: ACCOUNT_TOPICS,
      enabled: lotsView.visible,
    }),
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === id ? prev : undefined),
  });
  const reservations = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.units.reservations(id, {
        offset: resPaging.offset,
        limit: resPaging.pageSize,
        sort: resSort.sort,
        order: resSort.order,
      }),
      queryFn: (s) =>
        api.reservations(
          {
            unit_id: id,
            offset: resPaging.offset,
            limit: resPaging.pageSize,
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
  const setDailyLimit = useAction((pct: string) => api.setDailyPositionLimit(id, pct));
  const clearDailyLimit = useAction(() => api.clearDailyPositionLimit(id));
  const todayAdvice = useQuery(todayAdviceQueryOptions({ enabled: !unit.archived }));

  const [editOpen, setEditOpen] = useState(false);
  const [returnOpen, setReturnOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [posSearch, setPosSearch] = useState("");
  const [onlyActiveRes, setOnlyActiveRes] = useState(false);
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

  const lotItems = lots.data?.items ?? [];
  const lotTotal = lots.data?.total ?? 0;
  const totalLotAmount = useMemo(() => sumDecimal(lotItems.map((l) => l.remaining_amount)), [lotItems]);

  const resItems = reservations.data?.items ?? [];
  const resTotal = reservations.data?.total ?? 0;
  const activeResCount = resItems.filter((r) => r.status === "active").length;
  const shownRes = onlyActiveRes ? resItems.filter((r) => r.status === "active") : resItems;

  const refreshUnitTables = () =>
    refetchAll(
      positionsView.visible && positions,
      lotsView.visible && lots,
      reservationsView.visible && reservations,
    );

  return (
    <div className="flex min-w-0 flex-none flex-col gap-4">
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-start gap-3 px-[18px] pt-4 pb-3.5">
          <div className="min-w-[180px] flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-lg font-semibold">{unit.config.name}</h2>
              <EnvironmentPill environment={unit.environment} full />
              <CopyableId value={id} prefix="U-" label="单元编号" />
              {unit.archived && <Badge>已归档</Badge>}
              {!!unit.blockers.length && <Badge tone="warn">受阻</Badge>}
            </div>
            <p className="mt-1 flex flex-wrap items-center gap-1.5 text-2xs text-faint">
              <Tip content="单股最大仓位上限仅约束主动买入或加仓；资金分配在交易节点设置。">
                <span className="cursor-default rounded bg-overlay/[.04] px-1.5 py-0.5 font-medium text-muted-foreground">
                  {formatSinglePositionPct(unit.config.max_single_position_pct)}
                </span>
              </Tip>
              <span>· 最多持有 {max} 只</span>
              <span>· 剩余 {freeSlots} 个名额</span>
            </p>
          </div>

          {onCopy && <Button size="sm" variant="secondary" onClick={onCopy}>复制单元</Button>}
          {!unit.archived && (
            <div className="flex flex-none flex-wrap items-center gap-2">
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
                    刷新持仓与批次
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem danger disabled={archive.pending} onClick={() => setArchiveOpen(true)}>
                    <Archive />
                    归档交易单元
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
        </div>

        <div className="grid grid-cols-2 border-t border-border-soft sm:grid-cols-4 [&>div]:px-[18px] [&>div]:py-3 [&>div:nth-child(even)]:border-l [&>div:nth-child(even)]:border-border-soft [&>div:nth-child(n+3)]:border-t [&>div:nth-child(n+3)]:border-border-soft sm:[&>div:nth-child(n+3)]:border-t-0 sm:[&>div+div]:border-l sm:[&>div+div]:border-border-soft">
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
              <Progress
                value={slotPct}
                aria-label="持股名额占用"
                className="mt-2.5 h-[6px] bg-slot"
                indicatorClassName={unit.blockers.length ? "bg-warn" : "bg-primary"}
              />
            )}
          </div>
        </div>

        <div
          aria-label="总仓位上限控制"
          className="flex flex-col gap-2.5 border-t border-border-soft bg-inset/25 px-[18px] py-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 text-2xs font-medium text-muted-foreground">
                <Gauge aria-hidden className="size-3.5 text-faint" />
                当前生效总仓位上限
              </span>
              <span
                className={cn(
                  "font-mono text-sm font-semibold tabular-nums",
                  limitInfo.isZero ? "text-warn-fg" : "text-foreground",
                )}
              >
                {formatPositionLimitPct(limitInfo.effectivePct)}
              </span>
              {limitInfo.isZero && <Badge tone="warn">仅允许卖出</Badge>}
              {limitInfo.isDailyOverride ? (
                <>
                  <Badge tone="live">
                    单日临时 {formatPositionLimitPct(limitInfo.effectivePct)} · 目标交易日 {limitInfo.dailyDate}
                  </Badge>
                  <span className="text-2xs text-faint">
                    持久基准 {formatPositionLimitPct(limitInfo.basePct)}
                  </span>
                </>
              ) : (
                <Badge tone="mute">
                  持久基准 {formatPositionLimitPct(limitInfo.basePct)}
                </Badge>
              )}
            </div>

            {!unit.archived && limitInfo.isDailyOverride && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={limitBusy}
                pending={clearDailyLimit.pending}
                pendingText="恢复中…"
                onClick={() => void handleClearDailyLimit()}
              >
                {!clearDailyLimit.pending && <RotateCcw />}
                恢复基准
              </Button>
            )}
          </div>

          {!unit.archived && (
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex flex-wrap items-center gap-1" role="group" aria-label="单日总仓位快捷挡位">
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
                      className="h-7 px-2 font-mono text-2xs"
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
                <div className="relative w-24">
                  <Input
                    aria-label="自定义单日总仓位上限（%）"
                    inputMode="decimal"
                    placeholder="自定义"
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
                  className="h-7 px-2.5 text-2xs"
                  disabled={!customLimitValid || limitBusy}
                  pending={setDailyLimit.pending}
                >
                  设为单日临时
                </Button>
              </form>
            </div>
          )}

          {!unit.archived && hasCompleteAdvice && advice && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-soft bg-card/85 px-3 py-2 text-2xs">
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
          )}

          {(setDailyLimit.error || clearDailyLimit.error) && (
            <ErrorBanner error={setDailyLimit.error ?? clearDailyLimit.error} />
          )}
        </div>

        {!!unit.blockers.length && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0 border-border-soft px-[18px] py-2">
            <span className="font-semibold">单元受阻：</span>
            <span className="text-body">{unit.blockers.map((b) => b.message).join("；")}</span>
          </Banner>
        )}

        {archive.error && <ErrorBanner error={archive.error} className="mx-[18px] mb-3" />}
      </Card>

      {unit.cycle_id && (
        <SimulationPanel unit={unit} cycleId={unit.cycle_id} available={unreservedCash} onChanged={onChanged} />
      )}

      <Card ref={positionsView.ref} className="overflow-hidden">
        <CardHeader
          title={
            <>
              持仓
              {positions.data && <CountBadge value={posTotal} />}
            </>
          }
          hint={
            <span className="inline-flex items-center gap-1.5">
              <EnvironmentPill environment={unit.environment} />
              <span>{unit.config.name} · 持仓数量、T+1 可卖股数、在途预占与含费单位成本</span>
            </span>
          }
          aside={
            <RefreshButton
              tip="刷新持仓、批次与预占"
              aria-label="刷新单元持仓"
              refreshing={positions.isRefetching || lots.isRefetching || reservations.isRefetching}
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
        ) : filteredPos.length > 0 ? (
          <div className="max-h-[340px] overflow-auto">
            <DataTable>
              <DataTableHeader>
                <tr>
                  <SortableHead
                    active={posSort.sort === "security"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "security", "asc"))}
                    className="px-4 first:pl-4 last:pr-4"
                  >
                    证券
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "shares"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "shares", "desc"))}
                    className="px-4 first:pl-4 last:pr-4"
                  >
                    持仓（股）
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "sellable_shares"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "sellable_shares", "desc"))}
                    className="px-4 first:pl-4 last:pr-4"
                  >
                    可卖（股）
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "reserved_shares"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "reserved_shares", "desc"))}
                    className="px-4 first:pl-4 last:pr-4"
                  >
                    预占（股）
                  </SortableHead>
                  <SortableHead
                    numeric
                    active={posSort.sort === "cost_price"}
                    order={posSort.order}
                    onSort={() => setPosSort((prev) => nextSortState(prev, "cost_price", "desc"))}
                    className="px-4 first:pl-4 last:pr-4"
                  >
                    成本价（元）
                  </SortableHead>
                </tr>
              </DataTableHeader>
              <DataTableBody>
                {filteredPos.map((p) => {
                  const locked = Math.max(0, p.shares - p.sellable_shares);
                  return (
                    <DataTableRow
                      key={`${p.position.security.market}.${p.position.security.code}`}
                      className="[&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td]:whitespace-nowrap [&>td:first-child]:text-left"
                    >
                      <td>
                        <SecurityLabel security={p.position.security} />
                      </td>
                      <td>
                        <span className="font-mono font-medium text-foreground">
                          {shares(p.shares)}
                        </span>
                      </td>
                      <td>
                        {locked > 0 ? (
                          <Tip content={`含 ${shares(locked)} 股 T+1 冻结不可卖`}>
                            <span className="inline-flex cursor-default items-center gap-1 font-mono text-body">
                              {shares(p.sellable_shares)}
                              <span className="rounded bg-overlay/[.05] px-1 text-2xs text-faint">T+1</span>
                            </span>
                          </Tip>
                        ) : (
                          <span className="font-mono text-body">
                            {shares(p.sellable_shares)}
                          </span>
                        )}
                      </td>
                      <td>
                        <span
                          className={cn(
                            "font-mono",
                            p.reserved_shares > 0 ? "font-semibold text-foreground" : "text-faint",
                          )}
                        >
                          {shares(p.reserved_shares)}
                        </span>
                      </td>
                      <td>
                        <span className="font-mono text-body">
                          {decimal(p.cost_price, 3)}
                        </span>
                      </td>
                    </DataTableRow>
                  );
                })}
              </DataTableBody>
            </DataTable>
          </div>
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
        )}
        {positions.data && (
          <PaginationBar
            density="compact"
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

      <div className="space-y-4">
        <Card ref={lotsView.ref} className="overflow-hidden">
          <CardHeader
            title={
              <>
                持仓批次
                {lots.data && <CountBadge value={lotTotal} />}
              </>
            }
            hint="按买入成交日分批，决定可卖与成本"
            aside={
              lotItems.length > 0 && (
                <span>
                  {lotTotal > lotItems.length ? "本页剩余合计" : "剩余合计"}{" "}
                  <b className="font-mono font-medium text-body">{yuan(totalLotAmount)}</b> 元
                </span>
              )
            }
          />
          {lots.isPending && !lots.data ? (
            <TableSkeleton rows={3} />
          ) : lots.error && !lots.data ? (
            <EmptyState
              compact
              tone="warn"
              title="持仓批次读取失败"
              description={lots.error.problem.message}
              action={
                <Button size="sm" variant="secondary" onClick={() => void lots.refetch()}>
                  重试
                </Button>
              }
            />
          ) : lotItems.length > 0 ? (
            <div className="max-h-[300px] overflow-auto">
              <DataTable>
                <DataTableHeader>
                  <tr>
                    <SortableHead
                      active={lotSort.sort === "security"}
                      order={lotSort.order}
                      onSort={() => setLotSort((prev) => nextSortState(prev, "security", "asc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      证券
                    </SortableHead>
                    <SortableHead
                      numeric
                      active={lotSort.sort === "trading_date"}
                      order={lotSort.order}
                      onSort={() => setLotSort((prev) => nextSortState(prev, "trading_date", "asc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      买入日
                    </SortableHead>
                    <SortableHead
                      numeric
                      active={lotSort.sort === "remaining_shares"}
                      order={lotSort.order}
                      onSort={() => setLotSort((prev) => nextSortState(prev, "remaining_shares", "desc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      剩余（股）
                    </SortableHead>
                    <SortableHead
                      numeric
                      active={lotSort.sort === "remaining_amount"}
                      order={lotSort.order}
                      onSort={() => setLotSort((prev) => nextSortState(prev, "remaining_amount", "desc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      剩余金额
                    </SortableHead>
                  </tr>
                </DataTableHeader>
                <DataTableBody>
                  {lotItems.map((l) => (
                    <DataTableRow
                      key={l.lot_id}
                      className="[&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td]:whitespace-nowrap [&>td:first-child]:text-left"
                    >
                      <td>
                        <SecurityLabel security={l.position.security} />
                      </td>
                      <td>
                        <span className="font-mono text-muted-foreground">
                          {l.trading_date}
                        </span>
                      </td>
                      <td>
                        <span className="font-mono text-body">
                          {shares(l.remaining_shares)}
                        </span>
                      </td>
                      <td>
                        <span className="font-mono font-medium text-foreground">
                          {yuan(l.remaining_amount)}
                        </span>
                      </td>
                    </DataTableRow>
                  ))}
                </DataTableBody>
              </DataTable>
            </div>
          ) : (
            <EmptyState compact title="暂无持仓批次" description="买入成交入账或归属持仓后按买入日逐批展示" />
          )}
          {lots.data && (
            <PaginationBar
              density="compact"
              page={lotPaging.page}
              pageSize={lotPaging.pageSize}
              total={lotTotal}
              itemCount={lotItems.length}
              onPageChange={lotPaging.setPage}
              onPageSizeChange={lotPaging.setPageSize}
              pageSizeOptions={[20, 50, 100]}
            />
          )}
        </Card>

        <Card ref={reservationsView.ref} className="overflow-hidden">
          <CardHeader
            title={
              <>
                在途预占
                {reservations.data && <CountBadge value={activeResCount} tone={activeResCount > 0 ? "live" : undefined} />}
              </>
            }
            hint="在途原单占用的现金与股份"
            aside={
              resItems.length > activeResCount && (
                <Toggle
                  pressed={onlyActiveRes}
                  onPressedChange={setOnlyActiveRes}
                  className="inline-flex h-6 cursor-pointer items-center rounded-md border border-border bg-card px-2 text-2xs font-medium text-muted-foreground transition-colors hover:border-input hover:text-foreground focus-visible:ring-1 focus-visible:ring-ring data-pressed:border-primary data-pressed:bg-primary data-pressed:text-primary-foreground"
                >
                  {onlyActiveRes ? `仅看占用中（${activeResCount}）` : `全部（${resItems.length}）`}
                </Toggle>
              )
            }
          />
          {reservations.isPending && !reservations.data ? (
            <TableSkeleton rows={3} />
          ) : reservations.error && !reservations.data ? (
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
          ) : shownRes.length > 0 ? (
            <div className="max-h-[300px] overflow-auto">
              <DataTable>
                <DataTableHeader>
                  <tr>
                    <DataTableHead className="px-4 first:pl-4 last:pr-4">原单</DataTableHead>
                    <SortableHead
                      numeric
                      active={resSort.sort === "security"}
                      order={resSort.order}
                      onSort={() => setResSort((prev) => nextSortState(prev, "security", "asc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      证券
                    </SortableHead>
                    <SortableHead
                      numeric
                      active={resSort.sort === "cash"}
                      order={resSort.order}
                      onSort={() => setResSort((prev) => nextSortState(prev, "cash", "desc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      现金
                    </SortableHead>
                    <SortableHead
                      numeric
                      active={resSort.sort === "shares"}
                      order={resSort.order}
                      onSort={() => setResSort((prev) => nextSortState(prev, "shares", "desc"))}
                      className="px-4 first:pl-4 last:pr-4"
                    >
                      股份
                    </SortableHead>
                    <DataTableHead numeric className="px-4 first:pl-4 last:pr-4">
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
                        className="[&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td]:whitespace-nowrap [&>td:first-child]:text-left"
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
            </div>
          ) : (
            <EmptyState
              compact
              title={onlyActiveRes ? "当前没有占用中的预占" : "暂无预占记录"}
              description={
                onlyActiveRes
                  ? "可切换为「全部」查看已释放或已消耗的历史预占"
                  : "提交交易计划后，原单在途资金与股份会在此登记"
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
          {reservations.data && (
            <PaginationBar
              density="compact"
              page={resPaging.page}
              pageSize={resPaging.pageSize}
              total={resTotal}
              itemCount={resItems.length}
              onPageChange={resPaging.setPage}
              onPageSizeChange={resPaging.setPageSize}
              pageSizeOptions={[20, 50, 100]}
            />
          )}
        </Card>
      </div>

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
