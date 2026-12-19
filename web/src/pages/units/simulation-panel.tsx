import { useState } from "react";

import { api, type Unit } from "@/api/resources";
import { PeekLink } from "@/components/quick-peek";
import { SecurityLabel } from "@/components/security-label";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { CENT_DEC, compareDecimal, isPositiveDecimal, signedYuan } from "@/lib/decimal";
import { beijingDateTime, yuan } from "@/lib/format";
import { linkFrom } from "@/lib/return-link";

import { FeeCard } from "./account-panels";
import { ACCOUNT_CHANGES, Field } from "./shared";

export function SimulationPanel({ unit, cycleId, available, onChanged }: {
  unit: Unit;
  cycleId: string;
  available: string;
  onChanged: () => void;
}) {
  const id = unit.unit_id;
  const [offset, setOffset] = useState(0);
  const cycles = usePoll((signal) => api.cycles(id, { offset, limit: 20 }, signal), [id, offset], ACCOUNT_CHANGES);
  const [amount, setAmount] = useState("");
  const [open, setOpen] = useState(false);
  const [initial, setInitial] = useState("1000000");
  const valid = CENT_DEC.test(amount) && isPositiveDecimal(amount);
  const adjust = useAction(api.adjustCash);
  const reset = useAction(api.resetSimulation);
  const resume = useAction(api.resumeSimulation);

  async function changeCash(value: string) {
    if (await adjust.run(id, { cycle_id: cycleId, amount: value })) {
      setAmount("");
      setOffset(0);
      if (!offset) void cycles.refresh();
      onChanged();
    }
  }

  return (
    <Card className="flex flex-col gap-3 pb-3 text-xs">
      <CardHeader title="模拟周期" hint={unit.submission_paused ? "已暂停新委托" : "已实现盈亏扣除交易费用，资金增减单独记录"}
        aside={!unit.archived && (
          <div className="flex flex-wrap gap-2">
            {unit.submission_paused && (
              <Button size="sm" variant="primary" pending={resume.pending} onClick={async () => {
                if (await resume.run(id, { cycle_id: cycleId })) onChanged();
              }}>恢复模拟提交</Button>
            )}
            <Button size="sm" variant="secondary" onClick={() => setOpen(true)}>重置周期</Button>
          </div>
        )}
      />
      {!unit.archived && (
        <div className="flex flex-wrap items-end gap-2 px-4">
          <Field label="调整金额（元）">
            <Input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
          </Field>
          <Button disabled={!valid || adjust.pending} onClick={() => void changeCash(amount)}>追加资金</Button>
          <Button variant="secondary" disabled={!valid || adjust.pending || compareDecimal(amount, available) > 0}
            onClick={() => void changeCash("-" + amount)}>减少资金</Button>
          <span className="py-2 text-muted-foreground">最多可减少 {yuan(available)} 元</span>
        </div>
      )}
      <ErrorBanner error={adjust.error ?? resume.error ?? cycles.error} />
      <div className="divide-y divide-border-soft px-4">
        {cycles.data?.items.map((cycle) => (
          <details key={cycle.cycle_id} open={cycle.cycle_id === cycleId} className="py-2">
            <summary className="cursor-pointer leading-6">
              {beijingDateTime(cycle.started_at)} 至 {cycle.ended_at ? beijingDateTime(cycle.ended_at) : "当前"}
              <span className="ml-3 font-medium">已实现盈亏 {signedYuan(cycle.realized_pnl)} 元</span>
              <span className="block text-muted-foreground">
                初始 {yuan(cycle.initial_cash)} 元 · 净调整 {signedYuan(cycle.net_adjustment)} 元 · 现金 {yuan(cycle.cash)} 元 · 成交 {cycle.trades.length} 笔
              </span>
            </summary>
            <div className="mt-1 mb-1.5 flex flex-wrap items-center gap-3 text-2xs">
              <a
                href={linkFrom(`#/execution?unit_id=${encodeURIComponent(id)}&cycle_id=${encodeURIComponent(cycle.cycle_id)}`)}
                className="font-medium text-foreground hover:underline"
              >
                查看本周期委托
              </a>
              <a
                href={linkFrom(`#/fills?unit_id=${encodeURIComponent(id)}&cycle_id=${encodeURIComponent(cycle.cycle_id)}`)}
                className="font-medium text-foreground hover:underline"
              >
                查看本周期成交
              </a>
            </div>
            <ul className="max-h-52 overflow-y-auto bg-inset/40 px-3 leading-6 tabular-nums">
              {cycle.adjustments.map((entry, index) => (
                <li key={index}>{beijingDateTime(entry.adjusted_at)} · {entry.amount.startsWith("-") ? "减少" : "追加"} {yuan(entry.amount.replace(/^-/, ""))} 元 · 余额 {yuan(entry.balance)} 元</li>
              ))}
              {cycle.trades.map((trade) => (
                <li key={trade.fill_id} className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    {trade.trading_date} · <SecurityLabel security={trade.security} /> · {trade.side === "buy" ? "买入" : "卖出"} {trade.shares} 股 · 成交 {yuan(trade.amount)} 元 · 费用 {yuan(trade.fee)} 元
                  </span>
                  <PeekLink
                    target={{ kind: "order", id: trade.order_id }}
                    fallbackHref={`#/execution/orders/${encodeURIComponent(trade.order_id)}`}
                    className="font-mono text-2xs text-foreground hover:underline"
                  >
                    原单详情
                  </PeekLink>
                </li>
              ))}
            </ul>
          </details>
        ))}
        {(cycles.data?.total ?? 0) > 20 && (
          <div className="flex gap-2 pt-2">
            <Button disabled={!offset} onClick={() => setOffset(offset - 20)}>上一页</Button>
            <Button disabled={offset + 20 >= (cycles.data?.total ?? 0)} onClick={() => setOffset(offset + 20)}>下一页</Button>
          </div>
        )}
        {!unit.archived && unit.fee_rule && (
          <details className="pt-3">
            <summary className="mb-2 cursor-pointer font-medium">单元费用规则</summary>
            <FeeCard key={JSON.stringify(unit.fee_rule)} unitId={id} rule={unit.fee_rule} onSaved={onChanged} />
          </details>
        )}
      </div>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>重置虚拟单元「{unit.config.name}」</DialogTitle>
            <DialogDescription>结束当前周期并终止余单，释放预占。旧计划失效，交易记录保留。新周期开启后空仓，需主动恢复模拟提交。</DialogDescription>
          </DialogHeader>
          <Field label="新周期初始资金（元）">
            <Input inputMode="decimal" value={initial} onChange={(e) => setInitial(e.target.value)} />
          </Field>
          <ErrorBanner error={reset.error} />
          <DialogFooter>
            <Button variant="ghost" onClick={() => setOpen(false)}>取消</Button>
            <Button pending={reset.pending} disabled={!CENT_DEC.test(initial)} onClick={async () => {
              if (await reset.run(id, { cycle_id: cycleId, initial_cash: initial })) {
                setOpen(false);
                onChanged();
              }
            }}>确认重置</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
