from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from tradedag_sdk.data import (
    Bar,
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDailyMoneyFlow,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    HistoricalOpeningAuction,
    HistoricalPriceLimits,
    History,
    InputSpec,
    LimitEvent,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MarketCapability, StopSignal
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceReadMode, SourcesCapability, SourceStrategy

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.holding import holding_peak
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
    Output,
    PositionContext,
)
from tradedag.formula.service import FormulaService
from tradedag.formula.validation import enrich_definition
from tradedag.kernel.calendar import XshgCalendar
from tradedag.kernel.types import BEIJING, PositionKey, Problem, Rejected, Security
from tradedag.market._sql import MarketHistoryCacheStore
from tradedag.market.cache import LruCache
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.models import MarketData
from tradedag.market.point_in_time import (
    ApproximationUsageTracker,
    HistoricalApproximations,
    PointInTimeMarketData,
    PointInTimeSources,
)
from tradedag.market.service import MarketService
from tradedag.sources import MemorySourceResponseStore, MultiSourceService, SourcePluginEntry, SourcesRouter
from tradedag.trading.models import Position, Unit, UnitConfig
from tradedag.trading.rules import allows_same_day_sale, price_at
from tradedag.workflow.graph import dump
from tradedag.workflow.models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    CompareCondition,
    Comparison,
    ComputedField,
    ComputeNode,
    ConditionGroup,
    Member,
    MemberHolding,
    Pricing,
    RouteNode,
    RouteRule,
    SortNode,
    SortTerm,
    TradeRule,
)
from tradedag.workflow.nodes.common import Evidence, RoundCache
from tradedag.workflow.nodes.compute import calculate_compute_detailed
from tradedag.workflow.nodes.route import calculate_route
from tradedag.workflow.nodes.transform import calculate_sort

STOCK_SH = Security("SH", "600519", "贵州茅台")
STOCK_STAR = Security("SH", "688981", "中芯国际")
STOCK_CHINEXT = Security("SZ", "300750", "宁德时代")
STOCK_ST = Security("SH", "600001", "*ST测试")
ETF_SH = Security("SH", "510300", "沪深300ETF")
ETF_STAR = Security("SH", "588000", "科创50ETF")
INDEX_HS300 = Security("SH", "000300", "沪深300")
D1 = date(2024, 6, 3)
D2 = date(2024, 6, 4)
D3 = date(2024, 6, 5)
D4 = date(2024, 6, 6)
D0 = date(2024, 5, 31)


class _MutableClock:
    def __init__(self, current: datetime) -> None:
        self._now = current

    def set(self, current: datetime) -> None:
        self._now = current

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()


def _minute_bars_for_day(
    day: date,
    prices: list[Decimal] | None = None,
    *,
    kind: HistoricalMinuteKind = "ohlc",
    vol_per_min: Decimal = Decimal(1000),
) -> tuple[HistoricalMinuteBar, ...]:
    bars: list[HistoricalMinuteBar] = []
    idx = 0
    for session_start in (time(9, 30), time(13, 0)):
        base = datetime.combine(day, session_start, BEIJING)
        for offset in range(120):
            start = base + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            px = prices[idx] if prices is not None else Decimal("10.00") + Decimal(idx) * Decimal("0.01")
            if kind == "tick_series":
                bars.append(
                    HistoricalMinuteBar(
                        start=start,
                        end=end,
                        open=px,
                        high=px,
                        low=px,
                        close=px,
                        volume_shares=vol_per_min,
                        amount=(px * vol_per_min).quantize(Decimal("0.01")),
                    )
                )
            else:
                bars.append(
                    HistoricalMinuteBar(
                        start=start,
                        end=end,
                        open=px,
                        high=px + Decimal("0.05"),
                        low=px - Decimal("0.05"),
                        close=px + Decimal("0.02"),
                        volume_shares=vol_per_min,
                        amount=(px * vol_per_min).quantize(Decimal("0.01")),
                    )
                )
            idx += 1
    return tuple(bars)


class _MemoryMarketCapability(MarketCapability):
    def __init__(self, clock: _MutableClock, *, source: str = "mem_market") -> None:
        self.clock = clock
        self.source = source
        self.intraday: dict[tuple[Security, date], HistoricalIntraday] = {}
        self.daily: dict[Security, list[HistoricalDailyBar]] = {}
        self.actions: dict[Security, tuple[CorporateAction, ...]] = {}
        self.opening_auctions_data: dict[tuple[Security, date], HistoricalOpeningAuction] = {}
        self.money_flows: dict[Security, list[HistoricalDailyMoneyFlow]] = {}
        self.static_facts: dict[Security, SecurityFacts] = {}
        self.live_quotes: dict[Security, Quote] = {}
        self.boards: dict[date, frozenset[Security] | None] = {}
        self.limits: dict[date, tuple[bool, tuple[LimitEvent, ...]]] = {}

    def _ident(self, sec: Security) -> Security:
        return Security(sec.market, sec.code)

    def _stamp(self, day: date | None = None) -> Stamp:
        now = self.clock.now()
        d = day or now.astimezone(BEIJING).date()
        return Stamp(f"st-{self.source}-{d.isoformat()}", now, now, d, self.source)

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            found = self.live_quotes.get(self._ident(sec))
            out[sec] = found if found is not None else Problem("missing_input", "无实时报价", subject=sec)
        return out

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        del deadline, fields, stop
        out: dict[Security, SecurityFacts | Problem] = {}
        for sec in securities:
            found = self.static_facts.get(self._ident(sec))
            out[sec] = found if found is not None else Problem("missing_input", "无静态事实", subject=sec)
        return out

    def histories(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        raise AssertionError("PointInTimeMarketData 不应调用实时 MarketCapability.histories")

    def dragon_board(
        self,
        day: date,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> DragonBoard:
        return DragonBoard(self._stamp(day), day, self.boards.get(day))

    def limit_events(
        self,
        days: tuple[date, ...],
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> LimitEvents:
        complete: set[date] = set()
        events: list[LimitEvent] = []
        for day in days:
            entry = self.limits.get(day)
            if entry is None:
                continue
            is_complete, day_events = entry
            if is_complete:
                complete.add(day)
            events.extend(day_events)
        return LimitEvents(self._stamp(), frozenset(complete), tuple(events), days)

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        del deadline, stop
        out: dict[Security, HistoricalIntraday | Problem] = {}
        for security in securities:
            found = self.intraday.get((self._ident(security), trading_date))
            out[security] = found if found is not None else Problem("missing_input", "无历史分时数据", subject=security)
        return out

    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        del deadline, stop
        out: dict[Security, HistoricalDailyBars | Problem] = {}
        for security in securities:
            rows = [
                bar
                for bar in sorted(self.daily.get(self._ident(security), ()), key=lambda b: b.trading_date)
                if start_date <= bar.trading_date <= end_date
            ]
            out[security] = HistoricalDailyBars(security, start_date, end_date, self._stamp(end_date), tuple(rows))
        return out

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        del deadline, stop
        stamp = self._stamp()
        return {
            security: CapitalChanges(
                security,
                stamp,
                tuple(sorted(self.actions.get(self._ident(security), ()), key=lambda a: a.ex_date)),
            )
            for security in securities
        }

    def opening_auctions(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalOpeningAuction | Problem]:
        del deadline, stop
        out: dict[Security, HistoricalOpeningAuction | Problem] = {}
        for sec in securities:
            found = self.opening_auctions_data.get((self._ident(sec), trading_date))
            if found is not None:
                out[self._ident(sec)] = found
        return out

    def daily_money_flows(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
        del deadline, stop
        out: dict[Security, HistoricalDailyMoneyFlows | Problem] = {}
        for sec in securities:
            ident = self._ident(sec)
            rows = tuple(
                flow
                for flow in sorted(self.money_flows.get(ident, ()), key=lambda f: f.trading_date)
                if start_date <= flow.trading_date <= end_date
            )
            out[ident] = HistoricalDailyMoneyFlows(ident, start_date, end_date, self._stamp(end_date), rows)
        return out


def _make_pit_market(
    tmp_path: Path,
    cap: _MemoryMarketCapability,
    *,
    as_of: datetime,
    approximations: HistoricalApproximations | None = None,
    usage: ApproximationUsageTracker | None = None,
) -> tuple[PointInTimeMarketData, MarketHistoryCacheStore, MarketService]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = MarketHistoryCacheStore(tmp_path)
    svc = MarketService(cap.clock, cap, source=cap.source)
    cache = HistoricalMarketCache(svc, store, cap.clock)
    pit = PointInTimeMarketData(
        cache,
        as_of=as_of,
        approximations=approximations or HistoricalApproximations(),
        usage=usage,
    )
    return pit, store, svc


def _daily_bar(
    day: date,
    *,
    high: Decimal,
    close: Decimal | None = None,
    complete: bool = True,
) -> Bar:
    px = close if close is not None else high
    return Bar(
        start=datetime.combine(day, time(9, 30), BEIJING),
        end=datetime.combine(day, time(15, 0), BEIJING),
        complete=complete,
        open=px,
        high=high,
        low=px,
        close=px,
        volume_shares=Decimal(10000),
        amount=px * Decimal(10000),
    )


def _make_position_context(earliest_buy: date, *, held_days: int) -> PositionContext:
    return PositionContext(
        position=PositionKey("u1", STOCK_SH),
        cost_price=Decimal("10.00"),
        earliest_buy_date=earliest_buy,
        held_days=held_days,
        return_pct=None,
    )


def test_holding_peak_requests_forward_adjusted_bars_and_tolerates_suspended_days(
    local_sessions: tuple[date, ...],
) -> None:
    cal = XshgCalendar()
    now = datetime.combine(D3, time(10, 30), BEIJING)
    deadline = now + timedelta(minutes=5)
    requested_specs: list[InputSpec] = []

    market = MagicMock(spec=MarketData)
    market.held_days.side_effect = cal.held_days
    market.previous_trading_days.side_effect = cal.previous_trading_days

    def load_history(sec: Security, spec: InputSpec, at: datetime, dl: datetime) -> History:
        requested_specs.append(spec)
        stamp = Stamp("h1", at, None, at.astimezone(BEIJING).date(), "pit")
        return History(
            sec,
            spec,
            stamp,
            (
                _daily_bar(D0, high=Decimal("99.00")),
                _daily_bar(D1, high=Decimal("12.50")),
                _daily_bar(D3, high=Decimal("11.80"), complete=False),
            ),
        )

    market.history.side_effect = load_history
    pos = _make_position_context(D1, held_days=2)

    updated, _ = holding_peak(market, pos, now, deadline)
    assert requested_specs == [InputSpec("day", "forward", True, 3)]
    assert updated.holding_high == Decimal("12.50")


def test_holding_peak_accepts_fewer_bars_when_suspended_without_prior_bars(
    local_sessions: tuple[date, ...],
) -> None:
    cal = XshgCalendar()
    now = datetime.combine(D3, time(10, 30), BEIJING)
    deadline = now + timedelta(minutes=5)

    market = MagicMock(spec=MarketData)
    market.held_days.side_effect = cal.held_days
    market.previous_trading_days.side_effect = cal.previous_trading_days
    market.history.side_effect = lambda sec, spec, at, dl: History(
        sec,
        spec,
        Stamp("h2", at, None, at.astimezone(BEIJING).date(), "pit"),
        (
            _daily_bar(D1, high=Decimal("10.80")),
            _daily_bar(D3, high=Decimal("11.40"), complete=False),
        ),
    )

    updated, _ = holding_peak(market, _make_position_context(D1, held_days=2), now, deadline)
    assert updated.holding_high == Decimal("11.40")


def test_holding_peak_rejects_corrupt_or_out_of_range_bars(local_sessions: tuple[date, ...]) -> None:
    cal = XshgCalendar()
    now = datetime.combine(D3, time(10, 30), BEIJING)
    deadline = now + timedelta(minutes=5)

    market = MagicMock(spec=MarketData)
    market.held_days.side_effect = cal.held_days
    market.previous_trading_days.side_effect = cal.previous_trading_days

    market.history.side_effect = lambda sec, spec, at, dl: History(
        sec,
        spec,
        Stamp("h3", at, None, at.astimezone(BEIJING).date(), "pit"),
        (
            _daily_bar(D1, high=Decimal("10.00")),
            _daily_bar(D4, high=Decimal("12.00")),
        ),
    )
    with pytest.raises(Rejected) as future_err:
        holding_peak(market, _make_position_context(D1, held_days=2), now, deadline)
    assert future_err.value.problem.code == "missing_input"

    market.history.side_effect = lambda sec, spec, at, dl: History(
        sec,
        spec,
        Stamp("h4", at, None, at.astimezone(BEIJING).date(), "pit"),
        (
            _daily_bar(D1, high=Decimal(0)),
            _daily_bar(D3, high=Decimal("11.00"), complete=False),
        ),
    )
    with pytest.raises(Rejected) as corrupt_err:
        holding_peak(market, _make_position_context(D1, held_days=2), now, deadline)
    assert corrupt_err.value.problem.code == "missing_input"

    market.history.side_effect = lambda sec, spec, at, dl: History(
        sec,
        spec,
        Stamp("h5", at, None, at.astimezone(BEIJING).date(), "pit"),
        (_daily_bar(D0, high=Decimal("15.00")),),
    )
    with pytest.raises(Rejected) as pre_buy_err:
        holding_peak(market, _make_position_context(D1, held_days=2), now, deadline)
    assert pre_buy_err.value.problem.code == "missing_input"


def test_cross_sectional_quote_pre_auction_auction_intraday_and_no_lookahead(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident = Security("SH", "600519")

    prices = [Decimal("10.50") + Decimal(i) * Decimal("0.01") for i in range(240)]
    prices[59] = Decimal("11.18")
    prices[60] = Decimal("13.98")
    prices[239] = Decimal("14.98")
    bars = _minute_bars_for_day(D3, prices, kind="ohlc", vol_per_min=Decimal(1000))

    cap.intraday[(ident, D3)] = HistoricalIntraday(
        security=STOCK_SH,
        trading_date=D3,
        stamp=cap._stamp(D3),
        series_kind="ohlc",
        previous_close=None,
        open_price=Decimal("10.40"),
        bars=bars,
    )
    cap.daily[ident] = [
        HistoricalDailyBar(
            D2, Decimal("19.80"), Decimal("20.50"), Decimal("19.50"), Decimal("20.00"), Decimal(50000), Decimal(1000000)
        )
    ]
    cap.actions[ident] = (CorporateAction(ex_date=D3, bonus_shares_per_10=Decimal(10)),)
    cap.static_facts[ident] = SecurityFacts(
        STOCK_SH, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2001, 8, 27)
    )
    cap.opening_auctions_data[(ident, D3)] = HistoricalOpeningAuction(
        security=STOCK_SH,
        trading_date=D3,
        stamp=cap._stamp(D3),
        price=Decimal("10.40"),
        matched_shares=5000,
        unmatched_shares=500,
    )
    cap.money_flows[ident] = [HistoricalDailyMoneyFlow(D3, Decimal(880000))]

    pit, store, svc = _make_pit_market(
        tmp_path,
        cap,
        as_of=datetime.combine(D3, time(9, 20), BEIJING),
        approximations=HistoricalApproximations(static_facts=True),
    )
    try:
        dl = datetime.combine(D3, time(9, 21), BEIJING)
        q_pre = pit.quote(STOCK_SH, dl)
        f_pre = pit.facts(STOCK_SH, dl)
        assert q_pre.previous_close == Decimal("10.00")
        assert f_pre.upper_limit == Decimal("11.00")
        assert f_pre.lower_limit == Decimal("9.00")
        assert (
            q_pre.open is None
            and q_pre.high is None
            and q_pre.low is None
            and q_pre.last is None
            and q_pre.change_rate is None
            and q_pre.volume_shares is None
            and q_pre.amount is None
            and q_pre.auction_amount is None
            and q_pre.auction_unmatched_amount is None
            and q_pre.bids == ()
            and q_pre.asks == ()
            and q_pre.book_stamp is None
            and q_pre.iopv is None
            and q_pre.main_net_inflow is None
            and q_pre.flow_stamp is None
        )

        t_auc = datetime.combine(D3, time(9, 26), BEIJING)
        pit.set_as_of(t_auc)
        q_auc = pit.quote(STOCK_SH, t_auc + timedelta(minutes=1))
        assert q_auc.open == Decimal("10.40")
        assert q_auc.last == Decimal("10.40")
        assert q_auc.high == Decimal("10.40")
        assert q_auc.low == Decimal("10.40")
        assert q_auc.auction_amount == Decimal("52000.00")
        assert q_auc.auction_unmatched_amount == Decimal("5200.00")
        assert q_auc.auction_unmatched_ratio == Decimal("0.1")
        assert q_auc.change_rate == Decimal("0.04")
        assert q_auc.main_net_inflow is None and q_auc.flow_stamp is None

        t_1030 = datetime.combine(D3, time(10, 30), BEIJING)
        pit.set_as_of(t_1030)
        q_1030 = pit.quote(STOCK_SH, t_1030 + timedelta(minutes=1))
        assert q_1030.open == Decimal("10.40")
        assert q_1030.last == Decimal("11.20")
        assert q_1030.high == Decimal("11.23")
        assert q_1030.low == Decimal("10.40")
        assert q_1030.volume_shares == Decimal(60000)
        assert q_1030.bids == () and q_1030.asks == () and q_1030.book_stamp is None
        assert q_1030.iopv is None
        assert q_1030.main_net_inflow is None and q_1030.flow_stamp is None

        t_1500 = datetime.combine(D3, time(15, 0), BEIJING)
        pit.set_as_of(t_1500)
        q_1500 = pit.quote(STOCK_SH, t_1500 + timedelta(minutes=1))
        assert q_1500.last == Decimal("15.00")
        assert q_1500.volume_shares == Decimal(240000)
        assert q_1500.main_net_inflow == Decimal(880000)
        assert q_1500.flow_stamp is not None and q_1500.flow_stamp.trading_date == D3
    finally:
        svc.close()
        store.close()


@pytest.mark.parametrize("kind", ["ohlc", "tick_series"])
def test_opening_matching_quotes_and_history_ignore_future_bars(
    tmp_path: Path, local_sessions: tuple[date, ...], kind: HistoricalMinuteKind
) -> None:
    cap = _MemoryMarketCapability(_MutableClock(datetime(2026, 12, 26, 16, tzinfo=BEIJING)))
    ident = Security("SH", "600519")
    prior = HistoricalDailyBar(D2, *(Decimal("10.00"),) * 4, Decimal(1000), Decimal(10000))
    cap.daily[ident] = [prior, replace(prior, trading_date=D3, open=Decimal("10.20"), high=Decimal("10.40"))]
    cap.intraday[(ident, D3)] = HistoricalIntraday(
        ident,
        D3,
        cap._stamp(D3),
        kind,
        Decimal("10.00"),
        None,
        _minute_bars_for_day(D3, [Decimal("10.30")] * 240, kind=kind)[:1],
    )
    at = datetime.combine(D3, time(9, 25), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        deadline = at + timedelta(minutes=10)
        match = pit.open_auction_matching_snapshot(ident, at, deadline)
        assert match.price is None and match.volume_shares is None
        assert match.problem is None and match.suspended is None
        for minute in (25, 29, 30):
            checkpoint = at.replace(minute=minute)
            pit.set_as_of(checkpoint)
            quote = pit.quote(ident, deadline)
            assert quote.open is None and quote.last is None
            assert quote.volume_shares is None and quote.auction_amount is None
            history = pit.history(ident, InputSpec("day", "none", True, 1), checkpoint, deadline)
            assert [bar.start.date() for bar in history.bars] == [D2]
        pit.set_as_of(at.replace(minute=31))
        assert pit.quote(ident, deadline).last == cap.intraday[(ident, D3)].bars[0].close
    finally:
        svc.close()
        store.close()


def test_suspension_and_prices_wait_for_visible_activity_even_with_a_warm_daily_cache(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    cap = _MemoryMarketCapability(_MutableClock(datetime.combine(D4, time(16), BEIJING)))
    late, empty = Security("SH", "600519"), Security("SZ", "000001")
    prior = HistoricalDailyBar(D2, *(Decimal(10),) * 4, Decimal(1000), Decimal(10000))
    cap.daily[late] = [prior, replace(prior, trading_date=D3)]
    cap.daily[empty] = [prior]
    afternoon = _minute_bars_for_day(D3)[120]
    for sec, bars in ((late, (afternoon,)), (empty, ())):
        cap.intraday[sec, D3] = HistoricalIntraday(
            sec, D3, cap._stamp(D3), "ohlc", Decimal(10), afternoon.open if bars else None, bars
        )
        cap.opening_auctions_data[sec, D3] = HistoricalOpeningAuction(sec, D3, cap._stamp(D3))
    close = datetime.combine(D3, time(15), BEIJING)
    deadline = close + timedelta(minutes=1)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=close)
    try:
        assert pit.facts(late, deadline).suspended is False
        assert pit.facts(empty, deadline).suspended is True
        assert pit.close_auction_matching_snapshot(empty, close, deadline).suspended is True
        for t in (time(9, 20), time(9, 25), time(9, 31), time(13, 0, 59)):
            at = datetime.combine(D3, t, BEIJING)
            pit.set_as_of(at)
            facts = pit.facts_many((late, empty), deadline, fields=("suspended",))
            for sec in (late, empty):
                member = facts[sec]
                assert isinstance(member, SecurityFacts) and member.suspended is None
                assert pit.facts(sec, deadline).suspended is None
                quote = pit.quote(sec, deadline)
                assert quote.open is quote.last is quote.volume_shares is None
                assert pit.open_auction_matching_snapshot(sec, at, deadline).suspended is None
                if t >= time(9, 31):
                    minute = pit.minute_matching_snapshot(sec, at.replace(second=0), deadline)
                    assert minute.suspended is None and minute.bar is None
                if t == time(9, 20):
                    rule = TradeRule(0, Pricing("value", value=ConstantValue(10, "yuan")))
                    status = pit.facts(sec, deadline)
                    with pytest.raises(Rejected, match="停牌状态"):
                        price_at(sec, rule, quote, status, at, allow_optional_limits=True)
                    result = price_at(sec, rule, quote, status, at, allow_optional_limits=True, discrete_backtest=True)
                    assert result.price == Decimal(10)
                    failure = Problem("read_failed", "停牌状态读取失败", subject=sec, field="suspended")
                    failed = replace(status, problems=(failure,))
                    with pytest.raises(Rejected, match="停牌状态读取失败"):
                        price_at(sec, rule, quote, failed, at, allow_optional_limits=True, discrete_backtest=True)
        pit.set_as_of(afternoon.end)
        assert pit.facts(late, deadline).suspended is False
        assert pit.facts(empty, deadline).suspended is None
        assert pit.quote(late, deadline).last == afternoon.close
        assert pit.minute_matching_snapshot(late, afternoon.end, deadline).bar == afternoon
    finally:
        svc.close()
        store.close()


def test_opening_empty_zero_partial_and_failed_evidence_remain_distinct_and_retryable(
    tmp_path: Path, local_sessions: tuple[date, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _MemoryMarketCapability(_MutableClock(datetime.combine(D4, time(16), BEIJING)))
    secs = tuple(Security("SH", f"60000{i}") for i in range(5))
    empty, zero, price_only, volume_only, failed = secs
    stamp = cap._stamp(D3)
    outcomes = {
        empty: HistoricalOpeningAuction(empty, D3, stamp),
        zero: HistoricalOpeningAuction(zero, D3, stamp, Decimal(10), 0),
        price_only: HistoricalOpeningAuction(price_only, D3, stamp, Decimal(10)),
        volume_only: HistoricalOpeningAuction(volume_only, D3, stamp, matched_shares=100),
        failed: Problem("read_failed", "竞价源读取中断", subject=failed),
    }
    reads = MagicMock(return_value=outcomes)
    monkeypatch.setattr(cap, "opening_auctions", reads)
    at = datetime.combine(D3, time(9, 25), BEIJING)
    deadline = at + timedelta(minutes=1)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        quotes = pit.quote_many(secs, deadline, fields=("open", "volume_shares", "auction_amount"))
        for sec, price, volume, amount in (
            (empty, None, None, None),
            (zero, None, 0, 0),
            (price_only, 10, None, None),
            (volume_only, None, 100, None),
        ):
            quote = quotes[sec]
            assert isinstance(quote, Quote) and not quote.problems
            assert (quote.open, quote.volume_shares, quote.auction_amount) == (price, volume, amount)
            snapshot = pit.open_auction_matching_snapshot(sec, at, deadline)
            assert (snapshot.price, snapshot.volume_shares, snapshot.problem) == (price, volume, None)
            assert not pit.has_matching_activity(sec, at, deadline)
        assert reads.call_count == 1
        bad = quotes[failed]
        assert isinstance(bad, Quote) and bad.open is bad.volume_shares is None
        assert {problem.field for problem in bad.problems if problem.code == "read_failed"} == {
            "open",
            "volume_shares",
            "auction_amount",
        }
        assert pit.open_auction_matching_snapshot(failed, at, deadline).problem == outcomes[failed]
        with pytest.raises(Rejected, match="竞价源读取中断"):
            pit.history(failed, InputSpec("day", "none", True, 1), at, deadline)
        outcomes[failed] = HistoricalOpeningAuction(failed, D3, stamp, Decimal(10), 1000)
        recovered = pit.open_auction_matching_snapshot(failed, at, deadline)
        assert (recovered.price, recovered.volume_shares, recovered.problem) == (10, 1000, None)
        single = pit.quote(failed, deadline)
        assert (single.open, single.volume_shares, single.auction_amount) == (10, 1000, 10000)
        assert single.previous_close is None and single.change_rate is None
        assert {problem.field for problem in single.problems} == {"previous_close", "change_rate"}
        assert [call.args[0] for call in reads.call_args_list] == [secs, (failed,), (failed,), (failed,)]
    finally:
        svc.close()
        store.close()


@pytest.mark.parametrize("mode", ["standard", "downgrade", "strict"])
@pytest.mark.parametrize("first_minute", [0, 120])
def test_auction_does_not_borrow_or_deduct_first_visible_minutes_volume(
    tmp_path: Path, local_sessions: tuple[date, ...], mode: str, first_minute: int
) -> None:
    from tradedag.trading.models import BacktestMatchingConfig
    from tradedag.trading.venues.sim_historical import FineBacktestMatcher, StandardBacktestMatcher

    cap = _MemoryMarketCapability(_MutableClock(datetime.combine(D4, time(16), BEIJING)))
    sec = Security("SH", "600519")
    bar = _minute_bars_for_day(D3, [Decimal(10)] * 240)[first_minute]
    cap.opening_auctions_data[sec, D3] = HistoricalOpeningAuction(sec, D3, cap._stamp(D3))
    cap.intraday[sec, D3] = HistoricalIntraday(sec, D3, cap._stamp(D3), "ohlc", Decimal(10), Decimal(10), (bar,))
    auction = datetime.combine(D3, time(9, 25), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=auction)
    try:
        sandbox = MagicMock(pit_market=pit)
        plan = MagicMock(position=PositionKey("u1", sec), side="buy", shares=200, limit_price=Decimal("10.20"))
        order = MagicMock(
            order_id="o1", termination="open", remaining_shares=200, effective_at=auction.replace(minute=18)
        )
        sandbox.active_orders_before.return_value = ((plan, order),)
        matcher = (
            StandardBacktestMatcher()
            if mode == "standard"
            else FineBacktestMatcher(
                BacktestMatchingConfig(
                    matching_mode="fine", fine_fallback="strict" if mode == "strict" else "downgrade"
                )
            )
        )
        matcher.on_open_auction(sandbox, auction)
        if first_minute:
            morning = auction.replace(minute=31)
            pit.set_as_of(morning)
            matcher.on_continuous_tick(sandbox, morning)
        sandbox.record_order_fill.assert_not_called()
        sandbox.record_fine_downgrade.assert_not_called()
        sandbox.fail_order_missing_trades.assert_not_called()
        pit.set_as_of(bar.end)
        matcher.on_continuous_tick(sandbox, bar.end)
        if mode == "strict":
            sandbox.fail_order_missing_trades.assert_called_once()
            assert sandbox.fail_order_missing_trades.call_args.kwargs["at"] == bar.end
            sandbox.record_order_fill.assert_not_called()
        else:
            assert sandbox.record_fine_downgrade.call_count == int(mode == "downgrade")
            sandbox.record_order_fill.assert_called_once()
            assert sandbox.record_order_fill.call_args.kwargs["filled_at"] == bar.end
            assert sandbox.record_order_fill.call_args.kwargs["shares"] == 200
    finally:
        svc.close()
        store.close()


def test_zero_volume_first_minute_does_not_reveal_later_open_in_tick_envelopes(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    cap = _MemoryMarketCapability(_MutableClock(datetime.combine(D4, time(16), BEIJING)))
    sec = Security("SH", "600519")
    bars = _minute_bars_for_day(D3, kind="tick_series")
    first = replace(bars[0], volume_shares=Decimal(0), amount=Decimal(0))
    later = bars[120]
    cap.intraday[sec, D3] = HistoricalIntraday(
        sec, D3, cap._stamp(D3), "tick_series", Decimal(10), later.open, (first, later)
    )
    at = first.end
    deadline = at + timedelta(minutes=1)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        quote = pit.quote(sec, deadline)
        assert quote.open == quote.high == quote.low == quote.last == first.close
        assert quote.volume_shares == 0
        snapshot = pit.minute_matching_snapshot(sec, at, deadline)
        assert snapshot.bar == first and snapshot.suspended is None
        history = pit.history(sec, InputSpec("day", "none", True, 1), at, deadline)
        assert history.bars[0].open == history.bars[0].high == first.close
    finally:
        svc.close()
        store.close()


def test_day_change_releases_minute_data_and_rebuilds_history_from_local_cache(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    cap = _MemoryMarketCapability(_MutableClock(datetime(2026, 12, 26, 16, tzinfo=BEIJING)))
    sec = Security("SH", "600519")
    for day in (D2, D3):
        cap.intraday[sec, day] = HistoricalIntraday(
            sec, day, cap._stamp(day), "ohlc", Decimal(10), Decimal(10), _minute_bars_for_day(day)
        )
    first = datetime.combine(D2, time(9, 31), BEIJING)
    second = datetime.combine(D3, time(9, 31), BEIJING)
    deadline = second + timedelta(minutes=1)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=first)
    try:
        assert pit.minute_matching_snapshot(sec, first, deadline).bar is not None
        key = (sec, D2)
        caches = (pit._intraday_cache, pit._minute_series_cache, pit._matching_frame_cache)
        pit.set_as_of(first + timedelta(minutes=1))
        assert all(cache.get(key) is not None for cache in caches)
        prior_close = cap.intraday.pop(key).bars[-1].close
        pit.set_as_of(second)
        assert all(cache.get(key) is None for cache in caches)
        history = pit.history(sec, InputSpec("1m", "none", False, 2), second, deadline)
        assert [bar.start.date() for bar in history.bars] == [D2, D3]
        assert history.bars[0].close == prior_close
    finally:
        svc.close()
        store.close()


def test_tick_series_envelope_quote_and_usage_tracking(tmp_path: Path, local_sessions: tuple[date, ...]) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident = Security("SH", "600519")
    prices = [Decimal("10.20"), Decimal("9.80"), Decimal("10.50")] + [Decimal("10.50")] * 237
    bars = _minute_bars_for_day(D1, prices, kind="tick_series", vol_per_min=Decimal(500))
    cap.intraday[(ident, D1)] = HistoricalIntraday(
        security=STOCK_SH,
        trading_date=D1,
        stamp=cap._stamp(D1),
        series_kind="tick_series",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.10"),
        bars=bars,
    )
    usage = ApproximationUsageTracker()
    t = datetime.combine(D1, time(9, 32), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=t, usage=usage)
    try:
        q = pit.quote(STOCK_SH, t + timedelta(minutes=1))
        assert q.open == Decimal("10.10")
        assert q.last == Decimal("9.80")
        assert q.high == Decimal("10.20")
        assert q.low == Decimal("9.80")
        assert q.volume_shares == Decimal(1000)
        assert usage.tick_series_days == (D1,)
    finally:
        svc.close()
        store.close()


def test_historical_price_limits_rules_for_boards_ipo_st_and_etf(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)

    pre_reform = date(2020, 8, 21)
    post_reform = date(2020, 8, 24)
    st_pre_reform = date(2024, 6, 5)
    st_post_reform = date(2026, 7, 6)
    star_ipo_day1 = date(2024, 6, 3)
    star_ipo_day6 = date(2024, 6, 11)

    for sec, day in (
        (STOCK_CHINEXT, pre_reform),
        (STOCK_CHINEXT, post_reform),
        (STOCK_STAR, star_ipo_day1),
        (STOCK_STAR, star_ipo_day6),
        (STOCK_ST, st_pre_reform),
        (STOCK_ST, st_post_reform),
        (ETF_SH, D3),
        (ETF_STAR, D3),
    ):
        ident = Security(sec.market, sec.code)
        cap.intraday[(ident, day)] = HistoricalIntraday(
            security=sec,
            trading_date=day,
            stamp=cap._stamp(day),
            series_kind="ohlc",
            previous_close=Decimal("10.00")
            if sec.market != "SH" or not sec.code.startswith(("51", "58"))
            else Decimal("2.000"),
            open_price=Decimal("10.00")
            if sec.market != "SH" or not sec.code.startswith(("51", "58"))
            else Decimal("2.000"),
            bars=_minute_bars_for_day(day, [Decimal("10.00")] * 240, kind="ohlc")[:2],
        )

    cap.static_facts[Security("SH", "688981")] = SecurityFacts(
        STOCK_STAR, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=star_ipo_day1
    )
    cap.static_facts[Security("SH", "600001")] = SecurityFacts(
        STOCK_ST, cap._stamp(), True, True, False, finance_stamp=cap._stamp(), listing_date=date(2000, 1, 1)
    )
    cap.static_facts[Security("SZ", "300750")] = SecurityFacts(
        STOCK_CHINEXT, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2018, 6, 11)
    )
    cap.static_facts[Security("SH", "588000")] = SecurityFacts(
        ETF_STAR,
        cap._stamp(),
        False,
        False,
        False,
        exchange_traded_etf=True,
        upper_limit=Decimal("1.200"),
        lower_limit=Decimal("0.800"),
    )
    cap.live_quotes[Security("SH", "588000")] = Quote(
        security=ETF_STAR,
        stamp=cap._stamp(),
        last=Decimal("1.000"),
        open=Decimal("1.000"),
        previous_close=Decimal("1.000"),
        change_rate=Decimal(0),
        bids=(),
        asks=(),
        book_stamp=None,
        high=Decimal("1.000"),
        volume_shares=Decimal(1000),
        amount=Decimal(1000),
        low=Decimal("1.000"),
        problems=(),
    )

    usage_off = ApproximationUsageTracker()
    pit_off, store1, svc1 = _make_pit_market(
        tmp_path / "off",
        cap,
        as_of=datetime.combine(pre_reform, time(10, 0), BEIJING),
        approximations=HistoricalApproximations(static_facts=False),
        usage=usage_off,
    )
    try:
        f_cn_pre = pit_off.facts(STOCK_CHINEXT, datetime.combine(pre_reform, time(10, 1), BEIJING))
        assert (f_cn_pre.upper_limit, f_cn_pre.lower_limit) == (Decimal("11.00"), Decimal("9.00"))

        pit_off.set_as_of(datetime.combine(post_reform, time(10, 0), BEIJING))
        f_cn_post = pit_off.facts(STOCK_CHINEXT, datetime.combine(post_reform, time(10, 1), BEIJING))
        assert (f_cn_post.upper_limit, f_cn_post.lower_limit) == (Decimal("12.00"), Decimal("8.00"))

        pit_off.set_as_of(datetime.combine(star_ipo_day1, time(10, 0), BEIJING))
        f_star_1 = pit_off.facts(STOCK_STAR, datetime.combine(star_ipo_day1, time(10, 1), BEIJING))
        assert (f_star_1.upper_limit, f_star_1.lower_limit) == (None, None)

        pit_off.set_as_of(datetime.combine(star_ipo_day6, time(10, 0), BEIJING))
        f_star_6 = pit_off.facts(STOCK_STAR, datetime.combine(star_ipo_day6, time(10, 1), BEIJING))
        assert (f_star_6.upper_limit, f_star_6.lower_limit) == (Decimal("12.00"), Decimal("8.00"))

        pit_off.set_as_of(datetime.combine(D3, time(10, 0), BEIJING))
        deadline = datetime.combine(D3, time(10, 1), BEIJING)
        st_facts = pit_off.facts(STOCK_ST, deadline)
        assert st_facts.st is None
        unknown = pit_off.quote(STOCK_ST, deadline)
        assert (st_facts.upper_limit, st_facts.lower_limit) == (None, None)
        assert (
            price_at(
                STOCK_ST,
                TradeRule(0, Pricing("value", value=FieldRefValue("market", "last"))),
                unknown,
                st_facts,
                pit_off.as_of,
                allow_optional_limits=True,
            ).price
            == unknown.last
        )
        for limit_mode in ("upper_limit", "lower_limit"):
            with pytest.raises(Rejected, match="无有效的当日价格依据"):
                price_at(
                    STOCK_ST,
                    TradeRule(0, Pricing("value", value=FieldRefValue("market", limit_mode))),
                    unknown,
                    st_facts,
                    pit_off.as_of,
                    allow_optional_limits=True,
                )
        with pytest.raises(Rejected, match="ST"):
            price_at(
                STOCK_ST,
                TradeRule(0, Pricing("value", value=FieldRefValue("market", "last"))),
                unknown,
                st_facts,
                pit_off.as_of,
                allow_optional_limits=False,
            )
        f_etf_facts = pit_off.facts(ETF_SH, datetime.combine(D3, time(10, 1), BEIJING))
        assert (f_etf_facts.upper_limit, f_etf_facts.lower_limit) == (None, None)

        f_etf_none = pit_off.facts(ETF_STAR, datetime.combine(D3, time(10, 1), BEIJING))
        assert (f_etf_none.upper_limit, f_etf_none.lower_limit) == (None, None)
        assert not usage_off.static_facts_used
    finally:
        svc1.close()
        store1.close()

    usage_on = ApproximationUsageTracker()
    pit_on, store2, svc2 = _make_pit_market(
        tmp_path / "on",
        cap,
        as_of=datetime.combine(st_pre_reform, time(10, 0), BEIJING),
        approximations=HistoricalApproximations(static_facts=True),
        usage=usage_on,
    )
    try:
        f_st_pre = pit_on.facts(STOCK_ST, datetime.combine(st_pre_reform, time(10, 1), BEIJING))
        assert (f_st_pre.upper_limit, f_st_pre.lower_limit) == (Decimal("10.50"), Decimal("9.50"))
        assert usage_on.static_facts_used

        pit_on.set_as_of(datetime.combine(st_post_reform, time(10, 0), BEIJING))
        f_st_post = pit_on.facts(STOCK_ST, datetime.combine(st_post_reform, time(10, 1), BEIJING))
        assert (f_st_post.upper_limit, f_st_post.lower_limit) == (Decimal("11.00"), Decimal("9.00"))

        pit_on.set_as_of(datetime.combine(D3, time(10, 0), BEIJING))
        f_etf_on = pit_on.facts(ETF_SH, datetime.combine(D3, time(10, 1), BEIJING))
        assert (f_etf_on.upper_limit, f_etf_on.lower_limit) == (Decimal("2.200"), Decimal("1.800"))
        f_etf_approx = pit_on.facts(ETF_STAR, datetime.combine(D3, time(10, 1), BEIJING))
        assert (f_etf_approx.upper_limit, f_etf_approx.lower_limit) == (Decimal("2.400"), Decimal("1.600"))
    finally:
        svc2.close()
        store2.close()


def test_ex_right_previous_close_overrides_unadjusted_1m_prev_close_and_zero_auction_shares(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident_stock = Security("SH", "600519")
    ident_etf_no_live = Security("SZ", "159915")
    etf_no_live = Security("SZ", "159915", "创业板ETF")

    bars = _minute_bars_for_day(D3, [Decimal("10.30")] * 240, kind="ohlc", vol_per_min=Decimal(1000))
    cap.intraday[(ident_stock, D3)] = HistoricalIntraday(
        security=STOCK_SH,
        trading_date=D3,
        stamp=cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("10.30"),
        bars=bars,
    )
    cap.daily[ident_stock] = [
        HistoricalDailyBar(
            D2, Decimal("19.80"), Decimal("20.50"), Decimal("19.50"), Decimal("20.00"), Decimal(50000), Decimal(1000000)
        )
    ]
    cap.actions[ident_stock] = (CorporateAction(ex_date=D3, bonus_shares_per_10=Decimal(10)),)
    cap.static_facts[ident_stock] = SecurityFacts(
        STOCK_SH, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2001, 8, 27)
    )
    cap.opening_auctions_data[(ident_stock, D3)] = HistoricalOpeningAuction(
        security=STOCK_SH,
        trading_date=D3,
        stamp=cap._stamp(D3),
        price=None,
        matched_shares=0,
    )

    cap.intraday[(ident_etf_no_live, D3)] = HistoricalIntraday(
        security=etf_no_live,
        trading_date=D3,
        stamp=cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("2.000"),
        open_price=Decimal("2.010"),
        bars=_minute_bars_for_day(D3, [Decimal("2.010")] * 240, kind="ohlc")[:2],
    )

    pit, store, svc = _make_pit_market(
        tmp_path,
        cap,
        as_of=datetime.combine(D3, time(9, 26), BEIJING),
        approximations=HistoricalApproximations(static_facts=True),
    )
    try:
        q_auc = pit.quote(STOCK_SH, datetime.combine(D3, time(9, 27), BEIJING))
        f_auc = pit.facts(STOCK_SH, datetime.combine(D3, time(9, 27), BEIJING))
        assert q_auc.previous_close == Decimal("10.00")
        assert (f_auc.upper_limit, f_auc.lower_limit) == (Decimal("11.00"), Decimal("9.00"))
        assert q_auc.open is None and q_auc.last is None

        pit.set_as_of(datetime.combine(D3, time(9, 31), BEIJING))
        q_931 = pit.quote(STOCK_SH, datetime.combine(D3, time(9, 32), BEIJING))
        assert q_931.open == Decimal("10.30")
        assert q_931.last == Decimal("10.32")

        f_etf = pit.facts(etf_no_live, datetime.combine(D3, time(9, 32), BEIJING))
        assert (f_etf.upper_limit, f_etf.lower_limit) == (Decimal("2.200"), Decimal("1.800"))
    finally:
        svc.close()
        store.close()


def test_dynamic_anchor_history_forward_backward_in_progress_and_multi_minute_aggregation(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident = Security("SH", "600519")

    early_d1_prev = date(2021, 6, 9)
    early_ex1 = date(2021, 6, 10)
    early_d2_prev = date(2022, 6, 9)
    early_ex2 = date(2022, 6, 10)

    cap.daily[ident] = [
        HistoricalDailyBar(
            early_d1_prev,
            Decimal("20.00"),
            Decimal("20.00"),
            Decimal("20.00"),
            Decimal("20.00"),
            Decimal(10000),
            Decimal(200000),
        ),
        HistoricalDailyBar(
            early_d2_prev,
            Decimal("100.00"),
            Decimal("100.00"),
            Decimal("100.00"),
            Decimal("100.00"),
            Decimal(10000),
            Decimal(1000000),
        ),
        HistoricalDailyBar(
            D1, Decimal("19.60"), Decimal("22.00"), Decimal("19.50"), Decimal("20.00"), Decimal(50000), Decimal(1000000)
        ),
        HistoricalDailyBar(
            D2, Decimal("20.00"), Decimal("21.00"), Decimal("19.80"), Decimal("20.00"), Decimal(60000), Decimal(1200000)
        ),
    ]
    cap.actions[ident] = (
        CorporateAction(ex_date=early_ex1, cash_dividend_per_10=Decimal(20)),
        CorporateAction(ex_date=early_ex2, cash_dividend_per_10=Decimal(50)),
        CorporateAction(ex_date=D3, bonus_shares_per_10=Decimal(10)),
        CorporateAction(ex_date=D4, bonus_shares_per_10=Decimal(10), cash_dividend_per_10=Decimal(30)),
    )

    d2_prices = [Decimal("20.00")] * 240
    cap.intraday[(ident, D2)] = HistoricalIntraday(
        security=STOCK_SH,
        trading_date=D2,
        stamp=cap._stamp(D2),
        series_kind="tick_series",
        previous_close=Decimal("20.00"),
        open_price=Decimal("20.00"),
        bars=_minute_bars_for_day(D2, d2_prices, kind="tick_series", vol_per_min=Decimal(100)),
    )
    d3_prices = [Decimal("10.00") + Decimal(i % 10) * Decimal("0.01") for i in range(240)]
    d3_prices[44] = Decimal("10.40")
    d3_prices[45] = Decimal("11.90")
    d3_prices[239] = Decimal("10.88")
    cap.intraday[(ident, D3)] = HistoricalIntraday(
        security=STOCK_SH,
        trading_date=D3,
        stamp=cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("10.00"),
        bars=_minute_bars_for_day(D3, d3_prices, kind="ohlc", vol_per_min=Decimal(200)),
    )

    cap.opening_auctions_data[(ident, D3)] = HistoricalOpeningAuction(
        STOCK_SH, D3, cap._stamp(D3), price=Decimal("10.00"), matched_shares=200
    )
    t_1015 = datetime.combine(D3, time(10, 15), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=t_1015)
    try:
        dl = t_1015 + timedelta(minutes=1)

        h_fwd_ip = pit.history(STOCK_SH, InputSpec("day", "forward", True, 3), t_1015, dl)
        assert [b.start.date() for b in h_fwd_ip.bars] == [D1, D2, D3]
        assert [b.complete for b in h_fwd_ip.bars] == [True, True, False]
        assert (h_fwd_ip.bars[0].high, h_fwd_ip.bars[0].close) == (Decimal("11.00"), Decimal("10.00"))
        assert (h_fwd_ip.bars[1].high, h_fwd_ip.bars[1].close) == (Decimal("10.50"), Decimal("10.00"))
        h_none_ip = pit.history(STOCK_SH, InputSpec("day", "none", True, 3), t_1015, dl)
        assert h_fwd_ip.bars[2] == h_none_ip.bars[2]
        assert h_fwd_ip.bars[2].close == Decimal("10.42")
        assert h_fwd_ip.bars[2].high is not None and h_fwd_ip.bars[2].high < Decimal("11.00")

        h_fwd_closed = pit.history(STOCK_SH, InputSpec("day", "forward", False, 2), t_1015, dl)
        assert [b.start.date() for b in h_fwd_closed.bars] == [D1, D2]
        assert (h_fwd_closed.bars[0].close, h_fwd_closed.bars[1].close) == (Decimal("10.00"), Decimal("10.00"))

        h_bwd = pit.history(STOCK_SH, InputSpec("day", "backward", True, 2), t_1015, dl)
        assert h_bwd.bars[0].close == (Decimal("20.00") / (Decimal("0.90") * Decimal("0.95"))).quantize(Decimal("0.01"))
        assert h_bwd.bars[1].close == (
            Decimal("10.42") / (Decimal("0.90") * Decimal("0.95") * Decimal("0.50"))
        ).quantize(Decimal("0.01"))

        h_30m_ip = pit.history(STOCK_SH, InputSpec("30m", "forward", True, 4), t_1015, dl)
        assert [(b.start.date(), b.start.time(), b.end.time(), b.complete) for b in h_30m_ip.bars] == [
            (D2, time(14, 0), time(14, 30), True),
            (D2, time(14, 30), time(15, 0), True),
            (D3, time(9, 30), time(10, 0), True),
            (D3, time(10, 0), time(10, 30), False),
        ]
        assert h_30m_ip.bars[0].close == Decimal("10.00")
        assert h_30m_ip.bars[2].volume_shares == Decimal(6000)
        assert h_30m_ip.bars[3].volume_shares == Decimal(3000)
        assert h_30m_ip.bars[3].close == Decimal("10.42")

        h_60m_closed = pit.history(STOCK_SH, InputSpec("60m", "forward", False, 2), t_1015, dl)
        assert [(b.start.date(), b.start.time(), b.end.time(), b.complete) for b in h_60m_closed.bars] == [
            (D2, time(13, 0), time(14, 0), True),
            (D2, time(14, 0), time(15, 0), True),
        ]

        t_1500 = datetime.combine(D3, time(15, 0), BEIJING)
        pit.set_as_of(t_1500)
        h_eod = pit.history(STOCK_SH, InputSpec("day", "forward", False, 3), t_1500, t_1500 + timedelta(minutes=1))
        assert [b.start.date() for b in h_eod.bars] == [D1, D2, D3]
        assert all(b.complete for b in h_eod.bars)
        assert h_eod.bars[2].close == Decimal("10.90")

        t_0924 = datetime.combine(D3, time(9, 24), BEIJING)
        pit.set_as_of(t_0924)
        h_pre_auction = pit.history(
            STOCK_SH, InputSpec("day", "forward", True, 2), t_0924, t_0924 + timedelta(minutes=1)
        )
        assert [b.start.date() for b in h_pre_auction.bars] == [D1, D2]

        for auction_time in (time(9, 25), time(9, 28)):
            t_auction = datetime.combine(D3, auction_time, BEIJING)
            pit.set_as_of(t_auction)
            h_auction_ip = pit.history(
                STOCK_SH, InputSpec("day", "forward", True, 3), t_auction, t_auction + timedelta(minutes=1)
            )
            assert [b.start.date() for b in h_auction_ip.bars] == [D1, D2, D3]
            assert [b.complete for b in h_auction_ip.bars] == [True, True, False]
            assert (
                h_auction_ip.bars[2].open,
                h_auction_ip.bars[2].high,
                h_auction_ip.bars[2].low,
                h_auction_ip.bars[2].close,
            ) == (Decimal("10.00"), Decimal("10.00"), Decimal("10.00"), Decimal("10.00"))

        zero_auc_sec = Security("SZ", "000001")
        cap.daily[zero_auc_sec] = list(cap.daily[ident])
        cap.intraday[(zero_auc_sec, D3)] = HistoricalIntraday(
            security=zero_auc_sec,
            trading_date=D3,
            stamp=cap._stamp(D3),
            series_kind="ohlc",
            previous_close=Decimal("20.00"),
            open_price=Decimal("10.00"),
            bars=_minute_bars_for_day(D3, d3_prices, kind="ohlc", vol_per_min=Decimal(200)),
        )
        cap.opening_auctions_data[(zero_auc_sec, D3)] = HistoricalOpeningAuction(
            security=zero_auc_sec,
            trading_date=D3,
            stamp=cap._stamp(D3),
            price=Decimal("10.00"),
            matched_shares=0,
        )
        t_0926 = datetime.combine(D3, time(9, 26), BEIJING)
        pit.set_as_of(t_0926)
        h_zero_auction = pit.history(
            zero_auc_sec, InputSpec("day", "forward", True, 2), t_0926, t_0926 + timedelta(minutes=1)
        )
        assert [b.start.date() for b in h_zero_auction.bars] == [D1, D2]
    finally:
        svc.close()
        store.close()


def test_closed_day_events_flow_alignment_and_static_facts_gating_with_execution_rules(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident_stock = Security("SH", "600519")
    ident_star = Security("SH", "688981")
    ident_etf = Security("SH", "510300")

    for sec, ident, px in ((STOCK_SH, ident_stock, Decimal("10.00")), (ETF_SH, ident_etf, Decimal("3.500"))):
        cap.intraday[(ident, D3)] = HistoricalIntraday(
            security=sec,
            trading_date=D3,
            stamp=cap._stamp(D3),
            series_kind="ohlc",
            previous_close=px,
            open_price=px,
            bars=_minute_bars_for_day(D3, [px] * 240, kind="ohlc", vol_per_min=Decimal(1000)),
        )

    cap.boards[D2] = frozenset({ident_stock})
    cap.boards[D3] = frozenset({ident_stock})
    cap.limits[D1] = (True, ())
    cap.limits[D2] = (False, ())
    cap.limits[D3] = (
        True,
        (LimitEvent(ident_stock, D3, "sealed", seal_amount=Decimal(50000000), broken_count=1),),
    )
    cap.daily[ident_star] = [
        HistoricalDailyBar(
            D1, Decimal("40.00"), Decimal("41.00"), Decimal("39.50"), Decimal("40.00"), Decimal(30000), Decimal(1200000)
        ),
        HistoricalDailyBar(
            D2, Decimal("40.20"), Decimal("48.00"), Decimal("40.00"), Decimal("48.00"), Decimal(35000), Decimal(1680000)
        ),
    ]
    cap.static_facts[ident_star] = SecurityFacts(
        STOCK_STAR, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2020, 7, 16)
    )

    cap.money_flows[ident_stock] = [
        HistoricalDailyMoneyFlow(D2, Decimal(1200000)),
        HistoricalDailyMoneyFlow(D3, Decimal(-9500000)),
    ]

    cap.actions[ident_stock] = (
        CorporateAction(
            ex_date=D1,
            circulating_shares_after=Decimal(100000000),
            total_shares_after=Decimal(120000000),
        ),
        CorporateAction(
            ex_date=D4,
            circulating_shares_after=Decimal(200000000),
            total_shares_after=Decimal(240000000),
        ),
    )

    cap.static_facts[ident_stock] = SecurityFacts(
        STOCK_SH,
        cap._stamp(),
        True,
        False,
        False,
        circulating_shares=Decimal(200000000),
        total_shares=Decimal(240000000),
        finance_stamp=cap._stamp(),
        listing_date=date(2001, 8, 27),
        industry="酿酒行业",
        exchange_traded_etf=False,
        t_plus_zero=False,
        blocks=frozenset({"酿酒行业", "上证50"}),
    )
    cap.static_facts[ident_etf] = SecurityFacts(
        ETF_SH,
        cap._stamp(),
        False,
        False,
        False,
        listing_date=date(2012, 5, 28),
        industry="ETF",
        exchange_traded_etf=True,
        t_plus_zero=True,
        blocks=frozenset({"宽基ETF"}),
    )

    t_1030 = datetime.combine(D3, time(10, 30), BEIJING)
    dl = t_1030 + timedelta(minutes=1)
    usage_off = ApproximationUsageTracker()
    pit_off, store1, svc1 = _make_pit_market(
        tmp_path / "off",
        cap,
        as_of=t_1030,
        approximations=HistoricalApproximations(static_facts=False),
        usage=usage_off,
    )
    try:
        boards = pit_off.dragon_boards((D2, D3), t_1030, dl)
        assert boards[0].trading_date == D2 and boards[0].members == frozenset({ident_stock})
        assert boards[1].trading_date == D3 and boards[1].members is None

        lim = pit_off.limit_events((D1, D2, D3), t_1030, dl)
        assert lim.complete_days == frozenset({D1})
        assert all(ev.trading_date <= D2 for ev in lim.events)
        supp = pit_off.supplement_limit_events(ident_star, lim, t_1030, dl)
        assert [(ev.trading_date, ev.status, ev.seal_amount, ev.broken_count) for ev in supp.events] == [
            (D2, "sealed", None, None)
        ]

        assert pit_off.daily_main_net_inflow((STOCK_SH,), None, dl) == {ident_stock: Decimal(1200000)}
        assert pit_off.daily_main_net_inflow((STOCK_SH,), D3, dl) == {ident_stock: None}

        f_stock = pit_off.facts(STOCK_SH, dl, financial=True)
        assert f_stock.industry is None and f_stock.blocks is None
        assert f_stock.circulating_shares == Decimal(100000000)
        assert f_stock.total_shares == Decimal(120000000)
        q_stock = pit_off.quote(STOCK_SH, dl)
        res_px = price_at(
            STOCK_SH,
            TradeRule(0, Pricing("value", value=FieldRefValue("market", "last"))),
            q_stock,
            f_stock,
            t_1030,
            allow_optional_limits=True,
        )
        assert res_px.price == q_stock.last

        f_etf = pit_off.facts(ETF_SH, dl)
        assert f_etf.t_plus_zero is None
        assert allows_same_day_sale(ETF_SH, f_etf) is False
        assert not usage_off.static_facts_used

        t_1500 = datetime.combine(D3, time(15, 0), BEIJING)
        pit_off.set_as_of(t_1500)
        dl_1500 = t_1500 + timedelta(minutes=1)
        assert pit_off.dragon_boards((D3,), t_1500, dl_1500)[0].members == frozenset({ident_stock})
        assert D3 in pit_off.limit_events((D3,), t_1500, dl_1500).complete_days
        assert pit_off.daily_main_net_inflow((STOCK_SH,), None, dl_1500) == {ident_stock: Decimal(-9500000)}
    finally:
        svc1.close()
        store1.close()

    usage_on = ApproximationUsageTracker()
    pit_on, store2, svc2 = _make_pit_market(
        tmp_path / "on",
        cap,
        as_of=t_1030,
        approximations=HistoricalApproximations(static_facts=True),
        usage=usage_on,
    )
    try:
        fm = pit_on.facts_many((STOCK_SH,), dl, fields=("industry", "blocks"))
        entry = fm[ident_stock]
        assert isinstance(entry, SecurityFacts)
        assert entry.industry == "酿酒行业"
        assert entry.blocks == frozenset({"酿酒行业", "上证50"})
        f_etf_on = pit_on.facts(ETF_SH, dl)
        assert f_etf_on.t_plus_zero is True
        assert allows_same_day_sale(ETF_SH, f_etf_on) is True
        assert usage_on.static_facts_used
    finally:
        svc2.close()
        store2.close()


class _MemorySourcesCapability(SourcesCapability):
    def __init__(
        self,
        catalog: tuple[SourceStrategy, ...],
        handler,
    ) -> None:
        self._catalog = catalog
        self._handler = handler
        self.calls: list[tuple[str, date, datetime, datetime]] = []

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return self._catalog

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        mode: SourceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> SourceObservation:
        del mode, stop
        self.calls.append((strategy_id, trading_date, as_of, deadline))
        return self._handler(strategy_id, trading_date, as_of, deadline, observed)


def test_point_in_time_sources_with_real_sources_router_gates_non_pit_and_isolates_ephemeral(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    stock_future = Security("SZ", "001300", "未来新股")
    ident_sh = Security("SH", "600519")
    ident_future = Security("SZ", "001300")
    ident_etf = Security("SH", "510300")

    cap.static_facts[ident_sh] = SecurityFacts(
        STOCK_SH, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2001, 8, 27)
    )
    cap.static_facts[ident_future] = SecurityFacts(
        stock_future, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2025, 1, 15)
    )
    cap.static_facts[ident_etf] = SecurityFacts(
        ETF_SH, cap._stamp(), False, False, False, listing_date=None, exchange_traded_etf=True
    )

    def pit_handler(
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        observed: tuple[ObservedMember, ...],
    ) -> SourceObservation:
        assert deadline > real_clock.now()
        if strategy_id == "half_past_ten":
            publish_at = datetime.combine(trading_date, time(10, 30), BEIJING)
            if as_of < publish_at:
                return SourceObservation("pending", (), next_check_at=publish_at)
            return SourceObservation("complete", (STOCK_SH,), received_at=publish_at, available_at=publish_at)
        if strategy_id == "empty_closed":
            return SourceObservation("complete", (), received_at=as_of, available_at=as_of)
        raise AssertionError(strategy_id)

    def dir_handler(
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        observed: tuple[ObservedMember, ...],
    ) -> SourceObservation:
        assert deadline > real_clock.now()
        if strategy_id == "future_only":
            return SourceObservation("complete", (stock_future,), received_at=as_of, available_at=as_of)
        return SourceObservation("complete", (STOCK_SH, stock_future, ETF_SH), received_at=as_of, available_at=as_of)

    pit_reader = _MemorySourcesCapability(
        (
            SourceStrategy("half_past_ten", "十点半策略", point_in_time=True),
            SourceStrategy("empty_closed", "历史空名单策略", point_in_time=True),
        ),
        pit_handler,
    )
    dir_reader = _MemorySourcesCapability(
        (
            SourceStrategy("all_a_shares", "全部A股目录", point_in_time=False),
            SourceStrategy("future_only", "未来上市目录", point_in_time=False),
        ),
        dir_handler,
    )

    source_store = MemorySourceResponseStore()
    multi = MultiSourceService(
        real_clock,
        (
            SourcePluginEntry("src_pit", "时点选股插件", reader=pit_reader),
            SourcePluginEntry("src_dir", "目录选股插件", reader=dir_reader),
        ),
        store=source_store,
    )
    router = SourcesRouter(multi)

    t_0935 = datetime.combine(D3, time(9, 35), BEIJING)
    usage_off = ApproximationUsageTracker()
    pit_mkt, mkt_store, mkt_svc = _make_pit_market(
        tmp_path,
        cap,
        as_of=t_0935,
        approximations=HistoricalApproximations(non_pit_sources=False),
        usage=usage_off,
    )
    pit_sources_off = PointInTimeSources(router, pit_mkt)
    try:
        r_0935 = pit_sources_off.candidates("src_pit", "half_past_ten", D3, t_0935 + timedelta(minutes=1))
        assert r_0935.status == "pending" and r_0935.members == ()
        assert r_0935.next_check_at == datetime.combine(D3, time(10, 30), BEIJING)
        assert len(pit_reader.calls) == 1

        t_0940 = datetime.combine(D3, time(9, 40), BEIJING)
        pit_mkt.set_as_of(t_0940)
        r_0940 = pit_sources_off.candidates("src_pit", "half_past_ten", D3, t_0940 + timedelta(minutes=1))
        assert r_0940.status == "pending"
        assert len(pit_reader.calls) == 1

        t_1030 = datetime.combine(D3, time(10, 30), BEIJING)
        pit_mkt.set_as_of(t_1030)
        r_1030 = pit_sources_off.candidates("src_pit", "half_past_ten", D3, t_1030 + timedelta(minutes=1))
        assert r_1030.status == "complete" and r_1030.members == (STOCK_SH,)
        assert r_1030.snapshot_id is not None
        assert len(pit_reader.calls) == 2

        r_empty = pit_sources_off.candidates("src_pit", "empty_closed", D3, t_1030 + timedelta(minutes=1))
        assert r_empty.status == "complete" and r_empty.members == () and r_empty.snapshot_id is not None

        assert source_store.get_snapshot("src_pit", "half_past_ten", D3) is not None
        assert source_store.get_progress("src_pit", "half_past_ten", D3) is None

        with pytest.raises(Rejected) as rej:
            pit_sources_off.candidates("src_dir", "all_a_shares", D3, t_1030 + timedelta(minutes=1))
        assert rej.value.problem.code == "unsupported"
        assert "未开启非时点选股目录近似" in rej.value.problem.message
        assert len(dir_reader.calls) == 0
        assert not usage_off.non_pit_sources_used
        blocked, empty, ready = pit_sources_off.coverage()
        assert (blocked.plugin_id, blocked.strategy_id) == ("src_dir", "all_a_shares")
        assert blocked.read_count == blocked.error_count == 1
        assert empty.strategy_id == "empty_closed" and empty.read_count == empty.empty_count == 1
        assert ready.strategy_id == "half_past_ten" and ready.strategy_name == "十点半策略"
        assert (ready.read_count, ready.pending_count, ready.result_count) == (3, 2, 1)

        usage_on = ApproximationUsageTracker()
        pit_sources_on = PointInTimeSources(
            router,
            pit_mkt,
            approximations=HistoricalApproximations(non_pit_sources=True),
            usage=usage_on,
        )
        r_dir = pit_sources_on.candidates("src_dir", "all_a_shares", D3, t_1030 + timedelta(minutes=1))
        assert r_dir.status == "complete"
        assert r_dir.members == (ETF_SH, STOCK_SH)
        assert stock_future not in r_dir.members
        assert usage_on.non_pit_sources_used
        assert usage_on.snapshot().unknown_listing_count == 1
        for _ in range(2):
            filtered = pit_sources_on.candidates("src_dir", "future_only", D3, t_1030 + timedelta(minutes=1))
            assert filtered.status == "complete" and filtered.members == ()
        assert len(dir_reader.calls) == 2
        assert usage_on.snapshot().non_pit_sources_count == 3
        directory, future = pit_sources_on.coverage()
        assert directory.read_count == directory.approximate_count == 1
        assert future.read_count == future.approximate_count == 2
        assert future.empty_count == future.missing_count == 0
    finally:
        router.close()
        mkt_svc.close()
        mkt_store.close()


def test_source_coverage_separates_failed_observations_from_pending_and_rejections() -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    start = datetime.combine(D3, time(9, 30), BEIJING)
    cache = MagicMock(spec=HistoricalMarketCache)
    cache.market.clock = real_clock
    market = PointInTimeMarketData(cache, as_of=start)
    catalog = (SourceStrategy("daily", "每日精选"), SourceStrategy("unused", "未执行"))

    def missing(*_args: object) -> SourceObservation:
        return SourceObservation("failed", problem=Problem("missing_input", "缺少该日快照"))

    def failures(
        strategy_id: str, trading_date: date, as_of: datetime, deadline: datetime, observed: tuple[ObservedMember, ...]
    ) -> SourceObservation:
        if as_of == start:
            return SourceObservation("failed", problem=Problem("read_failed", "网络失败"))
        if as_of == start + timedelta(minutes=1):
            return SourceObservation("complete", ())
        if as_of == start + timedelta(minutes=2):
            return SourceObservation("failed", problem=Problem("not_found", "该日快照不存在"))
        if as_of == start + timedelta(minutes=3):
            raise Rejected(Problem("history_short", "历史范围不足"))
        raise Rejected(Problem("timeout", "来源超时"))

    first = _MemorySourcesCapability(catalog, missing)
    second = _MemorySourcesCapability(catalog, failures)
    backend = MultiSourceService(
        real_clock,
        (SourcePluginEntry("a", "来源甲", reader=first), SourcePluginEntry("b", "来源乙", reader=second)),
    )
    sources = PointInTimeSources(backend, market)
    deadline = start + timedelta(minutes=5)
    try:
        assert sources.strategies() and sources.coverage() == ()
        for _ in range(2):
            result = sources.candidates("a", "daily", D3, deadline)
            assert result.status == "pending" and result.problem is not None
            assert result.problem.code == "missing_input"
        assert len(first.calls) == 1
        for minute, code in enumerate(("read_failed", "invalid", "not_found")):
            market.set_as_of(start + timedelta(minutes=minute))
            result = sources.candidates("b", "daily", D3, deadline)
            assert result.status == "pending" and result.problem is not None and result.problem.code == code
        for minute, code in enumerate(("history_short", "timeout"), start=3):
            market.set_as_of(start + timedelta(minutes=minute))
            with pytest.raises(Rejected) as rejected:
                sources.candidates("b", "daily", D3, deadline)
            assert rejected.value.problem.code == code

        a, b = sources.coverage()
        assert a.strategy_id == b.strategy_id == "daily"
        assert (a.plugin_id, a.read_count, a.missing_count, a.error_count) == ("a", 2, 2, 0)
        assert (b.plugin_id, b.read_count, b.missing_count, b.error_count) == ("b", 5, 2, 3)
        assert a.empty_count == a.pending_count == b.empty_count == b.pending_count == 0
    finally:
        backend.close()


def _build_workflow_eval_harness(pit_market: PointInTimeMarketData, virtual_clock: _MutableClock):
    uow = MemoryUnitOfWork()
    refs = MagicMock()
    refs.references.return_value = ()
    formulas = FormulaService(uow, refs)
    ledger = MagicMock()
    execution = MagicMock()
    service = MagicMock()
    service.clock = virtual_clock
    service.uow = uow
    service.market = pit_market
    service.formulas = formulas
    service.ledger = ledger
    service.execution = execution
    service.read_position_context.side_effect = lambda pk, day, last, *, need_held_days: ledger.context(
        None, pk, day, last, need_held_days=need_held_days
    )
    service.read_unit.side_effect = lambda uid: next((u for u in ledger.units(None, (uid,)) if u.unit_id == uid), None)
    service.read_unit_positions.side_effect = lambda uid, *, as_of=None: ledger.positions(None, (uid,), as_of=as_of)
    service.read_unit_day_start.side_effect = lambda uid, *, as_of: ledger.day_start_positions(
        None, (uid,), as_of=as_of
    )
    service.read_unit_trade_fills.side_effect = lambda unit: execution.trade_fills_in_tx(None, unit_id=unit.unit_id)
    service.read_unit_open_orders.side_effect = lambda unit: execution.open_orders_in_tx(None, (unit.unit_id,))
    return service, formulas, ledger


def _snapshot_for(defn: Definition, use: FormulaUse, snap_id: str) -> tuple[str, FormulaSnapshot]:
    enriched = enrich_definition(defn)
    return dump(use), FormulaSnapshot(snap_id, "r1", enriched, use)


def test_workflow_calculation_routing_and_formula_engine_integration_no_lookahead(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident_sh = Security("SH", "600519")
    ident_star = Security("SH", "688981")
    ident_etf = Security("SH", "510300")

    cap.daily[ident_sh] = [
        HistoricalDailyBar(
            D0, Decimal("19.00"), Decimal("20.00"), Decimal("18.80"), Decimal("19.50"), Decimal(40000), Decimal(780000)
        ),
        HistoricalDailyBar(
            D1, Decimal("19.80"), Decimal("22.00"), Decimal("19.60"), Decimal("20.00"), Decimal(50000), Decimal(1000000)
        ),
    ]
    cap.daily[ident_star] = [
        HistoricalDailyBar(
            D1, Decimal("40.00"), Decimal("41.00"), Decimal("39.50"), Decimal("40.00"), Decimal(30000), Decimal(1200000)
        ),
        HistoricalDailyBar(
            D2, Decimal("40.20"), Decimal("48.00"), Decimal("40.00"), Decimal("48.00"), Decimal(35000), Decimal(1680000)
        ),
    ]

    cap.actions[ident_sh] = (
        CorporateAction(ex_date=D3, bonus_shares_per_10=Decimal(10)),
        CorporateAction(ex_date=D4, bonus_shares_per_10=Decimal(10), cash_dividend_per_10=Decimal(30)),
    )

    sh_prices = [Decimal("10.20")] * 240
    sh_prices[20] = Decimal("10.45")
    sh_prices[59] = Decimal("10.43")
    for idx in range(60, 240):
        sh_prices[idx] = Decimal("14.98")
    cap.intraday[(ident_sh, D3)] = HistoricalIntraday(
        STOCK_SH,
        D3,
        cap._stamp(D3),
        "ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("10.20"),
        bars=_minute_bars_for_day(D3, sh_prices, kind="ohlc", vol_per_min=Decimal(1000)),
    )
    cap.intraday[(ident_star, D3)] = HistoricalIntraday(
        STOCK_STAR,
        D3,
        cap._stamp(D3),
        "ohlc",
        previous_close=Decimal("41.00"),
        open_price=Decimal("41.20"),
        bars=_minute_bars_for_day(D3, [Decimal("41.50")] * 240, kind="ohlc", vol_per_min=Decimal(1000)),
    )
    cap.intraday[(ident_etf, D3)] = HistoricalIntraday(
        ETF_SH,
        D3,
        cap._stamp(D3),
        "ohlc",
        previous_close=Decimal("3.500"),
        open_price=Decimal("3.510"),
        bars=_minute_bars_for_day(D3, [Decimal("3.520")] * 240, kind="ohlc", vol_per_min=Decimal(2000)),
    )

    cap.boards[D2] = frozenset()
    cap.boards[D3] = frozenset({ident_star})

    cap.limits[D2] = (False, ())
    cap.money_flows[ident_sh] = [HistoricalDailyMoneyFlow(D3, Decimal(880000))]

    cap.static_facts[ident_sh] = SecurityFacts(
        STOCK_SH,
        cap._stamp(),
        True,
        False,
        False,
        listing_date=date(2001, 8, 27),
        industry="酿酒行业",
        blocks=frozenset({"酿酒行业", "上证50"}),
    )
    cap.static_facts[ident_star] = SecurityFacts(
        STOCK_STAR,
        cap._stamp(),
        True,
        False,
        False,
        finance_stamp=cap._stamp(),
        listing_date=date(2020, 7, 16),
        industry="半导体",
        blocks=frozenset({"半导体"}),
    )

    t_1030 = datetime.combine(D3, time(10, 30), BEIJING)
    virtual_clock = _MutableClock(t_1030)
    usage = ApproximationUsageTracker()
    pit_mkt, store, mkt_svc = _make_pit_market(
        tmp_path / "off",
        cap,
        as_of=t_1030,
        approximations=HistoricalApproximations(static_facts=False),
        usage=usage,
    )
    try:
        service, _formulas, ledger = _build_workflow_eval_harness(pit_mkt, virtual_clock)
        pos_key = PositionKey("u1", STOCK_SH)
        ledger.units.return_value = (Unit("u1", UnitConfig("u1", 5), False, Decimal(50000), Decimal(0), 0, ()),)
        ledger.positions.return_value = (Position(pos_key, 2000, 2000, 0, Decimal("10.00")),)
        ledger.context.side_effect = lambda tx, pk, d, last, *, need_held_days: PositionContext(
            pk,
            Decimal("10.00"),
            D1,
            pit_mkt.held_days(D1, d) if need_held_days else None,
            (last / Decimal("10.00") - Decimal(1)) * Decimal(100) if last is not None else None,
        )

        builtins = {f.formula_id: f for f in BUILTIN_FORMULAS}
        ma_def = Definition("ma2", "二日均线", "均线:MA(C,2);", (), (Output("均线", "number"),))
        ma_use = FormulaUse("ma2", ("均线",), {}, KlineInput("day", "forward", True, None))
        dd_use = FormulaUse("builtin-high-drawdown", ("自买入回撤",), {}, None)
        db_use = FormulaUse(
            "builtin-dragon-board",
            ("上榜次数",),
            {"DAYS": ConstantValue(1)},
            KlineInput("day", "none", False, None),
        )
        lim_use = FormulaUse("builtin-limit-status", ("收盘涨停",), {}, KlineInput("day", "none", False, None))
        seal_use = FormulaUse("builtin-limit-status", ("封单额",), {}, KlineInput("day", "none", False, None))
        blk_def = Definition("blk_wine", "酿酒板块", "命中:INBLOCK('酿酒行业');", (), (Output("命中", "signal"),))
        blk_use = FormulaUse("blk_wine", ("命中",), {}, None)

        snapshots = dict(
            [
                _snapshot_for(ma_def, ma_use, "s-ma2"),
                _snapshot_for(builtins["builtin-high-drawdown"], dd_use, "s-dd"),
                _snapshot_for(builtins["builtin-dragon-board"], db_use, "s-db"),
                _snapshot_for(builtins["builtin-limit-status"], lim_use, "s-lim"),
                _snapshot_for(builtins["builtin-limit-status"], seal_use, "s-seal"),
                _snapshot_for(blk_def, blk_use, "s-blk"),
            ]
        )

        holding_member = Member(
            STOCK_SH,
            (),
            (),
            None,
            None,
            None,
            2000,
            holdings=(MemberHolding("u1", 2000, 2000, Decimal("10.00")),),
            unit_ids=("u1",),
        )
        star_member = Member(STOCK_STAR, (), (), None, None, None, None)
        etf_member = Member(ETF_SH, (), (), None, None, None, None)

        comp_node = ComputeNode(
            "compute",
            (
                ComputedField("ma2_val", FormulaOutputValue(ma_use, "均线")),
                ComputedField("buy_dd", FormulaOutputValue(dd_use, "自买入回撤")),
            ),
        )
        comp_res = calculate_compute_detailed(
            service,
            "n_comp",
            "防穿越计算",
            comp_node,
            (holding_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        computed_by_name = {cv.name: cv for cv in comp_res.members[0].computed_fields}
        assert computed_by_name["ma2_val"].problem is None
        assert computed_by_name["ma2_val"].value == pytest.approx(10.225)
        assert computed_by_name["buy_dd"].problem is None
        assert computed_by_name["buy_dd"].value == pytest.approx(1.0 - 10.45 / 11.00)

        sort_res = calculate_sort(
            service,
            "n_sort",
            SortNode("sort", "weighted", (SortTerm(FieldRefValue("market", "last"), "descending", 1),)),
            (holding_member, star_member),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in sort_res.members] == [STOCK_STAR, STOCK_SH]
        assert sort_res.members[1].score is not None

        def single_rule_route(port_id: str, cond: CompareCondition) -> RouteNode:
            return RouteNode("route", (RouteRule(port_id, port_id, ConditionGroup("all", (cond,))),))

        route_db = single_rule_route(
            "on_board",
            CompareCondition(
                FormulaOutputValue(db_use, "上榜次数"),
                Comparison("gt", ConstantValue(0)),
            ),
        )
        r_db_1030 = calculate_route(
            service,
            "n_db",
            route_db,
            (star_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert r_db_1030.by_port["on_board"] == ()
        assert [m.security for m in r_db_1030.by_port[ROUTE_OTHER_PORT_ID]] == [STOCK_STAR]

        route_lim = single_rule_route(
            "sealed",
            CompareCondition(
                FormulaOutputValue(lim_use, "收盘涨停"),
                Comparison("eq", ConstantValue(1)),
            ),
        )
        r_lim = calculate_route(
            service,
            "n_lim",
            route_lim,
            (star_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in r_lim.by_port["sealed"]] == [STOCK_STAR]

        route_seal = single_rule_route(
            "big_seal",
            CompareCondition(
                FormulaOutputValue(seal_use, "封单额"),
                Comparison("gt", ConstantValue(1_000_000)),
            ),
        )
        r_seal = calculate_route(
            service,
            "n_seal",
            route_seal,
            (star_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert r_seal.by_port["big_seal"] == () and r_seal.by_port[ROUTE_OTHER_PORT_ID] == ()
        assert [m.security for m in r_seal.incomputable] == [STOCK_STAR]
        assert r_seal.incomputable[0].problem is not None and r_seal.incomputable[0].problem.code == "missing_input"

        for label, left_spec in (
            ("iopv", FieldRefValue("market", "iopv")),
            ("premium", ExpressionValue("折溢价率")),
        ):
            r_etf = calculate_route(
                service,
                f"n_{label}",
                single_rule_route("hit", CompareCondition(left_spec, Comparison("gt", ConstantValue(0)))),
                (etf_member,),
                snapshots,
                RoundCache(),
                Evidence(t_1030 + timedelta(minutes=5)),
                5,
                lambda: None,
            )
            assert [m.security for m in r_etf.incomputable] == [ETF_SH]
            assert r_etf.incomputable[0].matched_port_id == ROUTE_INCOMPUTABLE_PORT_ID

        route_flow = single_rule_route(
            "inflow",
            CompareCondition(
                FieldRefValue("market", "main_net_inflow"),
                Comparison("gt", ConstantValue(0)),
            ),
        )
        r_flow_1030 = calculate_route(
            service,
            "n_flow",
            route_flow,
            (holding_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in r_flow_1030.incomputable] == [STOCK_SH]

        route_blk = single_rule_route(
            "wine",
            CompareCondition(
                FormulaOutputValue(blk_use, "命中"),
                Comparison("eq", ConstantValue(1)),
            ),
        )
        r_blk_off = calculate_route(
            service,
            "n_blk_off",
            route_blk,
            (holding_member, star_member),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in r_blk_off.incomputable] == [STOCK_SH, STOCK_STAR]
        assert not usage.static_facts_used

        t_1500 = datetime.combine(D3, time(15, 0), BEIJING)
        virtual_clock.set(t_1500)
        pit_mkt.set_as_of(t_1500)
        r_db_1500 = calculate_route(
            service,
            "n_db_eod",
            route_db,
            (star_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1500 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in r_db_1500.by_port["on_board"]] == [STOCK_STAR]

        r_flow_1500 = calculate_route(
            service,
            "n_flow_eod",
            route_flow,
            (holding_member,),
            snapshots,
            RoundCache(),
            Evidence(t_1500 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in r_flow_1500.by_port["inflow"]] == [STOCK_SH]
    finally:
        mkt_svc.close()
        store.close()

    virtual_clock.set(t_1030)
    usage_on = ApproximationUsageTracker()
    pit_on, store_on, svc_on = _make_pit_market(
        tmp_path / "on",
        cap,
        as_of=t_1030,
        approximations=HistoricalApproximations(static_facts=True),
        usage=usage_on,
    )
    try:
        service_on, _, _ = _build_workflow_eval_harness(pit_on, virtual_clock)
        r_blk_on = calculate_route(
            service_on,
            "n_blk_on",
            route_blk,
            (holding_member, star_member),
            snapshots,
            RoundCache(),
            Evidence(t_1030 + timedelta(minutes=5)),
            5,
            lambda: None,
        )
        assert [m.security for m in r_blk_on.by_port["wine"]] == [STOCK_SH]
        assert [m.security for m in r_blk_on.by_port[ROUTE_OTHER_PORT_ID]] == [STOCK_STAR]
        assert r_blk_on.incomputable == ()
        assert usage_on.static_facts_used
    finally:
        svc_on.close()
        store_on.close()


def test_missing_bar_amount_synthesizes_from_close_times_volume(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    ident = Security("SH", "600519")
    base = datetime.combine(D3, time(9, 30), BEIJING)
    bars = (
        HistoricalMinuteBar(
            start=base,
            end=base + timedelta(minutes=1),
            open=Decimal("10.00"),
            high=Decimal("10.00"),
            low=Decimal("10.00"),
            close=Decimal("10.05"),
            volume_shares=Decimal(100),
            amount=None,
        ),
        HistoricalMinuteBar(
            start=base + timedelta(minutes=1),
            end=base + timedelta(minutes=2),
            open=Decimal("10.05"),
            high=Decimal("10.05"),
            low=Decimal("10.05"),
            close=Decimal("10.10"),
            volume_shares=Decimal(200),
            amount=Decimal("2015.00"),
        ),
        HistoricalMinuteBar(
            start=base + timedelta(minutes=2),
            end=base + timedelta(minutes=3),
            open=Decimal("10.10"),
            high=Decimal("10.10"),
            low=Decimal("10.10"),
            close=Decimal("10.10"),
            volume_shares=Decimal(0),
            amount=None,
        ),
    )
    cap.intraday[(ident, D3)] = HistoricalIntraday(
        security=STOCK_SH,
        trading_date=D3,
        stamp=cap._stamp(D3),
        series_kind="tick_series",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=bars,
    )
    t = base + timedelta(minutes=3)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=t)
    try:
        expected_amount = Decimal("1005.00") + Decimal("2015.00") + Decimal("0.00")
        q = pit.quote(STOCK_SH, t + timedelta(minutes=1))
        assert q.amount == expected_amount

        h_day = pit.history(STOCK_SH, InputSpec("day", "none", True, 1), t, t + timedelta(minutes=1))
        assert h_day.bars[0].amount == expected_amount

        t_5m = base + timedelta(minutes=5)
        cap.intraday[(ident, D3)] = HistoricalIntraday(
            security=STOCK_SH,
            trading_date=D3,
            stamp=cap._stamp(D3),
            series_kind="tick_series",
            previous_close=Decimal("10.00"),
            open_price=Decimal("10.00"),
            bars=bars
            + (
                HistoricalMinuteBar(
                    start=base + timedelta(minutes=3),
                    end=base + timedelta(minutes=4),
                    open=Decimal("10.10"),
                    high=Decimal("10.10"),
                    low=Decimal("10.10"),
                    close=Decimal("10.15"),
                    volume_shares=Decimal(100),
                    amount=None,
                ),
                HistoricalMinuteBar(
                    start=base + timedelta(minutes=4),
                    end=base + timedelta(minutes=5),
                    open=Decimal("10.15"),
                    high=Decimal("10.15"),
                    low=Decimal("10.15"),
                    close=Decimal("10.20"),
                    volume_shares=None,
                    amount=None,
                ),
            ),
        )
        pit2, store2, svc2 = _make_pit_market(tmp_path / "none_vol", cap, as_of=t_5m)
        try:
            h_5m = pit2.history(STOCK_SH, InputSpec("5m", "none", True, 1), t_5m, t_5m + timedelta(minutes=1))
            assert h_5m.bars[0].amount is None
        finally:
            svc2.close()
            store2.close()

        pit3, store3, svc3 = _make_pit_market(tmp_path / "agg_5m", cap, as_of=t)
        try:
            h_5m_ip = pit3.history(STOCK_SH, InputSpec("5m", "none", True, 1), t, t + timedelta(minutes=1))
            assert h_5m_ip.bars[0].amount == expected_amount
        finally:
            svc3.close()
            store3.close()
    finally:
        svc.close()
        store.close()


def test_pre_open_quote_and_suspended_facts_skip_redundant_intraday_calls(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    intraday_calls: list[tuple[Security, date]] = []

    class _TrackedIntradayCap(_MemoryMarketCapability):
        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            intraday_calls.extend((Security(security.market, security.code), trading_date) for security in securities)
            return super().intraday_bars(securities, trading_date, deadline, stop=stop)

    cap = _TrackedIntradayCap(real_clock)
    ident = Security("SH", "600519")
    cap.daily[ident] = [
        HistoricalDailyBar(
            D2, Decimal("19.80"), Decimal("20.50"), Decimal("19.50"), Decimal("20.00"), Decimal(50000), Decimal(1000000)
        )
    ]
    cap.actions[ident] = (CorporateAction(ex_date=D3, bonus_shares_per_10=Decimal(10)),)

    resumed = Security("SZ", "000002")
    cap.daily[resumed] = [replace(cap.daily[ident][0], trading_date=D3 - timedelta(days=42))]
    t_pre = datetime.combine(D3, time(9, 20), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path / "daily_ok", cap, as_of=t_pre)
    try:
        q_pre = pit.quote(STOCK_SH, t_pre + timedelta(minutes=1))
        assert q_pre.previous_close == Decimal("10.00")
        assert q_pre.last is None
        assert pit.quote(resumed, t_pre + timedelta(minutes=1)).previous_close == Decimal("20.00")
        assert intraday_calls == []
    finally:
        svc.close()
        store.close()

    no_daily_sec = Security("SZ", "000001")
    cap.intraday[(no_daily_sec, D3)] = HistoricalIntraday(
        security=no_daily_sec,
        trading_date=D3,
        stamp=cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("12.34"),
        open_price=None,
        bars=(),
    )
    pit_fb, store_fb, svc_fb = _make_pit_market(tmp_path / "fallback", cap, as_of=t_pre)
    try:
        q_fb = pit_fb.quote(no_daily_sec, t_pre + timedelta(minutes=1))
        assert q_fb.previous_close == Decimal("12.34")
        assert intraday_calls == [(no_daily_sec, D3)]
    finally:
        svc_fb.close()
        store_fb.close()

    cached_day_sec = Security("SH", "601318")
    cap.daily[cached_day_sec] = [
        HistoricalDailyBar(
            D3, Decimal("40.00"), Decimal("41.00"), Decimal("39.50"), Decimal("40.50"), Decimal(10000), Decimal(405000)
        )
    ]
    pit_daily, store_daily, svc_daily = _make_pit_market(tmp_path / "cached_daily", cap, as_of=t_pre)
    try:
        intraday_calls.clear()
        pit_daily.cache.daily_bars_range(cached_day_sec, D3, D3, real_clock.now() + timedelta(minutes=1))
        susp_facts = pit_daily.facts_many((cached_day_sec,), t_pre + timedelta(minutes=1), fields=("suspended",))[
            cached_day_sec
        ]
        assert isinstance(susp_facts, SecurityFacts) and susp_facts.suspended is None
        assert intraday_calls == []
    finally:
        svc_daily.close()
        store_daily.close()


def test_shared_static_facts_cache_reuses_across_instances_and_clears(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    facts_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []

    class _TrackedFactsCap(_MemoryMarketCapability):
        def facts(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            facts_calls.append((tuple(Security(s.market, s.code) for s in securities), fields))
            return super().facts(securities, deadline, fields=fields, stop=stop)

    cap = _TrackedFactsCap(real_clock)
    ident_sh = Security("SH", "600519")
    ident_sz = Security("SZ", "000001")
    cap.static_facts[ident_sh] = SecurityFacts(
        STOCK_SH,
        cap._stamp(),
        True,
        False,
        False,
        listing_date=date(2001, 8, 27),
        industry="酿酒行业",
        blocks=frozenset({"上证50"}),
    )
    cap.static_facts[ident_sz] = SecurityFacts(
        Security("SZ", "000001", "平安银行"),
        cap._stamp(),
        True,
        False,
        False,
        listing_date=date(1991, 4, 3),
        industry="银行",
        blocks=frozenset({"深证成指"}),
    )
    cap.daily[ident_sh] = [
        HistoricalDailyBar(
            D3, Decimal("10.00"), Decimal("10.20"), Decimal("9.90"), Decimal("10.10"), Decimal(10000), Decimal(101000)
        )
    ]
    cap.daily[ident_sz] = [
        HistoricalDailyBar(
            D3, Decimal("10.00"), Decimal("10.20"), Decimal("9.90"), Decimal("10.10"), Decimal(10000), Decimal(101000)
        )
    ]

    store = MarketHistoryCacheStore(tmp_path)
    svc = MarketService(cap.clock, cap, source=cap.source)
    cache1 = HistoricalMarketCache(svc, store, cap.clock)
    t = datetime.combine(D3, time(10, 0), BEIJING)
    dl = t + timedelta(minutes=1)
    try:
        pit1 = PointInTimeMarketData(cache1, as_of=t, approximations=HistoricalApproximations(static_facts=True))
        pit1.facts_many((STOCK_SH,), dl, fields=("name", "listing_date", "industry", "blocks"))
        assert len(facts_calls) == 1

        f_sh = pit1.facts(STOCK_SH, dl, financial=False)
        assert f_sh.st is False
        assert f_sh.industry == "酿酒行业"
        assert len(facts_calls) == 2
        assert facts_calls[1] == ((ident_sh,), ("st",))

        f_many_st = pit1.facts_many((ident_sh, ident_sz), dl, fields=("st", "industry"))
        f_sz = f_many_st[ident_sz]
        assert isinstance(f_sz, SecurityFacts)
        assert f_sz.st is False
        assert f_sz.industry == "银行"
        assert facts_calls[2:] == [((ident_sz,), ("industry", "st"))]

        cache2 = HistoricalMarketCache(svc, store, cap.clock)
        pit2 = PointInTimeMarketData(cache2, as_of=t, approximations=HistoricalApproximations(static_facts=True))
        pit2.facts_many((STOCK_SH,), dl, fields=("name", "listing_date", "industry", "blocks"))
        f_sz2 = pit2.facts(Security("SZ", "000001"), dl, financial=False)
        assert f_sz2.st is False
        assert facts_calls[3:] == [((ident_sz,), ("name", "listing_date"))]

        cache2.clear()
        pit3 = PointInTimeMarketData(cache2, as_of=t, approximations=HistoricalApproximations(static_facts=True))
        pit3.facts_many((STOCK_SH,), dl, fields=("name", "listing_date", "industry", "blocks"))
        assert len(facts_calls) == 5
    finally:
        svc.close()
        store.close()


def test_point_in_time_history_many_batches_daily_minute_and_capital_changes(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    daily_batches: list[tuple[Security, ...]] = []
    intraday_batches: list[tuple[Security, ...]] = []
    cap_batches: list[tuple[Security, ...]] = []

    class _TrackedBatchCap(_MemoryMarketCapability):
        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDailyBars | Problem]:
            daily_batches.append(securities)
            return super().daily_bars_range(securities, start_date, end_date, deadline, stop=stop)

        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            intraday_batches.append(securities)
            return super().intraday_bars(securities, trading_date, deadline, stop=stop)

        def capital_changes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, CapitalChanges | Problem]:
            cap_batches.append(securities)
            return super().capital_changes(securities, deadline, stop=stop)

    cap = _TrackedBatchCap(real_clock)
    sec_a = Security("SH", "600519")
    sec_b = Security("SZ", "000001")
    sec_short = Security("SZ", "000002")
    for sec in (sec_a, sec_b):
        cap.daily[sec] = [
            HistoricalDailyBar(
                D1,
                Decimal("10.00"),
                Decimal("10.50"),
                Decimal("9.90"),
                Decimal("10.20"),
                Decimal(50000),
                Decimal(500000),
            ),
            HistoricalDailyBar(
                D2,
                Decimal("10.20"),
                Decimal("10.80"),
                Decimal("10.10"),
                Decimal("10.50"),
                Decimal(60000),
                Decimal(630000),
            ),
        ]
        cap.intraday[(sec, D2)] = HistoricalIntraday(
            sec, D2, cap._stamp(D2), "ohlc", Decimal("10.20"), Decimal("10.20"), _minute_bars_for_day(D2)
        )
        cap.intraday[(sec, D3)] = HistoricalIntraday(
            sec, D3, cap._stamp(D3), "ohlc", Decimal("10.50"), Decimal("10.50"), _minute_bars_for_day(D3)
        )
        cap.actions[sec] = (CorporateAction(ex_date=D3, cash_dividend_per_10=Decimal("5.00")),)
    cap.daily[sec_short] = [
        HistoricalDailyBar(
            D2, Decimal("10.00"), Decimal("10.10"), Decimal("9.90"), Decimal("10.00"), Decimal(1000), Decimal(10000)
        )
    ]

    t_at = datetime.combine(D3, time(10, 15), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=t_at)
    try:
        dl = t_at + timedelta(minutes=1)
        day_got = pit.history_many((sec_a, sec_b, sec_short), InputSpec("day", "forward", True, 2), t_at, dl)
        day_a, day_b, day_short = day_got[sec_a], day_got[sec_b], day_got[sec_short]
        assert isinstance(day_a, History) and len(day_a.bars) == 2
        assert isinstance(day_b, History) and len(day_b.bars) == 2
        assert isinstance(day_short, Problem) and day_short.code == "history_short"
        assert any(len(batch) == 3 for batch in cap_batches)
        assert any(len(batch) >= 2 for batch in daily_batches)
        assert any(len(batch) == 3 for batch in intraday_batches)

        intraday_batches.clear()
        cap_batches.clear()
        min_got = pit.history_many((sec_a, sec_b), InputSpec("30m", "forward", True, 2), t_at, dl)
        min_a, min_b = min_got[sec_a], min_got[sec_b]
        assert isinstance(min_a, History) and len(min_a.bars) == 2
        assert isinstance(min_b, History) and len(min_b.bars) == 2
        assert cap_batches == []
        assert len(intraday_batches) == 1
        assert intraday_batches[0] == (sec_a, sec_b)
    finally:
        svc.close()
        store.close()


def test_point_in_time_shares_fallback_and_host_cache_clear(tmp_path: Path, local_sessions: tuple[date, ...]) -> None:
    d1, d2, d3, d4 = local_sessions[:4]
    real_clock = _MutableClock(datetime.combine(d4 + timedelta(days=5), time(16, 0), BEIJING))
    facts_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
    cap_calls: list[tuple[Security, ...]] = []

    class _TrackedCap(_MemoryMarketCapability):
        def facts(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            facts_calls.append((securities, fields))
            return super().facts(securities, deadline, fields=fields, stop=stop)

        def capital_changes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, CapitalChanges | Problem]:
            cap_calls.append(securities)
            return super().capital_changes(securities, deadline, stop=stop)

    cap = _TrackedCap(real_clock)
    s_step = Security("SZ", "000001")
    s_fallback = Security("SH", "600519")
    s_later = Security("SZ", "000002")
    s_pre_ipo = Security("SH", "688001")
    s_etf = Security("SH", "510300")
    s_missing_fin = Security("SH", "600036")

    cap.actions[s_step] = (
        CorporateAction(
            ex_date=d1,
            circulating_shares_after=Decimal(110_000_000),
            total_shares_after=Decimal(125_000_000),
        ),
        CorporateAction(
            ex_date=d4,
            circulating_shares_after=Decimal(140_000_000),
            total_shares_after=Decimal(150_000_000),
        ),
    )
    cap.actions[s_fallback] = (CorporateAction(ex_date=d4, cash_dividend_per_10=Decimal("10.00")),)
    cap.actions[s_later] = (
        CorporateAction(
            ex_date=d4,
            circulating_shares_after=Decimal(200_000_000),
            total_shares_after=Decimal(210_000_000),
        ),
    )
    cap.actions[s_pre_ipo] = ()
    cap.actions[s_etf] = ()
    cap.actions[s_missing_fin] = ()

    cap.static_facts[s_fallback] = SecurityFacts(
        s_fallback,
        cap._stamp(),
        True,
        False,
        False,
        circulating_shares=Decimal(1_256_197_800),
        total_shares=Decimal(1_256_197_800),
        finance_stamp=cap._stamp(),
        listing_date=d1,
    )
    cap.static_facts[s_pre_ipo] = SecurityFacts(
        s_pre_ipo,
        cap._stamp(),
        True,
        False,
        False,
        circulating_shares=Decimal(400_000_000),
        total_shares=Decimal(440_000_000),
        finance_stamp=cap._stamp(),
        listing_date=d3,
    )

    store = MarketHistoryCacheStore(tmp_path, synchronous="OFF")
    svc = MarketService(cap.clock, cap, source="mem")
    cache = HistoricalMarketCache(svc, store, cap.clock)
    try:
        t_d2 = datetime.combine(d2, time(10, 30), BEIJING)
        dl_d2 = t_d2 + timedelta(minutes=1)
        usage = ApproximationUsageTracker()
        pit = PointInTimeMarketData(
            cache,
            as_of=t_d2,
            approximations=HistoricalApproximations(static_facts=False),
            usage=usage,
        )
        got_d2 = pit.facts_many(
            (s_step, s_fallback, s_later, s_pre_ipo, s_etf, s_missing_fin),
            dl_d2,
            fields=("circulating_shares", "total_shares"),
        )
        step_f, fallback_f, later_f, pre_ipo_f, etf_f, missing_fin_f = (
            got_d2[s_step],
            got_d2[s_fallback],
            got_d2[s_later],
            got_d2[s_pre_ipo],
            got_d2[s_etf],
            got_d2[s_missing_fin],
        )
        assert isinstance(step_f, SecurityFacts)
        assert step_f.circulating_shares == Decimal(110_000_000)
        assert step_f.total_shares == Decimal(125_000_000)

        assert isinstance(fallback_f, SecurityFacts)
        assert fallback_f.circulating_shares == Decimal(1_256_197_800)
        assert fallback_f.total_shares == Decimal(1_256_197_800)

        assert isinstance(later_f, SecurityFacts)
        assert later_f.circulating_shares is None
        assert later_f.total_shares is None

        assert isinstance(pre_ipo_f, SecurityFacts)
        assert pre_ipo_f.circulating_shares is None
        assert pre_ipo_f.total_shares is None

        assert isinstance(etf_f, SecurityFacts)
        assert etf_f.circulating_shares is None
        assert etf_f.total_shares is None

        assert isinstance(missing_fin_f, SecurityFacts)
        assert missing_fin_f.circulating_shares is None
        assert missing_fin_f.total_shares is None

        assert not usage.static_facts_used
        assert facts_calls == [
            ((s_fallback, s_pre_ipo, s_missing_fin), ("circulating_shares", "total_shares", "listing_date"))
        ]
        assert len(cap_calls) == 1

        t_d3 = datetime.combine(d3, time(10, 30), BEIJING)
        dl_d3 = t_d3 + timedelta(minutes=1)
        pit.set_as_of(t_d3)
        got_d3 = pit.facts_many((s_fallback, s_pre_ipo), dl_d3, fields=("circulating_shares", "total_shares"))
        pre_ipo_d3 = got_d3[s_pre_ipo]
        assert isinstance(pre_ipo_d3, SecurityFacts)
        assert pre_ipo_d3.circulating_shares == Decimal(400_000_000)
        assert pre_ipo_d3.total_shares == Decimal(440_000_000)
        assert len(facts_calls) == 1
        assert len(cap_calls) == 1

        pit2 = PointInTimeMarketData(cache, as_of=t_d3, approximations=HistoricalApproximations(static_facts=False))
        single = pit2.facts(s_fallback, dl_d3, financial=True)
        assert single.circulating_shares == Decimal(1_256_197_800)
        assert single.total_shares == Decimal(1_256_197_800)
        assert len(facts_calls) == 2
        assert facts_calls[1] == ((s_fallback,), ("name",))
        assert len(cap_calls) == 1
        assert cache.get_static_facts(s_fallback) is not None

        cache.clear()
        assert cache.get_static_facts(s_fallback) is None
        pit3 = PointInTimeMarketData(cache, as_of=t_d3, approximations=HistoricalApproximations(static_facts=False))
        got_after_clear = pit3.facts_many((s_fallback,), dl_d3, fields=("circulating_shares", "total_shares"))
        after_f = got_after_clear[s_fallback]
        assert isinstance(after_f, SecurityFacts)
        assert after_f.circulating_shares == Decimal(1_256_197_800)
        assert len(cap_calls) == 2
    finally:
        svc.close()
        store.close()


def test_pit_interval_daily_cache_slices_in_memory_and_fetches_only_uncovered_tail(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    daily_calls: list[tuple[tuple[Security, ...], date, date]] = []

    class _TrackedDailyCap(_MemoryMarketCapability):
        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDailyBars | Problem]:
            daily_calls.append((securities, start_date, end_date))
            return super().daily_bars_range(securities, start_date, end_date, deadline, stop=stop)

    cap = _TrackedDailyCap(real_clock)
    ident = Security("SH", "600519")
    cap.daily[ident] = [
        HistoricalDailyBar(
            D1, Decimal("10.00"), Decimal("10.50"), Decimal("9.90"), Decimal("10.20"), Decimal(1000), Decimal(10200)
        ),
        HistoricalDailyBar(
            D2, Decimal("10.20"), Decimal("10.80"), Decimal("10.10"), Decimal("10.50"), Decimal(1200), Decimal(12600)
        ),
        HistoricalDailyBar(
            D3, Decimal("10.50"), Decimal("11.00"), Decimal("10.40"), Decimal("10.90"), Decimal(1500), Decimal(16350)
        ),
    ]
    t = datetime.combine(D3, time(15, 0), BEIJING)
    dl = t + timedelta(minutes=1)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=t)
    try:
        r1 = pit.daily_bars_range(ident, D1, D2, dl)
        assert [b.trading_date for b in r1] == [D1, D2]
        assert daily_calls == [((ident,), D1, D2)]

        r2 = pit.daily_bars_range(ident, D2, D2, dl)
        assert [b.trading_date for b in r2] == [D2]
        assert len(daily_calls) == 1

        r3 = pit.daily_bars_range(ident, D1, D3, dl)
        assert [b.trading_date for b in r3] == [D1, D2, D3]
        assert daily_calls == [((ident,), D1, D2), ((ident,), D3, D3)]

        r4 = pit.daily_bars_range(ident, D1, D3, dl)
        assert [b.trading_date for b in r4] == [D1, D2, D3]
        assert len(daily_calls) == 2
    finally:
        svc.close()
        store.close()


def test_previous_close_is_independent_of_a_cached_day_before_the_last_ex_date(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    clock = _MutableClock(datetime.combine(D4, time(16), BEIJING))
    cap = _MemoryMarketCapability(clock)
    sec = Security("SH", "600519")
    cap.daily[sec] = [
        HistoricalDailyBar(day, *(Decimal(price),) * 4, Decimal(1000), Decimal(price * 1000))
        for day, price in ((D1, 20), (D2, 11))
    ]
    cap.actions[sec] = (CorporateAction(D2, bonus_shares_per_10=Decimal(10)),)
    cap.intraday[sec, D3] = HistoricalIntraday(
        sec, D3, cap._stamp(D3), "ohlc", Decimal(11), Decimal(11), _minute_bars_for_day(D3, [Decimal(11)] * 240)
    )
    for warm in (False, True):
        pit, store, svc = _make_pit_market(tmp_path / str(warm), cap, as_of=datetime.combine(D1, time(15), BEIJING))
        try:
            deadline = clock.now() + timedelta(minutes=1)
            if warm:
                assert pit.quote(sec, deadline).last == 20
            pit.set_as_of(datetime.combine(D3, time(10), BEIJING))
            assert pit.quote(sec, deadline).previous_close == 11
        finally:
            svc.close()
            store.close()


@pytest.mark.parametrize("first_read", ["quote", "history", "history_many"])
def test_opening_quotes_and_partial_day_do_not_require_continuous_minutes(
    tmp_path: Path, local_sessions: tuple[date, ...], first_read: str
) -> None:
    calls: list[tuple[Security, ...]] = []

    class _NoMinutes(_MemoryMarketCapability):
        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            calls.append(securities)
            return {sec: Problem("read_failed", "历史分时响应为空。", subject=sec) for sec in securities}

    cap = _NoMinutes(_MutableClock(datetime(2026, 12, 26, 16, tzinfo=BEIJING)))
    matched = Security("SH", "600519")
    missing = Security("SZ", "000001")
    for sec in (matched, missing):
        cap.daily[sec] = [
            HistoricalDailyBar(D2, *(Decimal(10),) * 4, Decimal(1000), Decimal(10000)),
            HistoricalDailyBar(
                D3, Decimal("10.20"), Decimal(11), Decimal(9), Decimal(11), Decimal(9000), Decimal(95000)
            ),
        ]
    cap.opening_auctions_data[matched, D3] = HistoricalOpeningAuction(
        matched, D3, cap._stamp(D3), price=Decimal("10.19"), matched_shares=500, unmatched_shares=-25
    )
    cap.opening_auctions_data[missing, D3] = HistoricalOpeningAuction(
        missing, D3, cap._stamp(D3), price=None, matched_shares=None
    )
    at = datetime.combine(D3, time(9, 30, 59), BEIJING)
    deadline = at + timedelta(minutes=2)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        spec = InputSpec("day", "none", True, 1)
        if first_read == "history":
            assert pit.history(matched, spec, at, deadline).bars[-1].open == Decimal("10.19")
        if first_read == "history_many":
            first = pit.history_many((matched, missing), spec, at, deadline)[matched]
            assert isinstance(first, History) and first.bars[-1].amount == Decimal(5095)
        quotes = pit.quote_many((matched, missing), deadline, fields=("open", "auction_amount", "change_rate"))
        quote = quotes[matched]
        assert isinstance(quote, Quote)
        assert quote.open == quote.high == quote.low == quote.last == Decimal("10.19")
        assert quote.volume_shares == 500 and quote.amount == quote.auction_amount == Decimal(5095)
        assert quote.change_rate == Decimal("0.019") and quote.auction_unmatched_ratio == Decimal("-0.05")
        match = pit.open_auction_matching_snapshot(matched, at, deadline)
        assert (match.price, match.volume_shares) == (quote.open, 500)
        empty = quotes[missing]
        assert isinstance(empty, Quote) and empty.open is None and empty.last is None
        empty_match = pit.open_auction_matching_snapshot(missing, at, deadline)
        assert empty_match.price is None and empty_match.volume_shares is None and empty_match.problem is None
        histories = pit.history_many((matched, missing), spec, at, deadline)
        current = histories[matched]
        prior = histories[missing]
        assert isinstance(current, History) and current.bars[-1].close == quote.open
        assert isinstance(prior, History) and prior.bars[-1].start.date() == D2
        assert pit.history(matched, spec, at, deadline).bars == current.bars
        assert calls == []
        pit.set_as_of(datetime.combine(D3, time(9, 31), BEIJING))
        after = pit.quote_many((matched,), deadline, fields=("last",))[matched]
        assert isinstance(after, Problem) and after.code == "read_failed"
        assert calls == [(matched,)]
    finally:
        svc.close()
        store.close()


def test_opening_match_with_only_volume_never_borrows_intraday_open(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    cap = _MemoryMarketCapability(_MutableClock(datetime(2026, 12, 26, 16, tzinfo=BEIJING)))
    sec = Security("SH", "600519")
    cap.opening_auctions_data[sec, D3] = HistoricalOpeningAuction(sec, D3, cap._stamp(D3), matched_shares=300)
    cap.intraday[sec, D3] = HistoricalIntraday(sec, D3, cap._stamp(D3), "ohlc", Decimal(10), Decimal("10.30"), ())
    at = datetime.combine(D3, time(9, 25), BEIJING)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        quote = pit.quote_many((sec,), at + timedelta(minutes=1), fields=("open", "auction_amount"))[sec]
        assert isinstance(quote, Quote) and quote.open is None and quote.auction_amount is None
        assert quote.volume_shares == 300
        snapshot = pit.open_auction_matching_snapshot(sec, at, at + timedelta(minutes=1))
        assert snapshot.price is None and snapshot.volume_shares == 300
    finally:
        svc.close()
        store.close()


def test_opening_volume_only_batch_never_uses_future_minute(tmp_path: Path, local_sessions: tuple[date, ...]) -> None:
    calls: list[tuple[Security, ...]] = []

    class _TrackedMinutes(_MemoryMarketCapability):
        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            calls.append(securities)
            return super().intraday_bars(securities, trading_date, deadline, stop=stop)

    cap = _TrackedMinutes(_MutableClock(datetime(2026, 12, 26, 16, tzinfo=BEIJING)))
    secs = (Security("SH", "600519"), Security("SZ", "000001"))
    for sec in secs:
        cap.opening_auctions_data[sec, D3] = HistoricalOpeningAuction(
            sec, D3, cap._stamp(D3), matched_shares=300, unmatched_shares=-30
        )
        cap.intraday[sec, D3] = HistoricalIntraday(
            sec,
            D3,
            cap._stamp(D3),
            "tick_series",
            Decimal(10),
            None,
            _minute_bars_for_day(D3, [Decimal("10.50")] * 240, kind="tick_series")[:1],
        )
    cap.intraday[secs[0], D3] = replace(cap.intraday[secs[0], D3], open_price=Decimal("10.20"))
    at = datetime.combine(D3, time(9, 25), BEIJING)
    deadline = at + timedelta(minutes=10)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=at)
    pit._intraday_cache = LruCache(1)
    try:
        ratio = pit.quote_many(secs, deadline, fields=("auction_unmatched_ratio",))[secs[0]]
        assert isinstance(ratio, Quote) and ratio.auction_unmatched_ratio == Decimal("-0.1")
        assert calls == []
        quotes = pit.quote_many(secs, deadline, fields=("open", "auction_amount"))
        assert calls == []
        for quote in quotes.values():
            assert isinstance(quote, Quote) and quote.open is None and quote.auction_amount is None
            assert quote.volume_shares == 300
        pit.set_as_of(at.replace(minute=31))
        after = pit.quote_many(secs, deadline, fields=("last",))[secs[1]]
        assert isinstance(after, Quote) and after.last == Decimal("10.50")
        assert calls == [secs]
    finally:
        svc.close()
        store.close()


def test_pit_quote_many_strict_field_pruning_eod_fast_path_and_route_a_open(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    calls: dict[str, list[tuple[Security, ...]]] = {
        "intraday": [],
        "daily": [],
        "capital": [],
        "auction": [],
        "flow": [],
    }

    class _TrackedCap(_MemoryMarketCapability):
        def intraday_bars(self, securities, trading_date, deadline, *, stop=None):
            calls["intraday"].append(securities)
            return super().intraday_bars(securities, trading_date, deadline, stop=stop)

        def daily_bars_range(self, securities, start_date, end_date, deadline, *, stop=None):
            calls["daily"].append(securities)
            return super().daily_bars_range(securities, start_date, end_date, deadline, stop=stop)

        def capital_changes(self, securities, deadline, *, stop=None):
            calls["capital"].append(securities)
            return super().capital_changes(securities, deadline, stop=stop)

        def opening_auctions(self, securities, trading_date, deadline, *, stop=None):
            calls["auction"].append(securities)
            return super().opening_auctions(securities, trading_date, deadline, stop=stop)

        def daily_money_flows(self, securities, start_date, end_date, deadline, *, stop=None):
            calls["flow"].append(securities)
            return super().daily_money_flows(securities, start_date, end_date, deadline, stop=stop)

    cap = _TrackedCap(real_clock)
    sec_old_div = Security("SH", "600519")
    sec_ex_today = Security("SZ", "000001")
    for sec in (sec_old_div, sec_ex_today):
        cap.intraday[(sec, D3)] = HistoricalIntraday(
            sec,
            D3,
            cap._stamp(D3),
            "ohlc",
            Decimal("20.00"),
            Decimal("10.40"),
            _minute_bars_for_day(D3, [Decimal("10.40")] * 240, kind="ohlc", vol_per_min=Decimal(100)),
        )
        cap.daily[sec] = [
            HistoricalDailyBar(
                D2,
                Decimal("19.80"),
                Decimal("20.50"),
                Decimal("19.50"),
                Decimal("20.00"),
                Decimal(50000),
                Decimal(1000000),
            ),
            HistoricalDailyBar(
                D3,
                Decimal("10.40"),
                Decimal("10.80"),
                Decimal("10.20"),
                Decimal("10.75"),
                Decimal(60000),
                Decimal(645000),
            ),
        ]
    cap.actions[sec_old_div] = (CorporateAction(ex_date=date(2022, 6, 1), cash_dividend_per_10=Decimal("5.00")),)
    cap.actions[sec_ex_today] = (CorporateAction(ex_date=D3, bonus_shares_per_10=Decimal(10)),)
    cap.opening_auctions_data[(sec_old_div, D3)] = HistoricalOpeningAuction(
        sec_old_div,
        D3,
        cap._stamp(D3),
        price=Decimal("10.39"),
        matched_shares=5000,
        unmatched_shares=-1500,
    )
    cap.money_flows[sec_old_div] = [HistoricalDailyMoneyFlow(D3, Decimal(550000))]

    t_1015 = datetime.combine(D3, time(10, 15), BEIJING)
    dl = t_1015 + timedelta(minutes=1)
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=t_1015)
    try:
        q_last = pit.quote_many((sec_old_div, sec_ex_today), dl, fields=("last",))
        q_last_old = q_last[sec_old_div]
        assert isinstance(q_last_old, Quote) and q_last_old.last == Decimal("10.42")
        assert calls["auction"] == []
        assert calls["flow"] == []
        assert calls["capital"] == []
        assert calls["daily"] == []

        q_prev = pit.quote_many((sec_old_div, sec_ex_today), dl, fields=("last", "previous_close"))
        q_prev_old = q_prev[sec_old_div]
        q_prev_ex = q_prev[sec_ex_today]
        assert isinstance(q_prev_old, Quote) and q_prev_old.previous_close == Decimal("20.00")
        assert isinstance(q_prev_ex, Quote) and q_prev_ex.previous_close == Decimal("10.00")
        assert calls["daily"] == [(sec_ex_today,)]
        assert calls["auction"] == []
        assert calls["flow"] == []

        q_auc = pit.quote_many(
            (sec_old_div,),
            dl,
            fields=("open", "auction_amount", "auction_unmatched_amount", "auction_unmatched_ratio"),
        )[sec_old_div]
        assert isinstance(q_auc, Quote)
        assert q_auc.open == Decimal("10.39")
        assert q_auc.auction_amount == Decimal("51950.00")
        assert q_auc.auction_unmatched_amount == Decimal("-15585.00")
        assert q_auc.auction_unmatched_ratio == Decimal("-0.3")
    finally:
        svc.close()
        store.close()

    for bucket in calls.values():
        bucket.clear()
    t_1500 = datetime.combine(D3, time(15, 0), BEIJING)
    pit_eod, store_eod, svc_eod = _make_pit_market(tmp_path / "eod", cap, as_of=t_1500)
    try:
        q_eod = pit_eod.quote_many(
            (sec_old_div, sec_ex_today),
            t_1500 + timedelta(minutes=1),
            fields=("last", "open", "high", "low", "volume_shares"),
        )
        q_eod_old = q_eod[sec_old_div]
        assert isinstance(q_eod_old, Quote)
        assert q_eod_old.last == Decimal("10.75")
        assert q_eod_old.volume_shares == Decimal(60000)
        assert calls["intraday"] == []
        assert calls["auction"] == []
        assert calls["flow"] == []
        assert calls["capital"] == []
    finally:
        svc_eod.close()
        store_eod.close()


def test_pit_facts_many_requires_visible_activity_and_batches_etf_limit_ratios(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    quote_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
    facts_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
    auction_calls: list[tuple[Security, ...]] = []
    intraday_calls: list[tuple[Security, ...]] = []

    class _TrackedEtfCap(_MemoryMarketCapability):
        def quotes(self, securities, deadline, *, fields, stop=None):
            quote_calls.append((securities, fields))
            return super().quotes(securities, deadline, fields=fields, stop=stop)

        def facts(self, securities, deadline, *, fields, stop=None):
            facts_calls.append((securities, fields))
            return super().facts(securities, deadline, fields=fields, stop=stop)

        def opening_auctions(self, securities, trading_date, deadline, *, stop=None):
            auction_calls.append(securities)
            return super().opening_auctions(securities, trading_date, deadline, stop=stop)

        def intraday_bars(self, securities, trading_date, deadline, *, stop=None):
            intraday_calls.append(securities)
            return super().intraday_bars(securities, trading_date, deadline, stop=stop)

    cap = _TrackedEtfCap(real_clock)
    for etf, upper, lower, prev_c in (
        (ETF_SH, Decimal("2.200"), Decimal("1.800"), Decimal("2.000")),
        (ETF_STAR, Decimal("1.200"), Decimal("0.800"), Decimal("1.000")),
    ):
        ident = Security(etf.market, etf.code)
        cap.daily[ident] = [
            HistoricalDailyBar(D2, prev_c, prev_c, prev_c, prev_c, Decimal(10000), prev_c * Decimal(10000)),
            HistoricalDailyBar(D3, prev_c, prev_c, prev_c, prev_c, Decimal(10000), prev_c * Decimal(10000)),
        ]
        cap.static_facts[ident] = SecurityFacts(
            etf,
            cap._stamp(),
            False,
            False,
            False,
            exchange_traded_etf=True,
            upper_limit=upper,
            lower_limit=lower,
        )
        cap.live_quotes[ident] = Quote(
            etf,
            cap._stamp(),
            prev_c,
            prev_c,
            prev_c,
            Decimal(0),
            (),
            (),
            None,
            prev_c,
            Decimal(1000),
            prev_c * Decimal(1000),
            prev_c,
            (),
        )

    t = datetime.combine(D3, time(10, 0), BEIJING)
    pit, store, svc = _make_pit_market(
        tmp_path,
        cap,
        as_of=t,
        approximations=HistoricalApproximations(static_facts=True),
    )
    try:
        got = pit.facts_many(
            (ETF_SH, ETF_STAR),
            t + timedelta(minutes=1),
            fields=("upper_limit", "lower_limit", "suspended"),
        )
        f_sh = got[Security("SH", "510300")]
        f_star = got[Security("SH", "588000")]
        assert isinstance(f_sh, SecurityFacts) and (f_sh.upper_limit, f_sh.lower_limit) == (
            Decimal("2.200"),
            Decimal("1.800"),
        )
        assert isinstance(f_star, SecurityFacts) and (f_star.upper_limit, f_star.lower_limit) == (
            Decimal("1.200"),
            Decimal("0.800"),
        )
        assert f_sh.suspended is None and f_star.suspended is None
        assert auction_calls == intraday_calls == [(Security("SH", "510300"), Security("SH", "588000"))]
        assert len(facts_calls) == 1 and len(facts_calls[0][0]) == 2
        assert len(quote_calls) == 1 and len(quote_calls[0][0]) == 2
    finally:
        svc.close()
        store.close()


@pytest.mark.parametrize("first_read", ["single", "batch", "settlement"])
def test_capital_snapshot_refreshes_only_expired_members_before_ex_date_settlement(
    tmp_path: Path, local_sessions: tuple[date, ...], monkeypatch: pytest.MonkeyPatch, first_read: str
) -> None:
    from tradedag.backtest.metrics import settle_pre_open_corporate_actions
    from tradedag.trading.ledger.state import LedgerState
    from tradedag.trading.models import FeeRule, Lot

    clock = _MutableClock(datetime.combine(D1, time(16), BEIJING))
    cap = _MemoryMarketCapability(clock)
    stale = Security("SH", "600519")
    fresh = Security("SZ", "000001")
    cap.daily[stale] = [HistoricalDailyBar(D1, *(Decimal(20),) * 4, Decimal(1000), Decimal(20000))]
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=datetime.combine(D1, time(9), BEIJING))
    try:
        pit.cache.capital_changes(stale, clock.now() + timedelta(minutes=1))
        clock.set(datetime.combine(D4, time(16), BEIJING))
        dividend = CorporateAction(D2, cash_dividend_per_10=Decimal(2), bonus_shares_per_10=Decimal(10))
        later = CorporateAction(D3, cash_dividend_per_10=Decimal(1))
        cap.actions[stale] = (dividend, later)
        source_reads = MagicMock(wraps=cap.capital_changes)
        store_reads = MagicMock(wraps=store.get_capital_changes_many)
        monkeypatch.setattr(cap, "capital_changes", source_reads)
        monkeypatch.setattr(store, "get_capital_changes_many", store_reads)
        deadline = clock.now() + timedelta(minutes=1)
        first = pit.capital_changes_many((stale, fresh), deadline)
        assert all(isinstance(item, CapitalChanges) and not item.actions for item in first.values())
        assert pit.capital_changes(stale, deadline).actions == ()
        assert [call.args[0] for call in source_reads.call_args_list] == [(fresh,)]

        pit.set_as_of(datetime.combine(D2, time(9), BEIJING))
        if first_read == "single":
            assert pit.capital_changes(stale, deadline).actions == (dividend,)
        if first_read == "batch":
            current = pit.capital_changes_many((stale, fresh), deadline)[stale]
            assert isinstance(current, CapitalChanges) and current.actions == (dividend,)
        ledger = LedgerState(clock, account_fee_rule=FeeRule(*(Decimal(0),) * 6))
        ledger.add_unit(UnitConfig("u1", 5), unit_id="u1", initial_cash=Decimal(100000))
        position = PositionKey("u1", stale)
        ledger.add_lot(Lot("overnight", position, D1, 1000, Decimal(20000), Decimal(5), None))
        ledger.add_lot(Lot("today", position, D2, 1000, Decimal(9900), Decimal(5), None))
        records = settle_pre_open_corporate_actions(ledger, pit, D2)
        assert [(r.base_shares, r.added_shares, r.cash_payout) for r in records] == [(1000, 1000, Decimal(200))]
        assert [(lot.trading_date, lot.remaining_shares) for lot in ledger.lots()] == [(D1, 2000), (D2, 1000)]
        assert pit.quote(stale, deadline).previous_close == Decimal("9.90")
        for day, expected in ((D3, (dividend, later)), (D4, (dividend, later)), (D1, ())):
            pit.set_as_of(datetime.combine(day, time(9), BEIJING))
            assert pit.capital_changes(stale, deadline).actions == expected
            assert pit.capital_changes(fresh, deadline).actions == ()
        assert [call.args[0] for call in source_reads.call_args_list] == [(fresh,), (stale,)]
        assert [call.args[2] for call in store_reads.call_args_list] == [(stale, fresh), (stale,)]
    finally:
        svc.close()
        store.close()


def test_failed_capital_refresh_never_returns_stale_success_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _MutableClock(datetime.combine(D1, time(16), BEIJING))
    cap = _MemoryMarketCapability(clock)
    sec = Security("SH", "600519")
    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=datetime.combine(D1, time(9), BEIJING))
    try:
        assert pit.capital_changes(sec, clock.now() + timedelta(minutes=1)).actions == ()
        clock.set(datetime.combine(D3, time(16), BEIJING))
        pit.set_as_of(datetime.combine(D2, time(9), BEIJING))
        deadline = clock.now() + timedelta(minutes=1)
        failure = Problem("read_failed", "权益记录读取失败", subject=sec)
        with monkeypatch.context() as patch:
            patch.setattr(cap, "capital_changes", MagicMock(return_value={sec: failure}))
            assert pit.capital_changes_many((sec,), deadline)[sec] == failure
            with pytest.raises(Rejected, match="权益记录读取失败"):
                pit.capital_changes(sec, deadline)
        cap.actions[sec] = (CorporateAction(D2, cash_dividend_per_10=Decimal(2)),)
        assert pit.capital_changes(sec, deadline).actions == cap.actions[sec]
    finally:
        svc.close()
        store.close()


def test_pit_prefix_cache_and_metrics_eod_daily_and_settlement_batching(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    from tradedag.backtest.metrics import BacktestValuationTracker, settle_pre_open_corporate_actions
    from tradedag.trading.ledger.state import LedgerState
    from tradedag.trading.models import FeeRule, Lot, UnitConfig

    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap_calls: list[tuple[Security, ...]] = []
    intraday_calls: list[tuple[Security, ...]] = []
    auction_calls: list[tuple[Security, ...]] = []

    class _TrackedCap(_MemoryMarketCapability):
        def capital_changes(self, securities, deadline, *, stop=None):
            cap_calls.append(securities)
            return super().capital_changes(securities, deadline, stop=stop)

        def intraday_bars(self, securities, trading_date, deadline, *, stop=None):
            intraday_calls.append(securities)
            return super().intraday_bars(securities, trading_date, deadline, stop=stop)

        def opening_auctions(self, securities, trading_date, deadline, *, stop=None):
            auction_calls.append(securities)
            return super().opening_auctions(securities, trading_date, deadline, stop=stop)

    cap = _TrackedCap(real_clock)
    sec1 = Security("SH", "600519")
    sec2 = Security("SZ", "000001")
    prices = [Decimal("10.00") + Decimal((i * 7) % 19 - 9) * Decimal("0.01") for i in range(240)]
    bars = _minute_bars_for_day(D3, prices, kind="ohlc", vol_per_min=Decimal(500))
    cap.intraday[(sec1, D3)] = HistoricalIntraday(
        sec1, D3, cap._stamp(D3), "ohlc", Decimal("10.00"), Decimal("10.00"), bars
    )
    cap.daily[sec1] = [
        HistoricalDailyBar(
            D2, Decimal("10.00"), Decimal("10.10"), Decimal("9.90"), Decimal("10.00"), Decimal(10000), Decimal(100000)
        ),
        HistoricalDailyBar(
            D3, Decimal("10.00"), Decimal("10.50"), Decimal("9.80"), Decimal("10.35"), Decimal(20000), Decimal(207000)
        ),
    ]
    cap.daily[sec2] = [
        HistoricalDailyBar(
            D2, Decimal("20.00"), Decimal("20.10"), Decimal("19.90"), Decimal("20.00"), Decimal(10000), Decimal(200000)
        ),
        HistoricalDailyBar(
            D3, Decimal("20.00"), Decimal("20.50"), Decimal("19.80"), Decimal("20.40"), Decimal(20000), Decimal(408000)
        ),
    ]
    cap.actions[sec1] = (CorporateAction(ex_date=D3, cash_dividend_per_10=Decimal("2.00")),)
    cap.actions[sec2] = ()

    pit, store, svc = _make_pit_market(tmp_path, cap, as_of=datetime.combine(D3, time(9, 0), BEIJING))
    try:
        ledger = LedgerState(
            real_clock,
            account_fee_rule=FeeRule(
                Decimal("0.0003"), Decimal(5), Decimal("0.0005"), Decimal("0.00001"), Decimal("0.0003"), Decimal(5)
            ),
        )
        ledger.add_unit(UnitConfig("u1", 5), unit_id="u1", initial_cash=Decimal(100000))
        ledger.add_lot(Lot("lot-1", PositionKey("u1", sec1), D2, 1000, Decimal("10000.00"), Decimal("5.00"), None))
        ledger.add_lot(Lot("lot-2", PositionKey("u1", sec2), D2, 500, Decimal("10000.00"), Decimal("5.00"), None))

        divs = settle_pre_open_corporate_actions(ledger, pit, D3)
        assert len(divs) == 1 and divs[0].cash_payout == Decimal("200.00")
        assert cap_calls == [(sec1, sec2)]

        tracker = BacktestValuationTracker()
        px1 = tracker.resolve_eod_valuation_price(
            ledger=ledger, pit_market=pit, unit_id="u1", security=sec1, trading_date=D3
        )
        px2 = tracker.resolve_eod_valuation_price(
            ledger=ledger, pit_market=pit, unit_id="u1", security=sec2, trading_date=D3
        )
        assert px1 == Decimal("10.35") and px2 == Decimal("20.40")
        assert intraday_calls == []
        assert auction_calls == []

        for minute_offset in (1, 2, 10, 60, 120):
            t_check = datetime.combine(D3, time(9, 30), BEIJING) + timedelta(minutes=minute_offset)
            pit.set_as_of(t_check)
            q = pit.quote_many(
                (sec1,), t_check + timedelta(minutes=1), fields=("last", "high", "low", "volume_shares")
            )[sec1]
            assert isinstance(q, Quote)
            expected_slice = bars[:minute_offset]
            assert q.last == expected_slice[-1].close
            assert q.high == max(max(b.high for b in expected_slice), expected_slice[0].open)
            assert q.low == min(min(b.low for b in expected_slice), expected_slice[0].open)
            assert q.volume_shares == sum(
                (b.volume_shares for b in expected_slice if b.volume_shares is not None), Decimal(0)
            )
    finally:
        svc.close()
        store.close()


def test_pit_hot_start_single_day_read_on_exhausted_ipo_does_not_poison_history(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    ipo_sessions = tuple(day for day in local_sessions if date(2026, 9, 1) <= day <= date(2026, 11, 30))[:16]
    assert len(ipo_sessions) == 16
    target_day = ipo_sessions[-1]
    earlier_day = ipo_sessions[3]
    real_clock = _MutableClock(datetime(2026, 12, 31, 16, 0, tzinfo=BEIJING))
    sec_ipo = Security("SH", "688801")

    class _ExhaustedIpoCap(_MemoryMarketCapability):
        def __init__(self, clock: _MutableClock) -> None:
            super().__init__(clock)
            self.daily_calls = 0
            self.flow_calls = 0

        def daily_bars_range(self, securities, start_date, end_date, deadline, *, stop=None):
            del deadline, stop
            self.daily_calls += 1
            out: dict[Security, HistoricalDailyBars | Problem] = {}
            for sec in securities:
                all_bars = tuple(self.daily.get(sec, ()))
                actual_start = min(start_date, all_bars[0].trading_date) if all_bars else start_date
                actual_end = max(end_date, all_bars[-1].trading_date) if all_bars else end_date
                out[sec] = HistoricalDailyBars(
                    sec,
                    actual_start,
                    actual_end,
                    self._stamp(actual_end),
                    all_bars,
                    exhausted_start=True,
                )
            return out

        def daily_money_flows(self, securities, start_date, end_date, deadline, *, stop=None):
            del deadline, stop
            self.flow_calls += 1
            out: dict[Security, HistoricalDailyMoneyFlows | Problem] = {}
            for sec in securities:
                all_flows = tuple(self.money_flows.get(sec, ()))
                actual_start = min(start_date, all_flows[0].trading_date) if all_flows else start_date
                actual_end = max(end_date, all_flows[-1].trading_date) if all_flows else end_date
                out[sec] = HistoricalDailyMoneyFlows(
                    sec,
                    actual_start,
                    actual_end,
                    self._stamp(actual_end),
                    all_flows,
                    exhausted_start=True,
                )
            return out

    cap = _ExhaustedIpoCap(real_clock)
    cap.daily[sec_ipo] = [
        HistoricalDailyBar(
            day,
            Decimal("50.00") + Decimal(idx),
            Decimal("51.00") + Decimal(idx),
            Decimal("49.00") + Decimal(idx),
            Decimal("50.50") + Decimal(idx),
            Decimal(10000 + idx * 100),
            Decimal(500000 + idx * 10000),
        )
        for idx, day in enumerate(ipo_sessions)
    ]
    cap.money_flows[sec_ipo] = [
        HistoricalDailyMoneyFlow(day, Decimal(1000 + idx * 100)) for idx, day in enumerate(ipo_sessions)
    ]
    cap.actions[sec_ipo] = ()
    cap.intraday[(sec_ipo, target_day)] = HistoricalIntraday(
        sec_ipo,
        target_day,
        cap._stamp(target_day),
        "ohlc",
        Decimal("64.50"),
        Decimal("65.00"),
        _minute_bars_for_day(target_day, [Decimal("65.00")] * 240, kind="ohlc", vol_per_min=Decimal(100)),
    )
    cap.intraday[(sec_ipo, earlier_day)] = HistoricalIntraday(
        sec_ipo,
        earlier_day,
        cap._stamp(earlier_day),
        "ohlc",
        Decimal("52.50"),
        Decimal("53.00"),
        _minute_bars_for_day(earlier_day, [Decimal("53.00")] * 240, kind="ohlc", vol_per_min=Decimal(100)),
    )
    cap.opening_auctions_data[(sec_ipo, target_day)] = HistoricalOpeningAuction(
        sec_ipo,
        target_day,
        cap._stamp(target_day),
        price=Decimal("65.00"),
        matched_shares=2000,
        unmatched_shares=-200,
    )

    t_pre_open = datetime.combine(target_day, time(9, 29, 1), BEIJING)
    dl = t_pre_open + timedelta(minutes=1)
    t_target_eod = datetime.combine(target_day, time(15, 0), BEIJING)
    t_earlier_eod = datetime.combine(earlier_day, time(15, 0), BEIJING)
    spec_11 = InputSpec(period="day", adjustment="none", window=11, include_in_progress=False)
    spec_30 = InputSpec(period="day", adjustment="none", window=30, include_in_progress=False)

    pit_cold, store_cold, svc_cold = _make_pit_market(tmp_path, cap, as_of=t_pre_open)
    try:
        facts_cold = pit_cold.facts_many((sec_ipo,), dl, fields=("suspended",))[sec_ipo]
        assert isinstance(facts_cold, SecurityFacts) and facts_cold.suspended is False
        hist_cold = pit_cold.history_many((sec_ipo,), spec_11, t_pre_open, dl)[sec_ipo]
        assert isinstance(hist_cold, History) and len(hist_cold.bars) == 11
        pit_cold.set_as_of(t_target_eod)
        q_flow_cold = pit_cold.quote_many((sec_ipo,), t_target_eod + timedelta(minutes=1), fields=("main_net_inflow",))[
            sec_ipo
        ]
        assert isinstance(q_flow_cold, Quote) and q_flow_cold.main_net_inflow == Decimal(2500)
        pit_cold.set_as_of(t_earlier_eod)
        q_flow_early_cold = pit_cold.quote_many(
            (sec_ipo,),
            t_earlier_eod + timedelta(minutes=1),
            fields=("main_net_inflow",),
        )[sec_ipo]
        assert isinstance(q_flow_early_cold, Quote) and q_flow_early_cold.main_net_inflow == Decimal(1300)
    finally:
        svc_cold.close()
        store_cold.close()

    cap.daily_calls = 0
    cap.flow_calls = 0
    pit_hot, store_hot, svc_hot = _make_pit_market(tmp_path, cap, as_of=t_pre_open)
    try:
        facts_hot = pit_hot.facts_many((sec_ipo,), dl, fields=("suspended",))[sec_ipo]
        assert isinstance(facts_hot, SecurityFacts) and facts_hot.suspended is False
        q_auc_hot = pit_hot.quote_many((sec_ipo,), dl, fields=("open", "auction_amount"))[sec_ipo]
        assert isinstance(q_auc_hot, Quote)
        assert q_auc_hot.open == Decimal("65.00")

        hist_hot = pit_hot.history_many((sec_ipo,), spec_11, t_pre_open, dl)[sec_ipo]
        assert isinstance(hist_hot, History) and len(hist_hot.bars) == 11
        assert [b.start.date() for b in hist_hot.bars] == list(ipo_sessions[-12:-1])

        short_hot = pit_hot.history_many((sec_ipo,), spec_30, t_pre_open, dl)[sec_ipo]
        assert isinstance(short_hot, Problem) and short_hot.code == "history_short"

        pit_hot.set_as_of(t_target_eod)
        q_flow_hot = pit_hot.quote_many((sec_ipo,), t_target_eod + timedelta(minutes=1), fields=("main_net_inflow",))[
            sec_ipo
        ]
        assert isinstance(q_flow_hot, Quote) and q_flow_hot.main_net_inflow == Decimal(2500)

        pit_hot.set_as_of(t_earlier_eod)
        q_flow_early_hot = pit_hot.quote_many(
            (sec_ipo,),
            t_earlier_eod + timedelta(minutes=1),
            fields=("main_net_inflow",),
        )[sec_ipo]
        assert isinstance(q_flow_early_hot, Quote) and q_flow_early_hot.main_net_inflow == Decimal(1300)

        assert cap.daily_calls == 0
        assert cap.flow_calls == 0
    finally:
        svc_hot.close()
        store_hot.close()


def test_pre_reform_closing_evidence_and_approximation_isolation(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    real_clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = _MemoryMarketCapability(real_clock)
    at = datetime.combine(D3, time(9, 29, 1), BEIJING)
    deadline = at + timedelta(minutes=2)
    rows = (
        ("16.85", "18.35", "18.09"),
        ("3.82", "4.20", "4.20"),
        ("41.47", "44.74", "44.30"),
        ("67.28", "73.80", "72.74"),
        ("27.43", "30.10", "29.31"),
        ("14.21", "15.35", "15.23"),
        ("32.24", "35.10", "34.24"),
        ("10.00", "10.75", "10.75"),
        ("10.00", "10.50", "10.50"),
    )
    securities = tuple(Security("SH", f"60000{index}") for index in range(len(rows)))
    for sec, (previous, high, close) in zip(securities, rows, strict=True):
        cap.daily[sec] = [
            HistoricalDailyBar(D1, *[Decimal(previous)] * 4, Decimal(1000), None),
            HistoricalDailyBar(
                D2, Decimal(previous), Decimal(high), Decimal(previous), Decimal(close), Decimal(1000), None
            ),
        ]
        cap.static_facts[sec] = SecurityFacts(
            sec,
            cap._stamp(),
            True,
            sec in (securities[1], securities[-1]),
            False,
            finance_stamp=cap._stamp(),
            listing_date=date(2002, 1, 1),
        )
    strict, store, service = _make_pit_market(tmp_path, cap, as_of=at)
    usage = ApproximationUsageTracker()
    approximate = PointInTimeMarketData(
        HistoricalMarketCache(service, store, real_clock),
        as_of=at,
        approximations=HistoricalApproximations(static_facts=True),
        usage=usage,
    )
    try:
        native = strict.limit_events((D2,), at, deadline)
        for market in (strict, approximate, strict):
            batch = market.supplement_limit_events_many(securities, native, at, deadline)
            for index in (0, 2, 3, 4, 5, 6):
                result = batch[securities[index]]
                assert result.events == (LimitEvent(securities[index], D2, "unsealed"),)
                assert result.stamp.limit_basis[0].method == "below_high"
                assert result.complete_days == frozenset()
            resolved = batch[securities[1]]
            assert resolved.events == (LimitEvent(securities[1], D2, "sealed"),)
            basis = resolved.stamp.limit_basis[0]
            assert basis.method == "rule" and basis.ratio == Decimal("0.10")
            assert basis.upper_limit == Decimal("4.20")
            assert not batch[securities[-2]].closing_problems, batch[securities[-2]].closing_problems[0][1].message
            assert batch[securities[-2]].stamp.limit_basis[0].method == "excluded"
            candidate = batch[securities[-1]]
            if market is strict:
                assert candidate.events == ()
                assert "风险警示状态" in candidate.closing_problems[0][1].message
            else:
                assert candidate.events == (LimitEvent(securities[-1], D2, "sealed"),)
                assert candidate.stamp.limit_basis[0].upper_limit == Decimal("10.50")
                assert candidate.stamp.limit_basis[0].method == "static"
                assert usage.snapshot().static_facts_count == 1
    finally:
        service.close()
        store.close()


@pytest.mark.parametrize(
    ("previous", "low", "close", "historical_st", "expected"),
    [
        ("10", "9.30", "10.50", None, "unsealed"),
        ("10", "8.99", "10.25", None, None),
        ("10", "10", "11.01", None, None),
        ("10", "10", "11", True, None),
        ("0.10", "0.10", "0.11", None, "sealed"),
    ],
)
def test_pre_reform_closing_range_respects_historical_rules_and_tick_rounding(
    tmp_path: Path,
    local_sessions: tuple[date, ...],
    previous: str,
    low: str,
    close: str,
    historical_st: bool | None,
    expected: str | None,
) -> None:
    class WithHistoricalStatus(_MemoryMarketCapability):
        def historical_price_limits(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalPriceLimits | Problem]:
            if historical_st is None:
                return {}
            return {
                STOCK_SH: HistoricalPriceLimits(STOCK_SH, trading_date, self._stamp(trading_date), st=historical_st)
            }

    cap = WithHistoricalStatus(_MutableClock(datetime(2026, 12, 26, 16, tzinfo=BEIJING)))
    cap.static_facts[STOCK_SH] = SecurityFacts(
        STOCK_SH, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2001, 1, 1)
    )
    cap.daily[STOCK_SH] = [
        HistoricalDailyBar(D1, *[Decimal(previous)] * 4, Decimal(1000), None),
        HistoricalDailyBar(D2, Decimal(previous), Decimal(close), Decimal(low), Decimal(close), Decimal(1000), None),
    ]
    at = datetime.combine(D3, time(9, 29), BEIJING)
    pit, store, service = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        native = LimitEvents(cap._stamp(D2), frozenset(), (), (D2,))
        result = pit.supplement_limit_events(STOCK_SH, native, at, at + timedelta(minutes=1))
        if expected is None:
            assert not result.events and "超出" in result.closing_problems[0][1].message
        else:
            assert result.events[0].status == expected
            basis = result.stamp.limit_basis[0]
            assert basis.ratio is None
            assert (basis.low, basis.high) == (Decimal(low), Decimal(close))
    finally:
        service.close()
        store.close()


def test_original_historical_limits_shared_between_facts_and_closing(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    calls: list[date] = []

    class WithTradingRules(_MemoryMarketCapability):
        def historical_price_limits(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalPriceLimits | Problem]:
            calls.append(trading_date)
            return {
                STOCK_SH: HistoricalPriceLimits(
                    STOCK_SH, trading_date, self._stamp(trading_date), Decimal("4.20"), Decimal("3.44"), False
                ),
                STOCK_ST: HistoricalPriceLimits(STOCK_ST, trading_date, self._stamp(trading_date), st=True),
                STOCK_STAR: HistoricalPriceLimits(
                    STOCK_STAR, trading_date, self._stamp(trading_date), unrestricted=True
                ),
            }

    clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = WithTradingRules(clock)
    securities = (STOCK_SH, STOCK_ST, STOCK_STAR)
    for sec in securities:
        cap.daily[sec] = [
            HistoricalDailyBar(day, px, px, px, px, Decimal(1000), None)
            for day, px in ((D1, Decimal("4.00")), (D2, Decimal("4.20")))
        ]
    cap.static_facts[STOCK_ST] = SecurityFacts(
        STOCK_ST, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2001, 1, 1)
    )
    at = datetime.combine(D2, time(9, 29), BEIJING)
    pit, store, service = _make_pit_market(tmp_path, cap, as_of=at)
    try:
        prices = pit.facts_many(securities, at + timedelta(minutes=1), fields=("upper_limit", "lower_limit", "st"))
        for sec in securities:
            facts = prices[sec]
            assert isinstance(facts, SecurityFacts)
            assert facts.upper_limit == (None if sec == STOCK_STAR else Decimal("4.20"))
            assert facts.st == {STOCK_SH: False, STOCK_ST: True, STOCK_STAR: None}[sec]
        events = LimitEvents(cap._stamp(D2), frozenset(), (), (D2,))
        premature = LimitEvents(cap._stamp(D2), frozenset({D2}), (LimitEvent(STOCK_SH, D2, "sealed"),), (D2,))
        filtered = pit.supplement_limit_events(STOCK_SH, premature, at, at + timedelta(minutes=1))
        assert not filtered.events and not filtered.complete_days and not filtered.stamp.limit_basis
        later = datetime.combine(D3, time(9, 29), BEIJING)
        pit.set_as_of(later)
        result = pit.supplement_limit_events_many(securities, events, later, later + timedelta(minutes=1))
        assert result[STOCK_SH].events[0].status == "sealed"
        assert result[STOCK_SH].stamp.limit_basis[0].method == "historical"
        assert not result[STOCK_ST].closing_problems, result[STOCK_ST].closing_problems[0][1].message
        assert result[STOCK_ST].stamp.limit_basis[0].ratio == Decimal("0.05")
        assert result[STOCK_STAR].events[0].status == "unsealed"
        assert calls == [D2]
    finally:
        service.close()
        store.close()


def test_historical_limit_read_failure_is_retried_and_conflicts_stay_unknown(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    class UnstableRules(_MemoryMarketCapability):
        calls = 0

        def historical_price_limits(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalPriceLimits | Problem]:
            self.calls += 1
            if self.calls == 1:
                return {STOCK_SH: Problem("read_failed", "历史交易限制读取失败", subject=STOCK_SH)}
            return {
                STOCK_SH: HistoricalPriceLimits(STOCK_SH, trading_date, self._stamp(trading_date), Decimal("10.50"))
            }

    clock = _MutableClock(datetime(2026, 12, 26, 16, 0, tzinfo=BEIJING))
    cap = UnstableRules(clock)
    cap.static_facts[STOCK_SH] = SecurityFacts(
        STOCK_SH, cap._stamp(), True, False, False, finance_stamp=cap._stamp(), listing_date=date(2001, 1, 1)
    )
    cap.daily[STOCK_SH] = [
        HistoricalDailyBar(D2, Decimal(10), Decimal(11), Decimal(10), Decimal(10), Decimal(1000), None)
    ]
    at = datetime.combine(D2, time(9, 29), BEIJING)
    pit, store, service = _make_pit_market(
        tmp_path, cap, as_of=at, approximations=HistoricalApproximations(static_facts=True)
    )
    try:
        fields = ("upper_limit", "lower_limit", "st")
        failed = pit.facts_many((STOCK_SH,), at + timedelta(minutes=1), fields=fields)[STOCK_SH]
        assert isinstance(failed, SecurityFacts) and failed.st is None
        assert {problem.field for problem in failed.problems} == set(fields)
        recovered = pit.facts_many((STOCK_SH,), at + timedelta(minutes=1), fields=fields)[STOCK_SH]
        assert isinstance(recovered, SecurityFacts) and recovered.upper_limit == Decimal("10.50")
        assert recovered.lower_limit is None and not recovered.problems
        later = datetime.combine(D3, time(9, 29), BEIJING)
        pit.set_as_of(later)
        events = LimitEvents(cap._stamp(D2), frozenset(), (), (D2,))
        result = pit.supplement_limit_events(STOCK_SH, events, later, later + timedelta(minutes=1))
        assert not result.events and "超出" in result.closing_problems[0][1].message
        assert cap.calls == 2
    finally:
        service.close()
        store.close()
