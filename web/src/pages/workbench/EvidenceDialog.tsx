import { useEffect, useState } from "react";
import { api, newKey } from "../../api/client";
import type { Order, OrderEvidenceInput } from "../../api/types";
import { EVIDENCE_FACT_LABELS } from "../../api/types";
import { useCommand } from "../../lib/useAsync";
import { formatDate } from "../../lib/format";
import { Button, Dialog, ErrorState, Field, IconButton, IdText, Notice, Select, TextInput } from "../../components/ui";
import { formGridClass, formStackClass, sideTitleClass } from "../../lib/styles";

type FillDraft = { key: string; fillId: string; shares: string; amount: string };

type Props = {
  open: boolean;
  order: Order | null;
  onClose: () => void;
  onSubmitted: () => void;
};

export function EvidenceDialog({ open, order, onClose, onSubmitted }: Props) {
  const command = useCommand();
  const [fact, setFact] = useState<OrderEvidenceInput["fact"]>("unknown");
  const [externalOrderId, setExternalOrderId] = useState("");
  const [tradingDate, setTradingDate] = useState(formatDate(new Date().toISOString()));
  const [sourceReference, setSourceReference] = useState("");
  const [cumulativeShares, setCumulativeShares] = useState("");
  const [cancelledShares, setCancelledShares] = useState("");
  const [cumulativeAmount, setCumulativeAmount] = useState("");
  const [fills, setFills] = useState<FillDraft[]>([]);
  const [evidenceId, setEvidenceId] = useState("");

  useEffect(() => {
    if (!open || !order) return;
    const defaultFact: OrderEvidenceInput["fact"] =
      order.acceptance === "accepted"
        ? "accepted"
        : order.send_state === "terminal_received"
          ? "terminal_received"
          : "unknown";
    setFact(defaultFact);
    setExternalOrderId(order.external_order_id ?? "");
    setTradingDate(formatDate(new Date().toISOString()));
    setSourceReference("");
    setCumulativeShares("");
    setCancelledShares("");
    setCumulativeAmount("");
    setFills([]);
    setEvidenceId(`ev_${newKey()}`);
    command.clear();
    // 只在打开或换原单时重置；command 的引用稳定。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, order?.order_id]);

  const numeric = (value: string): number | null => (value.trim() === "" ? null : Number(value));
  const invalidShares =
    (cumulativeShares.trim() !== "" && (!Number.isFinite(Number(cumulativeShares)) || Number(cumulativeShares) < 0)) ||
    (cancelledShares.trim() !== "" && (!Number.isFinite(Number(cancelledShares)) || Number(cancelledShares) < 0));
  const invalidFills = fills.some(
    (fill) => !fill.fillId.trim() || !fill.amount.trim() || !(Number(fill.shares) > 0),
  );
  const blocked =
    !order ||
    !sourceReference.trim() ||
    !tradingDate ||
    invalidShares ||
    invalidFills ||
    (fills.length > 0 && !externalOrderId.trim());

  const addFill = () => {
    setFills((current) => [
      ...current,
      { key: `fill_${newKey()}`, fillId: "", shares: "", amount: "" },
    ]);
  };

  const updateFill = (key: string, patch: Partial<FillDraft>) => {
    setFills((current) => current.map((fill) => (fill.key === key ? { ...fill, ...patch } : fill)));
  };

  const submit = async () => {
    if (!order || blocked) return;
    const payload: OrderEvidenceInput = {
      evidence_id: evidenceId,
      order_id: order.order_id,
      external_order_id: externalOrderId.trim() || null,
      observed_at: new Date().toISOString(),
      trading_date: tradingDate,
      source_reference: sourceReference.trim(),
      fact,
      cumulative_shares: numeric(cumulativeShares),
      cancelled_shares: numeric(cancelledShares),
      fills: fills.map((fill) => ({
        fill_id: fill.fillId.trim(),
        order_id: order.order_id,
        external_order_id: externalOrderId.trim(),
        trading_date: tradingDate,
        shares: Number(fill.shares),
        amount: fill.amount.trim(),
      })),
      cumulative_amount: cumulativeAmount.trim() || null,
    };
    const result = await command.run(() => api.execution.reconcile(order.order_id, payload));
    if (result.ok) onSubmitted();
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="追加核对证据"
      description={
        order
          ? `原单 ${order.order_id} · 只追加可追查的事实，不做费用补证。`
          : "先在「原单」页选择一张原单。"
      }
      width={640}
      dismissible={!command.pending}
      footer={
        <>
          <Button onClick={onClose} disabled={command.pending}>
            取消
          </Button>
          <Button variant="primary" onClick={submit} loading={command.pending} disabled={blocked || command.pending}>
            追加证据
          </Button>
        </>
      }
    >
      {!order ? null : (
        <>
          <div className={formGridClass}>
            <Field label="事实">
              <Select value={fact} onChange={(event) => setFact(event.currentTarget.value as OrderEvidenceInput["fact"])}>
                {Object.entries(EVIDENCE_FACT_LABELS).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="交易日">
              <TextInput type="date" value={tradingDate} onChange={(event) => setTradingDate(event.currentTarget.value)} />
            </Field>
          </div>

          <div className={formGridClass}>
            <Field label="券商原单号" hint="留空表示终端未返回；有成交明细时必须填写">
              <TextInput
                value={externalOrderId}
                placeholder="券商窗口显示的原单号"
                onChange={(event) => setExternalOrderId(event.currentTarget.value)}
              />
            </Field>
            <Field label="来源引用" hint="例如：xiadan 查询窗口、券商回单编号">
              <TextInput
                value={sourceReference}
                placeholder="证据来自哪里"
                onChange={(event) => setSourceReference(event.currentTarget.value)}
              />
            </Field>
          </div>

          <div className={formGridClass}>
            <Field label="累计成交股数" hint="与券商证据一致；未知留空">
              <TextInput
                type="number"
                min={0}
                step="1"
                value={cumulativeShares}
                onChange={(event) => setCumulativeShares(event.currentTarget.value)}
              />
            </Field>
            <Field label="累计已撤股数" hint="确认撤销的余量；未知留空">
              <TextInput
                type="number"
                min={0}
                step="1"
                value={cancelledShares}
                onChange={(event) => setCancelledShares(event.currentTarget.value)}
              />
            </Field>
          </div>

          <Field label="累计成交金额（元）" hint="仅在与累计股数对应时填写；未知留空">
            <TextInput
              type="number"
              step="0.01"
              value={cumulativeAmount}
              onChange={(event) => setCumulativeAmount(event.currentTarget.value)}
            />
          </Field>

          <div className="flex flex-col gap-2">
            <div className={sideTitleClass}>
              成交明细
              <Button size="sm" icon="plus" onClick={addFill}>
                添加
              </Button>
            </div>
            <div className="text-micro text-muted">券商成交编号是原始凭证，不是本地成交身份；同一原单同日重复成交只入账一次。</div>
            {fills.length === 0 ? (
              <Notice tone="neutral" title="没有成交明细">
                只有累计股数不足以释放余量预占；缺少成交明细时继续保留，并按原单身份核对。
              </Notice>
            ) : (
              <div className={formStackClass}>
                {fills.map((fill, index) => (
                  <div className="flex flex-col gap-[7px] rounded-md border border-line bg-panel-subtle p-2" key={fill.key}>
                    <div className="flex items-center justify-between gap-2 text-micro text-muted">
                      <span>成交 {index + 1}</span>
                      <IconButton
                        icon="trash"
                        label="删除成交明细"
                        size={13}
                        onClick={() => setFills((current) => current.filter((entry) => entry.key !== fill.key))}
                      />
                    </div>
                    <div className="grid grid-cols-[1.2fr_0.9fr_0.8fr] gap-1.5">
                      <Field label="券商成交编号">
                        <TextInput
                          value={fill.fillId}
                          onChange={(event) => updateFill(fill.key, { fillId: event.currentTarget.value })}
                        />
                      </Field>
                      <Field label="股数">
                        <TextInput
                          type="number"
                          min={1}
                          step="1"
                          value={fill.shares}
                          onChange={(event) => updateFill(fill.key, { shares: event.currentTarget.value })}
                        />
                      </Field>
                      <Field label="金额（元）">
                        <TextInput
                          type="number"
                          step="0.01"
                          value={fill.amount}
                          onChange={(event) => updateFill(fill.key, { amount: event.currentTarget.value })}
                        />
                      </Field>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {invalidShares ? <Notice tone="danger" title="股数不合法">累计股数与已撤股数必须是非负数；未知请留空。</Notice> : null}
          {invalidFills ? <Notice tone="danger" title="成交明细不完整">每条成交需要券商成交编号、正股数与金额。</Notice> : null}
          {fills.length > 0 && !externalOrderId.trim() ? (
            <Notice tone="warning" title="缺少券商原单号">成交明细必须带券商原单号；否则不能作为可追查证据。</Notice>
          ) : null}
          {fact === "filled" && fills.length === 0 ? (
            <Notice tone="warning" title="已成交但缺少明细">
              仅有累计股数时服务端可能只登记为待核证据；不要因此推断余量已释放。
            </Notice>
          ) : null}

          {command.error ? <ErrorState error={command.error} /> : null}

          <div className="text-micro text-muted">
            证据 <IdText value={evidenceId} length={12} label="证据 ID" /> · 观察时间在提交时记录 · 提交不会修改费用规则
          </div>
        </>
      )}
    </Dialog>
  );
}
