import { useEffect, useMemo, useState } from "react";

import { type PoolListing, type ScreeningRound, type TaskProgress } from "../api";
import {
  CombinationSelect,
  combinationReady,
  operationKey,
  selectedCombinationId,
  useCombinationDetail,
  useCombinationSelection,
} from "../combinations";
import { useOperation, useResource } from "../data";
import { actionName, candidateName, factorDisplayName, parameterText, sortName, statusText, time } from "../format";
import { Link, navigate, queryValue, useLocation, withQuery } from "../router";
import { Empty, ErrorBanner, Icon, Loading, Notice, PageHeader, RefTrack, StatusMark } from "../ui";

type Filter = "all" | "passed" | "rejected" | "uncomputable";

const filterLabels: { key: Filter; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "passed", label: "通过" },
  { key: "rejected", label: "淘汰" },
  { key: "uncomputable", label: "不可计算" },
];

export default function Screening() {
  const location = useLocation();
  const pools = useResource<PoolListing>("/api/pools", { intervalMs: 20000 });
  const overview = useResource<{ recent_tasks: TaskProgress[] }>("/api/overview", { intervalMs: 10000 });
  const poolId = queryValue(location, "pool");
  const operationId = queryValue(location, "operation");
  const task = useResource<TaskProgress>(operationId ? `/api/operations/${encodeURIComponent(operationId)}` : null);
  const [filter, setFilter] = useState<Filter>("all");
  const [search, setSearch] = useState("");

  const listing = pools.data;
  const pool = useMemo(() => {
    if (!listing) return null;
    return listing.pools.find((item) => item.pool_id === poolId) ?? listing.pools.find((item) => item.screening) ?? listing.pools[0] ?? null;
  }, [listing, poolId]);
  const combination = useCombinationSelection(pool, location, { allowRemoved: Boolean(operationId) });
  const combinationDetail = useCombinationDetail(pool, combination, { intervalMs: 20000, operationId });
  const operation = useOperation((settled) => {
    void pools.refresh();
    void overview.refresh();
    void combinationDetail.refresh();
    navigate(
      withQuery("/screen", {
        pool: settled.target_id ?? poolId,
        combination: settled.combination_id ?? null,
        operation: settled.operation_id,
      }),
    );
  });

  const runtimePool = combinationDetail.detail;
  const selectedCombination = selectedCombinationId(combination);
  const currentTask = operationId && task.data?.operation_id === operationId ? task.data : null;
  const operationCombination = currentTask?.combination_id ?? null;
  const operationMatches =
    !operationId ||
    Boolean(
      currentTask &&
        currentTask.target_id === pool?.pool_id &&
        operationCombination === selectedCombination &&
        combination.mode !== "none",
    );

  const screening: ScreeningRound | null = operationId
    ? operationMatches
      ? (currentTask?.screening ?? null)
      : null
    : (runtimePool?.screening ?? null);
  const results = screening?.results ?? [];
  const ordered = screening?.ordered ?? [];
  const passed = results.filter((item) => item.status === "passed");
  const rejected = results.filter((item) => item.status === "rejected");
  const factorCount = new Set(results.flatMap((item) => item.factors.map((factor) => factor.factor_id))).size;
  const batch = runtimePool?.batch ?? null;
  const stockCode = queryValue(location, "stock");
  const selected =
    results.find((item) => item.stock_code === stockCode) ??
    results.find((item) => item.stock_code === ordered[0]) ??
    results.find((item) => item.status === "passed") ??
    results[0] ??
    null;

  const recentRuns = (overview.data?.recent_tasks ?? []).filter((item) => {
    if (!["pull_and_screen", "pool_poll"].includes(item.action)) return false;
    if (item.target_id !== pool?.pool_id) return false;
    if (combination.mode === "legacy") return item.combination_id == null;
    if (combination.mode === "explicit") return item.combination_id === selectedCombination;
    return false;
  });
  if (
    operationMatches &&
    currentTask &&
    ["pull_and_screen", "pool_poll"].includes(currentTask.action) &&
    !recentRuns.some((item) => item.operation_id === currentTask.operation_id)
  ) {
    recentRuns.unshift(currentTask);
  }
  const recordedSort =
    operationId && operationMatches ? currentTask?.configuration_snapshot?.sort : runtimePool?.configuration.sort ?? pool?.configuration.sort;
  const versionChanged = !operationId && Boolean(screening) && screening?.configuration_version !== runtimePool?.version;
  const sortKnown =
    Boolean(recordedSort) &&
    (operationId ? Boolean(currentTask?.configuration_snapshot) : screening?.configuration_version === runtimePool?.version);
  const sortValue = sortKnown && recordedSort ? sortName(recordedSort) : "未记录";
  const sortNote = sortKnown ? (operationId ? "按运行快照" : "按当前股池配置") : versionChanged ? "配置已变更，旧规则未记录" : "本轮未记录排序规则";

  useEffect(() => {
    setFilter("all");
    setSearch("");
  }, [screening?.operation_id, selectedCombination]);

  useEffect(() => {
    if (!operationId || !currentTask || !listing) return;
    if (operationMatches) {
      if (combination.mode === "explicit" && queryValue(location, "combination") !== selectedCombination) {
        navigate(
          withQuery("/screen", { pool: pool?.pool_id, combination: selectedCombination, operation: operationId }),
          { replace: true },
        );
      }
      return;
    }
    const operationPool = listing.pools.find((item) => item.pool_id === currentTask.target_id);
    if (operationPool && operationCombination) {
      navigate(
        withQuery("/screen", { pool: operationPool.pool_id, combination: operationCombination, operation: operationId }),
        { replace: true },
      );
      return;
    }
    if (operationPool && operationCombination === null && operationPool.configuration.combinations == null) {
      navigate(
        withQuery("/screen", { pool: operationPool.pool_id, operation: operationId }),
        { replace: true },
      );
      return;
    }
    navigate(withQuery("/screen", { pool: pool?.pool_id ?? null, combination: selectedCombination }), { replace: true });
  }, [
    combination.mode,
    currentTask,
    listing,
    location,
    operationCombination,
    operationId,
    operationMatches,
    pool?.pool_id,
    selectedCombination,
  ]);

  const filtered = results.filter((item) => {
    if (filter !== "all" && item.status !== filter) return false;
    if (search.trim()) {
      const needle = search.trim().toLowerCase();
      const name = candidateName(item.stock_code, batch).toLowerCase();
      if (!item.stock_code.toLowerCase().includes(needle) && !name.includes(needle)) return false;
    }
    return true;
  });

  function selectRun(value: string) {
    navigate(
      withQuery("/screen", {
        pool: pool?.pool_id ?? null,
        combination: selectedCombination,
        operation: value || null,
      }),
    );
  }

  function selectStock(code: string) {
    navigate(
      withQuery("/screen", {
        pool: poolId,
        combination: selectedCombination,
        operation: operationId,
        stock: code,
      }),
    );
  }

  async function start() {
    if (!pool || !combinationReady(combination, combinationDetail)) return;
    const targetCombinationId = selectedCombinationId(combination);
    await operation.start(operationKey(pool.pool_id, targetCombinationId), {
      action: "pull_and_screen",
      target_id: pool.pool_id,
      combination_id: targetCombinationId,
    });
  }

  return (
    <>
      <PageHeader
        title="筛选流程"
        meta={
          screening ? (
            <>
              {pool?.configuration.name ?? currentTask?.target_id ?? "股池"}
              {combination.mode === "explicit" && combination.selected ? ` · 组合 ${combination.selected.combination_id}` : ""} · 批次{" "}
              {screening.batch_id} · {time(screening.created_at)} · 配置 v{screening.configuration_version}
            </>
          ) : (
            "选择一次运行，回放候选、因子、条件与排序"
          )
        }
        actions={
          <>
            <CombinationSelect
              selection={combination}
              sources={listing?.sources ?? []}
              onChange={(next) => navigate(withQuery("/screen", { pool: pool?.pool_id ?? null, combination: next }))}
            />
            <button
              className="btn"
              onClick={() => void Promise.all([pools.refresh(), overview.refresh(), task.refresh(), combinationDetail.refresh()])}
              type="button"
            >
              <Icon name="refresh" size={14} />
              刷新
            </button>
            <button
              className="btn btn--primary"
              disabled={!pool || !combinationReady(combination, combinationDetail) || operation.busy}
              onClick={() => void start()}
              type="button"
            >
              <Icon name="play" size={14} />
              {operation.busy ? "正在执行…" : "开始本轮筛选"}
            </button>
          </>
        }
      />

      {pools.error ? <ErrorBanner message={pools.error} onRetry={() => void pools.refresh()} /> : null}
      {task.error ? <ErrorBanner message={task.error} onRetry={() => void task.refresh()} /> : null}
      {operation.error ? <ErrorBanner message={operation.error} /> : null}
      {combination.mode === "none" ? (
        <Notice tone="warn" title="未配置轮询组合">
          当前股池显式保存了空组合列表，不能提交人工筛选；请先到股池页保存至少一个轮询组合。
        </Notice>
      ) : null}
      {combinationDetail.error ? <ErrorBanner message={combinationDetail.error} onRetry={() => void combinationDetail.refresh()} /> : null}
      {combinationDetail.archived ? (
        <Notice tone="warn" title="组合已归档">
          该组合已从当前配置移除，只能查看历史运行记录，不能继续发起筛选。
        </Notice>
      ) : null}
      {operation.task ? (
        <Notice
          tone={operation.task.status === "failed" || operation.task.status === "blocked" ? "error" : "info"}
          title={`任务 ${statusText(operation.task.status)}`}
        >
          {operation.task.message}
        </Notice>
      ) : null}
      {pools.loading && !listing ? <Loading label="正在读取股池与运行记录" /> : null}
      {task.loading ? <Loading label="正在读取运行审计" /> : null}

      <section className="sheet mt-3">
        <div className="grid gap-3 px-4 py-3 md:grid-cols-[220px_1fr_auto] md:items-end">
          <label className="field">
            <span className="label">股池</span>
            <select
              className="input"
              onChange={(event) => navigate(withQuery("/screen", { pool: event.target.value }))}
              value={pool?.pool_id ?? ""}
            >
              {(listing?.pools ?? []).map((item) => (
                <option key={item.pool_id} value={item.pool_id}>
                  {item.configuration.name}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span className="label">运行记录</span>
            <select
              className="input"
              disabled={combination.mode === "none"}
              onChange={(event) => selectRun(event.target.value)}
              value={operationId ?? ""}
            >
              <option value="">最新一轮</option>
              {recentRuns.map((item) => (
                <option key={item.operation_id} value={item.operation_id}>
                  {time(item.created_at)} · {actionName(item.action)} · {statusText(item.status)}
                </option>
              ))}
            </select>
          </label>
          <div className="flex items-center gap-2 pb-0.5">
            <Link className="btn btn--quiet" href={withQuery("/", { pool: pool?.pool_id ?? null, combination: selectedCombination })}>
              返回指标单
            </Link>
          </div>
        </div>
      </section>

      {screening ? (
        <>
          <section aria-label="流程阶段" className="sheet mt-3 grid grid-cols-2 divide-x divide-rule md:grid-cols-5">
            {[
              { label: "候选", value: results.length, note: screening.batch_id },
              { label: "因子", value: factorCount, note: "按配置顺序执行" },
              { label: "条件", value: passed.length, note: `通过条件，淘汰 ${rejected.length} 只` },
              { label: "排序", value: sortValue, note: sortNote },
              { label: "有序", value: ordered.length, note: "等待买入检查" },
            ].map((item) => (
              <div className="px-4 py-3" key={item.label}>
                <div className="mono text-[9px] tracking-[0.1em] text-muted">{item.label}</div>
                <div className={`mt-1 font-mono leading-none ${item.label === "排序" ? "text-[13px] leading-tight" : "text-[20px]"} ${item.label === "有序" && screening.blocked_reason ? "text-red" : ""}`}>
                  {item.value}
                </div>
                <div className="mt-1 max-w-[24ch] truncate text-[10px] text-muted">{item.note}</div>
              </div>
            ))}
          </section>

          {screening.blocked_reason ? (
            <div className="mt-3">
              <Notice tone="error" title="本轮不交付买入候选">
                {screening.blocked_reason}
              </Notice>
            </div>
          ) : null}

          <div className="report-grid report-grid--audit mt-3">
            <section className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>逐股审计</h2>
                <span>
                  {filtered.length} / {results.length} 只
                </span>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-rule px-4 py-2">
                <div className="tabs border-b-0">
                  {filterLabels.map((item) => (
                    <button
                      aria-selected={filter === item.key}
                      key={item.key}
                      onClick={() => setFilter(item.key)}
                      type="button"
                    >
                      {item.label}
                      <span className="mono ml-1 text-[9px] text-muted">
                        {item.key === "all" ? results.length : results.filter((row) => row.status === item.key).length}
                      </span>
                    </button>
                  ))}
                </div>
                <label className="flex items-center gap-1.5 text-[10px] text-muted">
                  <Icon name="search" size={13} />
                  <input
                    aria-label="按代码或名称筛选"
                    className="input !h-7 !w-[150px] text-[10px]"
                    onChange={(event) => setSearch(event.target.value)}
                    placeholder="代码或名称"
                    value={search}
                  />
                </label>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>序</th>
                    <th>代码</th>
                    <th className="hidden sm:table-cell">名称</th>
                    <th className="num hidden sm:table-cell">评分</th>
                    <th>因子</th>
                    <th>状态</th>
                    <th className="hidden sm:table-cell">最后依据</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((row) => {
                    const filterable = row.factors.filter((factor) => factor.step !== "开盘涨幅排序");
                    const factorsPassed = filterable.filter((factor) => factor.status === "passed").length;
                    const factorsMissing = filterable.filter((factor) => factor.status === "uncomputable").length;
                    return (
                      <tr
                        className="click-row"
                        data-selected={row.stock_code === selected?.stock_code}
                        key={row.stock_code}
                        onClick={() => selectStock(row.stock_code)}
                      >
                        <td className="mono text-[10px] text-muted">{String(row.rank ?? "—").padStart(2, "0")}</td>
                        <td className="code">
                          <Link
                            className="text-ink no-underline hover:underline focus-visible:underline"
                            href={withQuery("/screen", {
                              pool: pool?.pool_id,
                              combination: selectedCombination,
                              operation: operationId,
                              stock: row.stock_code,
                            })}
                            onClick={(event) => event.stopPropagation()}
                          >
                            {row.stock_code}
                          </Link>
                        </td>
                        <td className="name hidden sm:table-cell">{candidateName(row.stock_code, batch)}</td>
                        <td className="num hidden sm:table-cell">{row.score ?? "—"}</td>
                        <td className="mono text-[10px]">
                          {factorsPassed}/{filterable.length}
                          {factorsMissing > 0 ? <span className="text-amber"> · 缺测 {factorsMissing}</span> : null}
                        </td>
                        <td>
                          <StatusMark status={row.status} />
                        </td>
                        <td className="hidden max-w-[26ch] truncate text-[10px] text-muted sm:table-cell" title={row.reason}>
                          {row.reason || "—"}
                        </td>
                      </tr>
                    );
                  })}
                  {filtered.length === 0 ? (
                    <tr>
                      <td className="text-[10px] text-muted" colSpan={7}>
                        当前筛选条件下没有候选。
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
              <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                审计覆盖原批次全部候选；不可计算不等于淘汰，缺测项仍可能影响入选或排序时整轮阻断。
              </div>
            </section>

            <aside className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>单股审计</h2>
                <span>{selected ? selected.stock_code : "未选择"}</span>
              </div>
              {selected ? (
                <>
                  <div className="border-b border-hair px-4 py-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="mt-1 text-[17px] font-semibold">
                          {selected.stock_code} {candidateName(selected.stock_code, batch)}
                        </div>
                        <div className="mt-1 text-[10px] text-muted">
                          评分 {selected.score ?? "—"}
                          {selected.rank ? ` · 有序候选 ${String(selected.rank).padStart(2, "0")}` : ""}
                        </div>
                      </div>
                      <StatusMark status={selected.status} />
                    </div>
                    {selected.reason ? <p className="mt-2 text-[10px] text-muted">{selected.reason}</p> : null}
                  </div>
                  <div className="px-4 py-1">
                    {selected.factors.map((factor) => (
                      <div className="border-b border-hair py-2 last:border-0" key={`${factor.factor_id}-${factor.step ?? ""}`}>
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[11px] font-medium">{factorDisplayName(factor.factor_id, factor.name, factor.step)}</span>
                          <StatusMark status={factor.status} />
                        </div>
                        {factor.step === "开盘涨幅排序" ? (
                          <div className="mt-1 flex items-center justify-between gap-2 text-[10px] text-muted">
                            <span>按开盘涨幅排序，不参与条件判断</span>
                            <span className="mono">{factor.value ?? "—"}</span>
                          </div>
                        ) : (
                          <>
                            <div className="mt-1">
                              <RefTrack condition={factor.condition} status={factor.status} value={factor.value} />
                            </div>
                            <div className="mt-1 flex items-start justify-between gap-2">
                              <span className="mono text-[9px] text-muted">{factor.condition || "无参考区间"}</span>
                              <span className="max-w-[18ch] text-right text-[9px] text-muted">{factor.reason}</span>
                            </div>
                          </>
                        )}
                        <div className="mt-1 mono text-[8px] text-muted">
                          {parameterText(factor.parameters)}
                          {factor.sources.length > 0 ? ` · ${factor.sources.join(", ")}` : ""}
                          {factor.fetched_at.length > 0 ? ` · ${time(factor.fetched_at[factor.fetched_at.length - 1])}` : ""}
                        </div>
                      </div>
                    ))}
                  </div>
                  <details className="border-t border-rule px-4 py-2">
                    <summary className="cursor-pointer text-[10px] text-muted">本轮方案与运行依据</summary>
                    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[10px]">
                      <dt className="text-muted">批次</dt>
                      <dd className="mono">{screening.batch_id}</dd>
                      <dt className="text-muted">交易日</dt>
                      <dd className="mono">{screening.trading_date}</dd>
                      <dt className="text-muted">配置版本</dt>
                      <dd className="mono">v{screening.configuration_version}</dd>
                      <dt className="text-muted">方案</dt>
                      <dd>{screening.selection?.plan_id ?? "—"} v{screening.selection?.version ?? "—"}</dd>
                      <dt className="text-muted">规则</dt>
                      <dd className="space-y-1">
                        {(screening.selection?.rules ?? []).map((rule) => (
                          <div key={rule}>{rule}</div>
                        ))}
                      </dd>
                    </dl>
                  </details>
                </>
              ) : (
                <Empty title="选择一只候选查看逐因子审计">审计覆盖原批次全部候选，包括淘汰与不可计算项。</Empty>
              )}
            </aside>
          </div>
        </>
      ) : (
        <div className="sheet mt-3">
          <Empty
            action={
              pool ? (
                <button
                  className="btn btn--primary"
                  disabled={!combinationReady(combination, combinationDetail) || operation.busy}
                  onClick={() => void start()}
                  type="button"
                >
                  {operation.busy ? "正在执行…" : "开始本轮筛选"}
                </button>
              ) : null
            }
            title="尚无可回放的筛选结果"
          >
            运行一次筛选后，这里会按候选、因子、条件、排序与有序候选展开逐股审计。
          </Empty>
        </div>
      )}
    </>
  );
}
