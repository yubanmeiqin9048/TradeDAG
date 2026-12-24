import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  Archive,
  ArrowDownToLine,
  ArrowUpFromLine,
  Check,
  Edit3,
  Lock,
  LockOpen,
  MoreHorizontal,
  PackageOpen,
  RefreshCw,
  Search,
  ShieldAlert,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import { ACCOUNT_TOPICS, RESOURCE_TOPICS, queryKeys } from "@/api/queries";
import {
  api,
  type ReservationStatus,
  type SetUnitRiskOverride,
  type TradingMode,
  type Unit,
  type UnitConfig,
  type UnitConfigInput,
} from "@/api/resources";
import { EnvironmentPill } from "@/components/environment-pill";
import { SecurityLabel, securityText } from "@/components/security-label";
import { Checkbox } from "@/components/ui/checkbox";
import { CountBadge } from "@/components/ui/count-badge";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { CopyableId } from "@/components/ui/copy-button";
import { Progress } from "@/components/ui/progress";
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
import { RadioGroup, RadioGroupIndicator, RadioGroupItem } from "@/components/ui/radio-group";
import { RefreshButton } from "@/components/ui/refresh-button";
import { toast } from "@/components/ui/toast";
import { Toggle } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { useVisibleOnce } from "@/hooks/use-visible-once";
import { CENT_DEC, compareDecimal, isPositiveDecimal, subtractDecimal, sumDecimal } from "@/lib/decimal";
import { decimal, shares, yuan } from "@/lib/format";
import type { Tone } from "@/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/lib/query";
import { cn } from "@/lib/utils";

import { SimulationPanel } from "./simulation-panel";
import {
  Field,
  Figure,
  RISK_VALIDITY_LABEL,
  TRADING_MODE_META,
  Table,
  TableSkeleton,
  formatPctValue,
  formatSinglePositionPct,
  formatTotalPositionCap,
  type BasicQuery,
  type Unassigned,
} from "./shared";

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
      <DialogContent className="max-w-lg">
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
  const toPctText = (raw: string | number | null | undefined) =>
    raw != null && Number.isFinite(Number(raw)) ? String(Number((Number(raw) * 100).toFixed(2))) : "";
  const [name, setName] = useState(copyFrom ? copyFrom.config.name + " 副本" : initial?.name ?? "");
  const [max, setMax] = useState(String(base?.max_holdings ?? 5));
  const [maxPctText, setMaxPctText] = useState(toPctText(base?.max_single_position_pct));
  const [maxTotalPctText, setMaxTotalPctText] = useState(toPctText(base?.max_total_position_pct ?? "1") || "100");
  const [defaultMode, setDefaultMode] = useState<TradingMode>(base?.default_trading_mode ?? "allow_all");
  const [defaultTotalPctText, setDefaultTotalPctText] = useState(toPctText(base?.default_total_position_pct));
  const [environment, setEnvironment] = useState<Unit["environment"] | "">("");
  const [cash, setCash] = useState("1000000");
  const save = useAction(async (config: UnitConfigInput) => {
    if (action) return action(config);
    if (!environment) return;
    const target = { name: config.name, environment, ...(environment === "simulated" && { initial_cash: cash }) };
    if (copyFrom) return api.copyUnit(copyFrom.unit_id, target);
    return api.createUnit({ ...config, ...target });
  });
  const ready = !!initial || environment === "live" || (environment === "simulated" && CENT_DEC.test(cash));
  const maxN = Number(max);
  const trimmedPct = maxPctText.trim();
  const parsedPct = trimmedPct === "" ? null : Number(trimmedPct);
  const pctValid = parsedPct === null || (Number.isFinite(parsedPct) && parsedPct > 0 && parsedPct <= 100);
  const normalizedPct = parsedPct === null ? null : String(Number((parsedPct / 100).toFixed(4)));

  const trimmedMaxTotal = maxTotalPctText.trim();
  const parsedMaxTotal = trimmedMaxTotal === "" ? Number.NaN : Number(trimmedMaxTotal);
  const maxTotalValid = Number.isFinite(parsedMaxTotal) && parsedMaxTotal > 0 && parsedMaxTotal <= 100;
  const normalizedMaxTotal = maxTotalValid ? String(Number((parsedMaxTotal / 100).toFixed(4))) : "1";

  const trimmedDefaultTotal = defaultTotalPctText.trim();
  const parsedDefaultTotal = trimmedDefaultTotal === "" ? null : Number(trimmedDefaultTotal);
  const defaultTotalValid =
    parsedDefaultTotal === null ||
    (Number.isFinite(parsedDefaultTotal) && parsedDefaultTotal > 0 && parsedDefaultTotal <= (maxTotalValid ? parsedMaxTotal : 100));
  const normalizedDefaultTotal = parsedDefaultTotal === null ? null : String(Number((parsedDefaultTotal / 100).toFixed(4)));

  const valid = name.trim() !== "" && Number.isInteger(maxN) && maxN >= 1 && pctValid && maxTotalValid && defaultTotalValid;
  const initialNormalizedPct =
    initial?.max_single_position_pct != null ? String(Number(initial.max_single_position_pct)) : null;
  const initialMaxTotal = initial ? String(Number(initial.max_total_position_pct)) : "1";
  const initialDefaultTotal =
    initial?.default_total_position_pct != null ? String(Number(initial.default_total_position_pct)) : null;
  const dirty =
    !initial ||
    name.trim() !== initial.name ||
    maxN !== initial.max_holdings ||
    normalizedPct !== initialNormalizedPct ||
    normalizedMaxTotal !== initialMaxTotal ||
    defaultMode !== initial.default_trading_mode ||
    normalizedDefaultTotal !== initialDefaultTotal;

  return (
    <form
      className="flex flex-col gap-3.5"
      onSubmit={async (e) => {
        e.preventDefault();
        const unit = await save.run({
          name: name.trim(),
          max_holdings: maxN,
          max_single_position_pct: normalizedPct,
          max_total_position_pct: normalizedMaxTotal,
          default_trading_mode: defaultMode,
          default_total_position_pct: normalizedDefaultTotal,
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
            placeholder="留空表示不限，例如 30"
            className="font-mono"
          />
        </Field>
        <Field label="最大总仓位上限（%）">
          <Input
            aria-label="最大总仓位上限"
            inputMode="decimal"
            disabled={!!copyFrom}
            value={maxTotalPctText}
            onChange={(e) => setMaxTotalPctText(e.target.value)}
            placeholder="例如 80 或 100"
            className="font-mono"
          />
        </Field>
      </div>

      <div className="flex flex-col gap-1.5">
        <span className="text-2xs text-faint">日初默认交易模式</span>
        <RadioGroup
          aria-label="日初默认交易模式"
          value={defaultMode}
          onValueChange={(next) => {
            if (next === "allow_all" || next === "reduce_only" || next === "paused") {
              setDefaultMode(next);
            }
          }}
          className="grid grid-cols-3 gap-2"
        >
          {(["allow_all", "reduce_only", "paused"] as const).map((mode) => (
            <RadioGroupItem
              key={mode}
              value={mode}
              disabled={!!copyFrom}
              className="flex items-center justify-center rounded-md border px-2 py-2 text-2xs font-medium data-checked:border-primary data-checked:bg-muted data-checked:text-foreground"
            >
              {TRADING_MODE_META[mode].label}
            </RadioGroupItem>
          ))}
        </RadioGroup>
      </div>

      <Field label="日初默认总仓位上限（%，选填）">
        <Input
          aria-label="日初默认总仓位上限"
          inputMode="decimal"
          disabled={!!copyFrom}
          value={defaultTotalPctText}
          onChange={(e) => setDefaultTotalPctText(e.target.value)}
          placeholder="留空表示沿用最大总仓位上限"
          className="font-mono"
        />
        <p className="text-2xs text-faint">跨交易日自动清除盘中锁定与仅当日约束，回落至日初默认状态。</p>
      </Field>

      {!valid && (name !== "" || max !== "" || trimmedPct !== "" || trimmedMaxTotal !== "" || trimmedDefaultTotal !== "") && (
        <p className="text-2xs text-body">
          请填写有效名称、大于等于 1 的持股名额、0 到 100 的最大总仓位上限，且日初默认总仓位不超过最大总仓位上限。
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
  const positions = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.units.positions(id, 200),
      queryFn: (s) => api.positions({ unit_id: id, limit: 200 }, s),
      topics: ACCOUNT_TOPICS,
      enabled: positionsView.visible,
    }),
  );
  const lots = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.units.lots(id, 200),
      queryFn: (s) => api.lots({ unit_id: id, limit: 200 }, s),
      topics: ACCOUNT_TOPICS,
      enabled: lotsView.visible,
    }),
  );
  const reservations = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.units.reservations(id, 200),
      queryFn: (s) => api.reservations({ unit_id: id, limit: 200 }, s),
      topics: RESOURCE_TOPICS,
      enabled: reservationsView.visible,
    }),
  );
  const archive = useAction(api.archiveUnit);
  const clearOverride = useAction(api.clearUnitRiskOverride);
  const clearConstraint = useAction(api.clearUnitRiskConstraint);

  const [editOpen, setEditOpen] = useState(false);
  const [riskOpen, setRiskOpen] = useState(false);
  const [returnOpen, setReturnOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [posSearch, setPosSearch] = useState("");
  const [onlyActiveRes, setOnlyActiveRes] = useState(false);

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
  const filteredPos = useMemo(() => {
    const q = posSearch.trim().toLowerCase();
    if (!q) return posItems;
    return posItems.filter((p) =>
      securityText(p.position.security).toLowerCase().includes(q),
    );
  }, [posItems, posSearch]);

  const lotItems = lots.data?.items ?? [];
  const totalLotAmount = useMemo(() => sumDecimal(lotItems.map((l) => l.remaining_amount)), [lotItems]);

  const resItems = reservations.data?.items ?? [];
  const activeResCount = resItems.filter((r) => r.status === "active").length;
  const shownRes = onlyActiveRes ? resItems.filter((r) => r.status === "active") : resItems;

  const refreshUnitTables = () =>
    refetchAll(
      positionsView.visible && positions,
      lotsView.visible && lots,
      reservationsView.visible && reservations,
    );

  const modeMeta = TRADING_MODE_META[unit.effective_trading_mode];
  const metrics = unit.risk_metrics;
  const isOverweight = metrics?.overweight_pct != null && isPositiveDecimal(metrics.overweight_pct);
  const defaultCapDisplay = unit.config.default_total_position_pct ?? unit.config.max_total_position_pct;

  return (
    <div className="flex min-w-0 flex-none flex-col gap-4">
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-start gap-3 px-[18px] pt-4 pb-3.5">
          <div className="min-w-[180px] flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-lg font-semibold">{unit.config.name}</h2>
              <EnvironmentPill environment={unit.environment} full />
              <Badge tone={modeMeta.tone}>{modeMeta.label}</Badge>
              {unit.manual_override?.locked_today && (
                <Badge tone="live" dot>
                  <Lock className="size-3" />
                  当日锁定
                </Badge>
              )}
              <CopyableId value={id} prefix="U-" label="单元编号" />
              {unit.archived && <Badge>已归档</Badge>}
              {!!unit.blockers.length && <Badge tone="warn">受阻</Badge>}
            </div>
            <p className="mt-1 flex flex-wrap items-center gap-1.5 text-2xs text-faint">
              <Tip content="永久总仓位硬顶；盘中覆写与工作流约束均不能突破此上限。">
                <span className="cursor-default rounded bg-overlay/[.04] px-1.5 py-0.5 font-medium text-muted-foreground">
                  {formatTotalPositionCap(unit.config.max_total_position_pct)}
                </span>
              </Tip>
              <Tip content="单股最大仓位上限仅约束主动买入或加仓；资金分配在交易节点设置。">
                <span className="cursor-default rounded bg-overlay/[.04] px-1.5 py-0.5 font-medium text-muted-foreground">
                  {formatSinglePositionPct(unit.config.max_single_position_pct)}
                </span>
              </Tip>
              <span>· 日初 {TRADING_MODE_META[unit.config.default_trading_mode].label} / {formatPctValue(defaultCapDisplay)}</span>
              <span>· 最多持有 {max} 只</span>
              <span>· 剩余 {freeSlots} 个名额</span>
            </p>
          </div>

          {onCopy && <Button size="sm" variant="secondary" onClick={onCopy}>复制单元</Button>}
          {!unit.archived && (
            <div className="flex flex-none flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary" onClick={() => setRiskOpen(true)}>
                <ShieldAlert />
                调整风控
              </Button>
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

        <div className="grid grid-cols-2 border-t border-border-soft bg-inset/20 sm:grid-cols-5 [&>div]:px-[18px] [&>div]:py-2.5 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <Figure label="生效总仓位上限" value={formatPctValue(unit.effective_total_position_pct)} />
          <Figure label="当前总仓位" value={formatPctValue(metrics?.current_position_pct)} />
          <Figure label="含在途总仓位" value={formatPctValue(metrics?.position_with_open_orders_pct)} />
          <Figure
            label="可增持预算"
            value={metrics?.incrementable_budget != null ? yuan(metrics.incrementable_budget) : "—"}
            unit={metrics?.incrementable_budget != null ? "元" : undefined}
          />
          <Figure
            label="超仓比例"
            value={formatPctValue(metrics?.overweight_pct)}
            emphasis={isOverweight ? "info" : undefined}
          />
        </div>

        {metrics?.valuation_reason && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0 border-border-soft px-[18px] py-2">
            <span className="font-semibold">估值不完整：</span>
            <span className="text-body">{metrics.valuation_reason}</span>
          </Banner>
        )}

        {unit.manual_override && (
          <Banner tone="info" variant="strip" className="flex flex-wrap items-center justify-between gap-2 border-t border-b-0 border-border-soft px-[18px] py-2">
            <div className="min-w-0 text-body">
              <span className="font-semibold">
                {unit.manual_override.locked_today ? "当日人工锁定：" : "当日人工覆写："}
              </span>
              <span>
                {unit.manual_override.trading_mode ? TRADING_MODE_META[unit.manual_override.trading_mode].label : "沿用默认模式"}
                {" · "}
                {unit.manual_override.total_position_pct != null
                  ? `上限 ${formatPctValue(unit.manual_override.total_position_pct)}`
                  : "沿用默认上限"}
                {unit.manual_override.note ? ` · ${unit.manual_override.note}` : ""}
              </span>
            </div>
            {!unit.archived && (
              <Button
                size="sm"
                variant="secondary"
                pending={clearOverride.pending}
                onClick={async () => {
                  if (await clearOverride.run(id)) {
                    toast.success("已解除当日人工锁定", unit.config.name);
                    onChanged();
                  }
                }}
              >
                <LockOpen />
                解除当日锁定
              </Button>
            )}
          </Banner>
        )}

        {unit.risk_constraints.length > 0 && (
          <div className="border-t border-border-soft px-[18px] py-2.5 text-2xs">
            <div className="mb-1.5 font-medium text-muted-foreground">生效的工作流风控约束</div>
            <ul className="flex flex-col gap-1.5">
              {unit.risk_constraints.map((c) => (
                <li
                  key={`${c.workflow_id}-${c.entry_id}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border-soft bg-inset/35 px-2.5 py-1.5"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={TRADING_MODE_META[c.trading_mode].tone}>
                      {TRADING_MODE_META[c.trading_mode].label}
                    </Badge>
                    <span className="font-mono text-body">
                      {c.total_position_pct != null ? `上限 ${formatPctValue(c.total_position_pct)}` : "不收紧上限"}
                    </span>
                    <Badge>{RISK_VALIDITY_LABEL[c.validity]}</Badge>
                    <span className="text-faint">{c.label || `${c.workflow_id} / ${c.entry_id}`}</span>
                    {c.run_id ? (
                      <Link
                        to="/workflows/$workflowId/runs/$runId"
                        params={{ workflowId: c.workflow_id, runId: c.run_id }}
                        className="text-2xs font-medium text-primary hover:underline"
                      >
                        追溯轮次
                      </Link>
                    ) : (
                      <Link
                        to="/workflows/$workflowId"
                        params={{ workflowId: c.workflow_id }}
                        className="text-2xs font-medium text-muted-foreground hover:text-foreground hover:underline"
                      >
                        查看工作流
                      </Link>
                    )}
                  </div>
                  {!unit.archived && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-2 text-2xs"
                      pending={clearConstraint.pending}
                      onClick={async () => {
                        if (await clearConstraint.run(id, c.workflow_id, c.entry_id)) {
                          toast.success("已移除风控约束", c.label || c.workflow_id);
                          onChanged();
                        }
                      }}
                    >
                      移除
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {!!unit.blockers.length && (
          <Banner tone="warn" variant="strip" className="border-t border-b-0 border-border-soft px-[18px] py-2">
            <span className="font-semibold">单元受阻：</span>
            <span className="text-body">{unit.blockers.map((b) => b.message).join("；")}</span>
          </Banner>
        )}

        {(archive.error || clearOverride.error || clearConstraint.error) && (
          <ErrorBanner error={archive.error ?? clearOverride.error ?? clearConstraint.error} className="mx-[18px] mb-3" />
        )}
      </Card>

      {unit.cycle_id && (
        <SimulationPanel unit={unit} cycleId={unit.cycle_id} available={unreservedCash} onChanged={onChanged} />
      )}

      <Card ref={positionsView.ref} className="overflow-hidden">
        <CardHeader
          title={
            <>
              持仓
              {positions.data && <CountBadge value={posItems.length} />}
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
          <Table
            maxHeight="max-h-[340px]"
            head={["证券", "持仓（股）", "可卖（股）", "预占（股）", "成本价（元）"]}
            rows={filteredPos.map((p) => {
              const locked = Math.max(0, p.shares - p.sellable_shares);
              return [
                <SecurityLabel key="s" security={p.position.security} />,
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
                  className={cn("font-mono", p.reserved_shares > 0 ? "font-semibold text-foreground" : "text-faint")}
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
      </Card>

      <div className="space-y-4">
        <Card ref={lotsView.ref} className="overflow-hidden">
          <CardHeader
            title={
              <>
                持仓批次
                {lots.data && <CountBadge value={lotItems.length} />}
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
            <Table
              maxHeight="max-h-[300px]"
              head={["证券", "买入日", "剩余（股）", "剩余金额"]}
              rows={lotItems.map((l) => [
                <SecurityLabel key="s" security={l.position.security} />,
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
            <Table
              maxHeight="max-h-[300px]"
              head={["原单", "证券", "现金", "股份", "状态"]}
              rows={shownRes.map((r) => {
                const [label, tone] = RESERVATION[r.status];
                return [
                  <CopyableId key="o" value={r.order_id} prefix="O-" label="原单编号" />,
                  <SecurityLabel key="s" security={r.position.security} />,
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
        </Card>
      </div>

      <UnitRiskDialog
        open={riskOpen}
        onOpenChange={setRiskOpen}
        unit={unit}
        onDone={(saved) => {
          onChanged();
          toast.success("风控状态已更新", `${saved.config.name} · ${TRADING_MODE_META[saved.effective_trading_mode].label}`);
        }}
      />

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

function UnitRiskDialog({
  open,
  onOpenChange,
  unit,
  onDone,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  unit: Unit;
  onDone: (saved: Unit) => void;
}) {
  const toPctText = (raw: string | number | null | undefined) =>
    raw != null && Number.isFinite(Number(raw)) ? String(Number((Number(raw) * 100).toFixed(2))) : "";
  const [mode, setMode] = useState<TradingMode>(
    unit.manual_override?.trading_mode ?? unit.effective_trading_mode,
  );
  const [capText, setCapText] = useState(
    toPctText(unit.manual_override?.total_position_pct ?? unit.effective_total_position_pct),
  );
  const [lockedToday, setLockedToday] = useState(unit.manual_override?.locked_today ?? true);
  const [note, setNote] = useState(unit.manual_override?.note ?? "");
  const submit = useAction((body: SetUnitRiskOverride) => api.setUnitRisk(unit.unit_id, body));

  const handleOpenChange = (next: boolean) => {
    if (next) {
      setMode(unit.manual_override?.trading_mode ?? unit.effective_trading_mode);
      setCapText(toPctText(unit.manual_override?.total_position_pct ?? unit.effective_total_position_pct));
      setLockedToday(unit.manual_override?.locked_today ?? true);
      setNote(unit.manual_override?.note ?? "");
      submit.reset();
    }
    onOpenChange(next);
  };

  const trimmedCap = capText.trim();
  const parsedCap = trimmedCap === "" ? null : Number(trimmedCap);
  const capValid = parsedCap === null || (Number.isFinite(parsedCap) && parsedCap > 0 && parsedCap <= 100);
  const normalizedCap = parsedCap === null ? null : String(Number((parsedCap / 100).toFixed(4)));
  const hardCapPct = Number((Number(unit.config.max_total_position_pct) * 100).toFixed(2));

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>调整风控状态 · {unit.config.name}</DialogTitle>
          <DialogDescription>
            盘中人工设定默认锁定至当日收盘（屏蔽工作流控仓覆盖，次交易日自动解除）；总仓位上限受永久硬顶（{hardCapPct}%）封顶。
          </DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3.5"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!capValid || submit.pending) return;
            const saved = await submit.run({
              trading_mode: mode,
              total_position_pct: normalizedCap,
              locked_today: lockedToday,
              note: note.trim(),
            });
            if (saved) {
              onOpenChange(false);
              onDone(saved);
            }
          }}
        >
          <div className="flex flex-col gap-1.5">
            <span className="text-2xs text-faint">交易模式</span>
            <RadioGroup
              aria-label="人工交易模式"
              value={mode}
              onValueChange={(next) => {
                if (next === "allow_all" || next === "reduce_only" || next === "paused") {
                  setMode(next);
                }
              }}
              className="grid grid-cols-3 gap-2"
            >
              {(["allow_all", "reduce_only", "paused"] as const).map((item) => (
                <RadioGroupItem
                  key={item}
                  value={item}
                  className="flex items-center justify-center rounded-md border px-2 py-2 text-2xs font-medium data-checked:border-primary data-checked:bg-muted data-checked:text-foreground"
                >
                  {TRADING_MODE_META[item].label}
                </RadioGroupItem>
              ))}
            </RadioGroup>
          </div>

          <Field label="总仓位上限（%，留空沿用日初默认）">
            <Input
              aria-label="人工总仓位上限"
              inputMode="decimal"
              value={capText}
              onChange={(e) => setCapText(e.target.value)}
              placeholder={`1–100（生效时受 ${hardCapPct}% 封顶）`}
              className="font-mono"
            />
          </Field>

          <Label className="flex cursor-pointer items-center gap-2 text-xs font-normal text-body">
            <Checkbox
              aria-label="锁定至当日收盘"
              checked={lockedToday}
              onCheckedChange={(checked) => setLockedToday(checked === true)}
            />
            <span>锁定至当日收盘（屏蔽工作流自动控仓）</span>
          </Label>

          <Field label="备注（选填）">
            <Input
              aria-label="风控备注"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="如 盘中风控减仓"
            />
          </Field>

          {!capValid && (
            <Banner tone="fail" variant="inline">
              总仓位上限须留空或填 0 到 100 之间的数值
            </Banner>
          )}
          {submit.error && <ErrorBanner error={submit.error} />}

          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button type="submit" variant="primary" disabled={!capValid} pending={submit.pending} pendingText="保存中…">
              保存风控
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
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
