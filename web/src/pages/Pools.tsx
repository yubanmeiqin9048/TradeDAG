import { useEffect, useMemo, useRef, useState } from "react";

import { ApiError, api, jsonHeaders, type FactorDefinition, type PoolConfiguration, type PoolDetail, type PoolListing } from "../api";
import {
  CombinationSelect,
  combinationReady,
  operationKey,
  selectedCombinationId,
  useCombinationDetail,
  useCombinationSelection,
} from "../combinations";
import { useOperation, useResource } from "../data";
import { factorLabel, money, parameterText, percent, time } from "../format";
import { Link, navigate, queryValue, useLocation, withQuery } from "../router";
import { Empty, ErrorBanner, Field, Icon, Loading, Notice, PageHeader, StatusMark } from "../ui";

function poolStatus(pool: PoolDetail): { status: string; label: string } {
  if (pool.archived) return { status: "waiting", label: "已归档" };
  if (pool.error_code) return { status: "failed", label: "失败" };
  if (pool.screening?.blocked_reason) return { status: "blocked", label: "阻断" };
  if (pool.stale) return { status: "uncomputable", label: "待复查" };
  if (pool.screening) return { status: "passed", label: "已筛选" };
  return { status: "waiting", label: "未运行" };
}

function cloneConfiguration(value: PoolConfiguration): PoolConfiguration {
  return structuredClone(value);
}

function blankBuying(): NonNullable<PoolConfiguration["buying"]> {
  return {
    budget_yuan: "",
    allocation: "equal_cash",
    slots: null,
    commission_rate: "",
    minimum_commission_yuan: "",
    transfer_rate: "",
    fee_basis: "",
    buy_slippage_pct: "0",
  };
}

export default function Pools() {
  const location = useLocation();
  const pools = useResource<PoolListing>("/api/pools");
  const listing = pools.data;
  const poolId = queryValue(location, "pool");
  const selected = useMemo(() => {
    if (!listing) return null;
    return listing.pools.find((item) => item.pool_id === poolId) ?? listing.pools[0] ?? null;
  }, [listing, poolId]);
  const combination = useCombinationSelection(selected, location);
  const combinationDetail = useCombinationDetail(selected, combination);
  const operation = useOperation(() => {
    void pools.refresh();
    void combinationDetail.refresh();
  });

  const [draft, setDraft] = useState<PoolConfiguration | null>(null);
  const [draftPoolId, setDraftPoolId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const dirtyRef = useRef(false);
  const dirty = draft !== null && selected !== null && JSON.stringify(draft) !== JSON.stringify(selected.configuration);
  dirtyRef.current = dirty;

  useEffect(() => {
    if (!selected) return;
    if (selected.pool_id !== draftPoolId || !dirtyRef.current) {
      setDraft(cloneConfiguration(selected.configuration));
      setDraftPoolId(selected.pool_id);
    }
  }, [selected, draftPoolId]);

  useEffect(() => {
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [dirty]);

  const factorDefinitions = useMemo(() => {
    const map = new Map<string, FactorDefinition>();
    for (const factor of listing?.factors ?? []) map.set(factor.factor_id, factor);
    return map;
  }, [listing?.factors]);

  function update<K extends keyof PoolConfiguration>(key: K, value: PoolConfiguration[K]) {
    setDraft((current) => (current ? { ...current, [key]: value } : current));
    setFeedback("");
  }

  function updateBuying(key: keyof NonNullable<PoolConfiguration["buying"]>, value: string | number | null) {
    setDraft((current) => {
      if (!current) return current;
      const buying = current.buying ?? blankBuying();
      return { ...current, buying: { ...buying, [key]: value } };
    });
    setFeedback("");
  }

  function updateFactor(factorId: string, updateValue: (factor: NonNullable<PoolConfiguration["factors"]>[number]) => NonNullable<PoolConfiguration["factors"]>[number]) {
    setDraft((current) => {
      if (!current) return current;
      const factors = current.factors ?? [];
      const index = factors.findIndex((item) => item.factor_id === factorId);
      const next = [...factors];
      if (index >= 0) next[index] = updateValue(next[index]);
      return { ...current, factors: next };
    });
    setFeedback("");
  }

  function addFactor(factor: FactorDefinition) {
    setDraft((current) => {
      if (!current) return current;
      if ((current.factors ?? []).some((item) => item.factor_id === factor.factor_id)) return current;
      const parameters = Object.fromEntries(Object.keys(factor.parameters.properties ?? {}).map((key) => [key, ""]));
      return { ...current, factors: [...(current.factors ?? []), { factor_id: factor.factor_id, enabled: true, parameters }] };
    });
    setFeedback("");
  }

  function removeFactor(factorId: string) {
    setDraft((current) => (current ? { ...current, factors: (current.factors ?? []).filter((item) => item.factor_id !== factorId) } : current));
    setFeedback("");
  }

  function choosePool(next: PoolDetail) {
    if (next.pool_id === selected?.pool_id) return;
    if (dirty && !window.confirm("股池配置有未保存修改，确定放弃并切换？")) return;
    setError("");
    setFeedback("");
    navigate(withQuery("/pools", { pool: next.pool_id }));
  }

  function chooseCombination(next: string) {
    if (!selected) return;
    setError("");
    setFeedback("");
    navigate(withQuery("/pools", { pool: selected.pool_id, combination: next }));
  }

  async function save() {
    if (!selected || !draft) return;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      const saved = await api<PoolDetail>(`/api/pools/${encodeURIComponent(selected.pool_id)}`, {
        method: "PUT",
        headers: { ...jsonHeaders, "If-Match": String(selected.version) },
        body: JSON.stringify(draft),
      });
      setDraft(cloneConfiguration(saved.configuration));
      setDraftPoolId(saved.pool_id);
      setFeedback(`配置 v${saved.version} 已保存；后续接收的轮次使用新配置，原任务保留原快照。`);
      await pools.refresh();
      await combinationDetail.refresh();
    } catch (reason) {
      setError(
        reason instanceof ApiError && reason.status === 409
          ? "配置已被其他操作更新，请刷新后重新编辑。"
          : reason instanceof Error
            ? reason.message
            : "配置未保存。",
      );
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    if (!selected) return;
    setDraft(cloneConfiguration(selected.configuration));
    setError("");
    setFeedback("");
    await pools.refresh();
  }

  async function runScreening() {
    if (!selected || !combinationReady(combination, combinationDetail)) return;
    const combinationId = selectedCombinationId(combination);
    await operation.start(operationKey(selected.pool_id, combinationId), {
      action: "pull_and_screen",
      target_id: selected.pool_id,
      combination_id: combinationId,
    });
  }

  if (pools.loading && !listing) return <Loading label="正在读取股池配置" />;
  if (pools.error) return <ErrorBanner message={pools.error} onRetry={() => void pools.refresh()} />;
  if (!listing) return <Loading label="正在读取股池配置" />;
  if (listing.pools.length === 0) {
    return (
      <>
        <PageHeader title="股池" meta="筛选、预算与执行的业务单位" />
        <div className="sheet">
          <Empty title="尚未配置股池">本机配置初始化时会建立首个股池；请先完成部署配置。</Empty>
        </div>
      </>
    );
  }

  const mark = combinationDetail.detail
    ? poolStatus(combinationDetail.detail)
    : {
        status: combination.mode === "none" ? "waiting" : "idle",
        label: combination.mode === "none" ? "无组合" : combinationDetail.error ? "读取失败" : "读取中",
      };
  const buying = draft?.buying ?? null;
  const combinations = draft?.combinations ?? selected?.configuration.combinations ?? null;
  const screening = combinationDetail.detail?.screening ?? null;
  const batch = combinationDetail.detail?.batch ?? null;
  const combinationId = selectedCombinationId(combination);
  const detailPending = combination.mode === "explicit" && combinationDetail.loading;

  return (
    <>
      <PageHeader
        title="股池"
        meta={
          selected ? (
            <>
              {selected.configuration.name} · 配置 v{selected.version} · {selected.saved_at ? `保存于 ${time(selected.saved_at)}` : "尚未保存"}
              {combination.mode === "explicit" && combination.selected ? ` · 组合 ${combination.selected.combination_id}` : ""}
            </>
          ) : (
            "选择股池"
          )
        }
        actions={
          <>
            <CombinationSelect selection={combination} sources={listing.sources} onChange={chooseCombination} />
            <button
              className="btn"
              onClick={() => void Promise.all([pools.refresh(), combinationDetail.refresh()])}
              type="button"
            >
              <Icon name="refresh" size={14} />
              刷新
            </button>
            <Link className="btn" href={withQuery("/screen", { pool: selected?.pool_id ?? null, combination: combinationId })}>
              <Icon name="flow" size={14} />
              筛选流程
            </Link>
            <button
              className="btn btn--primary"
              disabled={!selected || !combinationReady(combination, combinationDetail) || operation.busy}
              onClick={() => void runScreening()}
              type="button"
            >
              <Icon name="play" size={14} />
              {operation.busy ? "正在执行…" : "开始本轮筛选"}
            </button>
          </>
        }
      />

      {error ? <ErrorBanner message={error} /> : null}
      {feedback ? <Notice title="已保存">{feedback}</Notice> : null}
      {operation.error ? <ErrorBanner message={operation.error} /> : null}
      {combination.mode === "none" ? (
        <Notice tone="warn" title="未配置轮询组合">
          当前股池显式保存了空组合列表，不能提交人工筛选；请先保存至少一个轮询组合。
        </Notice>
      ) : null}
      {combinationDetail.error ? <ErrorBanner message={combinationDetail.error} onRetry={() => void combinationDetail.refresh()} /> : null}
      {combinationDetail.archived ? (
        <Notice tone="warn" title="组合已归档">
          该组合已从当前配置移除，只能查看历史批次与筛选结果，不能继续发起筛选。
        </Notice>
      ) : null}

      <div className="report-grid report-grid--pools mt-3">
        <section className="sheet">
          <div className="sheet-heading">
            <h2>股池索引</h2>
            <span>{String(listing.pools.length).padStart(2, "0")}</span>
          </div>
          <div>
            {listing.pools.map((pool) => {
              const rowMark = poolStatus(pool);
              return (
                <button
                  className="pool-row"
                  key={pool.pool_id}
                  onClick={() => choosePool(pool)}
                  type="button"
                  aria-current={pool.pool_id === selected?.pool_id ? "page" : undefined}
                >
                  <strong>{pool.configuration.name}</strong>
                  <StatusMark label={rowMark.label} status={rowMark.status} />
                  <small>
                    {listing.sources.find((item) => item.key === pool.configuration.source)?.name ?? pool.configuration.source} ·{" "}
                    {pool.configuration.factors?.filter((factor) => factor.enabled).length ?? 0} 项因子
                  </small>
                </button>
              );
            })}
          </div>
        </section>

        <section className="min-w-0 space-y-3">
          <section className="sheet">
            <div className="sheet-heading">
              <h2>{selected?.configuration.name ?? "股池配置"}</h2>
              <span>
                配置 v{selected?.version ?? "—"} / {mark.label}
              </span>
            </div>
            <div className="border-b border-rule px-4 py-3">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <StatusMark label={mark.label} status={mark.status} />
                    <span className="mono text-[9px] text-muted">批次 {screening?.trading_date ?? batch?.trading_date ?? "尚未取得"}</span>
                    <span className="mono text-[9px] text-muted">候选 {screening?.results.length ?? batch?.candidates.length ?? 0} 只</span>
                    <span className="mono text-[9px] text-muted">有序 {screening?.ordered?.length ?? 0} 只</span>
                  </div>
                  <p className="mt-2 max-w-[90ch] text-[11px] text-muted">
                    {detailPending
                      ? "正在读取所选组合的批次与筛选结果。"
                      : combination.mode === "none"
                        ? "当前股池显式设定了空组合列表，不能开始筛选。"
                        : combinationDetail.detail?.message ||
                          (screening
                            ? `批次 ${screening.batch_id} 已发布；${screening.results.length} 只候选完成筛选，${screening.ordered?.length ?? 0} 只有序。`
                            : "尚未取得候选；保存配置后可开始本轮筛选。")}
                  </p>
                </div>
                <Link className="btn btn--quiet" href={withQuery("/screen", { pool: selected?.pool_id ?? null, combination: combinationId })}>
                  查看逐股审计
                  <Icon name="arrow" size={13} />
                </Link>
              </div>
              {screening?.blocked_reason ? (
                <div className="mt-3">
                  <Notice tone="error" title="本轮阻断">{screening.blocked_reason}</Notice>
                </div>
              ) : null}
              {combinationDetail.detail?.configuration_errors && combinationDetail.detail.configuration_errors.length > 0 ? (
                <div className="mt-3">
                  <Notice tone="warn" title="配置提醒">{combinationDetail.detail.configuration_errors.join("；")}</Notice>
                </div>
              ) : null}
            </div>

            <div className="grid gap-3 px-4 py-3 md:grid-cols-2">
              <Field label="股池名称">
                <input className="input" onChange={(event) => update("name", event.target.value)} value={draft?.name ?? ""} />
              </Field>
              <Field label="外部策略">
                <select className="input" onChange={(event) => update("source", event.target.value)} value={draft?.source ?? ""}>
                  {listing.sources.map((source) => (
                    <option key={source.key} value={source.key}>
                      {source.name}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="处理顺序">
                <input
                  className="input mono"
                  min={0}
                  onChange={(event) => update("processing_order", Number(event.target.value))}
                  type="number"
                  value={draft?.processing_order ?? 0}
                />
              </Field>
              <Field label="候选排序">
                <select className="input" onChange={(event) => update("sort", event.target.value)} value={draft?.sort ?? "source"}>
                  <option value="source">来源顺序</option>
                  <option value="open_rise_asc">开盘涨幅升序</option>
                  <option value="open_rise_desc">开盘涨幅降序</option>
                </select>
              </Field>
              <Field label="轮询开始（北京时间）">
                <input className="input mono" onChange={(event) => update("polling_start", event.target.value)} placeholder="09:30" value={draft?.polling_start ?? ""} />
              </Field>
              <Field label="轮询结束（不包含）">
                <input className="input mono" onChange={(event) => update("polling_end", event.target.value)} placeholder="15:00" value={draft?.polling_end ?? ""} />
              </Field>
              <Field label="轮询间隔（秒）">
                <input
                  className="input mono"
                  min={1}
                  onChange={(event) => update("polling_interval_seconds", Number(event.target.value))}
                  type="number"
                  value={draft?.polling_interval_seconds ?? 30}
                />
              </Field>
              <Field label="参加自动轮询">
                <label className="flex h-[34px] items-center gap-2 text-[12px]">
                  <input checked={draft?.polling_enabled ?? false} onChange={(event) => update("polling_enabled", event.target.checked)} type="checkbox" />
                  启用
                </label>
              </Field>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-rule px-4 py-2">
              <span className="text-[10px] text-muted">
                {combination.mode === "explicit"
                  ? "本池使用轮询组合；请在上方选择组合后运行，因子仅对「按当前筛选配置」的组合生效。"
                  : combination.mode === "none"
                    ? "当前配置显式保存了空组合列表；保存至少一个组合后才能筛选。"
                    : "单组合配置；因子按保存顺序执行。"}
              </span>
              <div className="flex gap-2">
                <button className="btn" disabled={!dirty || busy} onClick={() => void reset()} type="button">
                  放弃修改
                </button>
                <button className="btn btn--primary" disabled={!dirty || busy} onClick={() => void save()} type="button">
                  {busy ? "保存中…" : "保存配置"}
                </button>
              </div>
            </div>
          </section>

          <section className="sheet">
            <div className="sheet-heading">
              <h2>因子配置</h2>
              <span>
                {draft?.factors?.filter((factor) => factor.enabled).length ?? 0} 项启用 / {draft?.factors?.length ?? 0} 项保存
              </span>
            </div>
            <div className="px-4 py-1">
              {(draft?.factors ?? []).length === 0 ? (
                <Empty
                  action={
                    <Link className="btn" href="/factors">
                      前往因子库
                    </Link>
                  }
                  title="尚未配置因子"
                >
                  因子库提供注册因子的参数说明和可复用预设；应用预设会写入本池的因子配置。
                </Empty>
              ) : (
                (draft?.factors ?? []).map((factor) => {
                  const definition = factorDefinitions.get(factor.factor_id);
                  const properties = definition?.parameters.properties ?? {};
                  return (
                    <div className="border-b border-hair py-3 last:border-b-0" key={factor.factor_id}>
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[12px] font-medium">{factorLabel(factor.factor_id, definition?.name ?? "")}</span>
                            <span className="mono text-[9px] text-muted">{factor.factor_id}</span>
                            {factor.enabled ? <StatusMark status="passed" label="启用" /> : <span className="marker">停用</span>}
                          </div>
                          <div className="mt-1 mono text-[9px] text-muted">{parameterText(factor.parameters)}</div>
                        </div>
                        <div className="flex items-center gap-2">
                          <label className="flex items-center gap-1.5 text-[10px] text-muted">
                            <input
                              checked={factor.enabled}
                              onChange={(event) => updateFactor(factor.factor_id, (item) => ({ ...item, enabled: event.target.checked }))}
                              type="checkbox"
                            />
                            启用
                          </label>
                          <button className="btn btn--quiet text-red" onClick={() => removeFactor(factor.factor_id)} type="button">
                            移除
                          </button>
                        </div>
                      </div>
                      <div className="mt-2 grid gap-2 sm:grid-cols-3">
                        {Object.keys(properties).length === 0 ? (
                          <span className="text-[10px] text-muted">该因子无参数。</span>
                        ) : (
                          Object.keys(properties).map((key) => (
                            <Field hint={properties[key]?.title ?? key} key={key} label={key}>
                              <input
                                className="input mono"
                                inputMode="decimal"
                                onChange={(event) =>
                                  updateFactor(factor.factor_id, (item) => ({
                                    ...item,
                                    parameters: { ...item.parameters, [key]: event.target.value },
                                  }))
                                }
                                step="any"
                                type="number"
                                value={factor.parameters[key] ?? ""}
                              />
                            </Field>
                          ))
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
            {listing.factors.length > 0 ? (
              <div className="flex flex-wrap items-center gap-2 border-t border-rule px-4 py-2">
                <span className="text-[10px] text-muted">添加因子</span>
                <select
                  className="input !h-8 !w-auto min-w-[160px] text-[11px]"
                  onChange={(event) => {
                    const factor = factorDefinitions.get(event.target.value);
                    if (factor) addFactor(factor);
                    event.target.value = "";
                  }}
                  value=""
                >
                  <option value="">选择因子…</option>
                  {listing.factors
                    .filter((factor) => !(draft?.factors ?? []).some((item) => item.factor_id === factor.factor_id))
                    .map((factor) => (
                      <option key={factor.factor_id} value={factor.factor_id}>
                        {factorLabel(factor.factor_id, factor.name)}
                      </option>
                    ))}
                </select>
                <Link className="btn btn--quiet ml-auto" href="/factors">
                  用预设配置
                  <Icon name="arrow" size={13} />
                </Link>
              </div>
            ) : null}
          </section>

          <section className="sheet">
            <div className="sheet-heading">
              <h2>预算与费用</h2>
              <span>{buying ? "买入已授权" : "未授权买入"}</span>
            </div>
            {buying ? (
              <>
                <div className="grid gap-3 px-4 py-3 md:grid-cols-2">
                  <Field label="持续预算本金（元）">
                    <input className="input mono" inputMode="decimal" onChange={(event) => updateBuying("budget_yuan", event.target.value)} value={buying.budget_yuan} />
                  </Field>
                  <Field label="分配方式">
                    <select className="input" onChange={(event) => updateBuying("allocation", event.target.value)} value={buying.allocation}>
                      <option value="equal_cash">等分现金</option>
                      <option value="slots">固定槽位</option>
                    </select>
                  </Field>
                  <Field label="槽位数">
                    <input
                      className="input mono"
                      disabled={buying.allocation !== "slots"}
                      min={1}
                      onChange={(event) => updateBuying("slots", event.target.value === "" ? null : Number(event.target.value))}
                      type="number"
                      value={buying.slots ?? ""}
                    />
                  </Field>
                  <Field label="佣金费率（小数比例）">
                    <input className="input mono" inputMode="decimal" onChange={(event) => updateBuying("commission_rate", event.target.value)} value={buying.commission_rate} />
                  </Field>
                  <Field label="最低佣金（元）">
                    <input className="input mono" inputMode="decimal" onChange={(event) => updateBuying("minimum_commission_yuan", event.target.value)} value={buying.minimum_commission_yuan} />
                  </Field>
                  <Field label="过户费率（小数比例）">
                    <input className="input mono" inputMode="decimal" onChange={(event) => updateBuying("transfer_rate", event.target.value)} value={buying.transfer_rate} />
                  </Field>
                  <Field label="费用估算依据">
                    <input className="input" onChange={(event) => updateBuying("fee_basis", event.target.value)} value={buying.fee_basis} />
                  </Field>
                  <Field label="买入滑点（百分数）">
                    <input className="input mono" inputMode="decimal" onChange={(event) => updateBuying("buy_slippage_pct", event.target.value)} value={buying.buy_slippage_pct} />
                  </Field>
                </div>
                <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                  股池预算、账户实际可用现金与持仓归属分别核算；槽位数量按预算等分，不替代账户现金。
                </div>
              </>
            ) : (
              <Empty
                action={
                  <button className="btn" onClick={() => update("buying", blankBuying())} type="button">
                    填写买入预算
                  </button>
                }
                title="当前未授权买入"
              >
                没有预算时只能查看与筛选，不会生成买入计划。填写完整预算、费用与滑点后再保存。
              </Empty>
            )}
          </section>

          <section className="sheet">
            <div className="sheet-heading">
              <h2>卖出条件</h2>
              <span>{draft?.selling ? "已配置" : "未配置"}</span>
            </div>
            {draft?.selling ? (
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 px-4 py-3 text-[11px]">
                <dt className="text-muted">止盈</dt>
                <dd className="mono">{draft.selling.take_profit_pct ? percent(draft.selling.take_profit_pct) : "未启用"}</dd>
                <dt className="text-muted">止损</dt>
                <dd className="mono">{draft.selling.stop_loss_pct ? percent(draft.selling.stop_loss_pct) : "未启用"}</dd>
                <dt className="text-muted">最长持有</dt>
                <dd className="mono">{draft.selling.max_holding_days ? `${draft.selling.max_holding_days} 个交易日` : "未启用"}</dd>
                <dt className="text-muted">定日定时</dt>
                <dd className="mono">{draft.selling.timed ? `${draft.selling.timed.trading_days} 个交易日后 ${draft.selling.timed.submit_time}` : "未启用"}</dd>
                <dt className="text-muted">卖出滑点</dt>
                <dd className="mono">{percent(draft.selling.sell_slippage_pct ?? "0")}</dd>
                <dt className="text-muted">竞价折价</dt>
                <dd className="mono">{draft.selling.auction_discount_pct ? percent(draft.selling.auction_discount_pct) : "未授权竞价"}</dd>
              </dl>
            ) : (
              <Empty title="当前未配置卖出条件">卖出按股池统一管理；不配置条件时不会自动生成卖单。</Empty>
            )}
            <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
              多个命中条件共用一份卖单；关闭自动卖出不会自动撤单。配置编辑在后续版本开放。
            </div>
          </section>

          <section className="sheet">
            <div className="sheet-heading">
              <h2>轮询组合</h2>
              <span>{combination.mode === "legacy" ? "单组合" : `${combinations?.length ?? 0} 个组合`}</span>
            </div>
            {combinations && combinations.length > 0 ? (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>组合</th>
                    <th>外部策略</th>
                    <th>选股方案</th>
                    <th>轮询窗口</th>
                    <th>间隔</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  {combinations.map((combo) => (
                    <tr key={combo.combination_id}>
                      <td className="code">{combo.combination_id}</td>
                      <td>{listing.sources.find((item) => item.key === combo.source)?.name ?? combo.source}</td>
                      <td>{listing.selection_plans.find((item) => item.plan_id === (combo.selection_plan ?? "configured"))?.name ?? combo.selection_plan ?? "configured"}</td>
                      <td className="mono text-[10px]">
                        {combo.polling_start} – {combo.polling_end}
                      </td>
                      <td className="num">{combo.polling_interval_seconds}s</td>
                      <td>{combo.polling_enabled ? <StatusMark status="passed" label="参加" /> : <span className="marker">停用</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="px-4 py-3 text-[11px] text-muted">
                {combination.mode === "none"
                  ? "当前配置显式保存了空组合列表；不会退回单组合运行，请先保存至少一个组合。"
                  : "单组合使用上方外部策略、轮询窗口与选股方案；保存后按处理顺序参与自动轮询。"}
              </div>
            )}
          </section>

          <section className="sheet p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-[12px] font-semibold">运行账目</h2>
                <p className="mt-1 text-[10px] text-muted">股池预算、账户现金与持仓归属分别表达；数值来自本机记录。</p>
              </div>
              <span className="marker">{screening ? `本轮 ${screening.results.length} 只候选` : "尚未筛选"}</span>
            </div>
            <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-[11px]">
              <dt className="text-muted">股池预算</dt>
              <dd className="mono">{selected?.budget?.configured_yuan ? money(selected.budget.configured_yuan) : "未授权买入"}</dd>
              <dt className="text-muted">持仓本金</dt>
              <dd className="mono">{selected?.budget ? money(selected.budget.position_principal_yuan) : "—"}</dd>
              <dt className="text-muted">预占本金 / 费用</dt>
              <dd className="mono">{selected?.budget ? `${money(selected.budget.reserved_principal_yuan)} / ${money(selected.budget.reserved_fee_yuan)}` : "—"}</dd>
              <dt className="text-muted">剩余预算</dt>
              <dd className="mono">{selected?.budget ? money(selected.budget.remaining_yuan) : "—"}</dd>
              <dt className="text-muted">账户可用</dt>
              <dd className="mono">{selected?.account?.available_cash_yuan ? money(selected.account.available_cash_yuan) : "—"}</dd>
              <dt className="text-muted">最近成功</dt>
              <dd className="mono">{combinationDetail.detail?.last_success ? time(combinationDetail.detail.last_success) : "尚未成功"}</dd>
            </dl>
          </section>
        </section>
      </div>
    </>
  );
}
