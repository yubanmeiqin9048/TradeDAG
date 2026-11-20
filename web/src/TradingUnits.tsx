import { useEffect, useState } from "react";

import { unitRequest, UnitRequestError, type AssetView, type AssignmentCommand, type AssignmentLot, type AssignmentPreview, type TradingUnit, type UnitLedger } from "./trading-unit-api";

type UnitPage = { items: TradingUnit[]; total: number; updated_at: string };
const blankLot: AssignmentLot = { market: "SZ", code: "", quantity: 100, acquired_on: "", cost_amount: "", basis: "" };

export default function TradingUnits() {
  const [page, setPage] = useState<UnitPage>();
  const [offset, setOffset] = useState(0);
  const [ledger, setLedger] = useState<UnitLedger>();
  const [name, setName] = useState("");
  const [limit, setLimit] = useState(3);
  const [mode, setMode] = useState<TradingUnit["allocation_mode"]>("remaining_slots");
  const [createName, setCreateName] = useState("");
  const [creation, setCreation] = useState<{ name: string; request_id: string }>();
  const [assets, setAssets] = useState<AssetView>();
  const [cash, setCash] = useState("0.00");
  const [lots, setLots] = useState<AssignmentLot[]>([]);
  const [draftLot, setDraftLot] = useState<AssignmentLot>({ ...blankLot });
  const [pending, setPending] = useState<AssignmentCommand>();
  const [preview, setPreview] = useState<AssignmentPreview>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function act(work: () => Promise<void>) {
    setBusy(true); setError("");
    try { await work(); } catch (reason) { setError(reason instanceof Error ? reason.message : "操作失败，请重试。"); } finally { setBusy(false); }
  }
  async function reload(start = offset) {
    setPage(await unitRequest<UnitPage>(`/api/trading-units?offset=${start}&limit=20`)); setOffset(start);
  }
  async function select(identity: string) {
    const result = await unitRequest<UnitLedger>(`/api/trading-units/${identity}/ledger`);
    setLedger(result); setName(result.unit.name); setLimit(result.unit.max_holdings); setMode(result.unit.allocation_mode);
  }
  useEffect(() => { void act(() => reload(0)); }, []);

  async function create() {
    const command = creation?.name === createName.trim() ? creation : { request_id: crypto.randomUUID(), name: createName.trim() };
    setCreation(command);
    const unit = await unitRequest<TradingUnit>("/api/trading-units", "POST", { ...command, max_holdings: 3, allocation_mode: "remaining_slots" });
    setCreation(undefined); setCreateName(""); setPreview(undefined); setLots([]); setCash("0.00");
    await reload(0); await select(unit.unit_id);
  }
  async function configure(archived = ledger?.unit.archived) {
    if (!ledger) return;
    await unitRequest(`/api/trading-units/${ledger.unit.unit_id}`, "PATCH", { expected_revision: ledger.unit.revision, name, max_holdings: limit, allocation_mode: mode, archived });
    setPreview(undefined); await select(ledger.unit.unit_id); await reload();
  }
  async function makePreview() {
    if (!ledger) return;
    const draft = { unit_id: ledger.unit.unit_id, cash, lots };
    const same = pending && JSON.stringify({ unit_id: pending.unit_id, cash: pending.cash, lots: pending.lots }) === JSON.stringify(draft);
    const command = same ? pending : { ...draft, request_id: crypto.randomUUID() };
    setPending(command);
    setPreview(await unitRequest<AssignmentPreview>("/api/asset-assignments/preview", "POST", command));
  }
  async function confirm() {
    if (!preview || !ledger) return;
    try {
      await unitRequest(`/api/asset-assignments/${preview.preview_id}/confirm`, "POST");
      setPreview(undefined); setPending(undefined); setCash("0.00"); setLots([]);
      await select(ledger.unit.unit_id); await reload();
      setAssets(await unitRequest<AssetView>("/api/account-assets"));
    } catch (reason) {
      if (reason instanceof UnitRequestError && reason.status === 409) { setPreview(undefined); setPending(undefined); }
      throw reason;
    }
  }

  return <section className="grid gap-5" aria-label="交易单元与持仓">
    <h2 className="text-xl">交易单元与持仓</h2>
    {error && <p role="alert">{error}</p>}
    <form className="sheet p-4" onSubmit={(event) => { event.preventDefault(); void act(create); }}>
      <label>单元名称<input className="border border-rule p-2" value={createName} required maxLength={100} onChange={(event) => setCreateName(event.target.value)} /></label>
      <button disabled={busy || !createName.trim()}>新建交易单元</button>
    </form>
    <div className="sheet p-4">
      <h3>交易单元（{page?.total ?? "—"}）</h3>
      {!page && <p role="status">正在加载单元…</p>}{page?.total === 0 && <p>尚无交易单元；未分配资产不供自动交易。</p>}
      {page?.items.map((unit) => <button className="m-2 border border-rule p-2" disabled={busy} key={unit.unit_id} onClick={() => { setPreview(undefined); setPending(undefined); setLots([]); setCash("0.00"); void act(() => select(unit.unit_id)); }}>{unit.name}{unit.archived ? "（已归档）" : ""}</button>)}
      <button disabled={busy} onClick={() => void act(async () => { await reload(); if (ledger) await select(ledger.unit.unit_id); })}>刷新单元</button>
      {page && <p>更新时间：{new Date(page.updated_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}（北京时间） <button disabled={busy || offset === 0} onClick={() => void act(() => reload(offset - 20))}>上一页</button> <button disabled={busy || offset + 20 >= page.total} onClick={() => void act(() => reload(offset + 20))}>下一页</button></p>}
    </div>
    {ledger && <div className="sheet grid gap-3 p-4">
      <h3>{ledger.unit.name} · {ledger.unit.archived ? "已归档" : "可用"}</h3>
      <p>单元现金：{ledger.unit.cash} 元；资金预占：{ledger.reserved_cash} 元；已占名额：{ledger.occupied_slots}</p>
      <form className="flex flex-wrap gap-3" onSubmit={(event) => { event.preventDefault(); void act(() => configure()); }}>
        <label>修改名称<input className="border border-rule p-2" value={name} required onChange={(event) => setName(event.target.value)} /></label>
        <label>最大持股数<input className="border border-rule p-2" type="number" min={1} max={10000} value={limit} onChange={(event) => setLimit(Number(event.target.value))} /></label>
        <label>现金分配方式<select value={mode} onChange={(event) => setMode(event.target.value as TradingUnit["allocation_mode"])}><option value="remaining_slots">按剩余名额分配</option><option value="batch_equal">本批等权</option></select></label>
        <button disabled={busy}>保存单元配置</button>
      </form>
      <button disabled={busy} onClick={() => void act(() => configure(!ledger.unit.archived))}>{ledger.unit.archived ? "恢复单元" : "归档单元"}</button>
      <p>待处理事项：{ledger.pending_items.join("；") || "无"}</p>
      <h4>归属持仓</h4>{ledger.positions.length === 0 && <p>本单元尚无持仓</p>}
      {ledger.positions.map((position) => <div key={position.position_id}><p>{position.market}:{position.code} · {position.quantity} 股 · 成本价 {position.cost_price} 元/股 · 最早取得 {position.acquired_on}</p><ul>{position.lots.map((lot) => <li key={lot.lot_id}>{lot.acquired_on} · {lot.quantity} 股 · 含费成本 {lot.cost_amount} 元 · {lot.basis}</li>)}</ul></div>)}
      {ledger.reservations.map((item) => <p key={item.order_id}>原单 {item.order_id}：{item.market}:{item.code} {item.side === "buy" ? "买入" : "卖出"}，预占 {item.cash} 元 / {item.quantity} 股</p>)}
    </div>}
    <div className="sheet grid gap-3 p-4">
      <h3>账户资产归属</h3><p>空库不表示账户为空。先查询账户，再预览并确认归属；确认会重新检查账户和占用。</p>
      <button disabled={busy} onClick={() => void act(async () => { setAssets(undefined); setPreview(undefined); setAssets(await unitRequest<AssetView>("/api/account-assets")); })}>查询账户资产</button>
      {assets && <><p>账户：{assets.account.account_id} · 可用现金：{assets.account.available_cash} 元</p><p>未分配现金：{assets.unallocated_cash} 元</p><p>查询时间：{new Date(assets.account.completed_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}（北京时间）</p>{assets.issues.map((issue) => <p key={issue}>{issue}</p>)}<h4>账户完整持仓</h4>{assets.account.positions.map((item) => <p key={`${item.market}:${item.code}`}>{item.market}:{item.code} · 总量 {item.quantity} 股 · 账户可卖 {item.sellable_quantity} 股</p>)}<h4>未分配持仓</h4>{assets.unallocated_positions.map((item) => <p key={`${item.market}:${item.code}`}>{item.market}:{item.code} · {item.quantity} 股</p>)}</>}
      {ledger && assets && !ledger.unit.archived && assets.issues.length === 0 && <>
        <label>归属现金（元）<input className="border border-rule p-2" type="number" min={0} step="0.01" value={cash} disabled={busy || !!preview} onChange={(event) => setCash(event.target.value)} /></label>
        <form className="flex flex-wrap gap-3" onSubmit={(event) => { event.preventDefault(); setLots([...lots, draftLot]); setDraftLot({ ...blankLot }); }}>
          <label>市场<select value={draftLot.market} disabled={!!preview} onChange={(event) => setDraftLot({ ...draftLot, market: event.target.value as "SH" | "SZ" })}><option value="SH">上海</option><option value="SZ">深圳</option></select></label>
          <label>代码<input required pattern="[0-9]{6}" value={draftLot.code} disabled={!!preview} onChange={(event) => setDraftLot({ ...draftLot, code: event.target.value })} /></label>
          <label>归属股数<input type="number" required min={1} step={1} value={draftLot.quantity} disabled={!!preview} onChange={(event) => setDraftLot({ ...draftLot, quantity: Number(event.target.value) })} /></label>
          <label>原成交日期<input type="date" required value={draftLot.acquired_on} disabled={!!preview} onChange={(event) => setDraftLot({ ...draftLot, acquired_on: event.target.value })} /></label>
          <label>含买费成本（元）<input type="number" required min="0.01" step="0.01" value={draftLot.cost_amount} disabled={!!preview} onChange={(event) => setDraftLot({ ...draftLot, cost_amount: event.target.value })} /></label>
          <label>成本与日期依据<input required value={draftLot.basis} disabled={!!preview} onChange={(event) => setDraftLot({ ...draftLot, basis: event.target.value })} /></label>
          <button disabled={busy || !!preview}>加入归属批次</button>
        </form>
        {lots.map((lot, index) => <p key={index}>{lot.market}:{lot.code} {lot.quantity} 股，{lot.acquired_on}，含费成本 {lot.cost_amount} 元 <button disabled={busy || !!preview} onClick={() => setLots(lots.filter((_, i) => i !== index))}>移除此批次</button></p>)}
        <button disabled={busy || !!preview} onClick={() => void act(makePreview)}>预览资产归属</button>
        {preview && <div><h4>待确认：{ledger.unit.name}</h4><p>现金 {preview.command.cash} 元，{preview.command.lots.length} 个取得批次</p><button disabled={busy} onClick={() => void act(confirm)}>确认本次归属</button><button disabled={busy} onClick={() => { setPreview(undefined); setPending(undefined); }}>返回修改</button></div>}
      </>}
    </div>
  </section>;
}
