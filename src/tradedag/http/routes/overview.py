"""
总览交易数据分析看板聚合与分页明细路由：
单次只读事务加载按数据库变更版本缓存的本地 FIFO 重放快照，配合非阻断实时报价返回
核心绩效、今日盈亏、仓位结构、收益曲线、多维分布、执行漏斗及服务端分页明细，绝不触发外部终端访问。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from tradedag_sdk.data import Quote
from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Security

from tradedag.http.forms import OverviewCounts, WorkbenchOverview
from tradedag.kernel.errors import capture_untrusted
from tradedag.kernel.types import Page, SortOrder
from tradedag.market.models import MarketData
from tradedag.trading.analytics.valuation import (
    AttributionSortKey,
    BuySortKey,
    BuyStatusFilter,
    ClosedSortKey,
    OverviewBaseKey,
    OverviewFifoBase,
    OverviewLedgerSnapshot,
    OverviewSnapshotCache,
    OverviewViewKey,
    PositionSortKey,
    build_fifo_base,
    build_overview_core,
    build_overview_view,
    cutoff_date_for_range,
    query_overview_attributions,
    query_overview_buys,
    query_overview_closed_trades,
    query_overview_positions,
)
from tradedag.trading.execution.service import WorkbenchExecution
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import (
    OverviewAttributionDimension,
    OverviewAttributionRow,
    OverviewBuyPerformance,
    OverviewClosedTrade,
    OverviewFilterOption,
    OverviewFilterOptions,
    OverviewOpenPosition,
    OverviewRange,
    TradingEnvironment,
)
from tradedag.workflow.service import WorkflowService

_QUOTE_TIMEOUT = timedelta(seconds=10)
_FIFO_TOPICS = ("account", "orders", "workflows")
_FUNNEL_TOPICS = ("account", "orders", "plans", "workflows", "runs")

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1, le=200)]


def _snapshot_cache(request: Request) -> OverviewSnapshotCache:
    return request.app.state.overview_snapshot_cache


async def _execution(request: Request) -> WorkbenchExecution:
    return request.app.state.execution


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


async def _market(request: Request) -> MarketData:
    return request.app.state.market


async def _clock(request: Request) -> Clock:
    return request.app.state.clock


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]
type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]
type MarketDep = Annotated[MarketData, Depends(_market)]
type ClockDep = Annotated[Clock, Depends(_clock)]
type CacheDep = Annotated[OverviewSnapshotCache, Depends(_snapshot_cache)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])


def _fetch_quotes(
    market: MarketData,
    securities: tuple[Security, ...],
    now: datetime,
) -> tuple[dict[Security, Quote], str | None]:
    if not securities:
        return {}, None
    outcome = capture_untrusted(
        lambda: market.quote_many(securities, now + _QUOTE_TIMEOUT, fields=("last", "previous_close", "change_rate")),
        catch_system_exit=False,
    )
    if outcome.failure is not None:
        if isinstance(outcome.failure, Rejected):
            return {}, outcome.failure.problem.message or "行情服务暂不可用"
        return {}, "行情读取暂不可用"
    raw = outcome.value
    assert raw is not None
    quotes: dict[Security, Quote] = {}
    for security, entry in raw.items():
        if isinstance(entry, Quote):
            quotes[security] = entry
        elif isinstance(entry, Problem):
            continue
    return quotes, None


def _load_snapshot(
    *,
    execution: WorkbenchExecution,
    workflows: WorkflowService,
    ledger: WorkbenchLedger,
    market: MarketData,
    cache: OverviewSnapshotCache,
    today: date,
    environment: TradingEnvironment | None,
    span: OverviewRange,
    unit_id: str | None,
    workflow_id: str | None,
    trading_date: date | None,
    include_counts: bool,
    include_funnel: bool = False,
) -> tuple[OverviewLedgerSnapshot, OverviewFilterOptions, OverviewCounts | None]:
    with execution.uow.read() as tx:
        counts: OverviewCounts | None = None
        if include_counts:
            active_workflows, running_workflows = workflows.workflow_activity_counts_in_tx(tx)
            pending_plans_total = len(execution.pending_plans_in_tx(tx))
            order_summary = execution.order_summary_in_tx(tx)
            open_orders_total = order_summary.tracking + order_summary.needs_evidence
            unknown_orders_total = len(execution.unknown_orders_in_tx(tx))
            evidence_orders_total = len(execution.evidence_orders_in_tx(tx))
            today_failed_total = workflows.count_runs_on_date_in_tx(tx, trading_date=today, status="failed")
            today_timed_out_total = workflows.count_runs_on_date_in_tx(tx, trading_date=today, status="timed_out")
            anomalies_total = unknown_orders_total + evidence_orders_total + today_failed_total + today_timed_out_total
            counts = OverviewCounts(
                running_workflows=running_workflows,
                active_workflows=active_workflows,
                pending_plans=pending_plans_total,
                open_orders=open_orders_total,
                anomalies=anomalies_total,
                unknown_orders=unknown_orders_total,
                evidence_orders=evidence_orders_total,
                failed_runs=today_failed_total,
                timed_out_runs=today_timed_out_total,
            )
        revs = ledger.change_revisions_in_tx(tx)

    rev_fifo = tuple((topic, revs.get(topic, 0)) for topic in _FIFO_TOPICS)
    rev_view = tuple((topic, revs.get(topic, 0)) for topic in (_FUNNEL_TOPICS if include_funnel else _FIFO_TOPICS))
    base_key: OverviewBaseKey = (rev_fifo, environment, unit_id)
    view_key: OverviewViewKey = (rev_view, today, environment, span, unit_id, workflow_id, trading_date, include_funnel)

    def load_base() -> tuple[OverviewFifoBase, OverviewBaseKey]:
        with execution.uow.read() as tx:
            current_revs = ledger.change_revisions_in_tx(tx)
            actual_rev_fifo = tuple((topic, current_revs.get(topic, 0)) for topic in _FIFO_TOPICS)
            all_units = ledger.units(tx, ())
            env_units = tuple(
                u for u in all_units if not u.archived and (environment is None or u.environment == environment)
            )
            scoped_units = tuple(u for u in env_units if unit_id is None or u.unit_id == unit_id)
            scoped_unit_ids = tuple(u.unit_id for u in scoped_units)

            wf_catalog = workflows.workflow_catalog_in_tx(tx)
            workflow_names = {wid: name for wid, name, _ in wf_catalog}
            node_names = workflows.workflow_node_names_in_tx(tx)
            filter_options = OverviewFilterOptions(
                units=tuple(
                    OverviewFilterOption(id=u.unit_id, name=u.config.name, environment=u.environment) for u in env_units
                ),
                workflows=tuple(
                    OverviewFilterOption(id=wid, name=name) for wid, name, archived in wf_catalog if not archived
                ),
            )

            scoped_lots = ledger.lots(tx, scoped_unit_ids) if scoped_unit_ids else ()
            scoped_postings = ledger.ledger_postings_in_tx(tx, scoped_unit_ids) if scoped_unit_ids else ()
            cycle_baselines = ledger.active_cycle_baselines_in_tx(tx, scoped_unit_ids) if scoped_unit_ids else {}

            sell_reserved: defaultdict[PositionKey, int] = defaultdict(int)
            if scoped_unit_ids:
                for r in ledger.active_unit_reservations_in_tx(tx, scoped_unit_ids):
                    if r.shares > 0:
                        sell_reserved[r.position] += r.shares

            batch_ids = tuple(dict.fromkeys(p.batch_id for p in scoped_postings if p.batch_id))
            batch_workflows = execution.batch_workflows_in_tx(tx, batch_ids) if batch_ids else {}

            sim_order_ids = tuple(
                dict.fromkeys(
                    p.order_id for p in scoped_postings if p.environment == "simulated" and p.occurred_at is None
                )
            )
            live_order_ids = tuple(
                dict.fromkeys(p.order_id for p in scoped_postings if p.environment == "live" and p.occurred_at is None)
            )
            sim_times, live_times = (
                execution.fill_timestamps_in_tx(tx, sim_order_ids=sim_order_ids, live_order_ids=live_order_ids)
                if (sim_order_ids or live_order_ids)
                else ({}, {})
            )

        base = build_fifo_base(
            units=scoped_units,
            postings=scoped_postings,
            active_lots=scoped_lots,
            sell_reserved_by_pos=sell_reserved,
            cycle_baselines=cycle_baselines,
            batch_workflows=batch_workflows,
            workflow_names=workflow_names,
            node_names=node_names,
            sim_times=sim_times,
            live_times=live_times,
            held_days_fn=market.held_days,
            filter_options=filter_options,
        )
        return base, (actual_rev_fifo, environment, unit_id)

    base = cache.get_or_load_base(base_key, load_base)

    def build_view() -> tuple[OverviewLedgerSnapshot, OverviewViewKey]:
        funnel_raw = None
        actual_key = view_key
        if include_funnel:
            scoped_unit_ids = tuple(u.unit_id for u in base.units)
            active_cycles = {u.unit_id: u.cycle_id for u in base.units}
            cycle_started = {uid: bl.started_at for uid, bl in base.cycle_baselines.items()}
            cutoff = None if trading_date is not None else cutoff_date_for_range(today, span)
            with execution.uow.read() as tx:
                current_revs = ledger.change_revisions_in_tx(tx)
                actual_rev_view = tuple((topic, current_revs.get(topic, 0)) for topic in _FUNNEL_TOPICS)
                actual_key = (
                    actual_rev_view,
                    today,
                    environment,
                    span,
                    unit_id,
                    workflow_id,
                    trading_date,
                    include_funnel,
                )
                funnel_raw = execution.execution_funnel_raw_in_tx(
                    tx,
                    unit_ids=scoped_unit_ids,
                    workflow_id=workflow_id,
                    active_cycles=active_cycles,
                    cycle_started_by_unit=cycle_started,
                    cutoff_date=cutoff,
                    target_date=trading_date,
                )
        snapshot = build_overview_view(
            base,
            today=today,
            span=span,
            workflow_id=workflow_id,
            trading_date=trading_date,
            funnel_raw=funnel_raw,
        )
        return snapshot, actual_key

    snapshot = cache.get_or_build_view(view_key, build_view)
    return snapshot, base.filter_options, counts


@router.get("/overview", operation_id="workbench_overview")
def workbench_overview(
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    market: MarketDep,
    clock: ClockDep,
    cache: CacheDep,
    environment: TradingEnvironment | None = None,
    range: OverviewRange = "all",
    unit_id: str | None = None,
    workflow_id: str | None = None,
    trading_date: date | None = None,
) -> WorkbenchOverview:
    """
    聚合总览交易数据分析看板轻量快照：全范围工作脉搏、核心绩效与今日盈亏、仓位结构、
    收益与回撤曲线、收益/持有期/时段/星期/月度分布、执行转化漏斗、下钻筛选项与各分页视图总数。
    普通只读访问绝不触发外部终端连接或账户刷新，行情缺失时严格返回空值与中文原因。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    execution.expire_due_plans(now)

    snapshot, filter_options, counts = _load_snapshot(
        execution=execution,
        workflows=workflows,
        ledger=ledger,
        market=market,
        cache=cache,
        today=today,
        environment=environment,
        span=range,
        unit_id=unit_id,
        workflow_id=workflow_id,
        trading_date=trading_date,
        include_counts=True,
        include_funnel=True,
    )
    assert counts is not None

    quotes, market_error = _fetch_quotes(market, snapshot.needed_securities, clock.now())
    summary, detail_totals = build_overview_core(snapshot, quotes, market_error, market.held_days)

    return WorkbenchOverview(
        counts=counts,
        summary=summary,
        equity_curve=snapshot.equity_curve,
        distributions=snapshot.distributions,
        execution_funnel=snapshot.execution_funnel,
        filters=filter_options,
        detail_totals=detail_totals,
        environment=environment,
        range=range,
        unit_id=unit_id,
        workflow_id=workflow_id,
        trading_date=trading_date,
        refreshed_at=clock.now(),
    )


@router.get("/overview/positions", operation_id="overview_positions")
def overview_positions(
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    market: MarketDep,
    clock: ClockDep,
    cache: CacheDep,
    environment: TradingEnvironment | None = None,
    unit_id: str | None = None,
    workflow_id: str | None = None,
    sort: PositionSortKey = "market_value",
    order: SortOrder = "desc",
    search: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[OverviewOpenPosition]:
    """
    分页查询当前筛选范围内的合并活跃持仓实时估值、今日盈亏与仓位占比。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    snapshot, _, _ = _load_snapshot(
        execution=execution,
        workflows=workflows,
        ledger=ledger,
        market=market,
        cache=cache,
        today=today,
        environment=environment,
        span="all",
        unit_id=unit_id,
        workflow_id=workflow_id,
        trading_date=None,
        include_counts=False,
    )
    quotes, market_error = _fetch_quotes(market, snapshot.needed_securities, clock.now())
    items, total = query_overview_positions(
        snapshot,
        quotes,
        market_error,
        market.held_days,
        sort=sort,
        order=order,
        search=search,
        offset=offset,
        limit=limit,
    )
    return Page(items, total, clock.now())


@router.get("/overview/buys", operation_id="overview_buys")
def overview_buys(
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    market: MarketDep,
    clock: ClockDep,
    cache: CacheDep,
    environment: TradingEnvironment | None = None,
    range: OverviewRange = "all",
    unit_id: str | None = None,
    workflow_id: str | None = None,
    trading_date: date | None = None,
    status: BuyStatusFilter = "all",
    sort: BuySortKey = "date",
    order: SortOrder = "desc",
    search: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[OverviewBuyPerformance]:
    """
    分页查询历史买入批次归因收益，支持按状态、关键字、日期与排序方式在服务端过滤与切片。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    snapshot, _, _ = _load_snapshot(
        execution=execution,
        workflows=workflows,
        ledger=ledger,
        market=market,
        cache=cache,
        today=today,
        environment=environment,
        span=range,
        unit_id=unit_id,
        workflow_id=workflow_id,
        trading_date=trading_date,
        include_counts=False,
    )
    if status == "closed":
        quotes: dict[Security, Quote] = {}
        market_error: str | None = None
    else:
        quotes, market_error = _fetch_quotes(market, snapshot.needed_securities, clock.now())
    items, total = query_overview_buys(
        snapshot,
        quotes,
        market_error,
        market.held_days,
        status=status,
        sort=sort,
        order=order,
        search=search,
        offset=offset,
        limit=limit,
    )
    return Page(items, total, clock.now())


@router.get("/overview/closed-trades", operation_id="overview_closed_trades")
def overview_closed_trades(
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    market: MarketDep,
    clock: ClockDep,
    cache: CacheDep,
    environment: TradingEnvironment | None = None,
    range: OverviewRange = "all",
    unit_id: str | None = None,
    workflow_id: str | None = None,
    trading_date: date | None = None,
    sort: ClosedSortKey = "date",
    order: SortOrder = "desc",
    search: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[OverviewClosedTrade]:
    """
    分页查询每笔卖出平仓的 FIFO 精确净收益、持有交易日与来源工作流节点；纯本地账本查询，不访问行情服务。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    snapshot, _, _ = _load_snapshot(
        execution=execution,
        workflows=workflows,
        ledger=ledger,
        market=market,
        cache=cache,
        today=today,
        environment=environment,
        span=range,
        unit_id=unit_id,
        workflow_id=workflow_id,
        trading_date=trading_date,
        include_counts=False,
    )
    items, total = query_overview_closed_trades(
        snapshot,
        sort=sort,
        order=order,
        search=search,
        offset=offset,
        limit=limit,
    )
    return Page(items, total, clock.now())


@router.get("/overview/attributions", operation_id="overview_attributions")
def overview_attributions(
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    market: MarketDep,
    clock: ClockDep,
    cache: CacheDep,
    dimension: OverviewAttributionDimension = "unit",
    environment: TradingEnvironment | None = None,
    range: OverviewRange = "all",
    unit_id: str | None = None,
    workflow_id: str | None = None,
    trading_date: date | None = None,
    sort: AttributionSortKey = "total_pnl",
    order: SortOrder = "desc",
    search: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[OverviewAttributionRow]:
    """
    按交易单元、工作流、交易节点、证券标的或市场板块分页查询多维收益归因排行。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    snapshot, _, _ = _load_snapshot(
        execution=execution,
        workflows=workflows,
        ledger=ledger,
        market=market,
        cache=cache,
        today=today,
        environment=environment,
        span=range,
        unit_id=unit_id,
        workflow_id=workflow_id,
        trading_date=trading_date,
        include_counts=False,
    )
    quotes, market_error = _fetch_quotes(market, snapshot.needed_securities, clock.now())
    items, total = query_overview_attributions(
        snapshot,
        quotes,
        market_error,
        market.held_days,
        dimension=dimension,
        sort=sort,
        order=order,
        search=search,
        offset=offset,
        limit=limit,
    )
    return Page(items, total, clock.now())
