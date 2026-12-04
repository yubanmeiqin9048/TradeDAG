/**
 * 交易单元：顶部账户概览（账户快照、未分配资产、待核对差异）；单元列表与创建；
 * 选中单元的配置、持仓、持仓批次、预占；把未分配资产归属到单元（预览后确认）。
 * 列表底部两个账户级条目：未分配资产、A 股交易费用（对本账户所有交易单元生效）。
 */
import { Archive, Plus, RefreshCw, X } from "lucide-react";
import { useState, type ReactNode } from "react";

import type { ApiError } from "@/api/client";
import { api, type AllocationView, type FeeRule, type Unit, type UnitConfig } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { beijingDateTime, beijingTime, decimal, shares, shortId, yuan } from "@/lib/format";
import { cn } from "@/lib/utils";

type Account = Awaited<ReturnType<typeof api.account>>;
type Unassigned = Awaited<ReturnType<typeof api.unassigned>>;
type Poll<T> = { data: T | undefined; error: ApiError | undefined; loading: boolean; refresh: () => void };

/** 左侧列表里「未分配资产」条目的选中值。 */
const UNASSIGNED = "__unassigned__";
/** 左侧列表里「A 股交易费用」条目的选中值。 */
const FEE = "__fee__";

/** 账户级条目的按钮样式。 */
const entryClass = (active: boolean) =>
  cn(
    "block w-full border-b border-border-soft bg-overlay/[.012] px-4 py-2.5 text-left transition-colors hover:bg-overlay/[.03]",
    active && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
  );

const ALLOCATION: Record<UnitConfig["allocation"], string> = {
  equal_batch: "同批等额",
  remaining_slots: "按剩余名额",
};

const RESERVATION: Record<"active" | "released" | "consumed", [string, "live" | "mute" | "ok"]> = {
  active: ["占用中", "live"],
  released: ["已释放", "mute"],
  consumed: ["已消耗", "ok"],
};

export function UnitsPage() {
  const units = usePoll((s) => api.units({ limit: 200 }, s), []);
  const account = usePoll((s) => api.account(s), []);
  const unassigned = usePoll((s) => api.unassigned(s), []);
  const fee = usePoll((s) => api.feeRule(s), []);
  const [selected, setSelected] = useState<string>();
  const [creating, setCreating] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const all = units.data?.items ?? [];
  const list = all.filter((u) => showArchived || !u.archived);
  const viewingUnassigned = selected === UNASSIGNED;
  const viewingFee = selected === FEE;
  const current = viewingUnassigned || viewingFee ? undefined : (all.find((u) => u.unit_id === selected) ?? list[0]);
  const ua = unassigned.data;
  // 未配置时后端返回 missing_input：给空表单，允许首次配置。
  const feeMissing = !fee.data && fee.error?.problem.code === "missing_input";

  return (
    <div className="flex flex-col gap-4 px-6 py-5">
    <AccountStrip account={account} unassigned={unassigned} />
    {/* 两栏等高：左栏拉伸到右栏详情的高度，账户级条目沉底，与右栏底边对齐 */}
    <div className="grid grid-cols-[340px_minmax(0,1fr)] items-stretch gap-4">
      <Card className="flex flex-col overflow-hidden">
        <CardHeader
          title={
            <>
              交易单元
              <span className="inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] border bg-overlay/5 px-1.5 text-2xs font-medium text-muted-foreground">
                {list.length}
              </span>
            </>
          }
          hint="每个单元独立核算现金、持仓与名额"
          aside={
            <Button size="sm" onClick={() => setCreating(true)} disabled={creating}>
              <Plus />
              新建
            </Button>
          }
        />
        {creating && (
          <div className="border-b bg-inset/60 px-4 py-3">
            <ConfigForm
              submitLabel="创建单元"
              action={api.createUnit}
              onCancel={() => setCreating(false)}
              onDone={(u) => {
                setCreating(false);
                setSelected(u.unit_id);
                units.refresh();
              }}
            />
          </div>
        )}
        <ul>
          {list.map((u) => (
            <li key={u.unit_id}>
              <button
                onClick={() => setSelected(u.unit_id)}
                aria-current={current?.unit_id === u.unit_id || undefined}
                className={cn(
                  "block w-full border-b border-border-soft px-4 py-3 text-left transition-colors hover:bg-overlay/[.02]",
                  current?.unit_id === u.unit_id && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                )}
              >
                <div className="flex items-center gap-2">
                  <span className="truncate text-xs font-semibold">{u.config.name}</span>
                  {u.archived && <Badge>已归档</Badge>}
                  {!!u.blockers.length && <Badge tone="warn">受阻</Badge>}
                  <span className="ml-auto text-2xs text-faint">
                    名额 <b className="font-medium text-body">{u.occupied_slots}/{u.config.max_holdings}</b>
                  </span>
                </div>
                <div className="mt-1 flex justify-between text-2xs text-faint">
                  <span>现金 <b className="font-semibold text-foreground">{yuan(u.cash)}</b></span>
                  <span>预占 <b className="font-semibold text-foreground">{yuan(u.reserved_cash)}</b></span>
                </div>
              </button>
            </li>
          ))}
        </ul>
        <Status poll={units} empty={creating ? "填写上方表单创建第一个单元" : "尚无交易单元，点击右上角新建"} count={list.length} />
        {!!list.length && (
          <div className="flex justify-between px-4 py-2.5 text-2xs text-faint">
            <span>
              共 <b className="font-medium text-body">{list.length}</b> 个单元
              {!!list.filter((u) => u.blockers.length).length && (
                <span className="text-warn-fg"> · {list.filter((u) => u.blockers.length).length} 个受阻</span>
              )}
            </span>
            <span>
              名额合计{" "}
              <b className="font-medium text-body">
                {list.reduce((n, u) => n + u.occupied_slots, 0)}/{list.reduce((n, u) => n + u.config.max_holdings, 0)}
              </b>
            </span>
          </div>
        )}
        {all.some((u) => u.archived) && (
          <label className="flex items-center gap-2 px-4 py-2.5 text-2xs text-faint">
            <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
            显示已归档单元
          </label>
        )}
        <div className="mt-auto border-y border-border-soft px-4 pb-1.5 pt-3 text-2xs font-medium text-faint">账户级</div>
        <button onClick={() => setSelected(UNASSIGNED)} aria-current={viewingUnassigned || undefined} className={entryClass(viewingUnassigned)}>
          <div className="flex items-center gap-2">
            <span className="text-xs font-medium text-body">未分配资产</span>
            {!!ua?.differences.length && <Badge tone="warn">待核对</Badge>}
            <span className="ml-auto text-2xs text-faint">
              现金 <b className="font-semibold text-foreground">{ua ? yuan(ua.cash) : "—"}</b>
              {" · "}持仓 <b className="font-medium text-body">{ua ? ua.holdings.length : "—"}</b> 只
            </span>
          </div>
        </button>
        <button onClick={() => setSelected(FEE)} aria-current={viewingFee || undefined} className={entryClass(viewingFee)}>
          <div className="flex items-center gap-2">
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
      </Card>

      {viewingUnassigned ? (
        <div className="flex min-w-0 flex-col gap-4">
          <UnassignedDetail account={account} unassigned={unassigned} />
          <ExternalTrades units={all} />
        </div>
      ) : viewingFee ? (
        fee.data || feeMissing ? (
          <FeeCard key={JSON.stringify(fee.data ?? null)} rule={fee.data} onSaved={fee.refresh} />
        ) : (
          <Card>
            <CardHeader title="A 股交易费用" />
            <Status poll={fee} empty="尚无 A 股交易费用" count={undefined} />
          </Card>
        )
      ) : current ? (
        <UnitDetail key={current.unit_id} unit={current} account={account} unassigned={unassigned} onChanged={units.refresh} />
      ) : (
        <Card className="grid h-64 place-items-center text-xs text-faint">
          {units.loading ? "读取中…" : "创建单元后，在这里查看持仓、批次与预占"}
        </Card>
      )}
    </div>
    </div>
  );
}

function ExternalTrades({ units }: { units: Unit[] }) {
  const [offset, setOffset] = useState(0);
  const trades = usePoll((signal) => api.externalTrades({ offset, limit: 50 }, signal), [offset]);
  return (
    <Card>
      <CardHeader title="人工成交归属" hint="费用按账户 A 股交易费用规则累计计算，非券商实际收费；每笔分摊入账后固定" />
      <Table head={["成交时间 / 编号", "证券 / 方向", "归属", "股数", "金额", "规则计算费用", "现金变化"]} rows={
        (trades.data?.items ?? []).flatMap((trade) => trade.allocations.map((part) => [
          `${beijingDateTime(trade.occurred_at)} / ${trade.fill_id}`,
          `${trade.security.market}${trade.security.code} ${trade.side === "buy" ? "买入" : "卖出"}`,
          part.unit_id ? (units.find((unit) => unit.unit_id === part.unit_id)?.config.name ?? part.unit_id) : "未分配",
          shares(part.shares), yuan(part.amount), yuan(part.calculated_fee), yuan(part.cash_delta),
        ]))
      } />
      <Status poll={trades} empty="尚无已核对入账的人工成交" count={trades.data?.items.length} />
      <div className="flex justify-end gap-2 p-3">
        <Button size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>上一页</Button>
        <Button size="sm" disabled={!trades.data || offset + 50 >= trades.data.total} onClick={() => setOffset(offset + 50)}>下一页</Button>
      </div>
    </Card>
  );
}

/** 账户概览：账户快照与未分配资产的数字，有待核对差异时整条提示。 */
function AccountStrip({ account, unassigned }: { account: Poll<Account>; unassigned: Poll<Unassigned> }) {
  const refresh = useCommand(api.refreshAccount);
  const a = account.data;
  const u = unassigned.data;
  const expired = a ? Date.now() - new Date(a.received_at).getTime() > 5000 : false;
  const missing = account.error && account.error.problem.code !== "not_found" ? account.error.problem.message : "尚无账户快照";
  return (
    <Card>
      <div className="flex items-stretch">
        <div className="grid min-w-0 flex-1 grid-cols-5 [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <Figure label="账户可用现金" value={a ? yuan(a.available_cash) : "—"} unit={a && "元"} />
          <Figure label="账户冻结现金" value={a ? yuan(a.frozen_cash) : "—"} unit={a && "元"} />
          <Figure label="账户持仓" value={a ? String(a.holdings.length) : "—"} unit={a && "只"} />
          <Figure label="未分配现金" value={u ? yuan(u.cash) : "—"} unit={u && "元"} />
          <Figure label="未分配持仓" value={u ? String(u.holdings.length) : "—"} unit={u && "只"} />
        </div>
        <div className="flex flex-none items-center gap-3.5 border-l border-border-soft px-[18px] py-3">
          <div className="text-right text-2xs text-faint">
            <div className="flex items-center justify-end gap-1.5">
              <span>账户快照 · 下单终端</span>
              {expired && <Badge tone="warn">已过期</Badge>}
            </div>
            <span className="mt-1 block">
              {a ? (
                <span className="text-body">采集于 {beijingDateTime(a.received_at)}</span>
              ) : account.loading ? (
                "读取中…"
              ) : (
                <span className="text-warn-fg">{missing}</span>
              )}
            </span>
          </div>
          <Button
            size="sm"
            disabled={refresh.pending}
            onClick={async () => {
              if (await refresh.run()) {
                account.refresh();
                unassigned.refresh();
              }
            }}
          >
            <RefreshCw className={refresh.pending ? "animate-spin" : undefined} />
            {refresh.pending ? "采集中…" : "刷新账户"}
          </Button>
        </div>
      </div>
      {refresh.error && <ErrorLine error={refresh.error} className="mx-[18px] mb-3" />}
      {!!u?.differences.length && (
        <div className="border-t border-warn/25 bg-warn/8 px-[18px] py-2 text-2xs">
          <span className="font-semibold text-warn-fg">待核对差异 · 受影响交易不得继续：</span>
          <span className="text-body">{u.differences.join("；")}</span>
        </div>
      )}
    </Card>
  );
}

/** 选中「未分配资产」时的右侧：未分配持仓与账户快照持仓。 */
function UnassignedDetail({ account, unassigned }: { account: Poll<Account>; unassigned: Poll<Unassigned> }) {
  const a = account.data;
  const u = unassigned.data;
  const holdingRows = (rows: Account["holdings"]) =>
    rows.map((h) => [<Sec key="s" m={h.security.market} c={h.security.code} />, shares(h.shares), shares(h.sellable_shares)]);
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card>
        <CardHeader
          title="未分配资产"
          hint="尚未分到任何交易单元的现金与持仓；选中单元后用「归属未分配资产」计入"
          aside={u && `未分配现金 ${yuan(u.cash)} 元`}
        />
        <Table head={["证券", "持仓（股）", "可卖（股）"]} rows={holdingRows(u?.holdings ?? [])} />
        <Status poll={unassigned} empty="没有未分配持仓" count={u?.holdings.length} />
      </Card>
      <Card>
        <CardHeader title="账户持仓" hint="下单终端最近一次账户快照" aside={a && `收到于 ${beijingDateTime(a.received_at)}`} />
        <Table head={["证券", "持仓（股）", "可卖（股）"]} rows={holdingRows(a?.holdings ?? [])} />
        <Status poll={account} empty={a ? "账户无持仓" : "尚无账户快照"} count={a?.holdings.length} />
      </Card>
    </div>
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
  action: (key: string, config: UnitConfig) => Promise<Unit>;
  onDone: (unit: Unit) => void;
  onCancel?: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [max, setMax] = useState(String(initial?.max_holdings ?? 5));
  const [allocation, setAllocation] = useState<UnitConfig["allocation"]>(initial?.allocation ?? "equal_batch");
  const save = useCommand(action);
  const maxN = Number(max);
  const valid = name.trim() !== "" && Number.isInteger(maxN) && maxN >= 1;
  const dirty =
    !initial || name.trim() !== initial.name || maxN !== initial.max_holdings || allocation !== initial.allocation;

  return (
    <form
      className="flex flex-col gap-2.5"
      onSubmit={async (e) => {
        e.preventDefault();
        const unit = await save.run({ name: name.trim(), max_holdings: maxN, allocation });
        if (unit) onDone(unit);
      }}
    >
      <div className="grid grid-cols-[1fr_96px] gap-2">
        <Field label="名称">
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="如 单元A" autoFocus={!initial} />
        </Field>
        <Field label="持股名额">
          <Input inputMode="numeric" value={max} onChange={(e) => setMax(e.target.value)} className="font-mono" />
        </Field>
      </div>
      <Field label="资金分配方式">
        <div className="grid grid-cols-2 gap-1 rounded-md border bg-inset p-0.5">
          {(Object.keys(ALLOCATION) as UnitConfig["allocation"][]).map((k) => (
            <button
              key={k}
              type="button"
              aria-pressed={allocation === k}
              onClick={() => setAllocation(k)}
              className={cn(
                "h-7 rounded-[5px] text-2xs text-muted-foreground transition-colors",
                allocation === k && "bg-secondary font-medium text-foreground shadow-[inset_0_0_0_1px_var(--input)]",
              )}
            >
              {ALLOCATION[k]}
            </button>
          ))}
        </div>
      </Field>
      <ErrorLine error={save.error} />
      <div className="flex justify-end gap-2">
        {onCancel && (
          <Button variant="ghost" onClick={onCancel}>
            取消
          </Button>
        )}
        <Button type="submit" variant="primary" disabled={!valid || !dirty || save.pending}>
          {save.pending ? "保存中…" : submitLabel}
        </Button>
      </div>
    </form>
  );
}

function UnitDetail({
  unit,
  account,
  unassigned,
  onChanged,
}: {
  unit: Unit;
  account: Poll<Account>;
  unassigned: Poll<Unassigned>;
  onChanged: () => void;
}) {
  const id = unit.unit_id;
  const positions = usePoll((s) => api.positions({ unit_id: id, limit: 200 }, s), [id]);
  const lots = usePoll((s) => api.lots({ unit_id: id, limit: 200 }, s), [id]);
  const reservations = usePoll((s) => api.reservations({ unit_id: id, limit: 200 }, s), [id]);
  const archive = useCommand(api.archiveUnit);
  const [editing, setEditing] = useState(false);
  const update = (key: string, config: UnitConfig) => api.updateUnit(key, id, config);
  const max = unit.config.max_holdings;

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card>
        <div className="flex items-start gap-4 px-[18px] pt-4 pb-3.5">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h2 className="truncate text-lg font-semibold">{unit.config.name}</h2>
              <span className="font-mono text-2xs text-faint" title={id}>
                {shortId(id, "U-")}
              </span>
              {unit.archived && <Badge>已归档</Badge>}
            </div>
            <p className="mt-0.5 text-2xs text-faint">
              {ALLOCATION[unit.config.allocation]} · 最多持有 {max} 只
            </p>
          </div>
          {!unit.archived && (
            <div className="ml-auto flex gap-2">
              <Button size="sm" onClick={() => setEditing((v) => !v)}>
                {editing ? "收起" : "修改配置"}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={archive.pending}
                onClick={async () => {
                  if (!window.confirm(`归档「${unit.config.name}」？归档后不再生成新计划。`)) return;
                  if (await archive.run(id)) onChanged();
                }}
              >
                <Archive />
                归档
              </Button>
            </div>
          )}
        </div>
        {editing && (
          <div className="border-t bg-inset/60 px-[18px] py-3">
            <ConfigForm
              initial={unit.config}
              submitLabel="保存配置"
              action={update}
              onCancel={() => setEditing(false)}
              onDone={() => {
                setEditing(false);
                onChanged();
              }}
            />
          </div>
        )}
        <div className="grid grid-cols-4 border-t [&>div]:px-[18px] [&>div]:py-3 [&>div+div]:border-l [&>div+div]:border-border-soft">
          <Figure label="现金" value={yuan(unit.cash)} unit="元" />
          <Figure label="预占现金" value={yuan(unit.reserved_cash)} unit="元" />
          <Figure label="已用名额" value={`${unit.occupied_slots}/${max}`} />
          <div>
            <span className="block text-2xs text-faint">名额占用</span>
            <div className="mt-2.5 grid gap-[3px]" style={{ gridTemplateColumns: `repeat(${Math.max(max, 1)}, 1fr)` }}>
              {Array.from({ length: max }, (_, i) => (
                <i key={i} className={cn("h-[5px] rounded-sm bg-slot", i < unit.occupied_slots && "bg-primary")} />
              ))}
            </div>
          </div>
        </div>
        {!!unit.blockers.length && (
          <div className="border-t border-warn/25 bg-warn/8 px-[18px] py-2 text-2xs text-warn-fg">
            受阻：{unit.blockers.join("；")}
          </div>
        )}
        <ErrorLine error={archive.error} className="mx-[18px] mb-3" />
      </Card>

      <Card>
        <CardHeader title="持仓" aside={positions.data && `读取于 ${beijingTime(positions.data.refreshed_at)}`} />
        <Table
          head={["证券", "持仓（股）", "可卖（股）", "预占（股）", "成本价"]}
          rows={(positions.data?.items ?? []).map((p) => [
            <Sec key="s" m={p.position.security.market} c={p.position.security.code} />,
            shares(p.shares),
            shares(p.sellable_shares),
            shares(p.reserved_shares),
            decimal(p.cost_price, 3),
          ])}
        />
        <Status poll={positions} empty="该单元暂无持仓" count={positions.data?.items.length} />
      </Card>

      <div className="grid grid-cols-2 gap-4">
        <Card>
          <CardHeader title="持仓批次" hint="按买入成交日分批，决定可卖与成本" />
          <Table
            head={["证券", "买入日", "剩余（股）", "剩余金额"]}
            rows={(lots.data?.items ?? []).map((l) => [
              <Sec key="s" m={l.position.security.market} c={l.position.security.code} />,
              l.trading_date,
              shares(l.remaining_shares),
              yuan(l.remaining_amount),
            ])}
          />
          <Status poll={lots} empty="暂无持仓批次" count={lots.data?.items.length} />
        </Card>
        <Card>
          <CardHeader title="预占" hint="在途原单占用的现金与股份" />
          <Table
            head={["原单", "证券", "现金", "股份", "状态"]}
            rows={(reservations.data?.items ?? []).map((r) => {
              const [label, tone] = RESERVATION[r.status];
              return [
                <span key="o" className="font-mono">{shortId(r.order_id, "O-")}</span>,
                <Sec key="s" m={r.position.security.market} c={r.position.security.code} />,
                yuan(r.cash),
                shares(r.shares),
                <Badge key="b" tone={tone}>{label}</Badge>,
              ];
            })}
          />
          <Status poll={reservations} empty="暂无预占" count={reservations.data?.items.length} />
        </Card>
      </div>

      {!unit.archived && <AllocationCard unitId={id} account={account} unassigned={unassigned} onConfirmed={() => (onChanged(), positions.refresh(), lots.refresh())} />}
    </div>
  );
}

type LotDraft = { market: "SH" | "SZ"; code: string; shares: string; bought: string; amount: string; fee: string };
const NEW_LOT: LotDraft = { market: "SH", code: "", shares: "", bought: "", amount: "", fee: "" };
const DEC = /^\d+(\.\d+)?$/;

/** 把未分配资产归属到本单元：先生成固定内容的预览，确认后生效。 */
function AllocationCard({
  unitId,
  account,
  unassigned,
  onConfirmed,
}: {
  unitId: string;
  account: Poll<Account>;
  unassigned: Poll<Unassigned>;
  onConfirmed: () => void;
}) {
  const preview = useCommand(api.previewAllocation);
  const confirm = useCommand(api.confirmAllocation);
  const [cash, setCash] = useState("");
  const [lots, setLots] = useState<LotDraft[]>([]);
  const [view, setView] = useState<AllocationView>();

  const snapshot = account.data?.account_snapshot_id;
  const lotsValid = lots.every(
    (l) => /^\d{6}$/.test(l.code) && /^\d+$/.test(l.shares) && Number(l.shares) > 0 && /^\d{4}-\d{2}-\d{2}$/.test(l.bought) && DEC.test(l.amount) && DEC.test(l.fee),
  );
  const valid = !!snapshot && DEC.test(cash.trim() || "0") && lotsValid && (Number(cash || 0) > 0 || lots.length > 0);
  const setLot = (i: number, patch: Partial<LotDraft>) => setLots(lots.map((l, j) => (j === i ? { ...l, ...patch } : l)));

  return (
    <Card>
      <CardHeader
        title="归属未分配资产"
        hint="先生成预览，预览内容固定；确认后现金与持仓批次计入本单元"
        aside={unassigned.data && `未分配现金 ${yuan(unassigned.data.cash)} 元`}
      />
      {!snapshot ? (
        <p className="px-4 py-5 text-center text-2xs text-faint">
          {account.loading ? "读取账户…" : <span className="text-warn-fg">需要账户快照：{account.error?.problem.message ?? "尚无账户快照"}</span>}
        </p>
      ) : view ? (
        <div className="px-4 py-3">
          <div className="flex items-center gap-2">
            <Badge tone={view.status === "confirmed" ? "ok" : "warn"} dot>
              {view.status === "confirmed" ? "已确认" : "预览 · 待确认"}
            </Badge>
            <span className="font-mono text-2xs text-faint">{shortId(view.allocation_id, "AL-")}</span>
            <span className="ml-auto text-xs">
              现金 <b className="font-semibold">{yuan(view.allocation.cash)}</b> 元 · 批次 {view.allocation.lots.length} 个
            </span>
          </div>
          <Table
            head={["证券", "股数", "买入日", "金额", "费用"]}
            rows={view.allocation.lots.map((l) => [
              <Sec key="s" m={l.security.market} c={l.security.code} />,
              shares(l.shares),
              l.bought,
              yuan(l.amount),
              yuan(l.fee),
            ])}
          />
          <ErrorLine error={confirm.error} className="mt-3" />
          <div className="mt-3 flex justify-end gap-2">
            {view.status === "preview" ? (
              <>
                <Button variant="ghost" onClick={() => (setView(undefined), confirm.reset())}>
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
                      unassigned.refresh();
                    }
                  }}
                >
                  {confirm.pending ? "确认中…" : "确认归属"}
                </Button>
              </>
            ) : (
              <Button onClick={() => (setView(undefined), setCash(""), setLots([]), preview.reset(), confirm.reset())}>
                再分配一笔
              </Button>
            )}
          </div>
        </div>
      ) : (
        <form
          className="px-4 py-3"
          onSubmit={async (e) => {
            e.preventDefault();
            const result = await preview.run({
              unit_id: unitId,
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
          <Field label="现金（元）">
            <Input inputMode="decimal" className="w-48 font-mono" placeholder="0.00" value={cash} onChange={(e) => setCash(e.target.value)} />
          </Field>
          <div className="mt-3 flex items-center justify-between">
            <span className="text-2xs text-faint">持仓批次（买入金额与费用需与成交记录一致）</span>
            <Button size="sm" variant="ghost" onClick={() => setLots([...lots, NEW_LOT])}>
              <Plus />
              添加批次
            </Button>
          </div>
          {lots.map((l, i) => (
            <div key={i} className="mt-2 grid grid-cols-[72px_96px_88px_124px_1fr_1fr_28px] items-center gap-1.5">
              <select
                aria-label="市场"
                className="h-8 rounded-md border border-input bg-inset px-1.5 text-xs"
                value={l.market}
                onChange={(e) => setLot(i, { market: e.target.value as LotDraft["market"] })}
              >
                <option value="SH">SH</option>
                <option value="SZ">SZ</option>
              </select>
              <Input aria-label="代码" placeholder="代码" className="font-mono" value={l.code} onChange={(e) => setLot(i, { code: e.target.value.trim() })} />
              <Input aria-label="股数" placeholder="股数" inputMode="numeric" className="font-mono" value={l.shares} onChange={(e) => setLot(i, { shares: e.target.value.trim() })} />
              <Input aria-label="买入日" type="date" value={l.bought} onChange={(e) => setLot(i, { bought: e.target.value })} />
              <Input aria-label="买入金额" placeholder="金额（元）" inputMode="decimal" className="font-mono" value={l.amount} onChange={(e) => setLot(i, { amount: e.target.value })} />
              <Input aria-label="费用" placeholder="费用（元）" inputMode="decimal" className="font-mono" value={l.fee} onChange={(e) => setLot(i, { fee: e.target.value })} />
              <button
                type="button"
                aria-label="移除批次"
                className="grid size-7 place-items-center rounded-md text-faint hover:bg-overlay/5 hover:text-foreground"
                onClick={() => setLots(lots.filter((_, j) => j !== i))}
              >
                <X className="size-3.5" />
              </button>
            </div>
          ))}
          <ErrorLine error={preview.error} className="mt-3" />
          <div className="mt-3 flex items-center justify-end gap-2">
            {!lotsValid && <span className="mr-auto text-2xs text-warn-fg">批次需填写 6 位代码、正整数股数、买入日、金额与费用</span>}
            <Button type="submit" variant="primary" disabled={!valid || preview.pending}>
              {preview.pending ? "生成中…" : "生成预览"}
            </Button>
          </div>
        </form>
      )}
    </Card>
  );
}

const FEE_FIELDS: [keyof FeeRule, string, string, string][] = [
  ["commission_rate", "佣金费率", "买卖双向 · 小数", "如 0.00025"],
  ["minimum_commission", "最低佣金（元）", "每笔委托", "如 5"],
  ["transfer_fee_rate", "过户费率", "买卖双向 · 小数", "如 0.00001"],
  ["stamp_tax_rate", "印花税率", "仅卖出 · 小数", "如 0.0005"],
];

const EMPTY_FEE: FeeRule = { commission_rate: "", minimum_commission: "", transfer_fee_rate: "", stamp_tax_rate: "" };

/** A 股交易费用：账户级，对本账户所有交易单元生效。 */
function FeeCard({ rule, onSaved }: { rule: FeeRule | undefined; onSaved: () => void }) {
  const base = rule ?? EMPTY_FEE;
  const [draft, setDraft] = useState<FeeRule>(base);
  const save = useCommand(api.saveFeeRule);
  const dirty = FEE_FIELDS.some(([k]) => draft[k].trim() !== base[k]);
  const valid = FEE_FIELDS.every(([k]) => DEC.test(draft[k].trim()));

  return (
    <Card>
      <CardHeader
        title="A 股交易费用"
        hint="对本账户所有交易单元生效；用于预估与成交入账，按原单累计成交金额计算、各项分别四舍五入到分"
        aside={!rule && <Badge tone="warn">未配置</Badge>}
      />
      <form
        className="px-4 py-3"
        onSubmit={async (e) => {
          e.preventDefault();
          const body = Object.fromEntries(FEE_FIELDS.map(([k]) => [k, draft[k].trim()])) as FeeRule;
          if (await save.run(body)) onSaved();
        }}
      >
        <div className="grid grid-cols-2 gap-x-4 gap-y-2.5 xl:grid-cols-4">
          {FEE_FIELDS.map(([k, label, hint, example]) => (
            <label key={k} className="flex flex-col gap-1">
              <span className="flex justify-between text-2xs text-faint">
                {label}
                <span>{hint}</span>
              </span>
              <Input
                inputMode="decimal"
                className="font-mono"
                placeholder={example}
                value={draft[k]}
                onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
              />
            </label>
          ))}
        </div>
        <ErrorLine error={save.error} className="mt-3" />
        <div className="mt-3 flex items-center justify-end gap-2">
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
  );
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  if (!rows.length) return null;
  return (
    <div className="overflow-auto">
      <table className="w-full text-xs">
        <thead>
          <tr className="text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:bg-overlay/[.014] [&>th]:px-4 [&>th]:font-medium [&>th]:text-right [&>th:first-child]:text-left">
            {head.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-border-soft last:border-b-0 [&>td]:h-9 [&>td]:px-4 [&>td]:text-right [&>td:first-child]:text-left">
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

function Sec({ m, c }: { m: string; c: string }) {
  return (
    <span className="font-mono text-body">
      {m}
      {c}
    </span>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </label>
  );
}

function Figure({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <div className="min-w-0">
      <span className="block text-2xs text-faint">{label}</span>
      <b className="mt-0.5 block truncate text-[15px] font-semibold">
        {value}
        {unit && <em className="ml-0.5 text-2xs font-normal text-faint not-italic">{unit}</em>}
      </b>
    </div>
  );
}

/** 空集与读取失败分开表达。 */
function Status({ poll, empty, count }: { poll: { error: ApiError | undefined; loading: boolean }; empty: string; count: number | undefined }) {
  if (count) return null;
  const text = poll.loading ? "读取中…" : poll.error ? <span className="text-warn-fg">{poll.error.problem.message}</span> : empty;
  return <p className="px-4 py-5 text-center text-2xs text-faint">{text}</p>;
}

function ErrorLine({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  return (
    <p role="alert" className={cn("rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg", className)}>
      {error.problem.code === "commit_unknown" ? "未收到回应，结果未知。再次操作会沿用同一身份。" : error.problem.message}
    </p>
  );
}
