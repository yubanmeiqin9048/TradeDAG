/**
 * 右侧宽屏抽屉：补录券商证据（单次补录意图独立生成 evidence_id，结果未知重试沿用同一身份）。
 */
import { Check, Plus, Sparkles, X } from "lucide-react";
import { useMemo, useState } from "react";

import { newCommandKey } from "@/shared/api/client";
import { api, type EvidenceInput, type Order, type Plan } from "@/shared/api/resources";
import { SecurityLabel } from "@/shared/components/security-label";
import { StatusDot } from "@/shared/ui/status-dot";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { CopyableId } from "@/shared/ui/copy-button";
import { DatePicker } from "@/shared/ui/date-range-picker";
import { Input } from "@/shared/ui/input";
import { RadioGroup, RadioGroupIndicator, RadioGroupItem } from "@/shared/ui/radio-group";
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/shared/ui/sheet";
import { toast } from "@/shared/ui/toast";
import { useCommand } from "@/shared/hooks/use-command";
import { DEC, INT, sumDecimal } from "@/shared/lib/decimal";
import { UNKNOWN, formatPrice, shares, shortId, yuan } from "@/shared/lib/format";
import { SIDE } from "@/shared/lib/labels";

import { FACT_META, FACT_ORDER, Field, RECON, SOURCE_PRESETS } from "./helpers";

type FillDraft = { fill_id: string; shares: string; amount: string };

function today(): string {
  return new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" });
}

export function EvidenceSheet({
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

  const validationHint = !source.trim()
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
      resource_rejected: false,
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
      <SheetContent className="w-[min(680px,92vw)]">
        <SheetHeader>
          <div className="flex items-center gap-2">
            <SheetTitle>补录券商证据</SheetTitle>
            <CopyableId value={evidenceId} prefix="E-" label="证据身份" />
          </div>
          <SheetDescription>按券商凭证原文填写；成交编号须保留前导零，未确认项留空即可</SheetDescription>
        </SheetHeader>

        <form onSubmit={(e) => void handleSubmit(e)} className="flex min-h-0 flex-1 flex-col">
          <SheetBody className="flex flex-col gap-5 p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-soft bg-inset px-3.5 py-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono font-semibold text-foreground">{shortId(order.order_id, "O-")}</span>
                {plan && (
                  <>
                    <span className={plan.side === "buy" ? "font-semibold text-buy-fg" : "font-semibold text-sell-fg"}>
                      {SIDE[plan.side]}
                    </span>
                    <SecurityLabel security={plan.position.security} />
                    <span className="text-2xs text-muted-foreground">
                      计划 {shares(plan.shares)} 股 · 限价 {formatPrice(plan.limit_price, plan.position.security)}
                    </span>
                  </>
                )}
              </div>
              <span className="font-mono text-2xs text-faint">
                当前已入账 {shares(order.filled_shares)} 股 · 券商号 {order.external_order_id ?? UNKNOWN}
              </span>
            </div>

            <section>
              <div className="mb-2.5">
                <h3 className="text-xs font-semibold text-foreground">1. 凭证事实</h3>
                <p className="text-xs text-faint">选择本次券商回报、交割单或终端截图所证明的委托状态</p>
              </div>
              <RadioGroup
                aria-label="凭证事实"
                value={fact}
                onValueChange={setFact}
                className="grid grid-cols-2 gap-2 sm:grid-cols-3"
              >
                {FACT_ORDER.map((k) => {
                  const meta = FACT_META[k];
                  return (
                    <RadioGroupItem
                      key={k}
                      value={k}
                      className="group flex flex-col rounded-md border border-border-soft bg-inset/40 px-3 py-2 text-left transition-colors hover:border-input hover:bg-overlay/[.02] data-checked:border-primary data-checked:bg-primary/8 data-checked:ring-1 data-checked:ring-primary/20 data-checked:ring-inset"
                    >
                      <span className="flex w-full items-center gap-1.5">
                        <StatusDot tone={meta.tone} />
                        <span className="text-xs font-medium text-body group-data-checked:text-foreground">
                          {meta.label}
                        </span>
                        <RadioGroupIndicator className="ml-auto">
                          <Check aria-hidden className="size-3.5 text-foreground" />
                        </RadioGroupIndicator>
                      </span>
                      <span className="mt-0.5 text-[11px] leading-snug text-faint">{meta.desc}</span>
                    </RadioGroupItem>
                  );
                })}
              </RadioGroup>
            </section>

            <section className="border-t border-border-soft pt-4">
              <div className="mb-3">
                <h3 className="text-xs font-semibold text-foreground">2. 凭证信息与来源</h3>
                <p className="text-xs text-faint">来源用于审计追溯；若录入逐笔成交明细，必须提供券商委托编号</p>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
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
                  <DatePicker ariaLabel="交易日" value={date} onChange={setDate} />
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
            </section>

            <section className="border-t border-border-soft pt-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-semibold text-foreground">3. 累计数量与金额</h3>
                  <p className="text-xs text-faint">按券商累计口径填写，未知项保持空白</p>
                </div>
                <div className="flex items-center gap-1.5">
                  {plan && (
                    <Button size="sm" variant="ghost" onClick={() => setCumShares(String(plan.shares))}>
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
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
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
            </section>

            <section className="border-t border-border-soft pt-4">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-semibold text-foreground">4. 逐笔成交明细（可选）</h3>
                  <p className="text-xs text-faint">核对通过后将按明细入账；成交编号务必保留券商原文前导零</p>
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
                  <div className="overflow-x-auto">
                    <div className="flex min-w-[380px] flex-col gap-2">
                      <div className="grid grid-cols-[minmax(108px,1fr)_96px_120px_28px] gap-2 px-1 text-[11px] text-faint">
                        <span>成交编号（原文）</span>
                        <span>股数</span>
                        <span>成交金额（元）</span>
                        <span />
                      </div>
                      {fills.map((f, i) => (
                        <div key={i} className="grid grid-cols-[minmax(108px,1fr)_96px_120px_28px] items-center gap-2">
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
                    </div>
                  </div>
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
                <p className="mt-3 rounded-md border border-dashed border-border-soft bg-overlay/[.018] px-3 py-3 text-center text-2xs text-faint">
                  暂未添加逐笔成交明细；若仅补录受理、拒绝或撤单状态，可直接提交。
                </p>
              )}
            </section>

            <ErrorBanner error={save.error} />
          </SheetBody>

          <div className="flex flex-none items-center justify-between gap-3 border-t border-border-soft bg-card px-5 py-3.5">
            <div className="min-w-0 flex-1 text-2xs">
              {validationHint ? (
                <span className="text-body">{validationHint}</span>
              ) : save.uncertain ? (
                <span className="text-body">上次提交结果未知，再次提交将沿用同一证据身份</span>
              ) : (
                <span className="text-faint">提交后将立即触发原单核对与状态刷新</span>
              )}
            </div>
            <div className="flex flex-none items-center gap-2">
              <Button variant="ghost" disabled={save.pending} onClick={() => onOpenChange(false)}>
                取消
              </Button>
              <Button
                type="submit"
                variant="primary"
                disabled={!valid}
                pending={save.pending}
                pendingText="提交中…"
              >
                {save.uncertain ? "按原身份重试" : "提交证据"}
              </Button>
            </div>
          </div>
        </form>
      </SheetContent>
    </Sheet>
  );
}
