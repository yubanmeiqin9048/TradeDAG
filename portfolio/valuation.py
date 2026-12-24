"""
基于同一账本事务快照、交易日历与共享报价，重放 FIFO 成交成本并计算总览一/二阶段多维交易数据分析指标：
核心绩效 KPI、今日盈亏、资金仓位与集中度、每日收益/回撤曲线、收益/持有期/时段/星期/月度分布、
执行转化漏斗与滑点分析，以及支持服务端排序、筛选与分页的当前持仓、历史买入、每笔平仓和多维归因视图。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from contracts.cache import LruCache, SingleFlight
from contracts.common import BEIJING, PositionKey, Rejected, Security
from contracts.data import Quote
from contracts.execution import ExecutionFunnelRaw
from contracts.ledger import Lot, TradingEnvironment, Unit
from contracts.workbench import (
    OverviewAttributionDimension,
    OverviewAttributionRow,
    OverviewBucketStat,
    OverviewBuyPerformance,
    OverviewClosedTrade,
    OverviewConfirmationStat,
    OverviewDailyPnl,
    OverviewDetailTotals,
    OverviewDistributions,
    OverviewExecutionFunnel,
    OverviewFilterOptions,
    OverviewMonthlyPnl,
    OverviewOpenPosition,
    OverviewPerformanceSummary,
    OverviewRange,
    OverviewSkipReasonStat,
)
from storage.portfolio import ActiveCycleBaseline, LedgerPosting

_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_TEN_THOUSAND = Decimal(10000)
_CENT = Decimal("0.01")
_COST_QUANT = Decimal("0.001")
_DAYS_QUANT = Decimal("0.1")

_EXPIRED_REASON = "固定计划已过期"
_CANCELLED_REASON = "用户已取消计划"

_RANGE_DAYS: dict[OverviewRange, int | None] = {
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "all": None,
}

_RETURN_BUCKET_SPECS: tuple[tuple[str, str, Decimal | None, Decimal | None], ...] = (
    ("lt_-7", "<-7%", None, Decimal(-7)),
    ("-7_-3", "-7% ~ -3%", Decimal(-7), Decimal(-3)),
    ("-3_0", "-3% ~ 0%", Decimal(-3), _ZERO),
    ("0_3", "0% ~ +3%", _ZERO, Decimal(3)),
    ("3_7", "+3% ~ +7%", Decimal(3), Decimal(7)),
    ("gt_7", ">+7%", Decimal(7), None),
)

_HOLDING_BUCKET_SPECS: tuple[tuple[str, str], ...] = (
    ("d1", "T+1（1 日）"),
    ("d2_3", "短线（2–3 日）"),
    ("d4_5", "波段（4–5 日）"),
    ("d6p", "中线（>5 日）"),
)

_SESSION_BUCKET_SPECS: tuple[tuple[str, str], ...] = (
    ("open_auction", "集合竞价（≤09:30）"),
    ("open_30m", "开盘半小时（09:30–10:00）"),
    ("morning", "上午盘（10:00–11:30）"),
    ("afternoon", "下午盘（13:00–14:30）"),
    ("close_30m", "尾盘（≥14:30）"),
    ("unknown", "时段未知"),
)

_WEEKDAY_LABELS: tuple[tuple[str, str], ...] = (
    ("mon", "周一"),
    ("tue", "周二"),
    ("wed", "周三"),
    ("thu", "周四"),
    ("fri", "周五"),
)

type HeldDaysFn = Callable[[date, date], int]
type PositionSortKey = Literal["market_value", "unrealized_pnl", "unrealized_pct", "today_pnl", "holding_days"]
type BuyStatusFilter = Literal["all", "open", "closed"]
type BuySortKey = Literal["date", "pnl", "pct"]
type ClosedSortKey = Literal["date", "best", "worst", "return_pct"]
type AttributionSortKey = Literal["total_pnl", "realized_pnl", "win_rate", "trade_count"]


def classify_board(security: Security) -> tuple[str, str, str]:
    """
    依据沪深普通 A 股代码规则返回 `(板块键, 板块中文名, 涨跌幅说明)`。
    """
    if security.market == "SH" and security.code.startswith("688"):
        return "star", "科创板", "±20% 涨跌幅"
    if security.market == "SZ" and security.code.startswith("30"):
        return "chinext", "创业板", "±20% 涨跌幅"
    if security.market == "SH":
        return "sh_main", "沪市主板", "±10% 涨跌幅"
    return "sz_main", "深市主板", "±10% 涨跌幅"


def cutoff_date_for_range(today: date, span: OverviewRange) -> date | None:
    """
    根据统计时间范围计算起始自然日期（含）；`all` 返回 None。
    """
    days = _RANGE_DAYS[span]
    if days is None:
        return None
    return today - timedelta(days=days - 1)


@dataclass
class _BuyLotReplay:
    fill_id: str
    order_id: str
    plan_id: str
    unit_id: str
    unit_name: str
    environment: TradingEnvironment
    security: Security
    board_key: str
    board_label: str
    workflow_id: str | None
    workflow_name: str | None
    main_node_id: str | None
    main_node_name: str | None
    confirmation: Literal["manual", "auto"]
    bought_date: date
    filled_at: datetime | None
    bought_shares: int
    bought_cost: Decimal
    remaining_shares: int
    remaining_amount: Decimal
    remaining_fee: Decimal
    sold_shares: int = 0
    sold_realized_pnl: Decimal = _ZERO
    last_sold_date: date | None = None


@dataclass(frozen=True)
class _ClosedTradeRecord:
    view: OverviewClosedTrade
    board_key: str
    buy_filled_at: datetime | None
    confirmation: Literal["manual", "auto"]
    buy_confirmation: Literal["manual", "auto"] | None


@dataclass(frozen=True)
class OverviewFifoBase:
    """
    与时间范围及工作流筛选无关的基础 FIFO 成本重放结果，按账本版本与单元范围缓存供总览与分页接口共享。
    """

    units: tuple[Unit, ...]
    unit_map: dict[str, Unit]
    postings: tuple[LedgerPosting, ...]
    active_lots: tuple[Lot, ...]
    sell_reserved_by_pos: dict[PositionKey, int]
    cycle_baselines: dict[str, ActiveCycleBaseline]
    workflow_names: dict[str, str]
    node_names: dict[tuple[str, str], str]
    filter_options: OverviewFilterOptions
    all_buys: tuple[_BuyLotReplay, ...]
    all_closed: tuple[_ClosedTradeRecord, ...]
    all_buys_by_fill: dict[str, _BuyLotReplay]
    posting_workflow: dict[str, str]


type OverviewBaseKey = tuple[
    tuple[tuple[str, int], ...],
    TradingEnvironment | None,
    str | None,
]

type OverviewViewKey = tuple[
    tuple[tuple[str, int], ...],
    date,
    TradingEnvironment | None,
    OverviewRange,
    str | None,
    str | None,
    date | None,
    bool,
]


class OverviewSnapshotCache:
    """
    总览分析两级缓存：第一级按账本版本与单元范围单飞缓存基础 FIFO 重放，第二级按完整筛选键单飞缓存视图快照。
    """

    def __init__(self, *, base_capacity: int = 16, view_capacity: int = 32) -> None:
        self._bases = LruCache[OverviewBaseKey, OverviewFifoBase](base_capacity)
        self._views = LruCache[OverviewViewKey, OverviewLedgerSnapshot](view_capacity)
        self._base_flight = SingleFlight[OverviewBaseKey, OverviewFifoBase]()
        self._view_flight = SingleFlight[OverviewViewKey, OverviewLedgerSnapshot]()

    def get_or_load_base(
        self,
        key: OverviewBaseKey,
        loader: Callable[[], tuple[OverviewFifoBase, OverviewBaseKey]],
    ) -> OverviewFifoBase:
        """
        命中或单飞加载基础 FIFO 重放结果；按实际事务版本号写入缓存，避免并发写入导致陈旧键投毒。
        """
        cached = self._bases.get(key)
        if cached is not None:
            return cached

        def run() -> OverviewFifoBase:
            existing = self._bases.get(key)
            if existing is not None:
                return existing
            base, actual_key = loader()
            self._bases.put(actual_key, base)
            return base

        return self._base_flight.run(key, run)

    def get_or_build_view(
        self,
        key: OverviewViewKey,
        builder: Callable[[], tuple[OverviewLedgerSnapshot, OverviewViewKey]],
    ) -> OverviewLedgerSnapshot:
        """
        命中或单飞构建指定范围与筛选口径的总览分析快照；按实际事务版本号写入缓存。
        """
        cached = self._views.get(key)
        if cached is not None:
            return cached

        def run() -> OverviewLedgerSnapshot:
            existing = self._views.get(key)
            if existing is not None:
                return existing
            snapshot, actual_key = builder()
            self._views.put(actual_key, snapshot)
            return snapshot

        return self._view_flight.run(key, run)


@dataclass(frozen=True)
class OverviewLedgerSnapshot:
    """
    纯本地数据库派生的总览分析快照（不含实时行情），可按数据库变更版本安全缓存供总览与分页查询复用。
    """

    today: date
    units: tuple[Unit, ...]
    unit_map: dict[str, Unit]
    workflow_names: dict[str, str]
    node_names: dict[tuple[str, str], str]
    scoped_postings: tuple[LedgerPosting, ...]
    posting_workflow: dict[str, str]
    scoped_buys: tuple[_BuyLotReplay, ...]
    scoped_closed: tuple[_ClosedTradeRecord, ...]
    all_buys_by_fill: dict[str, _BuyLotReplay]
    active_lots: tuple[Lot, ...]
    sell_reserved_by_pos: dict[PositionKey, int]
    needed_securities: tuple[Security, ...]
    capital_base: Decimal | None
    equity_curve: tuple[OverviewDailyPnl, ...]
    max_drawdown: Decimal
    max_drawdown_pct: Decimal | None
    max_drawdown_days: int
    current_drawdown: Decimal
    distributions: OverviewDistributions
    execution_funnel: OverviewExecutionFunnel
    today_realized_pnl: Decimal
    workflow_filter: str | None


@dataclass(frozen=True)
class _OpenValuation:
    positions: tuple[OverviewOpenPosition, ...]
    holding_count: int
    cost: Decimal
    market_value: Decimal | None
    unrealized: Decimal | None
    unrealized_pct: Decimal | None
    valuation_reason: str | None
    today_holding_pnl: Decimal | None
    today_pnl_reason: str | None
    top3_concentration_pct: Decimal | None
    unit_unrealized: dict[str, Decimal]
    unit_unrealized_reason: dict[str, str]
    unit_open_positions: dict[str, int]
    sec_unrealized: dict[tuple[str, str], Decimal]
    sec_unrealized_reason: dict[tuple[str, str], str]
    sec_known_obj: dict[tuple[str, str], Security]
    wf_unrealized: dict[str, Decimal]
    wf_unrealized_reason: dict[str, str]
    wf_open_positions: dict[str, int]
    node_unrealized: dict[str, Decimal]
    node_unrealized_reason: dict[str, str]
    node_open_positions: dict[str, int]
    board_unrealized: dict[str, Decimal]
    board_unrealized_reason: dict[str, str]
    board_open_positions: dict[str, int]


def _pct(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= _ZERO:
        return None
    return ((numerator * _HUNDRED) / denominator).quantize(_CENT, rounding=ROUND_HALF_UP)


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= _ZERO:
        return None
    return (numerator / denominator).quantize(_CENT, rounding=ROUND_HALF_UP)


def _bps(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator <= _ZERO:
        return None
    return ((numerator * _TEN_THOUSAND) / denominator).quantize(_CENT, rounding=ROUND_HALF_UP)


def _allocate_part(total: Decimal, take: int, shares: int, *, final: bool) -> Decimal:
    if final:
        return total
    return (total * take / shares).quantize(_CENT, rounding=ROUND_HALF_UP)


def _safe_held_days(held_days_fn: HeldDaysFn | None, bought: date | None, end_day: date) -> int | None:
    if held_days_fn is None or bought is None or end_day < bought:
        return None
    try:
        return held_days_fn(bought, end_day)
    except Rejected:
        return None


def _resolve_posting_time(
    posting: LedgerPosting,
    sim_times: Mapping[str, datetime],
    live_times: Mapping[tuple[str, str, str], datetime],
) -> datetime | None:
    if posting.occurred_at is not None:
        return posting.occurred_at
    if posting.environment == "simulated":
        return sim_times.get(posting.fill_id)
    return live_times.get((posting.order_id, posting.trading_date.isoformat(), posting.broker_fill_id))


def _session_key(ts: datetime | None) -> str:
    if ts is None:
        return "unknown"
    local_t = ts.astimezone(BEIJING).time()
    if local_t < time(9, 30):
        return "open_auction"
    if local_t < time(10, 0):
        return "open_30m"
    if local_t < time(13, 0):
        return "morning"
    if local_t < time(14, 30):
        return "afternoon"
    return "close_30m"


def _holding_bucket_key(days: int) -> str:
    if days <= 1:
        return "d1"
    if days <= 3:
        return "d2_3"
    if days <= 5:
        return "d4_5"
    return "d6p"


def _return_bucket_key(ret_pct: Decimal) -> str:
    for key, _, lo, hi in _RETURN_BUCKET_SPECS:
        if lo is None and hi is not None and ret_pct < hi:
            return key
        if lo is not None and hi is not None and lo <= ret_pct < hi:
            return key
        if lo is not None and hi is None and ret_pct >= lo:
            return key
    return "0_3"


def _summarize_bucket(key: str, label: str, items: list[OverviewClosedTrade]) -> OverviewBucketStat:
    count = len(items)
    if count == 0:
        return OverviewBucketStat(
            key=key,
            label=label,
            count=0,
            win_count=0,
            loss_count=0,
            win_rate_pct=None,
            total_pnl=_ZERO,
            avg_pnl=None,
            avg_return_pct=None,
        )
    wins = sum(1 for t in items if t.realized_pnl > _ZERO)
    losses = sum(1 for t in items if t.realized_pnl < _ZERO)
    total_pnl = sum((t.realized_pnl for t in items), _ZERO)
    avg_pnl = (total_pnl / Decimal(count)).quantize(_CENT, rounding=ROUND_HALF_UP)
    valid_rets = [t.return_pct for t in items if t.return_pct is not None]
    avg_ret = (
        (sum(valid_rets, _ZERO) / Decimal(len(valid_rets))).quantize(_CENT, rounding=ROUND_HALF_UP)
        if valid_rets
        else None
    )
    return OverviewBucketStat(
        key=key,
        label=label,
        count=count,
        win_count=wins,
        loss_count=losses,
        win_rate_pct=_pct(Decimal(wins), Decimal(count)),
        total_pnl=total_pnl,
        avg_pnl=avg_pnl,
        avg_return_pct=avg_ret,
    )


def _replay_fifo(
    postings: tuple[LedgerPosting, ...],
    unit_map: dict[str, Unit],
    batch_workflows: Mapping[str, str],
    workflow_names: Mapping[str, str],
    node_names: Mapping[tuple[str, str], str],
    sim_times: Mapping[str, datetime],
    live_times: Mapping[tuple[str, str, str], datetime],
    held_days_fn: HeldDaysFn | None,
) -> tuple[list[_BuyLotReplay], list[_ClosedTradeRecord], dict[str, str]]:
    all_buys: list[_BuyLotReplay] = []
    open_buys_by_key: defaultdict[tuple[str, str | None, str, str], list[_BuyLotReplay]] = defaultdict(list)
    all_closed: list[_ClosedTradeRecord] = []
    posting_workflow: dict[str, str] = {}

    for posting in postings:
        unit = unit_map.get(posting.unit_id)
        if unit is None:
            continue
        wid = batch_workflows.get(posting.batch_id) if posting.batch_id else None
        if wid:
            posting_workflow[posting.fill_id] = wid
        wname = workflow_names.get(wid, wid) if wid else None
        nid = posting.main_node_id or None
        nname = node_names.get((wid, nid), nid) if wid and nid else nid
        board_key, board_label, _ = classify_board(posting.security)
        filled_at = _resolve_posting_time(posting, sim_times, live_times)
        key = (posting.unit_id, posting.cycle_id, posting.security.market, posting.security.code)

        if posting.side == "buy":
            replay = _BuyLotReplay(
                fill_id=posting.fill_id,
                order_id=posting.order_id,
                plan_id=posting.plan_id,
                unit_id=posting.unit_id,
                unit_name=unit.config.name,
                environment=posting.environment,
                security=posting.security,
                board_key=board_key,
                board_label=board_label,
                workflow_id=wid,
                workflow_name=wname,
                main_node_id=nid,
                main_node_name=nname,
                confirmation=posting.confirmation,
                bought_date=posting.trading_date,
                filled_at=filled_at,
                bought_shares=posting.shares,
                bought_cost=posting.amount + posting.fee,
                remaining_shares=posting.shares,
                remaining_amount=posting.amount,
                remaining_fee=posting.fee,
            )
            all_buys.append(replay)
            open_buys_by_key[key].append(replay)
            continue

        net_proceeds = posting.amount - posting.fee
        realized_pnl = net_proceeds - posting.cost_removed
        eligible = [b for b in open_buys_by_key[key] if b.remaining_shares > 0 and b.bought_date < posting.trading_date]
        earliest_buy: date | None = None
        buy_wf_id: str | None = None
        buy_wf_name: str | None = None
        buy_filled_at: datetime | None = None
        buy_confirmation: Literal["manual", "auto"] | None = None
        needed = posting.shares
        matched_shares = 0
        allocated_proceeds = _ZERO
        total_eligible = sum(b.remaining_shares for b in eligible)
        can_match_all = total_eligible >= needed

        for buy in eligible:
            take = min(needed, buy.remaining_shares)
            if take <= 0:
                continue
            if earliest_buy is None:
                earliest_buy = buy.bought_date
                buy_wf_id = buy.workflow_id
                buy_wf_name = buy.workflow_name
                buy_filled_at = buy.filled_at
                buy_confirmation = buy.confirmation
            left = buy.remaining_shares - take
            amt_part = _allocate_part(buy.remaining_amount, take, buy.remaining_shares, final=left == 0)
            fee_part = _allocate_part(buy.remaining_fee, take, buy.remaining_shares, final=left == 0)
            cost_part = amt_part + fee_part
            matched_shares += take
            if can_match_all and matched_shares == posting.shares:
                proceeds_part = net_proceeds - allocated_proceeds
            else:
                proceeds_part = _allocate_part(net_proceeds, take, posting.shares, final=False)
            allocated_proceeds += proceeds_part
            buy.remaining_shares = left
            buy.remaining_amount -= amt_part
            buy.remaining_fee -= fee_part
            buy.sold_shares += take
            buy.sold_realized_pnl += proceeds_part - cost_part
            buy.last_sold_date = posting.trading_date
            needed -= take
            if needed == 0:
                break

        holding_days = max(0, (posting.trading_date - earliest_buy).days) if earliest_buy is not None else None
        holding_trading_days = _safe_held_days(held_days_fn, earliest_buy, posting.trading_date)
        trade_view = OverviewClosedTrade(
            fill_id=posting.fill_id,
            order_id=posting.order_id,
            plan_id=posting.plan_id,
            unit_id=posting.unit_id,
            unit_name=unit.config.name,
            environment=posting.environment,
            security=posting.security,
            board=board_label,
            trading_date=posting.trading_date,
            buy_date=earliest_buy,
            holding_days=holding_days,
            holding_trading_days=holding_trading_days,
            buy_workflow_id=buy_wf_id,
            buy_workflow_name=buy_wf_name,
            sell_workflow_id=wid,
            sell_workflow_name=wname,
            sell_node_id=nid,
            sell_node_name=nname,
            shares=posting.shares,
            cost=posting.cost_removed,
            proceeds=net_proceeds,
            fee=posting.fee,
            realized_pnl=realized_pnl,
            return_pct=_pct(realized_pnl, posting.cost_removed),
        )
        all_closed.append(
            _ClosedTradeRecord(
                view=trade_view,
                board_key=board_key,
                buy_filled_at=buy_filled_at,
                confirmation=posting.confirmation,
                buy_confirmation=buy_confirmation,
            )
        )
    return all_buys, all_closed, posting_workflow


def _daily_curve(
    postings: list[LedgerPosting],
    closed_records: list[_ClosedTradeRecord],
    capital_base: Decimal | None,
) -> tuple[tuple[OverviewDailyPnl, ...], Decimal, Decimal | None, int, Decimal]:
    daily_realized: defaultdict[date, Decimal] = defaultdict(lambda: _ZERO)
    daily_buys: defaultdict[date, int] = defaultdict(int)
    daily_sells: defaultdict[date, int] = defaultdict(int)
    daily_wins: defaultdict[date, int] = defaultdict(int)
    daily_losses: defaultdict[date, int] = defaultdict(int)
    daily_turnover: defaultdict[date, Decimal] = defaultdict(lambda: _ZERO)
    daily_fees: defaultdict[date, Decimal] = defaultdict(lambda: _ZERO)
    days_set: set[date] = set()

    for p in postings:
        days_set.add(p.trading_date)
        daily_fees[p.trading_date] += p.fee
        daily_turnover[p.trading_date] += p.amount
        if p.side == "buy":
            daily_buys[p.trading_date] += 1

    for rec in closed_records:
        t = rec.view
        days_set.add(t.trading_date)
        daily_sells[t.trading_date] += 1
        daily_realized[t.trading_date] += t.realized_pnl
        if t.realized_pnl > _ZERO:
            daily_wins[t.trading_date] += 1
        elif t.realized_pnl < _ZERO:
            daily_losses[t.trading_date] += 1

    curve: list[OverviewDailyPnl] = []
    cumulative = _ZERO
    peak = _ZERO
    peak_idx = 0
    max_drawdown = _ZERO
    max_drawdown_pct: Decimal | None = None
    max_drawdown_days = 0
    current_drawdown = _ZERO

    for idx, day in enumerate(sorted(days_set)):
        day_pnl = daily_realized[day]
        cumulative += day_pnl
        if cumulative >= peak:
            peak = cumulative
            peak_idx = idx
            dd = _ZERO
            dd_days = 0
        else:
            dd = peak - cumulative
            dd_days = idx - peak_idx
        max_drawdown = max(max_drawdown, dd)
        max_drawdown_days = max(max_drawdown_days, dd_days)
        current_drawdown = dd

        dd_pct: Decimal | None = None
        cum_ret_pct: Decimal | None = None
        if capital_base is not None and capital_base > _ZERO:
            cum_ret_pct = _pct(cumulative, capital_base)
            peak_equity = capital_base + peak
            if peak_equity > _ZERO:
                dd_pct = _pct(dd, peak_equity)
                if dd_pct is not None and (max_drawdown_pct is None or dd_pct > max_drawdown_pct):
                    max_drawdown_pct = dd_pct

        curve.append(
            OverviewDailyPnl(
                trading_date=day,
                realized_pnl=day_pnl,
                cumulative_pnl=cumulative,
                drawdown=dd,
                drawdown_pct=dd_pct,
                cumulative_return_pct=cum_ret_pct,
                buy_count=daily_buys[day],
                sell_count=daily_sells[day],
                win_count=daily_wins[day],
                loss_count=daily_losses[day],
                turnover=daily_turnover[day],
                fees=daily_fees[day],
            )
        )
    return tuple(curve), max_drawdown, max_drawdown_pct, max_drawdown_days, current_drawdown


def _build_distributions(
    postings: list[LedgerPosting],
    closed_records: list[_ClosedTradeRecord],
) -> OverviewDistributions:
    ret_map: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
    hold_map: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
    sess_map: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
    wday_map: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)

    for rec in closed_records:
        t = rec.view
        if t.return_pct is not None:
            ret_map[_return_bucket_key(t.return_pct)].append(t)
        hdays = t.holding_trading_days if t.holding_trading_days is not None else t.holding_days
        if hdays is not None:
            hold_map[_holding_bucket_key(hdays)].append(t)
        sess_map[_session_key(rec.buy_filled_at)].append(t)
        ref_day = t.buy_date or t.trading_date
        wd = ref_day.weekday()
        if 0 <= wd < 5:
            wday_map[_WEEKDAY_LABELS[wd][0]].append(t)

    return_buckets = tuple(_summarize_bucket(key, label, ret_map[key]) for key, label, _, _ in _RETURN_BUCKET_SPECS)
    holding_buckets = tuple(_summarize_bucket(key, label, hold_map[key]) for key, label in _HOLDING_BUCKET_SPECS)
    session_buckets = tuple(
        _summarize_bucket(key, label, sess_map[key])
        for key, label in _SESSION_BUCKET_SPECS
        if key != "unknown" or sess_map[key]
    )
    weekday_buckets = tuple(_summarize_bucket(key, label, wday_map[key]) for key, label in _WEEKDAY_LABELS)

    month_buys: defaultdict[str, int] = defaultdict(int)
    month_fees: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
    month_turnover: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
    month_closed: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
    months_set: set[str] = set()

    for p in postings:
        m = p.trading_date.strftime("%Y-%m")
        months_set.add(m)
        month_fees[m] += p.fee
        month_turnover[m] += p.amount
        if p.side == "buy":
            month_buys[m] += 1

    for rec in closed_records:
        m = rec.view.trading_date.strftime("%Y-%m")
        months_set.add(m)
        month_closed[m].append(rec.view)

    monthly_pnl: list[OverviewMonthlyPnl] = []
    for m in sorted(months_set):
        m_trades = month_closed[m]
        sells = len(m_trades)
        wins = sum(1 for t in m_trades if t.realized_pnl > _ZERO)
        losses = sum(1 for t in m_trades if t.realized_pnl < _ZERO)
        realized = sum((t.realized_pnl for t in m_trades), _ZERO)
        monthly_pnl.append(
            OverviewMonthlyPnl(
                month=m,
                realized_pnl=realized,
                fees=month_fees[m],
                buy_count=month_buys[m],
                sell_count=sells,
                win_count=wins,
                loss_count=losses,
                win_rate_pct=_pct(Decimal(wins), Decimal(sells)) if sells > 0 else None,
                turnover=month_turnover[m],
            )
        )

    return OverviewDistributions(
        return_buckets=return_buckets,
        holding_days_buckets=holding_buckets,
        session_buckets=session_buckets,
        weekday_buckets=weekday_buckets,
        monthly_pnl=tuple(monthly_pnl),
    )


def _build_execution_funnel(
    raw: ExecutionFunnelRaw | None,
    closed_records: list[_ClosedTradeRecord],
) -> OverviewExecutionFunnel:
    if raw is None:
        return OverviewExecutionFunnel(
            intent_count=0,
            skipped_intent_count=0,
            plan_count=0,
            pending_plan_count=0,
            expired_plan_count=0,
            cancelled_plan_count=0,
            replaced_plan_count=0,
            other_invalid_plan_count=0,
            submitted_order_count=0,
            filled_order_count=0,
            partial_cancelled_order_count=0,
            rejected_order_count=0,
            open_order_count=0,
            fill_rate_pct=None,
            avg_slippage_bps=None,
            buy_slippage_bps=None,
            sell_slippage_bps=None,
            slippage_sample_count=0,
            top_skip_reasons=(),
            confirmation_stats=(),
        )

    pending_plans = 0
    expired_plans = 0
    cancelled_plans = 0
    replaced_plans = 0
    other_invalid_plans = 0
    submitted_orders = 0
    filled_orders = 0
    partial_cancelled_orders = 0
    rejected_orders = 0
    open_orders = 0

    submitted_plan_shares = 0
    submitted_filled_shares = 0

    all_slips: list[Decimal] = []
    buy_slips: list[Decimal] = []
    sell_slips: list[Decimal] = []

    conf_plans: dict[Literal["manual", "auto"], int] = {"manual": 0, "auto": 0}
    conf_submitted: dict[Literal["manual", "auto"], int] = {"manual": 0, "auto": 0}
    conf_filled: dict[Literal["manual", "auto"], int] = {"manual": 0, "auto": 0}

    for row in raw.plans:
        if row.status == "preview":
            continue
        conf_plans[row.confirmation] += 1
        if row.status in ("pending", "authorized"):
            pending_plans += 1
        elif row.status == "invalid":
            if row.reason == _EXPIRED_REASON:
                expired_plans += 1
            elif row.reason == _CANCELLED_REASON:
                cancelled_plans += 1
            elif row.replaced_by_plan_id is not None or (row.reason and row.reason.startswith("同来源")):
                replaced_plans += 1
            else:
                other_invalid_plans += 1
        elif row.status == "submitted" or row.order_id is not None:
            submitted_orders += 1
            conf_submitted[row.confirmation] += 1
            submitted_plan_shares += row.shares
            submitted_filled_shares += row.order_filled_shares
            if row.order_filled_shares > 0:
                conf_filled[row.confirmation] += 1
                if row.limit_price > _ZERO:
                    avg_price = row.order_filled_amount / Decimal(row.order_filled_shares)
                    diff = (avg_price - row.limit_price) if row.side == "buy" else (row.limit_price - avg_price)
                    slip = _bps(diff, row.limit_price)
                    if slip is not None:
                        all_slips.append(slip)
                        if row.side == "buy":
                            buy_slips.append(slip)
                        else:
                            sell_slips.append(slip)
            term = row.order_termination
            if term == "filled":
                filled_orders += 1
            elif term == "remainder_cancelled":
                partial_cancelled_orders += 1
            elif term in ("rejected", "not_sent"):
                rejected_orders += 1
            else:
                open_orders += 1

    def _avg_dec(vals: list[Decimal]) -> Decimal | None:
        if not vals:
            return None
        return (sum(vals, _ZERO) / Decimal(len(vals))).quantize(_CENT, rounding=ROUND_HALF_UP)

    total_skips = Decimal(raw.skipped_intent_count)
    top_skips = tuple(
        OverviewSkipReasonStat(
            reason=reason,
            count=cnt,
            share_pct=_pct(Decimal(cnt), total_skips) or _ZERO,
        )
        for reason, cnt in raw.skip_reason_counts
    )

    closed_by_conf: dict[Literal["manual", "auto"], list[OverviewClosedTrade]] = {"manual": [], "auto": []}
    for rec in closed_records:
        mode = rec.buy_confirmation or rec.confirmation
        closed_by_conf[mode].append(rec.view)

    conf_stats: list[OverviewConfirmationStat] = []
    for mode in ("manual", "auto"):
        m_lit: Literal["manual", "auto"] = mode
        c_trades = closed_by_conf[m_lit]
        if conf_plans[m_lit] == 0 and not c_trades:
            continue
        wins = sum(1 for t in c_trades if t.realized_pnl > _ZERO)
        conf_stats.append(
            OverviewConfirmationStat(
                mode=m_lit,
                plan_count=conf_plans[m_lit],
                submitted_count=conf_submitted[m_lit],
                filled_order_count=conf_filled[m_lit],
                closed_trade_count=len(c_trades),
                win_rate_pct=_pct(Decimal(wins), Decimal(len(c_trades))) if c_trades else None,
                realized_pnl=sum((t.realized_pnl for t in c_trades), _ZERO),
            )
        )

    plan_count = sum(conf_plans.values())
    fill_rate = (
        _pct(Decimal(submitted_filled_shares), Decimal(submitted_plan_shares)) if submitted_plan_shares > 0 else None
    )

    return OverviewExecutionFunnel(
        intent_count=raw.intent_count,
        skipped_intent_count=raw.skipped_intent_count,
        plan_count=plan_count,
        pending_plan_count=pending_plans,
        expired_plan_count=expired_plans,
        cancelled_plan_count=cancelled_plans,
        replaced_plan_count=replaced_plans,
        other_invalid_plan_count=other_invalid_plans,
        submitted_order_count=submitted_orders,
        filled_order_count=filled_orders,
        partial_cancelled_order_count=partial_cancelled_orders,
        rejected_order_count=rejected_orders,
        open_order_count=open_orders,
        fill_rate_pct=fill_rate,
        avg_slippage_bps=_avg_dec(all_slips),
        buy_slippage_bps=_avg_dec(buy_slips),
        sell_slippage_bps=_avg_dec(sell_slips),
        slippage_sample_count=len(all_slips),
        top_skip_reasons=top_skips,
        confirmation_stats=tuple(conf_stats),
    )


def build_fifo_base(
    *,
    units: tuple[Unit, ...],
    postings: tuple[LedgerPosting, ...],
    active_lots: tuple[Lot, ...],
    sell_reserved_by_pos: Mapping[PositionKey, int],
    cycle_baselines: Mapping[str, ActiveCycleBaseline],
    batch_workflows: Mapping[str, str],
    workflow_names: Mapping[str, str],
    node_names: Mapping[tuple[str, str], str],
    sim_times: Mapping[str, datetime],
    live_times: Mapping[tuple[str, str, str], datetime],
    held_days_fn: HeldDaysFn | None,
    filter_options: OverviewFilterOptions | None = None,
) -> OverviewFifoBase:
    """
    执行与时间范围和工作流筛选无关的基础 FIFO 成本重放，产出可跨筛选条件复用的账本基座。
    """
    unit_map = {u.unit_id: u for u in units}
    all_buys, all_closed, posting_workflow = _replay_fifo(
        postings=postings,
        unit_map=unit_map,
        batch_workflows=batch_workflows,
        workflow_names=workflow_names,
        node_names=node_names,
        sim_times=sim_times,
        live_times=live_times,
        held_days_fn=held_days_fn,
    )
    all_buys_by_fill = {b.fill_id: b for b in all_buys}
    return OverviewFifoBase(
        units=units,
        unit_map=unit_map,
        postings=postings,
        active_lots=active_lots,
        sell_reserved_by_pos=dict(sell_reserved_by_pos),
        cycle_baselines=dict(cycle_baselines),
        workflow_names=dict(workflow_names),
        node_names=dict(node_names),
        filter_options=filter_options or OverviewFilterOptions(units=(), workflows=()),
        all_buys=tuple(all_buys),
        all_closed=tuple(all_closed),
        all_buys_by_fill=all_buys_by_fill,
        posting_workflow=posting_workflow,
    )


def build_overview_view(
    base: OverviewFifoBase,
    *,
    today: date,
    span: OverviewRange,
    workflow_id: str | None = None,
    trading_date: date | None = None,
    funnel_raw: ExecutionFunnelRaw | None = None,
) -> OverviewLedgerSnapshot:
    """
    在基础 FIFO 重放结果上按日期区间、工作流筛选与可选执行漏斗派生总览快照。
    """
    cutoff = cutoff_date_for_range(today, span)

    def _in_date(d: date) -> bool:
        if trading_date is not None:
            return d == trading_date
        return cutoff is None or d >= cutoff

    scoped_closed = [
        rec
        for rec in base.all_closed
        if _in_date(rec.view.trading_date)
        and (workflow_id is None or rec.view.buy_workflow_id == workflow_id or rec.view.sell_workflow_id == workflow_id)
    ]
    scoped_closed_fill_ids = {rec.view.fill_id for rec in scoped_closed}
    scoped_buys = [
        b for b in base.all_buys if _in_date(b.bought_date) and (workflow_id is None or b.workflow_id == workflow_id)
    ]
    scoped_buy_fill_ids = {b.fill_id for b in scoped_buys}

    scoped_postings = [
        p
        for p in base.postings
        if p.unit_id in base.unit_map
        and _in_date(p.trading_date)
        and (
            workflow_id is None
            or (p.side == "buy" and p.fill_id in scoped_buy_fill_ids)
            or (p.side == "sell" and p.fill_id in scoped_closed_fill_ids)
        )
    ]

    if workflow_id is not None:
        scoped_lots = tuple(
            lot
            for lot in base.active_lots
            if lot.remaining_shares > 0
            and lot.position.unit_id in base.unit_map
            and lot.fill_id is not None
            and (buy_info := base.all_buys_by_fill.get(lot.fill_id)) is not None
            and buy_info.workflow_id == workflow_id
        )
    else:
        scoped_lots = tuple(
            lot for lot in base.active_lots if lot.remaining_shares > 0 and lot.position.unit_id in base.unit_map
        )

    needed_securities = tuple(dict.fromkeys(lot.position.security for lot in scoped_lots))

    capital_base: Decimal | None = None
    if workflow_id is None and base.units and all(u.environment == "simulated" for u in base.units):
        base_sum = _ZERO
        all_have_base = True
        for u in base.units:
            bl = base.cycle_baselines.get(u.unit_id)
            if bl is None:
                all_have_base = False
                break
            base_sum += bl.initial_cash + bl.net_adjustment
        if all_have_base and base_sum > _ZERO:
            capital_base = base_sum

    curve, max_dd, max_dd_pct, max_dd_days, cur_dd = _daily_curve(scoped_postings, scoped_closed, capital_base)
    distributions = _build_distributions(scoped_postings, scoped_closed)
    funnel = _build_execution_funnel(funnel_raw, scoped_closed)
    today_realized = sum((rec.view.realized_pnl for rec in scoped_closed if rec.view.trading_date == today), _ZERO)

    return OverviewLedgerSnapshot(
        today=today,
        units=base.units,
        unit_map=base.unit_map,
        workflow_names=base.workflow_names,
        node_names=base.node_names,
        scoped_postings=tuple(scoped_postings),
        posting_workflow=base.posting_workflow,
        scoped_buys=tuple(scoped_buys),
        scoped_closed=tuple(scoped_closed),
        all_buys_by_fill=base.all_buys_by_fill,
        active_lots=scoped_lots,
        sell_reserved_by_pos=base.sell_reserved_by_pos,
        needed_securities=needed_securities,
        capital_base=capital_base,
        equity_curve=curve,
        max_drawdown=max_dd,
        max_drawdown_pct=max_dd_pct,
        max_drawdown_days=max_dd_days,
        current_drawdown=cur_dd,
        distributions=distributions,
        execution_funnel=funnel,
        today_realized_pnl=today_realized,
        workflow_filter=workflow_id,
    )


def build_ledger_snapshot(
    *,
    units: tuple[Unit, ...],
    postings: tuple[LedgerPosting, ...],
    active_lots: tuple[Lot, ...],
    sell_reserved_by_pos: Mapping[PositionKey, int],
    cycle_baselines: Mapping[str, ActiveCycleBaseline],
    batch_workflows: Mapping[str, str],
    workflow_names: Mapping[str, str],
    node_names: Mapping[tuple[str, str], str],
    sim_times: Mapping[str, datetime],
    live_times: Mapping[tuple[str, str, str], datetime],
    funnel_raw: ExecutionFunnelRaw | None,
    held_days_fn: HeldDaysFn | None,
    today: date,
    span: OverviewRange,
    workflow_id: str | None = None,
    trading_date: date | None = None,
) -> OverviewLedgerSnapshot:
    """
    基于纯本地数据库事务快照执行 FIFO 成本重放与一/二阶段统计预计算；不含行情依赖，可按变更版本安全缓存。
    """
    base = build_fifo_base(
        units=units,
        postings=postings,
        active_lots=active_lots,
        sell_reserved_by_pos=sell_reserved_by_pos,
        cycle_baselines=cycle_baselines,
        batch_workflows=batch_workflows,
        workflow_names=workflow_names,
        node_names=node_names,
        sim_times=sim_times,
        live_times=live_times,
        held_days_fn=held_days_fn,
    )
    return build_overview_view(
        base,
        today=today,
        span=span,
        workflow_id=workflow_id,
        trading_date=trading_date,
        funnel_raw=funnel_raw,
    )


def _value_open_positions(
    snapshot: OverviewLedgerSnapshot,
    quotes: Mapping[Security, Quote],
    market_error: str | None,
    held_days_fn: HeldDaysFn | None,
) -> _OpenValuation:
    lots_by_pos: defaultdict[tuple[str, Security], list[Lot]] = defaultdict(list)
    for lot in snapshot.active_lots:
        if lot.remaining_shares > 0 and lot.position.unit_id in snapshot.unit_map:
            lots_by_pos[(lot.position.unit_id, lot.position.security)].append(lot)

    open_holding_count = len(lots_by_pos)
    open_cost = _ZERO
    open_mv = _ZERO
    open_unrealized = _ZERO
    open_missing_reason: str | None = None

    today_holding_total = _ZERO
    today_missing_reason: str | None = None

    unit_unrealized: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    unit_unrealized_reason: dict[str, str] = {}
    unit_open_positions: dict[str, int] = defaultdict(int)
    sec_unrealized: dict[tuple[str, str], Decimal] = defaultdict(lambda: _ZERO)
    sec_unrealized_reason: dict[tuple[str, str], str] = {}
    sec_known_obj: dict[tuple[str, str], Security] = {}
    wf_unrealized: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    wf_unrealized_reason: dict[str, str] = {}
    wf_open_positions_set: defaultdict[str, set[tuple[str, str, str]]] = defaultdict(set)
    node_unrealized: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    node_unrealized_reason: dict[str, str] = {}
    node_open_positions_set: defaultdict[str, set[tuple[str, str, str]]] = defaultdict(set)
    board_unrealized: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    board_unrealized_reason: dict[str, str] = {}
    board_open_positions: dict[str, int] = defaultdict(int)

    raw_positions: list[tuple[OverviewOpenPosition, Decimal | None]] = []

    for (uid, sec), sec_lots in lots_by_pos.items():
        unit = snapshot.unit_map[uid]
        board_key, board_label, _ = classify_board(sec)
        sec_key = (sec.market, sec.code)
        if sec.name or sec_key not in sec_known_obj:
            sec_known_obj[sec_key] = sec

        unit_open_positions[uid] += 1
        board_open_positions[board_key] += 1

        total_shares = sum(item.remaining_shares for item in sec_lots)
        mature_shares = sum(item.remaining_shares for item in sec_lots if item.trading_date < snapshot.today)
        reserved_sell = snapshot.sell_reserved_by_pos.get(PositionKey(uid, sec), 0)
        sellable_shares = max(0, mature_shares - reserved_sell)
        cost_qty = sum((item.remaining_amount + item.remaining_fee for item in sec_lots), _ZERO)
        cost_price = (cost_qty / Decimal(total_shares)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
        earliest_bought = min(item.trading_date for item in sec_lots)
        holding_days = max(0, (snapshot.today - earliest_bought).days)
        holding_trading_days = _safe_held_days(held_days_fn, earliest_bought, snapshot.today)
        open_cost += cost_qty

        latest_wf_id: str | None = None
        latest_wf_name: str | None = None
        for lot in reversed(sec_lots):
            if lot.fill_id and lot.fill_id in snapshot.all_buys_by_fill:
                b = snapshot.all_buys_by_fill[lot.fill_id]
                if b.workflow_id:
                    latest_wf_id = b.workflow_id
                    latest_wf_name = b.workflow_name
                    break

        quote = quotes.get(sec)
        last_price = quote.last if quote is not None else None
        prev_close = quote.previous_close if quote is not None else None
        change_pct = quote.change_pct if quote is not None else None
        if change_pct is None and last_price is not None and prev_close is not None and prev_close > _ZERO:
            change_pct = _pct(last_price - prev_close, prev_close)

        if last_price is None:
            reason = market_error or "部分持仓缺少有效现价"
            if open_missing_reason is None:
                open_missing_reason = reason
            if today_missing_reason is None:
                today_missing_reason = reason
            unit_unrealized_reason.setdefault(uid, reason)
            sec_unrealized_reason.setdefault(sec_key, reason)
            board_unrealized_reason.setdefault(board_key, reason)
            pos_mv: Decimal | None = None
            pos_unreal: Decimal | None = None
            pos_unreal_pct: Decimal | None = None
            pos_today_pnl: Decimal | None = None
            pos_reason: str | None = reason
        else:
            pos_mv = last_price * total_shares
            pos_unreal = pos_mv - cost_qty
            pos_unreal_pct = _pct(pos_unreal, cost_qty)
            pos_reason = None
            open_mv += pos_mv
            open_unrealized += pos_unreal
            unit_unrealized[uid] += pos_unreal
            sec_unrealized[sec_key] += pos_unreal
            board_unrealized[board_key] += pos_unreal

            prior_shares = sum(item.remaining_shares for item in sec_lots if item.trading_date < snapshot.today)
            today_lots = [item for item in sec_lots if item.trading_date == snapshot.today]
            today_shares = sum(item.remaining_shares for item in today_lots)
            today_cost = sum((item.remaining_amount + item.remaining_fee for item in today_lots), _ZERO)
            if prior_shares > 0 and prev_close is None:
                pos_today_pnl = None
                if today_missing_reason is None:
                    today_missing_reason = market_error or "部分昨仓缺少昨收参考价"
            else:
                prior_delta = (
                    (last_price - prev_close) * prior_shares if prior_shares > 0 and prev_close is not None else _ZERO
                )
                today_delta = (last_price * today_shares - today_cost) if today_shares > 0 else _ZERO
                pos_today_pnl = prior_delta + today_delta
                today_holding_total += pos_today_pnl

        for lot in sec_lots:
            buy_info = snapshot.all_buys_by_fill.get(lot.fill_id) if lot.fill_id else None
            wf_key = buy_info.workflow_id if buy_info and buy_info.workflow_id else "__external__"
            wf_open_positions_set[wf_key].add((uid, sec.market, sec.code))
            lot_cost = lot.remaining_amount + lot.remaining_fee
            if last_price is None:
                wf_unrealized_reason.setdefault(wf_key, open_missing_reason or "部分持仓缺少有效现价")
            else:
                wf_unrealized[wf_key] += last_price * lot.remaining_shares - lot_cost
            if buy_info and buy_info.workflow_id and buy_info.main_node_id:
                nkey = f"{buy_info.workflow_id}:{buy_info.main_node_id}:buy"
                node_open_positions_set[nkey].add((uid, sec.market, sec.code))
                if last_price is None:
                    node_unrealized_reason.setdefault(nkey, open_missing_reason or "部分持仓缺少有效现价")
                else:
                    node_unrealized[nkey] += last_price * lot.remaining_shares - lot_cost

        raw_positions.append(
            (
                OverviewOpenPosition(
                    unit_id=uid,
                    unit_name=unit.config.name,
                    environment=unit.environment,
                    security=sec,
                    board=board_label,
                    shares=total_shares,
                    sellable_shares=sellable_shares,
                    cost_price=cost_price,
                    cost=cost_qty,
                    last_price=last_price,
                    previous_close=prev_close,
                    change_pct=change_pct,
                    market_value=pos_mv,
                    position_weight_pct=None,
                    today_pnl=pos_today_pnl,
                    unrealized_pnl=pos_unreal,
                    unrealized_pnl_pct=pos_unreal_pct,
                    earliest_bought_date=earliest_bought,
                    holding_days=holding_days,
                    holding_trading_days=holding_trading_days,
                    lot_count=len(sec_lots),
                    workflow_id=latest_wf_id,
                    workflow_name=latest_wf_name,
                    valuation_reason=pos_reason,
                ),
                pos_mv,
            )
        )

    if open_holding_count == 0:
        summary_mv: Decimal | None = _ZERO
        summary_unrealized: Decimal | None = _ZERO
        summary_unrealized_pct: Decimal | None = None
        summary_today_holding: Decimal | None = _ZERO
        top3_pct: Decimal | None = None
        final_positions: list[OverviewOpenPosition] = []
    elif open_missing_reason is not None:
        summary_mv = None
        summary_unrealized = None
        summary_unrealized_pct = None
        summary_today_holding = None
        top3_pct = None
        final_positions = [pos for pos, _ in raw_positions]
    else:
        summary_mv = open_mv
        summary_unrealized = open_unrealized
        summary_unrealized_pct = _pct(open_unrealized, open_cost)
        summary_today_holding = None if today_missing_reason is not None else today_holding_total
        mvs_sorted = sorted((mv for _, mv in raw_positions if mv is not None), reverse=True)
        top3_pct = _pct(sum(mvs_sorted[:3], _ZERO), open_mv) if open_mv > _ZERO else None
        final_positions = [
            pos.model_copy(update={"position_weight_pct": _pct(mv, open_mv)})
            if mv is not None and open_mv > _ZERO
            else pos
            for pos, mv in raw_positions
        ]

    return _OpenValuation(
        positions=tuple(final_positions),
        holding_count=open_holding_count,
        cost=open_cost,
        market_value=summary_mv,
        unrealized=summary_unrealized,
        unrealized_pct=summary_unrealized_pct,
        valuation_reason=open_missing_reason,
        today_holding_pnl=summary_today_holding,
        today_pnl_reason=today_missing_reason,
        top3_concentration_pct=top3_pct,
        unit_unrealized=dict(unit_unrealized),
        unit_unrealized_reason=unit_unrealized_reason,
        unit_open_positions=dict(unit_open_positions),
        sec_unrealized=dict(sec_unrealized),
        sec_unrealized_reason=sec_unrealized_reason,
        sec_known_obj=sec_known_obj,
        wf_unrealized=dict(wf_unrealized),
        wf_unrealized_reason=wf_unrealized_reason,
        wf_open_positions={k: len(v) for k, v in wf_open_positions_set.items()},
        node_unrealized=dict(node_unrealized),
        node_unrealized_reason=node_unrealized_reason,
        node_open_positions={k: len(v) for k, v in node_open_positions_set.items()},
        board_unrealized=dict(board_unrealized),
        board_unrealized_reason=board_unrealized_reason,
        board_open_positions=dict(board_open_positions),
    )


def _compute_streaks(closed_views: list[OverviewClosedTrade]) -> tuple[int, int, int]:
    max_win = 0
    max_loss = 0
    current = 0
    for t in closed_views:
        if t.realized_pnl > _ZERO:
            current = current + 1 if current > 0 else 1
            max_win = max(max_win, current)
        elif t.realized_pnl < _ZERO:
            current = current - 1 if current < 0 else -1
            max_loss = max(max_loss, abs(current))
        else:
            current = 0
    return max_win, max_loss, current


def _build_summary(
    snapshot: OverviewLedgerSnapshot,
    open_valuation: _OpenValuation,
) -> OverviewPerformanceSummary:
    postings = snapshot.scoped_postings
    closed_views = [rec.view for rec in snapshot.scoped_closed]
    buy_count = sum(1 for p in postings if p.side == "buy")
    sell_count = len(closed_views)
    total_fees = sum((p.fee for p in postings), _ZERO)
    total_turnover = sum((p.amount for p in postings), _ZERO)
    realized_total = sum((t.realized_pnl for t in closed_views), _ZERO)

    win_trades = [t for t in closed_views if t.realized_pnl > _ZERO]
    loss_trades = [t for t in closed_views if t.realized_pnl < _ZERO]
    wins = [t.realized_pnl for t in win_trades]
    losses = [t.realized_pnl for t in loss_trades]
    flat_count = sell_count - len(wins) - len(losses)

    gross_profit = sum(wins, _ZERO)
    gross_loss = abs(sum(losses, _ZERO))
    win_rate_pct = _pct(Decimal(len(wins)), Decimal(sell_count)) if sell_count > 0 else None
    avg_trade_pnl = (
        (realized_total / Decimal(sell_count)).quantize(_CENT, rounding=ROUND_HALF_UP) if sell_count > 0 else None
    )
    valid_returns = [t.return_pct for t in closed_views if t.return_pct is not None]
    avg_trade_return_pct = (
        (sum(valid_returns, _ZERO) / Decimal(len(valid_returns))).quantize(_CENT, rounding=ROUND_HALF_UP)
        if valid_returns
        else None
    )
    profit_factor = _ratio(gross_profit, gross_loss) if gross_loss > _ZERO else None
    avg_win = (gross_profit / Decimal(len(wins))).quantize(_CENT, rounding=ROUND_HALF_UP) if wins else None
    avg_loss = (sum(losses, _ZERO) / Decimal(len(losses))).quantize(_CENT, rounding=ROUND_HALF_UP) if losses else None
    payoff_ratio = (
        _ratio(avg_win, abs(avg_loss)) if avg_win is not None and avg_loss is not None and avg_loss < _ZERO else None
    )

    win_rets = [t.return_pct for t in win_trades if t.return_pct is not None]
    loss_rets = [t.return_pct for t in loss_trades if t.return_pct is not None]
    avg_win_pct = (
        (sum(win_rets, _ZERO) / Decimal(len(win_rets))).quantize(_CENT, rounding=ROUND_HALF_UP) if win_rets else None
    )
    avg_loss_pct = (
        (sum(loss_rets, _ZERO) / Decimal(len(loss_rets))).quantize(_CENT, rounding=ROUND_HALF_UP) if loss_rets else None
    )
    expectancy_pct = avg_trade_return_pct

    best_trade_pnl = max((t.realized_pnl for t in closed_views), default=None)
    worst_trade_pnl = min((t.realized_pnl for t in closed_views), default=None)

    valid_days = [t.holding_days for t in closed_views if t.holding_days is not None]
    avg_holding_days = (
        (Decimal(sum(valid_days)) / Decimal(len(valid_days))).quantize(_DAYS_QUANT, rounding=ROUND_HALF_UP)
        if valid_days
        else None
    )
    valid_tdays = [t.holding_trading_days for t in closed_views if t.holding_trading_days is not None]
    avg_holding_trading_days = (
        (Decimal(sum(valid_tdays)) / Decimal(len(valid_tdays))).quantize(_DAYS_QUANT, rounding=ROUND_HALF_UP)
        if valid_tdays
        else None
    )

    max_win_streak, max_loss_streak, current_streak = _compute_streaks(closed_views)

    fee_drag_pct = _pct(total_fees, gross_profit) if gross_profit > _ZERO else None
    fee_turnover_bps = _bps(total_fees, total_turnover) if total_turnover > _ZERO else None
    min_comm_hits = sum(
        1 for p in postings if p.minimum_commission > _ZERO and p.amount * p.commission_rate < p.minimum_commission
    )
    min_commission_ratio_pct = _pct(Decimal(min_comm_hits), Decimal(len(postings))) if postings else None

    total_cash = sum((u.cash for u in snapshot.units), _ZERO)
    reserved_cash = sum((u.reserved_cash for u in snapshot.units), _ZERO)
    occupied_quota = sum(u.occupied_holding_quota for u in snapshot.units)
    max_quota = sum(u.config.max_holdings for u in snapshot.units)
    quota_util_pct = _pct(Decimal(occupied_quota), Decimal(max_quota)) if max_quota > 0 else None
    envs = {u.environment for u in snapshot.units}
    mixed_envs = len(envs) > 1

    total_equity = total_cash + open_valuation.market_value if open_valuation.market_value is not None else None
    position_ratio_pct = (
        _pct(open_valuation.market_value, total_equity)
        if open_valuation.market_value is not None and total_equity is not None and total_equity > _ZERO
        else None
    )

    total_pnl = realized_total + open_valuation.unrealized if open_valuation.unrealized is not None else None
    cumulative_return_pct = (
        _pct(total_pnl, snapshot.capital_base)
        if total_pnl is not None and snapshot.capital_base is not None and snapshot.capital_base > _ZERO
        else None
    )
    today_pnl = (
        snapshot.today_realized_pnl + open_valuation.today_holding_pnl
        if open_valuation.today_holding_pnl is not None
        else None
    )

    return OverviewPerformanceSummary(
        realized_pnl=realized_total,
        unrealized_pnl=open_valuation.unrealized,
        unrealized_pnl_pct=open_valuation.unrealized_pct,
        total_pnl=total_pnl,
        today_realized_pnl=snapshot.today_realized_pnl,
        today_holding_pnl=open_valuation.today_holding_pnl,
        today_pnl=today_pnl,
        today_pnl_reason=open_valuation.today_pnl_reason,
        total_cash=total_cash,
        reserved_cash=reserved_cash,
        total_equity=total_equity,
        position_ratio_pct=position_ratio_pct,
        occupied_holding_quota=occupied_quota,
        max_holding_quota=max_quota,
        quota_utilization_pct=quota_util_pct,
        top3_concentration_pct=open_valuation.top3_concentration_pct,
        mixed_environments=mixed_envs,
        cumulative_return_pct=cumulative_return_pct,
        total_fees=total_fees,
        total_turnover=total_turnover,
        buy_count=buy_count,
        sell_count=sell_count,
        trade_count=buy_count + sell_count,
        win_count=len(wins),
        loss_count=len(losses),
        flat_count=flat_count,
        win_rate_pct=win_rate_pct,
        avg_trade_pnl=avg_trade_pnl,
        avg_trade_return_pct=avg_trade_return_pct,
        profit_factor=profit_factor,
        payoff_ratio=payoff_ratio,
        avg_win=avg_win,
        avg_loss=avg_loss,
        avg_win_pct=avg_win_pct,
        avg_loss_pct=avg_loss_pct,
        expectancy_pct=expectancy_pct,
        best_trade_pnl=best_trade_pnl,
        worst_trade_pnl=worst_trade_pnl,
        max_drawdown=snapshot.max_drawdown,
        max_drawdown_pct=snapshot.max_drawdown_pct,
        max_drawdown_days=snapshot.max_drawdown_days,
        current_drawdown=snapshot.current_drawdown,
        max_win_streak=max_win_streak,
        max_loss_streak=max_loss_streak,
        current_streak=current_streak,
        avg_holding_days=avg_holding_days,
        avg_holding_trading_days=avg_holding_trading_days,
        fee_drag_pct=fee_drag_pct,
        fee_turnover_bps=fee_turnover_bps,
        min_commission_ratio_pct=min_commission_ratio_pct,
        open_holding_count=open_valuation.holding_count,
        open_cost=open_valuation.cost,
        open_market_value=open_valuation.market_value,
        valuation_reason=open_valuation.valuation_reason,
    )


def _attr_metrics(
    closed: list[OverviewClosedTrade],
) -> tuple[int, int, Decimal | None, Decimal | None, Decimal | None, Decimal]:
    sells = len(closed)
    wins = [t.realized_pnl for t in closed if t.realized_pnl > _ZERO]
    losses = [t.realized_pnl for t in closed if t.realized_pnl < _ZERO]
    realized = sum((t.realized_pnl for t in closed), _ZERO)
    win_rate = _pct(Decimal(len(wins)), Decimal(sells)) if sells > 0 else None
    gross_profit = sum(wins, _ZERO)
    gross_loss = abs(sum(losses, _ZERO))
    pf = _ratio(gross_profit, gross_loss) if gross_loss > _ZERO else None
    valid_rets = [t.return_pct for t in closed if t.return_pct is not None]
    avg_ret = (
        (sum(valid_rets, _ZERO) / Decimal(len(valid_rets))).quantize(_CENT, rounding=ROUND_HALF_UP)
        if valid_rets
        else None
    )
    return len(wins), len(losses), win_rate, pf, avg_ret, realized


def _build_attributions(
    snapshot: OverviewLedgerSnapshot,
    open_valuation: _OpenValuation,
    dimension: OverviewAttributionDimension,
) -> list[OverviewAttributionRow]:
    if dimension == "unit":
        unit_buys: defaultdict[str, int] = defaultdict(int)
        unit_fees: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        unit_turnover: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        unit_closed: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
        for p in snapshot.scoped_postings:
            unit_fees[p.unit_id] += p.fee
            unit_turnover[p.unit_id] += p.amount
            if p.side == "buy":
                unit_buys[p.unit_id] += 1
        for rec in snapshot.scoped_closed:
            unit_closed[rec.view.unit_id].append(rec.view)
        rows: list[OverviewAttributionRow] = []
        for u in snapshot.units:
            uid = u.unit_id
            u_closed = unit_closed.get(uid, [])
            wins, losses, wr, pf, avg_ret, realized = _attr_metrics(u_closed)
            reason = open_valuation.unit_unrealized_reason.get(uid)
            unreal = None if reason is not None else open_valuation.unit_unrealized.get(uid, _ZERO)
            total = realized + unreal if unreal is not None else None
            rows.append(
                OverviewAttributionRow(
                    dimension="unit",
                    key=uid,
                    label=u.config.name,
                    sublabel=f"名额 {u.occupied_holding_quota}/{u.config.max_holdings}",
                    unit_id=uid,
                    environment=u.environment,
                    buy_count=unit_buys.get(uid, 0),
                    sell_count=len(u_closed),
                    win_count=wins,
                    loss_count=losses,
                    win_rate_pct=wr,
                    profit_factor=pf,
                    avg_return_pct=avg_ret,
                    realized_pnl=realized,
                    unrealized_pnl=unreal,
                    total_pnl=total,
                    total_fees=unit_fees.get(uid, _ZERO),
                    turnover=unit_turnover.get(uid, _ZERO),
                    open_positions=open_valuation.unit_open_positions.get(uid, 0),
                    valuation_reason=reason,
                )
            )
        return rows

    if dimension == "workflow":
        wf_buys: defaultdict[str, int] = defaultdict(int)
        wf_fees: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        wf_turnover: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        wf_closed: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
        wf_roles: defaultdict[str, set[str]] = defaultdict(set)
        keys_seen: set[str] = set()
        for p in snapshot.scoped_postings:
            wk = snapshot.posting_workflow.get(p.fill_id) or "__external__"
            keys_seen.add(wk)
            wf_fees[wk] += p.fee
            wf_turnover[wk] += p.amount
            if p.side == "buy":
                wf_buys[wk] += 1
                wf_roles[wk].add("buy")
            else:
                wf_roles[wk].add("sell")
        for rec in snapshot.scoped_closed:
            t = rec.view
            bw = t.buy_workflow_id or "__external__"
            sw = t.sell_workflow_id or "__external__"
            keys_seen.add(bw)
            keys_seen.add(sw)
            wf_closed[bw].append(t)
            if sw != bw:
                wf_closed[sw].append(t)
        for wk in open_valuation.wf_open_positions:
            keys_seen.add(wk)
        rows = []
        for wk in keys_seen:
            w_closed = wf_closed.get(wk, [])
            wins, losses, wr, pf, avg_ret, realized = _attr_metrics(w_closed)
            reason = open_valuation.wf_unrealized_reason.get(wk)
            unreal = None if reason is not None else open_valuation.wf_unrealized.get(wk, _ZERO)
            total = realized + unreal if unreal is not None else None
            roles = wf_roles.get(wk, set())
            role_label = (
                "买+卖"
                if roles == {"buy", "sell"}
                else "买入策略"
                if "buy" in roles
                else "卖出策略"
                if "sell" in roles
                else "持仓归属"
            )
            label = "外部归属/未关联工作流" if wk == "__external__" else snapshot.workflow_names.get(wk, wk)
            rows.append(
                OverviewAttributionRow(
                    dimension="workflow",
                    key=wk,
                    label=label,
                    sublabel=role_label,
                    workflow_id=None if wk == "__external__" else wk,
                    buy_count=wf_buys.get(wk, 0),
                    sell_count=len(w_closed),
                    win_count=wins,
                    loss_count=losses,
                    win_rate_pct=wr,
                    profit_factor=pf,
                    avg_return_pct=avg_ret,
                    realized_pnl=realized,
                    unrealized_pnl=unreal,
                    total_pnl=total,
                    total_fees=wf_fees.get(wk, _ZERO),
                    turnover=wf_turnover.get(wk, _ZERO),
                    open_positions=open_valuation.wf_open_positions.get(wk, 0),
                    valuation_reason=reason,
                )
            )
        return rows

    if dimension == "node":
        node_buys: defaultdict[str, int] = defaultdict(int)
        node_fees: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        node_turnover: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        node_closed: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
        node_buy_realized: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        node_buy_closed_cnt: defaultdict[str, int] = defaultdict(int)
        node_buy_wins: defaultdict[str, int] = defaultdict(int)
        node_buy_losses: defaultdict[str, int] = defaultdict(int)
        node_meta: dict[str, tuple[str, str, str, Literal["buy", "sell"]]] = {}

        for p in snapshot.scoped_postings:
            wid = snapshot.posting_workflow.get(p.fill_id)
            nid = p.main_node_id
            if not wid or not nid:
                continue
            nkey = f"{wid}:{nid}:{p.side}"
            wname = snapshot.workflow_names.get(wid, wid)
            nname = snapshot.node_names.get((wid, nid), nid)
            node_meta[nkey] = (wid, wname, nname, p.side)
            node_fees[nkey] += p.fee
            node_turnover[nkey] += p.amount
            if p.side == "buy":
                node_buys[nkey] += 1

        for b in snapshot.scoped_buys:
            if not b.workflow_id or not b.main_node_id:
                continue
            nkey = f"{b.workflow_id}:{b.main_node_id}:buy"
            wname = b.workflow_name or b.workflow_id
            nname = b.main_node_name or b.main_node_id
            node_meta.setdefault(nkey, (b.workflow_id, wname, nname, "buy"))
            if b.sold_shares > 0:
                node_buy_closed_cnt[nkey] += 1
                node_buy_realized[nkey] += b.sold_realized_pnl
                if b.sold_realized_pnl > _ZERO:
                    node_buy_wins[nkey] += 1
                elif b.sold_realized_pnl < _ZERO:
                    node_buy_losses[nkey] += 1

        for rec in snapshot.scoped_closed:
            t = rec.view
            if t.sell_workflow_id and t.sell_node_id:
                nkey = f"{t.sell_workflow_id}:{t.sell_node_id}:sell"
                wname = t.sell_workflow_name or t.sell_workflow_id
                nname = t.sell_node_name or t.sell_node_id
                node_meta.setdefault(nkey, (t.sell_workflow_id, wname, nname, "sell"))
                node_closed[nkey].append(t)

        rows = []
        for nkey, (wid, wname, nname, side) in node_meta.items():
            nid = nkey.split(":")[1]
            if side == "sell":
                s_closed = node_closed.get(nkey, [])
                wins, losses, wr, pf, avg_ret, realized = _attr_metrics(s_closed)
                rows.append(
                    OverviewAttributionRow(
                        dimension="node",
                        key=nkey,
                        label=nname,
                        sublabel=f"{wname} · 卖出节点",
                        workflow_id=wid,
                        node_id=nid,
                        buy_count=0,
                        sell_count=len(s_closed),
                        win_count=wins,
                        loss_count=losses,
                        win_rate_pct=wr,
                        profit_factor=pf,
                        avg_return_pct=avg_ret,
                        realized_pnl=realized,
                        unrealized_pnl=_ZERO,
                        total_pnl=realized,
                        total_fees=node_fees.get(nkey, _ZERO),
                        turnover=node_turnover.get(nkey, _ZERO),
                        open_positions=0,
                        valuation_reason=None,
                    )
                )
            else:
                b_closed_cnt = node_buy_closed_cnt.get(nkey, 0)
                b_wins = node_buy_wins.get(nkey, 0)
                b_losses = node_buy_losses.get(nkey, 0)
                b_realized = node_buy_realized.get(nkey, _ZERO)
                reason = open_valuation.node_unrealized_reason.get(nkey)
                unreal = None if reason is not None else open_valuation.node_unrealized.get(nkey, _ZERO)
                total = b_realized + unreal if unreal is not None else None
                rows.append(
                    OverviewAttributionRow(
                        dimension="node",
                        key=nkey,
                        label=nname,
                        sublabel=f"{wname} · 买入节点",
                        workflow_id=wid,
                        node_id=nid,
                        buy_count=node_buys.get(nkey, 0),
                        sell_count=b_closed_cnt,
                        win_count=b_wins,
                        loss_count=b_losses,
                        win_rate_pct=_pct(Decimal(b_wins), Decimal(b_closed_cnt)) if b_closed_cnt > 0 else None,
                        profit_factor=None,
                        avg_return_pct=None,
                        realized_pnl=b_realized,
                        unrealized_pnl=unreal,
                        total_pnl=total,
                        total_fees=node_fees.get(nkey, _ZERO),
                        turnover=node_turnover.get(nkey, _ZERO),
                        open_positions=open_valuation.node_open_positions.get(nkey, 0),
                        valuation_reason=reason,
                    )
                )
        return rows

    if dimension == "board":
        board_buys: defaultdict[str, int] = defaultdict(int)
        board_fees: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        board_turnover: defaultdict[str, Decimal] = defaultdict(lambda: _ZERO)
        board_closed: defaultdict[str, list[OverviewClosedTrade]] = defaultdict(list)
        board_meta: dict[str, tuple[str, str]] = {}
        for p in snapshot.scoped_postings:
            bk, bl, bd = classify_board(p.security)
            board_meta[bk] = (bl, bd)
            board_fees[bk] += p.fee
            board_turnover[bk] += p.amount
            if p.side == "buy":
                board_buys[bk] += 1
        for rec in snapshot.scoped_closed:
            bk, bl, bd = classify_board(rec.view.security)
            board_meta[bk] = (bl, bd)
            board_closed[bk].append(rec.view)
        for lot in snapshot.active_lots:
            bk, bl, bd = classify_board(lot.position.security)
            board_meta[bk] = (bl, bd)
        rows = []
        for bk, (bl, bd) in board_meta.items():
            b_closed = board_closed.get(bk, [])
            wins, losses, wr, pf, avg_ret, realized = _attr_metrics(b_closed)
            reason = open_valuation.board_unrealized_reason.get(bk)
            unreal = None if reason is not None else open_valuation.board_unrealized.get(bk, _ZERO)
            total = realized + unreal if unreal is not None else None
            rows.append(
                OverviewAttributionRow(
                    dimension="board",
                    key=bk,
                    label=bl,
                    sublabel=bd,
                    buy_count=board_buys.get(bk, 0),
                    sell_count=len(b_closed),
                    win_count=wins,
                    loss_count=losses,
                    win_rate_pct=wr,
                    profit_factor=pf,
                    avg_return_pct=avg_ret,
                    realized_pnl=realized,
                    unrealized_pnl=unreal,
                    total_pnl=total,
                    total_fees=board_fees.get(bk, _ZERO),
                    turnover=board_turnover.get(bk, _ZERO),
                    open_positions=open_valuation.board_open_positions.get(bk, 0),
                    valuation_reason=reason,
                )
            )
        return rows

    sec_known_obj = dict(open_valuation.sec_known_obj)
    sec_buys: defaultdict[tuple[str, str], int] = defaultdict(int)
    sec_fees: defaultdict[tuple[str, str], Decimal] = defaultdict(lambda: _ZERO)
    sec_turnover: defaultdict[tuple[str, str], Decimal] = defaultdict(lambda: _ZERO)
    sec_closed: defaultdict[tuple[str, str], list[OverviewClosedTrade]] = defaultdict(list)
    sec_open_counts: defaultdict[tuple[str, str], int] = defaultdict(int)
    for pos in open_valuation.positions:
        sec_open_counts[(pos.security.market, pos.security.code)] += 1
    for p in snapshot.scoped_postings:
        sk = (p.security.market, p.security.code)
        if p.security.name or sk not in sec_known_obj:
            sec_known_obj[sk] = p.security
        sec_fees[sk] += p.fee
        sec_turnover[sk] += p.amount
        if p.side == "buy":
            sec_buys[sk] += 1
    for rec in snapshot.scoped_closed:
        t = rec.view
        sk = (t.security.market, t.security.code)
        if t.security.name or sk not in sec_known_obj:
            sec_known_obj[sk] = t.security
        sec_closed[sk].append(t)
    rows = []
    for sk, sec_obj in sec_known_obj.items():
        s_closed = sec_closed.get(sk, [])
        wins, losses, wr, pf, avg_ret, realized = _attr_metrics(s_closed)
        reason = open_valuation.sec_unrealized_reason.get(sk)
        unreal = None if reason is not None else open_valuation.sec_unrealized.get(sk, _ZERO)
        total = realized + unreal if unreal is not None else None
        _, board_label, _ = classify_board(sec_obj)
        rows.append(
            OverviewAttributionRow(
                dimension="security",
                key=f"{sec_obj.market}:{sec_obj.code}",
                label=sec_obj.name or f"{sec_obj.market}{sec_obj.code}",
                sublabel=board_label,
                security=sec_obj,
                buy_count=sec_buys.get(sk, 0),
                sell_count=len(s_closed),
                win_count=wins,
                loss_count=losses,
                win_rate_pct=wr,
                profit_factor=pf,
                avg_return_pct=avg_ret,
                realized_pnl=realized,
                unrealized_pnl=unreal,
                total_pnl=total,
                total_fees=sec_fees.get(sk, _ZERO),
                turnover=sec_turnover.get(sk, _ZERO),
                open_positions=sec_open_counts.get(sk, 0),
                valuation_reason=reason,
            )
        )
    return rows


def build_overview_core(
    snapshot: OverviewLedgerSnapshot,
    quotes: Mapping[Security, Quote],
    market_error: str | None,
    held_days_fn: HeldDaysFn | None,
) -> tuple[OverviewPerformanceSummary, OverviewDetailTotals]:
    """
    结合实时报价计算总览核心绩效汇总与各分页明细视图的精确总数。
    """
    open_val = _value_open_positions(snapshot, quotes, market_error, held_days_fn)
    summary = _build_summary(snapshot, open_val)

    wf_keys: set[str] = set(open_val.wf_open_positions.keys())
    node_keys: set[str] = set(open_val.node_open_positions.keys())
    sec_keys: set[tuple[str, str]] = set(open_val.sec_known_obj.keys())
    board_keys: set[str] = set(open_val.board_open_positions.keys())

    for p in snapshot.scoped_postings:
        wk = snapshot.posting_workflow.get(p.fill_id) or "__external__"
        wf_keys.add(wk)
        if wk != "__external__" and p.main_node_id:
            node_keys.add(f"{wk}:{p.main_node_id}:{p.side}")
        sec_keys.add((p.security.market, p.security.code))
        board_keys.add(classify_board(p.security)[0])
    for rec in snapshot.scoped_closed:
        t = rec.view
        wf_keys.add(t.buy_workflow_id or "__external__")
        wf_keys.add(t.sell_workflow_id or "__external__")
        if t.sell_workflow_id and t.sell_node_id:
            node_keys.add(f"{t.sell_workflow_id}:{t.sell_node_id}:sell")
        sec_keys.add((t.security.market, t.security.code))
        board_keys.add(rec.board_key)

    totals = OverviewDetailTotals(
        open_positions=len(open_val.positions),
        buy_records=len(snapshot.scoped_buys),
        closed_trades=len(snapshot.scoped_closed),
        units=len(snapshot.units),
        workflows=len(wf_keys),
        nodes=len(node_keys),
        securities=len(sec_keys),
        boards=len(board_keys),
    )
    return summary, totals


def query_overview_positions(
    snapshot: OverviewLedgerSnapshot,
    quotes: Mapping[Security, Quote],
    market_error: str | None,
    held_days_fn: HeldDaysFn | None,
    *,
    sort: PositionSortKey = "market_value",
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[tuple[OverviewOpenPosition, ...], int]:
    """
    返回服务端筛选、排序并分页后的当前合并活跃持仓列表及完整总数。
    """
    open_val = _value_open_positions(snapshot, quotes, market_error, held_days_fn)
    items = list(open_val.positions)
    kw = (search or "").strip().lower()
    if kw:
        items = [
            p
            for p in items
            if kw
            in f"{p.security.market}{p.security.code} {p.security.name or ''} {p.unit_name} {p.board} {p.workflow_name or ''}".lower()
        ]
    if sort == "market_value":
        items.sort(
            key=lambda p: (
                p.market_value is None,
                -(p.market_value if p.market_value is not None else p.cost),
                p.unit_name,
                p.security.code,
            )
        )
    elif sort == "unrealized_pnl":
        items.sort(
            key=lambda p: (
                p.unrealized_pnl is None,
                -(p.unrealized_pnl if p.unrealized_pnl is not None else _ZERO),
                p.security.code,
            )
        )
    elif sort == "unrealized_pct":
        items.sort(
            key=lambda p: (
                p.unrealized_pnl_pct is None,
                -(p.unrealized_pnl_pct if p.unrealized_pnl_pct is not None else _ZERO),
                p.security.code,
            )
        )
    elif sort == "today_pnl":
        items.sort(
            key=lambda p: (p.today_pnl is None, -(p.today_pnl if p.today_pnl is not None else _ZERO), p.security.code)
        )
    else:
        items.sort(key=lambda p: (-p.holding_days, p.security.code))
    total = len(items)
    return tuple(items[offset : offset + limit]), total


def _materialize_buy_view(
    buy: _BuyLotReplay,
    quotes: Mapping[Security, Quote],
    market_error: str | None,
    held_days_fn: HeldDaysFn | None,
    today: date,
) -> OverviewBuyPerformance:
    avg_buy_price = (buy.bought_cost / Decimal(buy.bought_shares)).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
    if buy.remaining_shares == 0:
        status: Literal["open", "partial", "closed"] = "closed"
        last_price: Decimal | None = None
        unrealized: Decimal | None = _ZERO
        total_pnl: Decimal | None = buy.sold_realized_pnl
        reason: str | None = None
        end_day = buy.last_sold_date or buy.bought_date
    else:
        status = "partial" if buy.sold_shares > 0 else "open"
        end_day = today
        quote = quotes.get(buy.security)
        if quote is None or quote.last is None:
            last_price = None
            unrealized = None
            total_pnl = None
            reason = market_error or "缺少有效现价"
        else:
            last_price = quote.last
            rem_cost = buy.remaining_amount + buy.remaining_fee
            unrealized = quote.last * buy.remaining_shares - rem_cost
            total_pnl = buy.sold_realized_pnl + unrealized
            reason = None
    return OverviewBuyPerformance(
        fill_id=buy.fill_id,
        order_id=buy.order_id,
        plan_id=buy.plan_id,
        unit_id=buy.unit_id,
        unit_name=buy.unit_name,
        environment=buy.environment,
        security=buy.security,
        board=buy.board_label,
        workflow_id=buy.workflow_id,
        workflow_name=buy.workflow_name,
        main_node_id=buy.main_node_id,
        main_node_name=buy.main_node_name,
        bought_date=buy.bought_date,
        bought_shares=buy.bought_shares,
        avg_buy_price=avg_buy_price,
        bought_cost=buy.bought_cost,
        status=status,
        sold_shares=buy.sold_shares,
        remaining_shares=buy.remaining_shares,
        last_price=last_price,
        holding_days=max(0, (end_day - buy.bought_date).days),
        holding_trading_days=_safe_held_days(held_days_fn, buy.bought_date, end_day),
        realized_pnl=buy.sold_realized_pnl,
        unrealized_pnl=unrealized,
        total_pnl=total_pnl,
        return_pct=_pct(total_pnl, buy.bought_cost) if total_pnl is not None else None,
        valuation_reason=reason,
    )


def query_overview_buys(
    snapshot: OverviewLedgerSnapshot,
    quotes: Mapping[Security, Quote],
    market_error: str | None,
    held_days_fn: HeldDaysFn | None,
    *,
    status: BuyStatusFilter = "all",
    sort: BuySortKey = "date",
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[tuple[OverviewBuyPerformance, ...], int]:
    """
    返回服务端状态筛选、搜索、排序并分页后的历史买入归因收益及完整总数；按日期排序时仅实例化当前页记录。
    """
    kw = (search or "").strip().lower()
    filtered: list[_BuyLotReplay] = []
    for buy in reversed(snapshot.scoped_buys):
        if status == "closed" and buy.remaining_shares != 0:
            continue
        if status == "open" and buy.remaining_shares == 0:
            continue
        if kw:
            hay = f"{buy.security.market}{buy.security.code} {buy.security.name or ''} {buy.unit_name} {buy.board_label} {buy.workflow_name or ''} {buy.order_id}".lower()
            if kw not in hay:
                continue
        filtered.append(buy)

    total = len(filtered)
    if sort == "date":
        page_slice = filtered[offset : offset + limit]
        return (
            tuple(_materialize_buy_view(b, quotes, market_error, held_days_fn, snapshot.today) for b in page_slice),
            total,
        )

    def _buy_metric(buy: _BuyLotReplay) -> Decimal | None:
        if buy.remaining_shares == 0:
            tp: Decimal | None = buy.sold_realized_pnl
        else:
            q = quotes.get(buy.security)
            if q is None or q.last is None:
                tp = None
            else:
                tp = buy.sold_realized_pnl + (
                    q.last * buy.remaining_shares - (buy.remaining_amount + buy.remaining_fee)
                )
        if tp is None:
            return None
        return tp if sort == "pnl" else _pct(tp, buy.bought_cost)

    scored = [(b, _buy_metric(b)) for b in filtered]
    scored.sort(key=lambda pair: (pair[1] is None, -(pair[1] if pair[1] is not None else _ZERO)))
    page_slice = [b for b, _ in scored[offset : offset + limit]]
    return (
        tuple(_materialize_buy_view(b, quotes, market_error, held_days_fn, snapshot.today) for b in page_slice),
        total,
    )


def query_overview_closed_trades(
    snapshot: OverviewLedgerSnapshot,
    *,
    sort: ClosedSortKey = "date",
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[tuple[OverviewClosedTrade, ...], int]:
    """
    返回服务端搜索、排序并分页后的每笔平仓收益明细及完整总数。
    """
    kw = (search or "").strip().lower()
    items = [rec.view for rec in reversed(snapshot.scoped_closed)]
    if kw:
        items = [
            t
            for t in items
            if kw
            in f"{t.security.market}{t.security.code} {t.security.name or ''} {t.unit_name} {t.board} {t.buy_workflow_name or ''} {t.sell_workflow_name or ''} {t.sell_node_name or ''} {t.order_id}".lower()
        ]
    if sort == "best":
        items.sort(key=lambda t: -t.realized_pnl)
    elif sort == "worst":
        items.sort(key=lambda t: t.realized_pnl)
    elif sort == "return_pct":
        items.sort(key=lambda t: (t.return_pct is None, -(t.return_pct if t.return_pct is not None else _ZERO)))
    total = len(items)
    return tuple(items[offset : offset + limit]), total


def query_overview_attributions(
    snapshot: OverviewLedgerSnapshot,
    quotes: Mapping[Security, Quote],
    market_error: str | None,
    held_days_fn: HeldDaysFn | None,
    *,
    dimension: OverviewAttributionDimension = "unit",
    sort: AttributionSortKey = "total_pnl",
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[tuple[OverviewAttributionRow, ...], int]:
    """
    返回服务端按维度聚合、搜索、排序并分页后的多维归因列表及完整总数。
    """
    open_val = _value_open_positions(snapshot, quotes, market_error, held_days_fn)
    rows = _build_attributions(snapshot, open_val, dimension)
    kw = (search or "").strip().lower()
    if kw:
        rows = [
            r
            for r in rows
            if kw in f"{r.label} {r.sublabel or ''} {r.security.market + r.security.code if r.security else ''}".lower()
        ]
    if sort == "realized_pnl":
        rows.sort(key=lambda r: (-r.realized_pnl, r.label))
    elif sort == "win_rate":
        rows.sort(
            key=lambda r: (
                r.win_rate_pct is None,
                -(r.win_rate_pct if r.win_rate_pct is not None else _ZERO),
                -r.sell_count,
                r.label,
            )
        )
    elif sort == "trade_count":
        rows.sort(key=lambda r: (-(r.buy_count + r.sell_count), r.label))
    else:
        rows.sort(
            key=lambda r: (
                r.total_pnl is None,
                -(r.total_pnl if r.total_pnl is not None else r.realized_pnl),
                r.label,
            )
        )
    total = len(rows)
    return tuple(rows[offset : offset + limit]), total


_RATIO_QUANT = Decimal("0.000001")


def _unit_closed_records(unit: Unit, postings: Sequence[LedgerPosting]) -> list[_ClosedTradeRecord]:
    closed: list[_ClosedTradeRecord] = []
    for p in postings:
        if p.side != "sell":
            continue
        net_proceeds = p.amount - p.fee
        realized = net_proceeds - p.cost_removed
        board_key, board_label, _ = classify_board(p.security)
        closed.append(
            _ClosedTradeRecord(
                view=OverviewClosedTrade(
                    fill_id=p.fill_id,
                    order_id=p.order_id,
                    plan_id=p.plan_id,
                    unit_id=p.unit_id,
                    unit_name=unit.config.name,
                    environment=p.environment,
                    security=p.security,
                    board=board_label,
                    trading_date=p.trading_date,
                    buy_date=None,
                    holding_days=None,
                    holding_trading_days=None,
                    buy_workflow_id=None,
                    buy_workflow_name=None,
                    sell_workflow_id=None,
                    sell_workflow_name=None,
                    sell_node_id=None,
                    sell_node_name=None,
                    shares=p.shares,
                    cost=p.cost_removed,
                    proceeds=net_proceeds,
                    fee=p.fee,
                    realized_pnl=realized,
                    return_pct=_pct(realized, p.cost_removed),
                ),
                board_key=board_key,
                buy_filled_at=None,
                confirmation=p.confirmation,
                buy_confirmation=None,
            )
        )
    return closed


def compute_unit_pnl_and_drawdown(
    *,
    unit: Unit,
    postings: Sequence[LedgerPosting],
    active_lots: Sequence[Lot],
    cycle_baseline: ActiveCycleBaseline | None,
    today_adjustment: Decimal,
    prices: Mapping[Security, Decimal],
    previous_closes: Mapping[Security, Decimal],
    today: date,
    need_today_pnl: bool = True,
    need_drawdown: bool = True,
    fallback_reason: str | None = None,
) -> tuple[Decimal | None, Decimal | None, str | None]:
    """
    复用账本 FIFO 记账与净值曲线口径计算单个交易单元的当日盈亏比例与当前回撤比例（0..1 小数）。
    虚拟单元限定在当前活动模拟周期并排除资金调整；持仓缺估值或分母非正时返回 None 及原因，绝不补零。
    """
    current_shares: defaultdict[Security, int] = defaultdict(int)
    current_cost = _ZERO
    for lot in active_lots:
        if lot.remaining_shares <= 0:
            continue
        current_shares[lot.position.security] += lot.remaining_shares
        current_cost += lot.remaining_amount + lot.remaining_fee

    missing_last = [
        sec
        for sec, qty in current_shares.items()
        if qty > 0 and ((px := prices.get(sec)) is None or not px.is_finite() or px <= _ZERO)
    ]
    if missing_last:
        reason = fallback_reason or "缺少持仓估值：" + "、".join(f"{s.market}{s.code}" for s in missing_last)
        return None, None, reason

    current_mv = sum((Decimal(qty) * prices[sec] for sec, qty in current_shares.items() if qty > 0), _ZERO)
    current_equity = unit.cash + current_mv
    first_reason: str | None = None

    today_pnl_pct: Decimal | None = None
    if need_today_pnl:
        today_buy_outflow = _ZERO
        today_sell_inflow = _ZERO
        today_buy_shares: defaultdict[Security, int] = defaultdict(int)
        today_sell_shares: defaultdict[Security, int] = defaultdict(int)
        for p in postings:
            if p.trading_date != today:
                continue
            if p.side == "buy":
                today_buy_outflow += p.amount + p.fee
                today_buy_shares[p.security] += p.shares
            else:
                today_sell_inflow += p.amount - p.fee
                today_sell_shares[p.security] += p.shares
        opening_cash = unit.cash + today_buy_outflow - today_sell_inflow - today_adjustment
        opening_shares: dict[Security, int] = {}
        all_secs = set(current_shares) | set(today_buy_shares) | set(today_sell_shares)
        for sec in all_secs:
            qty = current_shares[sec] - today_buy_shares[sec] + today_sell_shares[sec]
            if qty > 0:
                opening_shares[sec] = qty
        missing_prev = [
            sec
            for sec in opening_shares
            if (pc := previous_closes.get(sec)) is None or not pc.is_finite() or pc <= _ZERO
        ]
        if missing_prev:
            first_reason = fallback_reason or "缺少昨仓昨收价：" + "、".join(
                f"{s.market}{s.code}" for s in missing_prev
            )
        else:
            opening_mv = sum((Decimal(qty) * previous_closes[sec] for sec, qty in opening_shares.items()), _ZERO)
            opening_total_assets = opening_cash + opening_mv
            if opening_total_assets <= _ZERO:
                first_reason = "期初单元总资产非正，无法计算单元当日盈亏比例"
            else:
                today_pnl = current_equity - opening_total_assets - today_adjustment
                today_pnl_pct = (today_pnl / opening_total_assets).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    current_drawdown_pct: Decimal | None = None
    if need_drawdown:
        closed_records = _unit_closed_records(unit, postings)
        curve, *_ = _daily_curve(list(postings), closed_records, None)
        peak_realized = _ZERO
        current_realized = _ZERO
        for point in curve:
            current_realized = point.cumulative_pnl
            peak_realized = max(peak_realized, current_realized)
        current_unrealized = current_mv - current_cost
        current_total_pnl = current_realized + current_unrealized
        if unit.environment == "simulated":
            capital_base = (
                cycle_baseline.initial_cash + cycle_baseline.net_adjustment if cycle_baseline is not None else None
            )
        else:
            capital_base = current_equity - current_total_pnl
        if capital_base is None or capital_base <= _ZERO:
            if first_reason is None:
                first_reason = "单元净值基准非正，无法计算单元当前回撤"
        else:
            peak_pnl = max(peak_realized, current_total_pnl)
            peak_equity = capital_base + peak_pnl
            if peak_equity <= _ZERO:
                if first_reason is None:
                    first_reason = "单元历史净值高点非正，无法计算单元当前回撤"
            else:
                drawdown = max(_ZERO, peak_pnl - current_total_pnl)
                current_drawdown_pct = (drawdown / peak_equity).quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)

    return today_pnl_pct, current_drawdown_pct, first_reason
