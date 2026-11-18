import { useEffect, useRef, useState } from "react";
import { ArrowRight, Check, ChevronRight, Circle, CircleAlert, CircleCheck, CircleX, Database, Folder, ListFilter, Plus, Search, X } from "lucide-react";
import type { Candidate, FactorConfiguration, FactorExplanation, PoolDetail, PoolListing, TaskProgress } from "./api";
import { Button } from "./components/ui/button";
import { time } from "./ui-state";

const states: Record<string, string> = { passed: "通过", rejected: "淘汰", uncomputable: "不可计算", not_run: "未执行", pending: "待筛选" };
const taskStates: Record<string, string> = { queued: "等待执行", running: "执行中", waiting: "等待当天发布", completed: "已完成", blocked: "已阻止", failed: "失败", interrupted: "中断，待核对" };
const sortNames: Record<string, string> = { source: "来源顺序", open_rise_asc: "开盘涨幅升序", open_rise_desc: "开盘涨幅降序" };

export function PlanDirectory({ listing, selectedId, selectedCombination, onChoose }: { listing: PoolListing; selectedId: string; selectedCombination?: string | null; onChoose: (pool: PoolDetail | null, combinationId?: string) => void }) {
  const [query, setQuery] = useState("");
  const sources = [...listing.sources, ...listing.pools.filter(pool => !listing.sources.some(source => source.key === pool.configuration.source)).map(pool => ({ key: pool.configuration.source, name: pool.configuration.source }))].filter((source, index, all) => all.findIndex(item => item.key === source.key) === index);
  const matches = listing.pools.filter(pool => pool.configuration.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  return <aside className="plan-directory" aria-label="选股方案目录">
    <div className="directory-heading"><h2>选股方案</h2><Button variant="outline" onClick={() => onChoose(null)}><Plus size={16} aria-hidden="true" />新建</Button></div>
    <label className="directory-search"><Search size={17} aria-hidden="true" /><input aria-label="搜索方案名称" placeholder="搜索方案名称" value={query} onChange={event => setQuery(event.target.value)} /></label>
    <div className="directory-provider"><Database size={18} aria-hidden="true" /><strong>gushi</strong><span>股池来源</span></div>
    <div className="directory-groups">{matches.filter(pool => pool.configuration.combinations != null).map(pool => <details key={pool.pool_id} open className="directory-group">
      <summary><ChevronRight size={14} className="directory-chevron" aria-hidden="true" /><Folder size={17} aria-hidden="true" /><span>{pool.configuration.name}</span><small>股池</small></summary>
      <div className="directory-plans">{pool.configuration.combinations?.map(combo => <button key={combo.combination_id} type="button" aria-pressed={selectedId === pool.pool_id && selectedCombination === combo.combination_id} onClick={() => onChoose(pool, combo.combination_id)}><span className="plan-dot" /><span>{listing.sources.find(source => source.key === combo.source)?.name ?? combo.source} · {listing.selection_plans?.find(plan => plan.plan_id === combo.selection_plan)?.name ?? (combo.selection_plan && combo.selection_plan !== "configured" ? combo.selection_plan : "表单方案")}{!combo.polling_enabled && <span className="combination-state">已停用</span>}</span></button>)}
      {!pool.configuration.combinations?.length && <button type="button" aria-pressed={selectedId === pool.pool_id} onClick={() => onChoose(pool)}>股池详情</button>}</div>
    </details>)}{sources.filter(source => matches.some(pool => pool.configuration.combinations == null && pool.configuration.source === source.key) || (!query.trim() && !listing.pools.some(pool => pool.configuration.combinations != null))).map(source => <details key={source.key} open className="directory-group">
      <summary><ChevronRight size={14} className="directory-chevron" aria-hidden="true" /><Folder size={17} aria-hidden="true" /><span>{source.name}</span><small>外部策略</small></summary>
      <div className="directory-plans">{matches.filter(pool => pool.configuration.combinations == null && pool.configuration.source === source.key).map(pool => <button key={pool.pool_id} type="button" aria-pressed={selectedId === pool.pool_id} onClick={() => onChoose(pool)}><span className="plan-dot" /><span>{pool.configuration.name}</span></button>)}
        {!listing.pools.some(pool => pool.configuration.source === source.key) && <p>尚无方案</p>}</div>
    </details>)}</div>
    {!matches.length && <p className="directory-empty">{query.trim() ? "没有匹配的方案。试试其他名称。" : "新建方案，配置选股规则。"}</p>}
  </aside>;
}

function ruleSummary(factor: FactorConfiguration, name: string): string {
  const p = factor.parameters;
  const period = p.period != null ? `（${p.period} 日）` : "";
  const unit = factor.factor_id === "volume_ratio" ? " 倍" : factor.factor_id === "average_amount" ? " 万元" : "%";
  if (["volume_ratio", "cumulative_change", "opening_change", "yesterday_change"].includes(factor.factor_id) && p.threshold != null) return `${name}${period} ${["volume_ratio", "cumulative_change"].includes(factor.factor_id) ? "≥" : "≤"} ${p.threshold}${unit}`;
  if (["average_amount", "ma_deviation", "range_amplitude"].includes(factor.factor_id) && p.lower != null && p.upper != null) return `${name}${period} ${p.lower} 至 ${p.upper}${unit}`;
  return `${name}：${Object.entries(p).map(([key, value]) => `${key}=${String(value)}`).join("、") || "未填写参数"}`;
}

export function RuleSummary({ pool, listing }: { pool: PoolDetail; listing: PoolListing }) {
  const factors = pool.configuration.factors?.filter(factor => factor.enabled) ?? [];
  const plan = listing.selection_plans?.find(item => item.plan_id === pool.configuration.selection_plan);
  if (pool.configuration.selection_plan && pool.configuration.selection_plan !== "configured") return <div className="plan-rules"><ListFilter size={18} aria-hidden="true" /><span>{plan?.name ?? pool.configuration.selection_plan}{pool.selection && ` · v${pool.selection.version}`} {pool.selection?.rules.join(" · ")}</span></div>;
  return <div className="plan-rules"><ListFilter size={18} aria-hidden="true" /><span><span className="rule-caption">筛选条件</span>{factors.length ? factors.map(factor => ruleSummary(factor, listing.factors?.find(item => item.factor_id === factor.factor_id)?.name ?? factor.factor_id)).join(" · ") : "未启用因子，不额外过滤"}</span></div>;
}

export function SelectionAudit({ round }: { round: NonNullable<PoolDetail["screening"]> }) {
  return <>
    {round.blocked_reason ? <p role="status" className="pool-warning">本轮阻断：{round.blocked_reason}</p> : round.ordered?.length === 0 ? <p>筛选完成，本轮无入选候选。</p> : round.ordered && <p>有序买入候选：{round.ordered.join("、")}</p>}
    {round.results.map(item => <details key={item.stock_code} className="factor-explanation"><summary>{item.stock_code} · {states[item.status]}</summary>
      {item.reason && <p>{item.reason}</p>}{item.rank != null && <p>原排名：{item.rank}{item.score != null && ` · 分数：${item.score}`}</p>}
      {item.factors.map((factor, index) => <div className="factor-result" key={factor.step || index}><h4>{factor.step && factor.step !== factor.factor_id ? factor.step : factor.name} · {states[factor.status]}</h4><p>{factorValue(factor)}{factor.condition && ` · ${factor.condition}`}</p>{factor.basis && factor.basis !== factor.condition && <p>{factor.basis}</p>}<p>{factor.reason}</p><p>输入日期：{factor.input_dates.join("、") || "—"}</p><p>来源：{factor.sources.join("、") || "—"} · {factor.fetched_at.map(time).join("、") || "—"}</p><p>参数：{JSON.stringify(factor.parameters)}</p></div>)}
    </details>)}
  </>;
}

function ResultStatus({ status }: { status: string }) {
  const Icon = status === "passed" ? CircleCheck : status === "rejected" ? CircleX : status === "uncomputable" ? CircleAlert : Circle;
  return <span className={`screening-status status-${status}`}><Icon size={15} aria-hidden="true" />{states[status] ?? status}</span>;
}

function factorValue(factor: FactorExplanation): string {
  if (factor.value === null) return "—";
  const value = Number(factor.value);
  if (!Number.isFinite(value)) return factor.value;
  if (factor.factor_id === "average_amount") return `${value / 10000} 万元`;
  if (factor.factor_id === "volume_ratio") return value.toFixed(2);
  if (["opening_change", "yesterday_change", "cumulative_change", "ma_deviation", "range_amplitude"].includes(factor.factor_id)) return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
  return factor.value;
}

function OpeningValue({ candidate }: { candidate: Candidate }) {
  const field = candidate.open_rise;
  if (field.value === null || field.validity !== "valid") return <span className="neutral">—</span>;
  return <span className={field.value > 0 ? "market-rise" : field.value < 0 ? "market-fall" : ""}>{field.value > 0 ? "+" : ""}{field.value.toFixed(2)}%</span>;
}

export function StockWorkspace({ pool, progress }: { pool: PoolDetail; progress: TaskProgress | null }) {
  const [filter, setFilter] = useState("all");
  const [stockCode, setStockCode] = useState<string | null>(null);
  const [showDetail, setShowDetail] = useState(false);
  const selectedButton = useRef<HTMLButtonElement | null>(null);
  const inspector = useRef<HTMLElement | null>(null);
  useEffect(() => { if (showDetail) inspector.current?.focus(); }, [showDetail, stockCode]);
  const candidates = [...(pool.batch?.candidates ?? [])].sort((a, b) => a.source_order - b.source_order);
  const screening = pool.screening?.batch_id === pool.batch?.batch_id ? pool.screening : null;
  const current = Boolean(screening && (pool.combination_id || screening.configuration_version === pool.version) && !pool.stale);
  const results = new Map(screening?.results.map(result => [result.stock_code, result]) ?? []);
  const visible = candidates.filter(candidate => filter === "all" || (results.get(candidate.stock_code)?.status ?? "pending") === filter);
  const stock = candidates.find(candidate => candidate.stock_code === stockCode);
  const result = stock ? results.get(stock.stock_code) : undefined;
  const buyTask = [...pool.tasks, ...(progress ? [progress] : [])].filter(task => task.action === "buy_check" && task.batch_id === pool.batch?.batch_id && task.configuration_version === pool.version && task.requested_date === pool.batch?.trading_date && !pool.stale).sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
  const currentTask = progress && ["queued", "running", "waiting", "blocked", "failed", "interrupted"].includes(progress.status) ? progress : null;
  function closeDetail() { setShowDetail(false); selectedButton.current?.focus(); }
  return <>
    <ol className="selection-workflow" aria-label="选股处理流程">
      <li className={pool.batch && !pool.stale ? "step-complete" : ""}><span className="step-symbol">{pool.batch && !pool.stale ? <Check size={16} /> : "1"}</span><div><strong>拉取当天候选</strong><p>{currentTask?.action === "pull_candidates" ? taskStates[currentTask.status] : pool.stale ? "历史批次 · 待重新拉取" : pool.batch ? `${candidates.length} 只 · 已完成` : "尚未拉取"}</p></div></li>
      <li className={current && !screening?.blocked_reason ? "step-complete" : ""}><span className="step-symbol">{current && !screening?.blocked_reason ? <Check size={16} /> : "2"}</span><div><strong>方案筛选与排序</strong><p>{currentTask && ["screen_candidates", "pull_and_screen"].includes(currentTask.action) ? taskStates[currentTask.status] : screening?.blocked_reason ? "本轮阻断" : current ? ["passed", "rejected", "uncomputable"].map(status => `${screening!.results.filter(item => item.status === status).length}${states[status]}`).join(" · ") : screening ? "结果待更新 · 请重新筛选" : "尚未筛选"}</p></div></li>
      <li className={buyTask?.status === "completed" ? "step-complete" : ""}><span className="step-symbol">{buyTask?.status === "completed" ? <Check size={16} /> : "3"}</span><div><strong>买入检查</strong><p>{buyTask ? taskStates[buyTask.status] : "本批次尚未执行"}</p></div></li>
    </ol>
    {pool.stale && <p role="status" className="pool-warning">数据过期：保留最近成功结果，仅供查看；不用于当前交易。</p>}
    {screening && !current && <p className="pool-warning">筛选结果与当前配置或候选状态不同，仅供核对；请重新筛选。</p>}
    {pool.screening?.blocked_reason && <p role="status" className="pool-warning">本轮阻断：{pool.screening.blocked_reason}</p>}
    {current && screening?.ordered?.length === 0 && !screening.blocked_reason && <p role="status">筛选完成，本轮无入选候选。</p>}
    <div className={`stock-workspace ${showDetail && stock ? "with-inspector" : ""}`}>
      <section className="stock-list" aria-label="股票筛选结果">
        <div className="stock-list-heading"><h2>{pool.stale ? "最近批次股票" : "当天股票"}</h2><span>按来源顺序展示</span></div>
        <div className="stock-filters" aria-label="筛选结果过滤">{["all", "passed", "rejected", "uncomputable", ...(screening?.results.some(row => row.status === "not_run") ? ["not_run"] : []), ...(candidates.some(candidate => !results.has(candidate.stock_code)) ? ["pending"] : [])].map(status => <button type="button" key={status} aria-pressed={filter === status} onClick={() => { setFilter(status); setShowDetail(false); }}>{status === "all" ? "全部" : states[status]}<span>{status === "all" ? candidates.length : candidates.filter(candidate => (results.get(candidate.stock_code)?.status ?? "pending") === status).length}</span></button>)}</div>
        <div className="stock-table-wrap"><table className="stock-table"><thead><tr><th scope="col"><span className="sr-only">来源顺序</span></th><th scope="col">股票</th><th scope="col">开盘涨幅</th><th scope="col" title="昨日成交量相对前 N 日均量；N 以因子配置为准">量比</th><th scope="col">筛选结果</th></tr></thead><tbody>{visible.map(candidate => {
          const item = results.get(candidate.stock_code);
          const ratio = item?.factors.find(factor => factor.factor_id === "volume_ratio");
          return <tr key={candidate.stock_code} className={showDetail && stockCode === candidate.stock_code ? "stock-selected" : ""} onClick={() => { setStockCode(candidate.stock_code); setShowDetail(true); }}>
            <td>{candidate.source_order}</td><td><button type="button" ref={showDetail && stockCode === candidate.stock_code ? selectedButton : undefined} aria-label={`查看 ${candidate.stock_name || candidate.stock_code} 详情`} aria-expanded={showDetail && stockCode === candidate.stock_code} aria-controls={showDetail && stockCode === candidate.stock_code ? "stock-inspector" : undefined} onClick={() => { setStockCode(candidate.stock_code); setShowDetail(true); }}><strong>{candidate.stock_name || candidate.stock_code}</strong><small>{candidate.stock_code}</small></button></td>
            <td><OpeningValue candidate={candidate} /></td><td>{ratio ? factorValue(ratio) : "—"}</td><td><ResultStatus status={item?.status ?? "pending"} /></td>
          </tr>;
        })}</tbody></table></div>
        {!visible.length && <div className="stock-empty"><ListFilter size={26} aria-hidden="true" /><h3>{!pool.batch ? "等待当天候选" : !candidates.length ? "当天候选为空" : "没有此类结果"}</h3><p>{!pool.batch ? "拉取并筛选，查看逐股结果与数据依据。" : !candidates.length ? "来源成功返回当天完整空股池。" : "切换到“全部”查看其他股票。"}</p></div>}
        {screening?.ordered == null ? <p className="stock-table-note">通过候选的执行排序：{sortNames[pool.configuration.sort] ?? pool.configuration.sort}。量比为昨日成交量相对前 N 日均量；未计算时显示“—”。</p> : screening.ordered.length > 0 && <p className="stock-table-note">有序买入候选：{screening.ordered.join("、")}</p>}
      </section>
      {showDetail && stock && <aside id="stock-inspector" ref={inspector} tabIndex={-1} className="stock-inspector" aria-label="个股详情" onKeyDown={event => { if (event.key === "Escape") closeDetail(); }}>
        <header><h2>个股详情</h2><button type="button" className="inspector-close" aria-label="关闭个股详情" onClick={closeDetail}><X size={19} aria-hidden="true" /></button></header>
        <div className="inspector-content"><h3>{stock.stock_name || stock.stock_code}</h3><div className="inspector-stock-id"><span>{stock.stock_code}</span><ResultStatus status={result?.status ?? "pending"} /></div>
          {result?.factors.find(factor => factor.status !== "passed") && <p className="inspector-reason"><CircleAlert size={16} aria-hidden="true" />{result.factors.find(factor => factor.status !== "passed")!.reason}</p>}
          <div className="inspector-factors">{result?.factors.map(factor => <div className="inspector-factor" key={factor.factor_id}><div><strong>{factor.name}</strong><span className={["opening_change", "yesterday_change", "cumulative_change", "ma_deviation"].includes(factor.factor_id) && factor.value !== null ? Number(factor.value) > 0 ? "market-rise" : Number(factor.value) < 0 ? "market-fall" : "" : ""}>{factorValue(factor)}</span></div><p>{factor.condition}</p><ResultStatus status={factor.status} /></div>)}</div>
          <div className="inspector-conclusion"><h4>本轮结论</h4><p>{!result ? "尚未筛选，请先拉取并筛选候选。" : !current ? "这是历史筛选结果，仅供核对。请重新筛选后执行买入检查。" : result.reason || (result.status === "passed" ? "因子通过。资金、持仓、行情和交易准入仍需买入检查。" : result.status === "rejected" ? "未满足全部条件，本轮不进入买入名单。" : "数据不足，暂时无法判断，本轮不进入买入名单。")}</p>{result?.rank != null && <p>原排名：{result.rank}{result.score != null && ` · 分数：${result.score}`}</p>}</div>
          <details className="stock-evidence"><summary>查看数据依据<ChevronRight size={15} aria-hidden="true" /></summary><dl className="batch-meta"><div><dt>候选日期</dt><dd>{stock.trading_date}</dd></div><div><dt>来源 / 获取时间</dt><dd>{stock.source} · {time(stock.fetched_at)}</dd></div><div><dt>开盘价</dt><dd>{stock.open_price.value ?? "—"} · {stock.open_price.unit}<p>{stock.open_price.message}</p></dd></div><div><dt>开盘涨幅</dt><dd>{stock.open_rise.value ?? "—"} · {stock.open_rise.unit}<p>{stock.open_rise.reference} · {stock.open_rise.message}</p></dd></div><div><dt>交易约束依据</dt><dd>{stock.sort_block_reason || stock.trade_block_reason || "以买入检查结果为准"}</dd></div></dl>
            {result?.factors.map(factor => <section key={factor.factor_id}><h4>{factor.name}</h4><p>{factor.reason}</p><p>输入日期：{factor.input_dates.join("、") || "—"}</p><p>来源：{factor.sources.join("、") || "—"}</p><p>获取时间：{factor.fetched_at.map(time).join("、") || "—"}</p><p>参数：{JSON.stringify(factor.parameters)}</p></section>)}
          </details>
        </div>
      </aside>}
    </div>
    <details className="batch-evidence"><summary>批次与筛选记录<ArrowRight size={14} aria-hidden="true" /></summary>{!pool.combination_id && <p>{pool.message}</p>}<p>最近成功：{time(pool.last_success)} · 最近尝试：{time(pool.last_attempt)}</p>{pool.batch && <dl className="batch-meta"><div><dt>请求 / 返回日期</dt><dd>{pool.batch.requested_date} / {pool.batch.trading_date} · {pool.batch.date_validation === "valid" ? "日期校验通过" : "日期校验待核对"}</dd></div><div><dt>批次</dt><dd>{pool.batch.batch_id}</dd></div><div><dt>来源 / 获取时间</dt><dd>{pool.batch.source} · {time(pool.batch.fetched_at)}</dd></div><div><dt>批次配置</dt><dd>v{pool.batch.configuration_version}</dd></div></dl>}
      {pool.screening && <div><p>筛选：{pool.screening.trading_date} · 配置 v{pool.screening.configuration_version} · {time(pool.screening.created_at)} · 批次 {pool.screening.batch_id}</p>{pool.screening.selection && <p>实际方案：{pool.screening.selection.plan_id} · v{pool.screening.selection.version}</p>}<SelectionAudit round={pool.screening} /></div>}
    </details>
  </>;
}
