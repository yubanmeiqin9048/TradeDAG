import { useMemo } from "react";

import { type FactorExplanation, type Overview as OverviewData, type PoolDetail, type PoolListing } from "../api";
import {
  CombinationSelect,
  combinationReady,
  operationKey,
  selectedCombinationId,
  useCombinationDetail,
  useCombinationSelection,
} from "../combinations";
import { useOperation, useResource } from "../data";
import { candidateName, factorDisplayName, factorLabel, money, parameterText, sortName, statusText, time } from "../format";
import { Link, navigate, queryValue, useLocation, withQuery } from "../router";
import { Empty, ErrorBanner, Icon, Loading, Notice, PageHeader, RefTrack, StatusMark } from "../ui";

function poolStatus(pool: PoolDetail): { status: string; label: string } {
  if (pool.archived) return { status: "waiting", label: "已归档" };
  if (pool.error_code) return { status: "failed", label: "失败" };
  if (pool.screening?.blocked_reason) return { status: "blocked", label: "阻断" };
  if (pool.stale) return { status: "uncomputable", label: "待复查" };
  if (pool.screening) return { status: "passed", label: "已筛选" };
  return { status: "waiting", label: "未运行" };
}

function sourceName(pool: PoolDetail, listing: PoolListing): string {
  return listing.sources.find((item) => item.key === pool.configuration.source)?.name ?? pool.configuration.source;
}

function factorSummary(results: { factors: FactorExplanation[] }[]) {
  const rows = new Map<string, { factorId: string; name: string; condition: string; parameters: Record<string, unknown>; passed: number; rejected: number; missing: number; notRun: number; source: string; fetchedAt: string | null }>();
  for (const candidate of results) {
    for (const factor of candidate.factors) {
      if (factor.step === "开盘涨幅排序") continue;
      const row = rows.get(factor.factor_id) ?? {
        factorId: factor.factor_id,
        name: factor.name,
        condition: "",
        parameters: factor.parameters,
        passed: 0,
        rejected: 0,
        missing: 0,
        notRun: 0,
        source: "",
        fetchedAt: null,
      };
      if (!row.condition && factor.condition) row.condition = factor.condition;
      if (factor.sources.length > 0) {
        let latest: string | null = null;
        let latestAt = Number.NEGATIVE_INFINITY;
        for (const value of factor.fetched_at) {
          const parsed = Date.parse(value);
          if (Number.isFinite(parsed) && parsed > latestAt) {
            latest = value;
            latestAt = parsed;
          }
        }
        const currentAt = row.fetchedAt ? Date.parse(row.fetchedAt) : Number.NEGATIVE_INFINITY;
        if (!row.source || (latest && latestAt > currentAt)) {
          row.source = factor.sources.join(", ");
          row.fetchedAt = latest;
        }
      }
      if (factor.status === "passed") row.passed += 1;
      else if (factor.status === "rejected") row.rejected += 1;
      else if (factor.status === "uncomputable") row.missing += 1;
      else row.notRun += 1;
      rows.set(factor.factor_id, row);
    }
  }
  return [...rows.values()];
}

function orderedResults(pool: PoolDetail | null) {
  const screening = pool?.screening;
  if (!screening) return [];
  const byCode = new Map(screening.results.map((item) => [item.stock_code, item]));
  if (screening.ordered && screening.ordered.length > 0) {
    return screening.ordered.map((code) => byCode.get(code)).filter((item): item is NonNullable<typeof item> => item !== undefined);
  }
  return screening.results
    .filter((item) => item.status === "passed")
    .sort((left, right) => (left.rank ?? Number.MAX_SAFE_INTEGER) - (right.rank ?? Number.MAX_SAFE_INTEGER));
}

function candidateFactors(candidate: { factors: FactorExplanation[] } | null) {
  return candidate?.factors ?? [];
}

export default function Overview() {
  const location = useLocation();
  const pools = useResource<PoolListing>("/api/pools", { intervalMs: 20000 });
  const overview = useResource<OverviewData>("/api/overview", { intervalMs: 10000 });
  const listing = pools.data;
  const poolId = queryValue(location, "pool");
  const selectedPool = useMemo(() => {
    if (!listing) return null;
    return listing.pools.find((item) => item.pool_id === poolId) ?? listing.pools.find((item) => item.screening) ?? listing.pools[0] ?? null;
  }, [listing, poolId]);
  const combination = useCombinationSelection(selectedPool, location);
  const combinationDetail = useCombinationDetail(selectedPool, combination, { intervalMs: 20000 });
  const operation = useOperation(() => {
    void pools.refresh();
    void overview.refresh();
    void combinationDetail.refresh();
  });

  const runtimePool = combinationDetail.detail;
  const combinationId = selectedCombinationId(combination);
  const screening = runtimePool?.screening ?? null;
  const results = screening?.results ?? [];
  const passed = results.filter((item) => item.status === "passed");
  const rejected = results.filter((item) => item.status === "rejected");
  const uncomputable = results.filter((item) => item.status === "uncomputable" || item.factors.some((factor) => factor.status === "uncomputable"));
  const exception = uncomputable[0] ?? null;
  const ordered = orderedResults(runtimePool).length;
  const factors = factorSummary(results);
  const orderedRows = orderedResults(runtimePool);
  const stockCode = queryValue(location, "stock") ?? orderedRows[0]?.stock_code ?? results[0]?.stock_code ?? null;
  const candidate = results.find((item) => item.stock_code === stockCode) ?? null;
  const poolMark = runtimePool
    ? poolStatus(runtimePool)
    : {
        status: combination.mode === "none" ? "waiting" : "idle",
        label: combination.mode === "none" ? "无组合" : combinationDetail.error ? "读取失败" : "读取中",
      };
  const batch = runtimePool?.batch ?? null;
  const detailPending = combination.mode === "explicit" && combinationDetail.loading;
  const conclusion =
    pools.loading && !listing
      ? "正在读取今日记录。"
      : combination.mode === "none"
        ? "当前股池未配置轮询组合，不能开始筛选。"
        : detailPending
          ? "正在读取所选组合的筛选结果。"
          : combinationDetail.error
            ? "所选组合详情未能读取。"
            : results.length
              ? `${results.length} 只候选，${passed.length} 只通过，${rejected.length} 只淘汰，${uncomputable.length} 只待复查。`
              : selectedPool
                ? "尚无筛选结果，可开始本轮筛选。"
                : pools.error
                  ? "股池状态未能读取。"
                  : "尚未配置股池。";
  const summaryItems: { label: string; value: number; note: string; href?: string }[] = selectedPool && combination.mode !== "none"
    ? [
        { label: "候选", value: results.length || batch?.candidates.length || 0, note: combination.selected ? `${selectedPool.configuration.name} · ${combination.selected.combination_id}` : selectedPool.configuration.name },
        { label: "通过", value: passed.length, note: "满足筛选条件" },
        {
          label: "待复查",
          value: uncomputable.length,
          note: exception ? `${candidateName(exception.stock_code, batch)} · 点击查看` : "缺测或不可计算",
          href: exception ? withQuery("/", { pool: selectedPool.pool_id, combination: combinationId, stock: exception.stock_code }) : undefined,
        },
        { label: "有序", value: ordered, note: sortName(runtimePool?.configuration.sort ?? selectedPool.configuration.sort) },
      ]
    : [];

  function selectStock(code: string) {
    navigate(withQuery("/", { pool: selectedPool?.pool_id, combination: combinationId, stock: code }));
  }

  function poolHref(pool: PoolDetail): string {
    return withQuery("/", {
      pool: pool.pool_id,
      combination: pool.pool_id === selectedPool?.pool_id ? combinationId : null,
    });
  }

  async function runScreening() {
    if (!selectedPool || !combinationReady(combination, combinationDetail)) return;
    const targetCombinationId = selectedCombinationId(combination);
    await operation.start(operationKey(selectedPool.pool_id, targetCombinationId), {
      action: "pull_and_screen",
      target_id: selectedPool.pool_id,
      combination_id: targetCombinationId,
    });
  }

  return (
    <>
      <PageHeader
        title="今日指标单"
        meta={
          <>
            <div className="text-[12px] text-ink">{conclusion}</div>
            {selectedPool ? (
              <div className="mt-0.5 font-mono text-[9px] tracking-[0.04em]">
                {selectedPool.configuration.name}
                {combination.mode === "explicit" && combination.selected ? ` · 组合 ${combination.selected.combination_id}` : ""} · 批次{" "}
                {screening?.trading_date ?? batch?.trading_date ?? "尚未取得"} · 配置 v
                {selectedPool.version}
              </div>
            ) : null}
          </>
        }
        actions={
          <>
            <CombinationSelect selection={combination} sources={listing?.sources ?? []} onChange={(next) => navigate(withQuery("/", { pool: selectedPool?.pool_id, combination: next }))} />
            <button
              className="btn"
              disabled={pools.loading}
              onClick={() => void Promise.all([pools.refresh(), combinationDetail.refresh()])}
              type="button"
            >
              <Icon name="refresh" size={14} />
              刷新
            </button>
            <Link className="btn" href={withQuery("/screen", { pool: selectedPool?.pool_id ?? null, combination: combinationId })}>
              <Icon name="flow" size={14} />
              查看筛选流程
            </Link>
            <button
              className="btn btn--primary"
              disabled={!selectedPool || !combinationReady(combination, combinationDetail) || operation.busy}
              onClick={() => void runScreening()}
              type="button"
            >
              <Icon name="play" size={14} />
              {operation.busy ? "正在执行…" : "开始本轮筛选"}
            </button>
          </>
        }
      />

      {pools.error ? <ErrorBanner message={pools.error} onRetry={() => void pools.refresh()} /> : null}
      {operation.error ? <ErrorBanner message={operation.error} onRetry={() => void operation.reset()} /> : null}
      {combination.mode === "none" ? (
        <Notice tone="warn" title="未配置轮询组合">
          当前股池显式保存了空组合列表，不能提交人工筛选；请先到股池页保存至少一个轮询组合。
        </Notice>
      ) : null}
      {combinationDetail.error ? <ErrorBanner message={combinationDetail.error} onRetry={() => void combinationDetail.refresh()} /> : null}
      {combinationDetail.archived ? (
        <Notice tone="warn" title="组合已归档">
          该组合已从当前配置移除，只能查看历史批次与筛选结果，不能继续发起筛选。
        </Notice>
      ) : null}
      {pools.loading && !listing ? <Loading label="正在读取股池与筛选结果" /> : null}

      {!pools.loading && !pools.error && listing && listing.pools.length === 0 ? (
        <div className="sheet">
          <Empty
            action={
              <Link className="btn" href="/pools">
                前往股池
              </Link>
            }
            title="尚未配置股池"
          >
            股池是筛选、预算与执行的业务单位。先在股池页明确来源、因子和预算，再开始筛选。
          </Empty>
        </div>
      ) : null}

      {selectedPool && listing ? (
        <>
          <section aria-label="报告摘要" className="sheet mb-3 grid grid-cols-2 divide-x divide-rule md:grid-cols-4">
            {summaryItems.length === 0 ? (
              <div className="col-span-2 px-4 py-3 text-[11px] text-muted md:col-span-4">
                {combination.mode === "none" ? "当前股池没有可运行的轮询组合。" : "正在读取当前组合的筛选结果。"}
              </div>
            ) : null}
            {summaryItems.map((item) => (
              <div className="px-4 py-3" key={item.label}>
                <div className="mono text-[9px] tracking-[0.1em] text-muted">{item.label}</div>
                <div className={`mt-1 font-mono text-[20px] leading-none ${item.label === "待复查" && item.value > 0 ? "text-amber" : ""}`}>
                  {item.href ? (
                    <Link className="text-amber underline decoration-dotted underline-offset-4 hover:decoration-solid" href={item.href}>
                      {item.value}
                    </Link>
                  ) : (
                    item.value
                  )}
                </div>
                <div className="mt-1 text-[10px] text-muted">{item.note}</div>
              </div>
            ))}
          </section>

          {screening?.blocked_reason ? (
            <Notice tone="error" title="本轮不交付买入候选">
              {screening.blocked_reason}
            </Notice>
          ) : null}
          {!screening && runtimePool?.message ? (
            <Notice tone={runtimePool.stale ? "warn" : "info"} title="当前运行状态">
              {runtimePool.message}
            </Notice>
          ) : null}
          {operation.task ? (
            <div className="mt-3">
              <Notice tone={operation.task.status === "failed" || operation.task.status === "blocked" ? "error" : "info"} title={`任务 ${statusText(operation.task.status)}`}>
                {operation.task.message}
              </Notice>
            </div>
          ) : null}

          <div className="report-grid mt-3">
            <section aria-label="股池列表" className="sheet">
              <div className="sheet-heading">
                <h2>股池</h2>
                <span>{String(listing.pools.length).padStart(2, "0")}</span>
              </div>
              <div>
                {listing.pools.map((pool) => {
                  const mark = poolStatus(pool);
                  const active = pool.pool_id === selectedPool.pool_id;
                  return (
                    <Link
                      ariaCurrent={active ? "page" : undefined}
                      className="pool-row"
                      href={poolHref(pool)}
                      key={pool.pool_id}
                    >
                      <strong>{pool.configuration.name}</strong>
                      <StatusMark label={mark.label} status={mark.status} />
                      <small>
                        {sourceName(pool, listing)} · {pool.screening?.results.length ?? pool.batch?.candidates.length ?? 0} 只候选
                      </small>
                    </Link>
                  );
                })}
              </div>
            </section>

            <section aria-label="逐因子指标单" className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>{selectedPool.configuration.name} · 逐因子指标单</h2>
                <span>
                  批次 {screening?.trading_date ?? batch?.trading_date ?? "—"} / {screening?.results.length ?? 0} 只
                </span>
              </div>
              {!screening ? (
                <Empty
                  action={
                    <button
                      className="btn btn--primary"
                      disabled={!combinationReady(combination, combinationDetail) || operation.busy}
                      onClick={() => void runScreening()}
                      type="button"
                    >
                      {operation.busy ? "正在执行…" : "开始本轮筛选"}
                    </button>
                  }
                  title="尚未取得本轮筛选结果"
                >
                  系统会先取得完整候选批次，再按配置顺序计算因子与条件；未决数据不会被按零处理。
                </Empty>
              ) : (
                <>
                  <table className="data-table factor-table">
                    <thead>
                      <tr>
                        <th>因子</th>
                        <th>参考区间</th>
                        <th className="num">通过</th>
                        <th className="num">淘汰</th>
                        <th className="num">缺测</th>
                        <th className="num hidden sm:table-cell">未运行</th>
                        <th className="hidden sm:table-cell">最近来源</th>
                      </tr>
                    </thead>
                    <tbody>
                      {factors.map((factor) => (
                        <tr key={factor.factorId}>
                          <td>
                            <div className="name">{factorLabel(factor.factorId, factor.name)}</div>
                            <div className="mono text-[9px] text-muted">{parameterText(factor.parameters)}</div>
                          </td>
                          <td className="mono text-[10px] text-muted">{factor.condition || "—"}</td>
                          <td className="num">{factor.passed}</td>
                          <td className="num">{factor.rejected}</td>
                          <td className="num">
                            {factor.missing > 0 ? <span className="text-amber">{factor.missing}</span> : 0}
                          </td>
                          <td className="num hidden sm:table-cell">{factor.notRun}</td>
                          <td className="hidden sm:table-cell">
                            <div className="text-[10px]">{factor.source || "—"}</div>
                            <div className="mono text-[9px] text-muted">{factor.fetchedAt ? time(factor.fetchedAt) : "—"}</div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <div className="flex items-center justify-between gap-3 border-t border-rule px-4 py-2">
                    <span className="text-[10px] text-muted">
                      另有 {results.filter((item) => item.status === "rejected").length} 只淘汰 ·{" "}
                      {results.filter((item) => item.status === "uncomputable").length} 只不可计算
                    </span>
                    <Link className="btn btn--quiet" href={withQuery("/screen", { pool: selectedPool.pool_id, combination: combinationId, operation: screening.operation_id })}>
                      查看逐股审计
                      <Icon name="arrow" size={13} />
                    </Link>
                  </div>
                  <div className="border-t border-rule px-4 py-2">
                    <div className="mb-1 flex items-center justify-between">
                      <span className="text-[11px] font-medium">有序候选</span>
                      <span className="mono text-[9px] text-muted">{orderedRows.length} 只 / 等待执行判断</span>
                    </div>
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>序</th>
                          <th>代码</th>
                          <th>名称</th>
                          <th className="num">评分</th>
                          <th>因子</th>
                          <th>状态</th>
                        </tr>
                      </thead>
                      <tbody>
                        {orderedRows.map((row) => {
                          const filterable = row.factors.filter((factor) => factor.step !== "开盘涨幅排序");
                          const missing = filterable.filter((factor) => factor.status === "uncomputable").length;
                          return (
                            <tr
                              className="click-row"
                              data-selected={row.stock_code === candidate?.stock_code}
                              key={row.stock_code}
                              onClick={() => selectStock(row.stock_code)}
                            >
                              <td className="mono text-[10px] text-muted">{String(row.rank ?? "—").padStart(2, "0")}</td>
                              <td className="code">
                                <Link
                                  className="text-ink no-underline hover:underline focus-visible:underline"
                                  href={withQuery("/", { pool: selectedPool.pool_id, combination: combinationId, stock: row.stock_code })}
                                  onClick={(event) => event.stopPropagation()}
                                >
                                  {row.stock_code}
                                </Link>
                              </td>
                              <td className="name">{candidateName(row.stock_code, batch)}</td>
                              <td className="num">{row.score ?? "—"}</td>
                              <td className="text-[10px] text-muted">
                                {filterable.filter((factor) => factor.status === "passed").length}/{filterable.length}
                                {missing > 0 ? <span className="text-amber"> · 缺测 {missing}</span> : null}
                              </td>
                              <td>
                                <StatusMark status={row.status} />
                              </td>
                            </tr>
                          );
                        })}
                        {orderedRows.length === 0 ? (
                          <tr>
                            <td className="text-[10px] text-muted" colSpan={6}>
                              本轮没有通过筛选的候选。
                            </td>
                          </tr>
                        ) : null}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </section>

            <aside aria-label="单股指标单" className="space-y-3">
              <section className="sheet">
                <div className="sheet-heading">
                  <h2>单股指标单</h2>
                  <span>{candidate ? candidate.stock_code : "未选择"}</span>
                </div>
                {candidate ? (
                  <>
                    <div className="border-b border-hair px-4 py-3">
                      <div className="flex items-start justify-between gap-3">
                        <div>
                          <div className="mt-1 text-[18px] font-semibold">
                            {candidate.stock_code} {candidateName(candidate.stock_code, batch)}
                          </div>
                          <div className="mt-1 text-[10px] text-muted">
                            评分 {candidate.score ?? "—"} · {statusText(candidate.status)}
                            {candidate.rank ? ` · 有序候选 ${String(candidate.rank).padStart(2, "0")}` : ""}
                          </div>
                        </div>
                        <StatusMark status={candidate.status} />
                      </div>
                      {candidate.reason ? <p className="mt-2 text-[10px] text-muted">{candidate.reason}</p> : null}
                    </div>
                    <div className="px-4 py-1">
                      {candidateFactors(candidate).map((factor) => (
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
                                <span className="max-w-[16ch] text-right text-[9px] text-muted">{factor.reason}</span>
                              </div>
                            </>
                          )}
                        </div>
                      ))}
                    </div>
                    <details className="border-t border-rule px-4 py-2">
                      <summary className="cursor-pointer text-[10px] text-muted">证据与参数</summary>
                      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[10px]">
                        <dt className="text-muted">来源</dt>
                        <dd className="mono">{candidateFactors(candidate).flatMap((factor) => factor.sources).filter((item, index, all) => all.indexOf(item) === index).join(", ") || "—"}</dd>
                        <dt className="text-muted">取数</dt>
                        <dd className="mono">{candidateFactors(candidate).flatMap((factor) => factor.fetched_at).filter((item, index, all) => all.indexOf(item) === index).map(time).join(" · ") || "—"}</dd>
                        <dt className="text-muted">日期</dt>
                        <dd className="mono">{candidateFactors(candidate).flatMap((factor) => factor.input_dates).filter((item, index, all) => all.indexOf(item) === index).slice(-3).join(" · ") || "—"}</dd>
                        <dt className="text-muted">配置</dt>
                        <dd className="mono">v{screening?.configuration_version ?? selectedPool.version}</dd>
                      </dl>
                    </details>
                  </>
                ) : (
                  <Empty title="选择一只候选查看指标单">点击有序候选或逐股审计中的股票代码。</Empty>
                )}
              </section>
              <section aria-label="能力与待核对" className="sheet p-4">
                <h2 className="mb-2 text-[12px] font-semibold">待核对与能力</h2>
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-2 text-[10px]">
                  <dt className="text-muted">本轮状态</dt>
                  <dd>
                    <StatusMark label={poolMark.label} status={poolMark.status} />
                  </dd>
                  <dt className="text-muted">最近成功</dt>
                  <dd className="mono">{runtimePool?.last_success ? time(runtimePool.last_success) : "尚未成功"}</dd>
                  <dt className="text-muted">最近尝试</dt>
                  <dd className="mono">{runtimePool?.last_attempt ? time(runtimePool.last_attempt) : "—"}</dd>
                  <dt className="text-muted">股池预算</dt>
                  <dd className="mono">{selectedPool.budget?.configured_yuan ? money(selectedPool.budget.configured_yuan) : "未授权买入"}</dd>
                  <dt className="text-muted">账户可用</dt>
                  <dd className="mono">{selectedPool.account?.available_cash_yuan ? money(selectedPool.account.available_cash_yuan) : "—"}</dd>
                </dl>
                <div className="mt-3 border-t border-hair pt-2 text-[10px] text-muted">
                  自动买入当前为 <span className="text-ink">{overview.data ? (overview.data.automation.buy ? "开" : "关") : "未能读取"}</span>；开启须在系统状态页预览完整范围并确认。关闭自动开关不会自动撤单。
                </div>
              </section>
            </aside>
          </div>
        </>
      ) : null}
    </>
  );
}
