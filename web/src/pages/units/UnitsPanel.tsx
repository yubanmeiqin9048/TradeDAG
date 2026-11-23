import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import type {
  Lot,
  Page,
  Position,
  Reservation,
  Unit,
  UnitConfig,
} from "../../api/types";
import { go, useRoute } from "../../lib/route";
import { useUnsavedGuard } from "../../lib/guard";
import { useAsync, useCommand } from "../../lib/useAsync";
import { errorMessage, formatMoney, formatPrice, formatShares, shortId } from "../../lib/format";
import {
  Button,
  ConfirmDialog,
  Dialog,
  EmptyState,
  ErrorState,
  Field,
  IconButton,
  IdText,
  Notice,
  Pagination,
  Select,
  StatusPill,
  TableSkeleton,
  TableWrap,
  Tabs,
  TextInput,
  cx,
  useToast,
} from "../../components/ui";
import {
  layoutTwoClass,
  panelActionsClass,
  panelClass,
  panelHeadClass,
  tableClass,
  formStackClass,
  formGridClass,
  summaryCellClass,
  summaryLabelClass,
  summaryValueClass,
} from "../../lib/styles";
import {
  ALLOCATION_MODE_LABELS,
  RESERVATION_STATUS_LABELS,
  unitAvailableCash,
  unitConfigDraft,
} from "./helpers";

type DetailTab = "positions" | "lots" | "reservations" | "config";

// 汇总格沿用旧 .summary-cell：浅底、细边框、标签 10px、数值 17px 等宽数字。
const SUMMARY_VALUE_CLASS = cx(summaryValueClass, "text-[17px]");

export function UnitsPanel() {
  const route = useRoute();
  const toast = useToast();
  const [config, setConfig] = useState<UnitConfig | null>(null);
  const [dirty, setDirty] = useState(false);
  const [detailTab, setDetailTab] = useState<DetailTab>("positions");
  const [pendingSelect, setPendingSelect] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [createConfig, setCreateConfig] = useState<UnitConfig>({
    name: "新交易单元",
    max_holdings: 5,
    allocation: "equal_batch",
  });
  const [archiveOpen, setArchiveOpen] = useState(false);
  const loadedRef = useRef<string | null>(null);

  const units = useAsync<Page<Unit>>(() => api.units.list({ limit: 100 }), []);
  const fallbackId = units.data?.items[0]?.unit_id;
  const selectedId = route.unit ?? fallbackId ?? null;
  const selectedUnit = units.data?.items.find((unit) => unit.unit_id === selectedId);

  const save = useCommand();
  const create = useCommand();
  const archive = useCommand();

  useEffect(() => {
    if (!route.unit && fallbackId) go({ area: "units", unit: fallbackId }, { replace: true });
  }, [route.unit, fallbackId]);

  useEffect(() => {
    if (!selectedUnit) {
      if (!units.data) return;
      if (loadedRef.current !== selectedId) {
        loadedRef.current = selectedId;
        setConfig(null);
        setDirty(false);
      }
      return;
    }
    if (loadedRef.current === selectedUnit.unit_id) return;
    loadedRef.current = selectedUnit.unit_id;
    setConfig(unitConfigDraft(selectedUnit));
    setDirty(false);
    setDetailTab("positions");
    save.clear();
    create.clear();
    archive.clear();
    // 只在切换单元时装载配置；保存后的列表刷新不覆盖当前编辑。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedUnit, selectedId]);

  useEffect(() => {
    if (!dirty) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);

  useUnsavedGuard(dirty, "交易单元配置有未保存修改；离开会丢失配置。");

  const applySelect = (id: string) => {
    setPendingSelect(null);
    loadedRef.current = null;
    go({ unit: id });
  };

  const requestSelect = (id: string) => {
    if (id === selectedId) return;
    if (dirty) {
      setPendingSelect(id);
      return;
    }
    applySelect(id);
  };

  const changeConfig = (patch: Partial<UnitConfig>) => {
    setConfig((current) => (current ? { ...current, ...patch } : current));
    setDirty(true);
  };

  const saveConfig = async () => {
    if (!selectedUnit || !config) return;
    const result = await save.run(() => api.units.edit(selectedUnit.unit_id, config));
    if (result.ok) {
      setConfig({ ...result.value.config });
      setDirty(false);
      units.reload();
      toast.push({ tone: "success", title: "单元配置已保存", description: result.value.config.name });
    }
  };

  const openCreate = () => {
    setCreateConfig({ name: "新交易单元", max_holdings: 5, allocation: "equal_batch" });
    create.clear();
    setCreateOpen(true);
  };

  const submitCreate = async () => {
    const result = await create.run(() => api.units.create(createConfig));
    if (!result.ok) return;
    setCreateOpen(false);
    loadedRef.current = null;
    units.reload();
    go({ area: "units", unit: result.value.unit_id });
    toast.push({ tone: "success", title: "交易单元已创建", description: result.value.config.name });
  };

  const confirmArchive = async () => {
    if (!selectedUnit) return;
    const result = await archive.run(() => api.units.archive(selectedUnit.unit_id));
    setArchiveOpen(false);
    if (result.ok) {
      units.reload();
      toast.push({ tone: "success", title: "交易单元已归档", description: result.value.config.name });
    } else {
      toast.push({ tone: "danger", title: "归档未完成", description: errorMessage(result.error) });
    }
  };

  const availableCash = selectedUnit ? unitAvailableCash(selectedUnit) : 0;

  return (
    <div>
      <div className={layoutTwoClass}>
        <aside
          className={cx(
            panelClass,
            "sticky top-0 flex h-[calc(100vh-240px)] flex-col self-start overflow-hidden max-[1199px]:static max-[1199px]:h-auto",
          )}
        >
          <div className="flex items-center justify-between gap-2 border-b border-line px-3.5 py-3">
            <div className="[&_h2]:text-base [&_h2]:font-semibold [&_p]:mt-0.5 [&_p]:text-micro [&_p]:text-muted">
              <h2>交易单元</h2>
              <p>现金与预占分别表达</p>
            </div>
            <div className="flex items-center gap-1">
              <span className="inline-flex h-5 min-w-[22px] items-center justify-center rounded-full border border-line bg-panel-subtle px-1.5 font-num text-micro text-muted">
                {units.data?.items.length ?? 0}
              </span>
              <IconButton
                icon="plus"
                label="新建交易单元"
                onClick={openCreate}
                disabled={dirty}
              />
            </div>
          </div>
          {units.error ? (
            <button
              className="block w-full cursor-pointer border-0 border-b border-warning-border bg-warning-bg px-3 py-[7px] text-left text-micro text-warning"
              type="button"
              onClick={units.reload}
            >
              列表刷新失败 · 点击重试
            </button>
          ) : null}
          <div className="flex flex-1 flex-col gap-0.5 overflow-auto p-1.5">
            {units.status === "loading" && !units.data ? (
              <div className="px-2.5 py-3 text-meta text-muted">载入交易单元…</div>
            ) : null}
            {units.status === "error" && !units.data ? (
              <div className="p-2.5">
                <ErrorState error={units.error} onRetry={units.reload} />
              </div>
            ) : null}
            {(units.data?.items ?? []).map((unit) => (
              <button
                key={unit.unit_id}
                type="button"
                className={cx(
                  "flex w-full cursor-pointer flex-col gap-[3px] rounded-md border border-transparent bg-transparent px-[9px] py-2 text-left",
                  "hover:bg-panel-subtle active:brightness-[0.97]",
                  unit.unit_id === selectedId && "border-primary bg-primary-soft hover:bg-primary-soft",
                )}
                onClick={() => requestSelect(unit.unit_id)}
              >
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="min-w-0 flex-1 truncate text-body font-semibold text-ink">
                    {unit.config.name}
                  </span>
                  {unit.unit_id === selectedId ? (
                    <span
                      className="inline-block size-[5px] flex-none rounded-full bg-primary"
                      aria-hidden="true"
                    />
                  ) : null}
                  {unit.archived ? <StatusPill tone="muted">已归档</StatusPill> : null}
                </span>
                <span className="flex items-center gap-2 text-micro text-muted">
                  <span>现金 {formatMoney(unit.cash)}</span>
                  <span>可用 {formatMoney(unitAvailableCash(unit))}</span>
                </span>
                <span className="flex items-center gap-2 text-micro text-muted">
                  <span>
                    名额 {unit.occupied_slots}/{unit.config.max_holdings}
                  </span>
                  <span>{ALLOCATION_MODE_LABELS[unit.config.allocation]}</span>
                  {unit.blockers.length > 0 ? <StatusPill tone="danger">阻断</StatusPill> : null}
                </span>
              </button>
            ))}
            {units.data && units.data.items.length === 0 ? (
              <div className="px-2.5 py-3 text-meta text-muted">还没有交易单元。</div>
            ) : null}
          </div>
          <div className="border-t border-line px-3.5 py-2 text-micro text-muted">
            {units.data
              ? `共 ${units.data.total} 个${units.data.total > units.data.items.length ? ` · 显示前 ${units.data.items.length} 个` : ""}`
              : "—"}
          </div>
        </aside>

        <section className={panelClass}>
          {!selectedUnit ? (
            <div className="px-6 py-12">
              {units.status === "loading" ? (
                <EmptyState icon="ledger" title="正在载入交易单元" description="读取本机单元现金、名额与预占。" />
              ) : units.status === "error" ? (
                <ErrorState error={units.error} onRetry={units.reload} />
              ) : (
                <EmptyState
                  icon="ledger"
                  title="还没有交易单元"
                  description="先建立一个单元，再为它归属现金与持仓、配置名额和费率。"
                  action={
                    <Button variant="primary" icon="plus" onClick={openCreate}>
                      新建交易单元
                    </Button>
                  }
                />
              )}
            </div>
          ) : (
            <>
              <div
                className={cx(
                  panelHeadClass,
                  "items-center max-[1199px]:flex-col max-[1199px]:items-start max-[1199px]:gap-2",
                )}
              >
                <div>
                  <h2 className="flex flex-wrap items-center gap-[7px] text-[15px] font-semibold">
                    {selectedUnit.config.name}
                    {selectedUnit.archived ? <StatusPill tone="muted">已归档</StatusPill> : null}
                    {selectedUnit.blockers.length > 0 ? <StatusPill tone="danger">有阻断</StatusPill> : null}
                  </h2>
                  <p className="mt-0.5 flex flex-wrap items-center gap-1 text-micro text-muted">
                    <IdText value={selectedUnit.unit_id} length={12} label="单元 ID" /> ·{" "}
                    {ALLOCATION_MODE_LABELS[selectedUnit.config.allocation]}
                  </p>
                </div>
                <div className={panelActionsClass}>
                  <IconButton
                    icon="refresh"
                    label="刷新交易单元"
                    onClick={units.reload}
                    disabled={units.refreshing}
                  />
                </div>
              </div>

              <div className={cx(formStackClass, "border-b border-line px-3.5 py-3")}>
                <div className="grid grid-cols-4 gap-2 max-[1199px]:grid-cols-2">
                  <div className={summaryCellClass}>
                    <span className={summaryLabelClass}>单元现金</span>
                    <b className={SUMMARY_VALUE_CLASS}>{formatMoney(selectedUnit.cash)}</b>
                  </div>
                  <div className={summaryCellClass}>
                    <span className={summaryLabelClass}>原单预占现金</span>
                    <b className={SUMMARY_VALUE_CLASS}>{formatMoney(selectedUnit.reserved_cash)}</b>
                  </div>
                  <div className={summaryCellClass}>
                    <span className={summaryLabelClass}>可用现金</span>
                    <b className={cx(SUMMARY_VALUE_CLASS, availableCash < 0 && "text-danger")}>
                      {formatMoney(availableCash)}
                    </b>
                  </div>
                  <div className={summaryCellClass}>
                    <span className={summaryLabelClass}>名额（不同证券）</span>
                    <b className={SUMMARY_VALUE_CLASS}>
                      {selectedUnit.occupied_slots}
                      <small className="text-micro font-normal text-muted">
                        {" "}
                        / {selectedUnit.config.max_holdings}
                      </small>
                    </b>
                  </div>
                </div>
                {selectedUnit.blockers.length > 0 ? (
                  <Notice tone="danger" title="单元存在阻断">
                    <ul className="m-0 ml-4 list-disc p-0">
                      {selectedUnit.blockers.map((blocker) => (
                        <li key={blocker}>{blocker}</li>
                      ))}
                    </ul>
                  </Notice>
                ) : null}
              </div>

              <Tabs
                items={[
                  { id: "positions", label: "持仓" },
                  { id: "lots", label: "批次" },
                  { id: "reservations", label: "预占" },
                  { id: "config", label: "配置" },
                ]}
                value={detailTab}
                onChange={(id) => setDetailTab(id as DetailTab)}
                label="交易单元明细"
                className="px-3.5"
              />

              <div className="min-h-[220px] min-w-0 p-3.5">
                {detailTab === "positions" ? (
                  <PositionsList key={selectedId} unitId={selectedId ?? ""} />
                ) : null}
                {detailTab === "lots" ? (
                  <LotsList key={selectedId} unitId={selectedId ?? ""} />
                ) : null}
                {detailTab === "reservations" ? (
                  <ReservationsList key={selectedId} unitId={selectedId ?? ""} />
                ) : null}
                {detailTab === "config" ? (
                  <div>
                    {!config ? (
                      <div className="px-2.5 py-3 text-meta text-muted">载入配置…</div>
                    ) : (
                      <>
                        {selectedUnit.archived ? (
                          <div className="mb-3.5">
                            <Notice tone="muted" title="单元已归档" icon="lock">
                              归档单元不再参与新计划；已有持仓、批次与预占仍可核对。当前没有取消归档接口。
                            </Notice>
                          </div>
                        ) : null}
                        <fieldset className="m-0 min-w-0 border-0 p-0" disabled={selectedUnit.archived}>
                          <div className={formGridClass}>
                                                        <Field label="名称" hint="用于工作流节点和计划展示。">
                              <TextInput
                                value={config.name}
                                maxLength={120}
                                onChange={(event) => changeConfig({ name: event.currentTarget.value })}
                              />
                            </Field>
                            <Field label="最大持仓数" hint="名额按不同证券计，不是股数。">
                              <TextInput
                                type="number"
                                min={1}
                                step="1"
                                value={config.max_holdings}
                                onChange={(event) =>
                                  changeConfig({
                                    max_holdings: Math.max(
                                      1,
                                      Math.round(Number(event.currentTarget.value) || 1),
                                    ),
                                  })
                                }
                              />
                            </Field>
                          </div>
                          <Field
                            label="本批分配方式"
                            hint="等分本批在本批新目标间等分可用现金；余量按名额优先填满空余名额。只影响本批新目标。"
                          >
                            <Select
                              value={config.allocation}
                              onChange={(event) =>
                                changeConfig({
                                  allocation: event.currentTarget.value as UnitConfig["allocation"],
                                })
                              }
                            >
                              {Object.entries(ALLOCATION_MODE_LABELS).map(([id, label]) => (
                                <option key={id} value={id}>
                                  {label}
                                </option>
                              ))}
                            </Select>
                          </Field>
                        </fieldset>

                        {save.error ? (
                          <div className="mb-3 flex flex-col gap-2">
                            <div className="mb-3.5">
                              <ErrorState error={save.error}>
                                <Button size="sm" onClick={save.clear}>
                                  关闭
                                </Button>
                              </ErrorState>
                            </div>
                          </div>
                        ) : null}

                        <div className="mt-3.5 flex flex-wrap items-center gap-2">
                          <Button
                            variant="primary"
                            icon="save"
                            onClick={saveConfig}
                            loading={save.pending}
                            disabled={
                              !dirty ||
                              selectedUnit.archived ||
                              save.pending ||
                              !config.name.trim()
                            }
                          >
                            保存配置
                          </Button>
                          {!selectedUnit.archived ? (
                            <Button
                              variant="danger"
                              icon="lock"
                              onClick={() => setArchiveOpen(true)}
                              disabled={dirty || archive.pending}
                              title={dirty ? "先保存或放弃配置修改" : undefined}
                            >
                              归档单元
                            </Button>
                          ) : null}
                        </div>
                        <div className="text-micro text-muted">
                          归档不会删除已有持仓或证据；有持仓、活动预占或计划时服务端会拒绝归档。
                        </div>
                      </>
                    )}
                  </div>
                ) : null}
              </div>
            </>
          )}
        </section>
      </div>

      <Dialog
        open={createOpen}
        onClose={() => {
          if (!create.pending) setCreateOpen(false);
        }}
        title="新建交易单元"
        description="单元是一条独立账本；新建后仍需要从账户证据归属现金与持仓。"
        width={520}
        dismissible={!create.pending}
        footer={
          <>
            <Button onClick={() => setCreateOpen(false)} disabled={create.pending}>
              取消
            </Button>
            <Button
              variant="primary"
              onClick={submitCreate}
              loading={create.pending}
              disabled={
                !createConfig.name.trim() || createConfig.max_holdings < 1 || create.pending
              }
            >
              创建单元
            </Button>
          </>
        }
      >
        <div className={formStackClass}>
          <Field label="名称" hint="名称用于工作流节点、计划与准入检查。">
            <TextInput
              value={createConfig.name}
              maxLength={120}
              onChange={(event) =>
                setCreateConfig({ ...createConfig, name: event.currentTarget.value })
              }
            />
          </Field>
          <div className={formGridClass}>
            <Field label="最大持仓数" hint="名额按不同证券计。">
              <TextInput
                type="number"
                min={1}
                step="1"
                value={createConfig.max_holdings}
                onChange={(event) =>
                  setCreateConfig({
                    ...createConfig,
                    max_holdings: Math.max(1, Math.round(Number(event.currentTarget.value) || 1)),
                  })
                }
              />
            </Field>
            <Field label="本批分配方式">
              <Select
                value={createConfig.allocation}
                onChange={(event) =>
                  setCreateConfig({
                    ...createConfig,
                    allocation: event.currentTarget.value as UnitConfig["allocation"],
                  })
                }
              >
                {Object.entries(ALLOCATION_MODE_LABELS).map(([id, label]) => (
                  <option key={id} value={id}>
                    {label}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          {create.error ? (
            <ErrorState error={create.error}>
              <Button size="sm" onClick={create.clear}>
                关闭
              </Button>
            </ErrorState>
          ) : null}
        </div>
      </Dialog>

      <ConfirmDialog
        open={pendingSelect !== null}
        title="放弃未保存的配置？"
        description="切换单元会丢弃当前单元的配置修改；已有持仓、批次和预占不受影响。"
        confirmLabel="放弃并切换"
        tone="danger"
        onConfirm={() => {
          if (pendingSelect) applySelect(pendingSelect);
        }}
        onCancel={() => setPendingSelect(null)}
      />

      <ConfirmDialog
        open={archiveOpen}
        title="归档交易单元？"
        description={
          selectedUnit
            ? `「${selectedUnit.config.name}」将不再用于新计划；若仍有持仓、活动预占或相关计划，服务端会拒绝归档。已有证据与批次保留。`
            : undefined
        }
        confirmLabel="归档"
        tone="danger"
        pending={archive.pending}
        onConfirm={confirmArchive}
        onCancel={() => {
          if (!archive.pending) setArchiveOpen(false);
        }}
      />
    </div>
  );
}

function PositionsList({ unitId }: { unitId: string }) {
  const [offset, setOffset] = useState(0);
  const positions = useAsync<Page<Position>>(
    () => api.units.positions(unitId, { limit: 50, offset }),
    [unitId, offset],
  );

  if (positions.status === "loading" && !positions.data) {
    return <TableSkeleton rows={4} columns={5} />;
  }
  if (positions.error && !positions.data) {
    return <ErrorState error={positions.error} onRetry={positions.reload} />;
  }
  if (!positions.data || positions.data.items.length === 0) {
    return (
      <EmptyState
        icon="ledger"
        title="该单元还没有持仓"
        description="买入成交核对后才会形成本地持仓与批次；账户快照不会直接覆盖单元持仓。"
      />
    );
  }

  return (
    <div>
      <TableWrap>
        <table className={tableClass}>
          <thead>
            <tr>
              <th>证券</th>
              <th className="num">持有</th>
              <th className="num">可卖</th>
              <th className="num">预占</th>
              <th className="num">成本价</th>
            </tr>
          </thead>
          <tbody>
            {positions.data.items.map((position) => (
              <tr key={`${position.position.security.market}:${position.position.security.code}`}>
                <td>
                  <b>{position.position.security.code}</b>{" "}
                  <span className="text-muted">
                    {position.position.security.market === "SH" ? "沪" : "深"}
                  </span>
                </td>
                <td className="num">{formatShares(position.shares)}</td>
                <td className="num">{formatShares(position.sellable_shares)}</td>
                <td className="num">{formatShares(position.reserved_shares)}</td>
                <td className="num">{formatPrice(position.cost_price)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <Pagination
        offset={offset}
        limit={50}
        total={positions.data.total}
        onChange={setOffset}
        disabled={positions.refreshing}
      />
    </div>
  );
}

function LotsList({ unitId }: { unitId: string }) {
  const [offset, setOffset] = useState(0);
  const lots = useAsync<Page<Lot>>(
    () => api.units.lots(unitId, { limit: 50, offset }),
    [unitId, offset],
  );

  if (lots.status === "loading" && !lots.data) {
    return <TableSkeleton rows={4} columns={6} />;
  }
  if (lots.error && !lots.data) {
    return <ErrorState error={lots.error} onRetry={lots.reload} />;
  }
  if (!lots.data || lots.data.items.length === 0) {
    return (
      <EmptyState
        icon="history"
        title="该单元还没有批次"
        description="成交核对后按成交形成批次；导入的历史持仓保留原始批次依据，不伪造本地成交。"
      />
    );
  }

  return (
    <div>
      <TableWrap>
        <table className={tableClass}>
          <thead>
            <tr>
              <th>批次</th>
              <th>证券</th>
              <th>买入日</th>
              <th className="num">剩余股数</th>
              <th className="num">剩余金额</th>
              <th className="num">剩余费用</th>
              <th>成交依据</th>
            </tr>
          </thead>
          <tbody>
            {lots.data.items.map((lot) => (
              <tr key={lot.lot_id}>
                <td>
                  <code title={lot.lot_id} className="font-code">{shortId(lot.lot_id, 10)}</code>
                </td>
                <td>
                  <b>{lot.position.security.code}</b>{" "}
                  <span className="text-muted">{lot.position.security.market === "SH" ? "沪" : "深"}</span>
                </td>
                <td>{lot.trading_date}</td>
                <td className="num">{formatShares(lot.remaining_shares)}</td>
                <td className="num">{formatMoney(lot.remaining_amount)}</td>
                <td className="num">{formatMoney(lot.remaining_fee)}</td>
                <td>
                  {lot.fill_id ? (
                    <code title={lot.fill_id} className="font-code">{shortId(lot.fill_id, 10)}</code>
                  ) : (
                    <span className="text-muted">导入/历史</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <Pagination
        offset={offset}
        limit={50}
        total={lots.data.total}
        onChange={setOffset}
        disabled={lots.refreshing}
      />
    </div>
  );
}

function ReservationsList({ unitId }: { unitId: string }) {
  const [offset, setOffset] = useState(0);
  const reservations = useAsync<Page<Reservation>>(
    () => api.units.reservations(unitId, { limit: 50, offset }),
    [unitId, offset],
  );

  if (reservations.status === "loading" && !reservations.data) {
    return <TableSkeleton rows={4} columns={5} />;
  }
  if (reservations.error && !reservations.data) {
    return <ErrorState error={reservations.error} onRetry={reservations.reload} />;
  }
  if (!reservations.data || reservations.data.items.length === 0) {
    return (
      <EmptyState
        icon="lock"
        title="该单元没有预占"
        description="原单创建后，买入以元、卖出以股占用资源；申请撤单不会立即释放，只有确认证据或成交核对才会改变占用。"
      />
    );
  }

  return (
    <div>
      <TableWrap>
        <table className={tableClass}>
          <thead>
            <tr>
              <th>原单</th>
              <th>证券</th>
              <th className="num">占用现金</th>
              <th className="num">占用股数</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {reservations.data.items.map((reservation) => (
              <tr key={reservation.reservation_id}>
                <td>
                  <code title={reservation.order_id} className="font-code">{shortId(reservation.order_id, 10)}</code>
                </td>
                <td>
                  <b>{reservation.position.security.code}</b>{" "}
                  <span className="text-muted">
                    {reservation.position.security.market === "SH" ? "沪" : "深"}
                  </span>
                </td>
                <td className="num">{formatMoney(reservation.cash)}</td>
                <td className="num">{formatShares(reservation.shares)}</td>
                <td>
                  <StatusPill
                    tone={
                      reservation.status === "active"
                        ? "warning"
                        : reservation.status === "consumed"
                          ? "success"
                          : "neutral"
                    }
                  >
                    {RESERVATION_STATUS_LABELS[reservation.status]}
                  </StatusPill>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
      <Pagination
        offset={offset}
        limit={50}
        total={reservations.data.total}
        onChange={setOffset}
        disabled={reservations.refreshing}
      />
    </div>
  );
}
