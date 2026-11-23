import { useEffect, useState } from "react";
import { api, newKey } from "../../api/client";
import type {
  AccountSnapshot,
  AllocationView,
  Page,
  Unit,
  UnassignedAssets,
} from "../../api/types";
import { go } from "../../lib/route";
import { useUnsavedGuard } from "../../lib/guard";
import { useAsync, useCommand } from "../../lib/useAsync";
import {
  formatDate,
  formatDateTime,
  formatMoney,
  formatShares,
  shortId,
} from "../../lib/format";
import {
  Button,
  ConfirmDialog,
  ErrorState,
  Field,
  IconButton,
  IdText,
  Notice,
  Select,
  StatusPill,
  TableSkeleton,
  TableWrap,
  TextInput,
  useToast,
} from "../../components/ui";
import { ALLOCATION_STATUS_LABELS } from "./helpers";

type LotDraft = {
  key: string;
  market: "SH" | "SZ";
  code: string;
  shares: string;
  bought: string;
  amount: string;
  fee: string;
};

function emptyLot(): LotDraft {
  return {
    key: `lot_${newKey()}`,
    market: "SZ",
    code: "",
    shares: "",
    bought: formatDate(new Date().toISOString()),
    amount: "",
    fee: "",
  };
}

const numeric = (value: string): number | null => {
  if (value.trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
};

export function AccountPanel() {
  const toast = useToast();
  const [unitId, setUnitId] = useState("");
  const [cash, setCash] = useState("");
  const [lots, setLots] = useState<LotDraft[]>([]);
  const [preview, setPreview] = useState<AllocationView | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const account = useAsync<AccountSnapshot>(() => api.account.snapshot(), []);
  // 账户读取会串行占用真实终端；先取得账户快照，再读取未分配资产，避免两个请求同时排队。
  const unassigned = useAsync<UnassignedAssets | undefined>(
    () => (account.data ? api.account.unassigned() : Promise.resolve(undefined)),
    [account.data?.account_snapshot_id],
  );
  const units = useAsync<Page<Unit>>(() => api.units.list({ limit: 100 }), []);
  const previewCommand = useCommand();
  const confirmCommand = useCommand();

  useEffect(() => {
    if (unitId || !units.data) return;
    const first = units.data.items.find((unit) => !unit.archived);
    if (first) setUnitId(first.unit_id);
  }, [units.data, unitId]);

  useEffect(() => {
    setPreview(null);
  }, [account.data?.account_snapshot_id]);

  useEffect(() => {
    setPreview(null);
  }, [unitId, cash, lots]);

  const availableUnits = units.data?.items.filter((unit) => !unit.archived) ?? [];
  const invalidLots = lots.some(
    (lot) =>
      !/^\d{6}$/.test(lot.code) ||
      !(Number(lot.shares) > 0) ||
      !lot.bought ||
      numeric(lot.amount) === null ||
      (numeric(lot.amount) ?? -1) < 0 ||
      numeric(lot.fee) === null ||
      (numeric(lot.fee) ?? -1) < 0,
  );
  const invalidCash = numeric(cash) !== null && (numeric(cash) ?? 0) < 0;
  const hasInput = cash.trim() !== "" || lots.length > 0;
  const hasDifferences = (unassigned.data?.differences.length ?? 0) > 0;
  const blocked =
    !account.data || !unitId || invalidLots || invalidCash || !hasInput || hasDifferences;

  useUnsavedGuard(
    hasInput || preview !== null,
    "资产归属表单尚未确认；离开会丢失当前输入或预览。",
  );

  const updateLot = (key: string, patch: Partial<LotDraft>) => {
    setLots((current) => current.map((lot) => (lot.key === key ? { ...lot, ...patch } : lot)));
  };

  const runPreview = async () => {
    if (!account.data || blocked) return;
    const body = {
      unit_id: unitId,
      account_snapshot_id: account.data.account_snapshot_id,
      cash: numeric(cash) ?? 0,
      lots: lots.map((lot) => ({
        security: { market: lot.market, code: lot.code },
        shares: Number(lot.shares),
        bought: lot.bought,
        amount: numeric(lot.amount) ?? 0,
        fee: numeric(lot.fee) ?? 0,
      })),
    };
    const result = await previewCommand.run(() => api.account.previewAllocation(body));
    if (result.ok) setPreview(result.value);
  };

  const runConfirm = async () => {
    if (!preview) return;
    const result = await confirmCommand.run(() =>
      api.account.confirmAllocation(preview.allocation_id),
    );
    setConfirmOpen(false);
    if (result.ok) {
      setPreview(null);
      setCash("");
      setLots([]);
      account.reload();
      units.reload();
      toast.push({
        tone: "success",
        title: "归属已确认",
        description: `预览 ${shortId(result.value.allocation_id, 10)} 已写入单元账本`,
      });
    }
  };

  const unitName = (id: string) =>
    units.data?.items.find((unit) => unit.unit_id === id)?.config.name ?? shortId(id, 10);

  return (
    <div className="account-panel">
      <div className="account-head">
        <div>
          <h2>账户证据与资产归属</h2>
          <p>外部账户事实只用于核对与归属，不直接覆盖单元余额；本地预占与账户冻结交叉验证。</p>
        </div>
        <Button
          icon="refresh"
          onClick={() => {
            account.reload();
            units.reload();
          }}
          loading={account.refreshing}
        >
          刷新账户
        </Button>
      </div>

      {account.status === "loading" && !account.data ? (
        <TableSkeleton rows={3} columns={4} />
      ) : account.error && !account.data ? (
        <ErrorState
          error={account.error}
          onRetry={() => account.reload()}
        >
          <Button size="sm" onClick={() => go({ area: "settings" })}>
            连接设置
          </Button>
        </ErrorState>
      ) : account.data ? (
        <>
          <div className="summary-grid account-summary">
            <div className="summary-cell">
              <span>账户可用资金</span>
              <b>{formatMoney(account.data.available_cash)}</b>
            </div>
            <div className="summary-cell">
              <span>账户冻结资金</span>
              <b>{formatMoney(account.data.frozen_cash)}</b>
            </div>
            <div className="summary-cell">
              <span>账户持仓</span>
              <b>
                {account.data.holdings.length}
                <small> 只</small>
              </b>
            </div>
            <div className="summary-cell">
              <span>原单冻结</span>
              <b>
                {account.data.order_freezes.length}
                <small> 笔</small>
              </b>
            </div>
          </div>
          <div className="account-snapshot-meta">
            采集于 {formatDateTime(account.data.received_at)} · 快照{" "}
            <IdText value={account.data.account_snapshot_id} length={12} label="账户快照 ID" />
          </div>

          <div className="account-grid">
            <div className="panel">
              <div className="panel-head">
                <div className="panel-title">
                  <h2>账户持仓</h2>
                  <p>只表达外部账户事实；不推断单元归属。</p>
                </div>
                <span className="count-badge">{account.data.holdings.length}</span>
              </div>
              <div className="panel-body is-flush">
                {account.data.holdings.length === 0 ? (
                  <div className="account-empty-note">账户快照没有持仓。</div>
                ) : (
                  <TableWrap>
                    <table className="table">
                      <thead>
                        <tr>
                          <th>证券</th>
                          <th className="num">持有</th>
                          <th className="num">可卖</th>
                        </tr>
                      </thead>
                      <tbody>
                        {account.data.holdings.map((holding) => (
                          <tr key={`${holding.security.market}:${holding.security.code}`}>
                            <td>
                              <b>{holding.security.code}</b>{" "}
                              <span className="muted">
                                {holding.security.market === "SH" ? "沪" : "深"}
                              </span>
                            </td>
                            <td className="num">{formatShares(holding.shares)}</td>
                            <td className="num">{formatShares(holding.sellable_shares)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </TableWrap>
                )}
                {account.data.order_freezes.length > 0 ? (
                  <div className="account-freezes">
                    <div className="section-title">原单冻结</div>
                    <TableWrap>
                      <table className="table">
                        <thead>
                          <tr>
                            <th>原单</th>
                            <th className="num">冻结现金</th>
                            <th className="num">冻结股数</th>
                          </tr>
                        </thead>
                        <tbody>
                          {account.data.order_freezes.map((freeze) => (
                            <tr key={freeze.order_id}>
                              <td>
                                <code title={freeze.order_id}>{shortId(freeze.order_id, 10)}</code>
                              </td>
                              <td className="num">{formatMoney(freeze.cash)}</td>
                              <td className="num">{formatShares(freeze.shares)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </TableWrap>
                  </div>
                ) : null}
              </div>
            </div>

            <div className="panel">
              <div className="panel-head">
                <div className="panel-title">
                  <h2>未分配资产</h2>
                  <p>最新账户证据扣除已归属后的余额。</p>
                </div>
                {unassigned.data ? (
                  <span className="count-badge">{unassigned.data.holdings.length}</span>
                ) : null}
              </div>
              <div className="panel-body is-flush">
                {unassigned.status === "loading" && !unassigned.data ? (
                  <div className="account-empty-note">读取未分配资产…</div>
                ) : unassigned.error && !unassigned.data ? (
                  <div className="account-panel-error">
                    <ErrorState error={unassigned.error} onRetry={unassigned.reload} />
                  </div>
                ) : unassigned.data ? (
                  <div className="unassigned-body">
                    <div className="unassigned-cash">
                      <span>未分配现金</span>
                      <b>{formatMoney(unassigned.data.cash)}</b>
                    </div>
                    {unassigned.data.holdings.length > 0 ? (
                      <TableWrap>
                        <table className="table">
                          <thead>
                            <tr>
                              <th>证券</th>
                              <th className="num">持有</th>
                              <th className="num">可卖</th>
                            </tr>
                          </thead>
                          <tbody>
                            {unassigned.data.holdings.map((holding) => (
                              <tr key={`${holding.security.market}:${holding.security.code}`}>
                                <td>
                                  <b>{holding.security.code}</b>{" "}
                                  <span className="muted">
                                    {holding.security.market === "SH" ? "沪" : "深"}
                                  </span>
                                </td>
                                <td className="num">{formatShares(holding.shares)}</td>
                                <td className="num">{formatShares(holding.sellable_shares)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </TableWrap>
                    ) : (
                      <div className="account-empty-note">没有未分配持仓。</div>
                    )}
                    {unassigned.data.differences.length > 0 ? (
                      <div className="unassigned-differences">
                        <Notice tone="danger" title="存在待核对差异">
                          <ul className="unit-blockers">
                            {unassigned.data.differences.map((difference) => (
                              <li key={difference}>{difference}</li>
                            ))}
                          </ul>
                        </Notice>
                      </div>
                    ) : (
                      <div className="account-empty-note">没有待核对差异。</div>
                    )}
                  </div>
                ) : null}
              </div>
            </div>
          </div>
        </>
      ) : null}

      <div className="panel allocation-panel">
        <div className="panel-head">
          <div className="panel-title">
            <h2>归属到交易单元</h2>
            <p>从最新账户证据分配现金和已有持仓批次；确认后写入单元账本。</p>
          </div>
          {account.data ? (
            <span className="account-snapshot-ref">
              快照 <code>{shortId(account.data.account_snapshot_id, 10)}</code>
            </span>
          ) : null}
        </div>
        <div className="panel-body">
          {!account.data ? (
            <Notice tone="warning" title="账户证据不可用">
              读取账户快照后才能预览归属；请先配置终端账户并刷新。
            </Notice>
          ) : (
            <>
              {hasDifferences ? (
                <Notice tone="danger" title="存在待核对差异，归属已暂停">
                  受影响交易不得继续；先处理账户差异，再重新读取未分配资产。
                </Notice>
              ) : null}
              <div className="form-grid">
                <Field label="目标单元" hint="只能选择未归档单元；归属会改变该单元账本。">
                  <Select value={unitId} onChange={(event) => setUnitId(event.currentTarget.value)}>
                    <option value="">选择单元</option>
                    {availableUnits.map((unit) => (
                      <option key={unit.unit_id} value={unit.unit_id}>
                        {unit.config.name}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="拟分配现金（元）" hint="未知或只归属持仓时留空，按 0 处理。">
                  <TextInput
                    type="number"
                    min={0}
                    step="0.01"
                    value={cash}
                    onChange={(event) => setCash(event.currentTarget.value)}
                  />
                </Field>
              </div>
              {unassigned.data ? (
                <div className="allocation-cash-action">
                  <Button
                    size="sm"
                    variant="link"
                    onClick={() => setCash(unassigned.data?.cash ?? "")}
                  >
                    填入未分配现金 {formatMoney(unassigned.data.cash)}
                  </Button>
                </div>
              ) : null}

              <div className="section-title allocation-lots-title">
                <span>已有持仓批次</span>
                <Button size="sm" icon="plus" onClick={() => setLots((current) => [...current, emptyLot()])}>
                  添加批次
                </Button>
              </div>
              <div className="field-hint">
                已有持仓归属必须提供原始买入日、买入金额与已确定费用；不能用快照收益反推批次成本。
              </div>

              {lots.length === 0 ? (
                <div className="allocation-lots-empty">本次只归属现金；需要归属持仓时添加原始批次。</div>
              ) : (
                <div className="form-stack allocation-lots">
                  {lots.map((lot, index) => (
                    <div className="rule-row" key={lot.key}>
                      <div className="rule-row-head">
                        <span>持仓批次 {index + 1}</span>
                        <IconButton
                          icon="trash"
                          label={`删除持仓批次 ${index + 1}`}
                          size={13}
                          tone="danger"
                          onClick={() =>
                            setLots((current) => current.filter((entry) => entry.key !== lot.key))
                          }
                        />
                      </div>
                      <div className="rule-grid">
                        <Field label="市场">
                          <Select
                            value={lot.market}
                            onChange={(event) =>
                              updateLot(lot.key, {
                                market: event.currentTarget.value as "SH" | "SZ",
                              })
                            }
                          >
                            <option value="SH">沪市</option>
                            <option value="SZ">深市</option>
                          </Select>
                        </Field>
                        <Field label="代码">
                          <TextInput
                            value={lot.code}
                            maxLength={6}
                            inputMode="numeric"
                            placeholder="000001"
                            onChange={(event) =>
                              updateLot(lot.key, {
                                code: event.currentTarget.value.replace(/\D/g, "").slice(0, 6),
                              })
                            }
                          />
                        </Field>
                        <Field label="股数">
                          <TextInput
                            type="number"
                            min={1}
                            step="1"
                            value={lot.shares}
                            onChange={(event) => updateLot(lot.key, { shares: event.currentTarget.value })}
                          />
                        </Field>
                        <Field label="买入日">
                          <TextInput
                            type="date"
                            value={lot.bought}
                            onChange={(event) => updateLot(lot.key, { bought: event.currentTarget.value })}
                          />
                        </Field>
                        <Field label="金额（元）">
                          <TextInput
                            type="number"
                            min={0}
                            step="0.01"
                            value={lot.amount}
                            onChange={(event) => updateLot(lot.key, { amount: event.currentTarget.value })}
                          />
                        </Field>
                        <Field label="费用（元）">
                          <TextInput
                            type="number"
                            min={0}
                            step="0.01"
                            value={lot.fee}
                            onChange={(event) => updateLot(lot.key, { fee: event.currentTarget.value })}
                          />
                        </Field>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              {invalidCash ? (
                <Notice tone="danger" title="现金不合法">
                  拟分配现金必须是非负数；未知时留空。
                </Notice>
              ) : null}
              {invalidLots ? (
                <Notice tone="danger" title="批次不完整">
                  每条批次需要六位代码、正股数、买入日、非负金额与非负费用。
                </Notice>
              ) : null}
              {!hasInput ? (
                <div className="field-hint">填写现金或添加原始批次后才能预览归属。</div>
              ) : null}

              {previewCommand.error ? (
                <div className="formula-errors">
                  <ErrorState error={previewCommand.error}>
                    <Button size="sm" onClick={previewCommand.clear}>
                      关闭
                    </Button>
                  </ErrorState>
                </div>
              ) : null}

              <div className="allocation-preview-action">
                <Button
                  variant="primary"
                  icon="eye"
                  onClick={runPreview}
                  loading={previewCommand.pending}
                  disabled={blocked || previewCommand.pending}
                >
                  预览归属
                </Button>
                <span className="field-hint">预览只生成固定身份，不改变账本；确认时才写入。</span>
              </div>

              {preview ? (
                <div className="allocation-preview">
                  <div className="allocation-preview-head">
                    <div>
                      <h3>归属预览</h3>
                      <p>
                        单元 {unitName(preview.allocation.unit_id)} · 现金{" "}
                        {formatMoney(preview.allocation.cash)} ·{" "}
                        {preview.allocation.lots.length} 个持仓批次
                      </p>
                    </div>
                    <StatusPill tone={preview.status === "confirmed" ? "success" : "info"}>
                      {ALLOCATION_STATUS_LABELS[preview.status]}
                    </StatusPill>
                  </div>
                  {preview.allocation.lots.length > 0 ? (
                    <TableWrap>
                      <table className="table">
                        <thead>
                          <tr>
                            <th>证券</th>
                            <th className="num">股数</th>
                            <th>买入日</th>
                            <th className="num">金额</th>
                            <th className="num">费用</th>
                          </tr>
                        </thead>
                        <tbody>
                          {preview.allocation.lots.map((lot, index) => (
                            <tr key={`${lot.security.market}:${lot.security.code}:${index}`}>
                              <td>
                                <b>{lot.security.code}</b>{" "}
                                <span className="muted">
                                  {lot.security.market === "SH" ? "沪" : "深"}
                                </span>
                              </td>
                              <td className="num">{formatShares(lot.shares)}</td>
                              <td>{lot.bought}</td>
                              <td className="num">{formatMoney(lot.amount)}</td>
                              <td className="num">{formatMoney(lot.fee)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </TableWrap>
                  ) : (
                    <div className="account-empty-note">本次只归属现金。</div>
                  )}
                  {confirmCommand.error ? (
                    <ErrorState error={confirmCommand.error}>
                      <Button size="sm" onClick={confirmCommand.clear}>
                        关闭
                      </Button>
                    </ErrorState>
                  ) : null}
                  <div className="allocation-preview-actions">
                    <Button
                      variant="primary"
                      onClick={() => setConfirmOpen(true)}
                      loading={confirmCommand.pending}
                      disabled={preview.status === "confirmed" || confirmCommand.pending}
                    >
                      确认归属
                    </Button>
                    <Button onClick={() => setPreview(null)} disabled={confirmCommand.pending}>
                      放弃预览
                    </Button>
                  </div>
                  <div className="field-hint">
                    确认时服务端会重新校验账户事实与预占；失败后请重新读取并预览，不要重复确认旧身份。
                  </div>
                </div>
              ) : null}
            </>
          )}
        </div>
      </div>

      <ConfirmDialog
        open={confirmOpen}
        title="确认归属？"
        description={
          preview
            ? `将 ${formatMoney(preview.allocation.cash)} 与 ${preview.allocation.lots.length} 个持仓批次归属到「${unitName(preview.allocation.unit_id)}」。确认后会写入单元账本，并重新校验账户事实与预占。`
            : undefined
        }
        confirmLabel="确认归属"
        pending={confirmCommand.pending}
        onConfirm={runConfirm}
        onCancel={() => {
          if (!confirmCommand.pending) setConfirmOpen(false);
        }}
      />
    </div>
  );
}
