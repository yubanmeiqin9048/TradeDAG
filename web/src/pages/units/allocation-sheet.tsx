/**
 * 右侧宽屏抽屉：把未分配资产归属到目标交易单元（支持一键带入未分配现金与未分配持仓，固定预览后确认）。
 */
import { Check, Plus, RefreshCw, X } from "lucide-react";
import { useState } from "react";

import { api, type AllocationView, type Unit } from "@/api/resources";
import { SecurityLabel } from "@/components/security-label";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { CopyableId } from "@/components/ui/copy-button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { DEC, isPositiveDecimal } from "@/lib/decimal";
import { beijingDateTime, shares, shortId, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

import {
  Field,
  NEW_LOT,
  reportReconciliation,
  Table,
  type Account,
  type AllocationPreset,
  type BasicPoll,
  type LotDraft,
  type Unassigned,
} from "./shared";

export function AllocationSheet({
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
  account: BasicPoll<Account>;
  unassigned: BasicPoll<Unassigned>;
  onConfirmed: () => void;
}) {
  const open = preset !== null;
  const presetKey = preset ? `${preset.unitId ?? ""}-${JSON.stringify(preset.initialLots ?? [])}` : "closed";

  return (
    <Sheet open={open} onOpenChange={(next) => !next && onClose()}>
      <SheetContent className="w-[min(780px,92vw)]">
        <SheetHeader>
          <SheetTitle>归属未分配资产</SheetTitle>
          <SheetDescription>先生成内容固定的归属预览，确认后现金与持仓批次正式计入目标交易单元。</SheetDescription>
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
  account: BasicPoll<Account>;
  unassigned: BasicPoll<Unassigned>;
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
      <div className="flex items-center gap-2 rounded-lg border bg-inset/50 px-3.5 py-2.5 text-2xs">
        <StepPill index={1} label="填写归属内容" active={step === 1} done={step > 1} />
        <span aria-hidden className="h-px flex-1 bg-border" />
        <StepPill index={2} label="核对固定预览" active={step === 2} done={step > 2} />
        <span aria-hidden className="h-px flex-1 bg-border" />
        <StepPill index={3} label="确认入账" active={step === 3} done={step === 3} />
      </div>

      <div className="grid grid-cols-1 gap-3 rounded-lg border bg-inset/40 p-3.5 sm:grid-cols-[1.2fr_1fr]">
        <Field label="目标交易单元">
          {view ? (
            <div className="flex h-8 items-center gap-2 text-xs font-semibold text-foreground">
              <span>{targetUnit?.config.name ?? resolvedUnitId}</span>
              {targetUnit && (
                <span className="font-mono text-2xs font-normal text-faint">{shortId(targetUnit.unit_id, "U-")}</span>
              )}
            </div>
          ) : (
            <Select
              value={resolvedUnitId || null}
              items={activeUnits.map((u) => ({
                value: u.unit_id,
                label: `${u.config.name}（现金 ${yuan(u.cash)} 元 · 名额 ${u.occupied_holding_quota}/${u.config.max_holdings}）`,
              }))}
              onValueChange={(next) => {
                if (next) setTargetUnitId(next);
              }}
            >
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
        <div className="flex items-center justify-between gap-2 sm:border-l sm:border-border-soft sm:pl-3">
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
              pending={refreshAccount.pending}
              pendingText="采集中…"
              onClick={async () => {
                const result = await refreshAccount.run();
                if (result) {
                  void account.refresh();
                  void unassigned.refresh();
                  reportReconciliation(result);
                }
              }}
            >
              {!refreshAccount.pending && <RefreshCw />}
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
              <CopyableId value={view.allocation_id} prefix="AL-" label="归属编号" />
              <span className="ml-auto text-xs text-muted-foreground">
                归属现金 <b className="font-mono font-semibold text-foreground">{yuan(view.allocation.cash)}</b> 元 ·
                批次 <b className="font-mono font-semibold text-foreground">{view.allocation.lots.length}</b> 个
              </span>
            </div>
            {view.allocation.lots.length > 0 ? (
              <Table
                head={["证券", "股数", "买入日", "买入金额", "费用"]}
                rows={view.allocation.lots.map((l) => [
                  <SecurityLabel key="s" security={l.security} />,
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
                  pending={confirm.pending}
                  pendingText="核对账户中…"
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
                  确认归属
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
                <Button variant="secondary" onClick={onClose}>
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
            <div className="flex flex-wrap items-end gap-3">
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
                <Button size="sm" variant="secondary" className="h-8" onClick={() => setCash(ua.cash ?? "")}>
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
                    className="inline-flex h-6 items-center gap-1 rounded-md border border-border bg-card px-2 font-mono text-2xs text-body transition-colors hover:border-primary/40 hover:bg-primary/8 hover:text-foreground"
                  >
                    <Plus className="size-3" />
                    <SecurityLabel security={h.security} /> · {shares(h.shares)} 股
                  </button>
                ))}
              </div>
            )}

            {lots.length > 0 ? (
              <div className="mt-3 flex flex-col gap-2.5">
                {lots.map((l, i) => (
                  <div key={i} className="rounded-lg border border-border-soft bg-inset/45 p-3">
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
                    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                      <Field label="市场">
                        <Select
                          value={l.market}
                          items={{ SH: "SH（沪市）", SZ: "SZ（深市）" }}
                          onValueChange={(next) => {
                            if (next) setLot(i, { market: next as LotDraft["market"] });
                          }}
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
              <span className="mr-auto text-2xs text-body">归属现金需填写非负十进制数</span>
            ) : !lotsValid ? (
              <span className="mr-auto text-2xs text-body">
                批次需填写 6 位代码、正整数股数、买入日、金额与费用
              </span>
            ) : null}
            <Button variant="ghost" onClick={onClose} disabled={preview.pending}>
              取消
            </Button>
            <Button
              type="submit"
              variant="primary"
              disabled={!valid}
              pending={preview.pending}
              pendingText="生成中…"
            >
              生成预览
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

function StepPill({ index, label, active, done }: { index: number; label: string; active: boolean; done: boolean }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 font-medium",
        active ? "text-foreground" : done ? "text-ok-fg" : "text-faint",
      )}
    >
      <span
        className={cn(
          "grid size-4 place-items-center rounded-full font-mono text-2xs",
          active ? "bg-primary text-primary-foreground" : done ? "bg-ok/20 text-ok-fg" : "bg-overlay/8 text-faint",
        )}
      >
        {done ? <Check className="size-2.5" /> : index}
      </span>
      {label}
    </span>
  );
}
