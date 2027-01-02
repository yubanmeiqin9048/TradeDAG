from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock
from uuid import uuid4

from starlette.testclient import TestClient
from tradedag_sdk.data import (
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalIntraday,
    HistoricalOpeningAuction,
    HistoricalTrades,
    HistoricalTradeTick,
    History,
    InputSpec,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MarketCapability, StopSignal

from tests.support.backtest_helpers import BenchClock as _BenchClock
from tests.support.backtest_helpers import MemoryBacktestSourcesCap, setup_memory_backtest_plugins
from tests.support.backtest_helpers import build_minute_bars as _build_minute_bars
from tradedag.kernel.types import BEIJING, Problem, Rejected, Security, is_etf_security, is_ordinary_stock
from tradedag.market.models import FineMatchingDayContext
from tradedag.runtime.workbench import open_workbench
from tradedag.trading.venues.sim_historical import FineBacktestMatcher

BASE = "http://127.0.0.1:9001"
STOCK_SH = Security("SH", "600519", "贵州茅台")
STOCK_SZ = Security("SZ", "000001", "平安银行")
STOCK_UNUSED = Security("SH", "601318", "中国平安")
STOCK_STAR = Security("SH", "688001", "华兴源创")
ETF_SH = Security("SH", "510300", "沪深300ETF")
D1 = date(2024, 6, 3)
D2 = date(2024, 6, 4)
D3 = date(2024, 6, 5)


class _FineMarketCap(MarketCapability):
    def __init__(self, clock: _BenchClock) -> None:
        self.clock = clock
        self.intraday_by_key: dict[tuple[Security, date], HistoricalIntraday | Problem] = {}
        self.trades_by_key: dict[tuple[Security, date], HistoricalTrades | Problem] = {}
        self.daily_by_sec: dict[Security, list[HistoricalDailyBar]] = {}
        self.opening_auctions_by_key: dict[tuple[Security, date], HistoricalOpeningAuction] = {}
        self.actions_by_sec: dict[Security, tuple[CorporateAction, ...]] = {}
        self.static_by_sec: dict[Security, SecurityFacts] = {}
        self.historical_trades_calls: list[tuple[Security, date]] = []

    @staticmethod
    def _ident(sec: Security) -> Security:
        return Security(sec.market, sec.code)

    def _stamp(self, day: date | None = None) -> Stamp:
        now = self.clock.now()
        return Stamp(uuid4().hex, now, now, day or now.date(), "mem_market")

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
            ident = self._ident(sec)
            px = Decimal("3.450") if is_etf_security(ident) else Decimal("10.00")
            out[ident] = Quote(
                security=ident,
                stamp=self._stamp(),
                last=px,
                open=px,
                previous_close=px,
                change_rate=Decimal(0),
                bids=(),
                asks=(),
                book_stamp=None,
                high=px,
                volume_shares=Decimal(10000),
                amount=px * Decimal(10000),
                low=px,
                problems=(),
            )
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
            ident = self._ident(sec)
            if ident in self.static_by_sec:
                out[ident] = replace(self.static_by_sec[ident], stamp=self._stamp())
                continue
            etf = is_etf_security(ident)
            ordinary = is_ordinary_stock(ident)
            tick = Decimal("0.001") if etf else Decimal("0.01")
            px = Decimal("3.450") if etf else Decimal("10.00")
            out[ident] = SecurityFacts(
                security=Security(ident.market, ident.code, sec.name or f"测试{ident.code}"),
                stamp=self._stamp(),
                ordinary_a_share=ordinary,
                st=False,
                suspended=False,
                circulating_shares=Decimal(100_000_000) if ordinary else None,
                total_shares=Decimal(120_000_000) if ordinary else None,
                finance_stamp=self._stamp(),
                listing_date=date(2015, 1, 5),
                industry="制造" if ordinary else None,
                exchange_traded_etf=etf,
                t_plus_zero=False,
                blocks=frozenset({"沪深300"}),
                upper_limit=(px * Decimal("1.1")).quantize(tick),
                lower_limit=(px * Decimal("0.9")).quantize(tick),
            )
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
        del as_of, deadline, stop
        return {sec: History(security=sec, spec=spec, stamp=self._stamp(), bars=()) for sec in securities}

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
            ident = self._ident(security)
            configured = self.intraday_by_key.get((ident, trading_date))
            if isinstance(configured, Problem):
                out[ident] = configured
                continue
            if configured is not None:
                out[ident] = configured
                continue
            base = Decimal("3.450") if is_etf_security(security) else Decimal("10.00")
            out[ident] = HistoricalIntraday(
                security=ident,
                trading_date=trading_date,
                stamp=self._stamp(trading_date),
                series_kind="ohlc",
                previous_close=base,
                open_price=base,
                bars=_build_minute_bars(trading_date, default_price=base),
            )
        return out

    def historical_trades(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalTrades:
        del deadline, stop
        ident = self._ident(security)
        self.historical_trades_calls.append((ident, trading_date))
        configured = self.trades_by_key.get((ident, trading_date))
        if isinstance(configured, HistoricalTrades):
            return configured
        if isinstance(configured, Problem):
            raise Rejected(configured)
        raise Rejected(Problem("missing_input", "当前行情来源未提供该日历史分笔成交明细。", subject=ident))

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
            ident = self._ident(security)
            if ident in self.daily_by_sec:
                bars = tuple(b for b in self.daily_by_sec[ident] if start_date <= b.trading_date <= end_date)
                out[ident] = HistoricalDailyBars(ident, start_date, end_date, self._stamp(end_date), bars)
                continue
            base = Decimal("3.450") if is_etf_security(ident) else Decimal("10.00")
            generated: list[HistoricalDailyBar] = []
            cursor = max(start_date, end_date - timedelta(days=260))
            while cursor <= end_date:
                if cursor.weekday() < 5:
                    configured = self.intraday_by_key.get((ident, cursor))
                    if isinstance(configured, Problem):
                        cursor += timedelta(days=1)
                        continue
                    if isinstance(configured, HistoricalIntraday):
                        if configured.bars:
                            open_px = configured.open_price or configured.bars[0].open
                            high_px = max(bar.high for bar in configured.bars)
                            low_px = min(bar.low for bar in configured.bars)
                            close_px = configured.bars[-1].close
                            vol = sum((bar.volume_shares or Decimal(0) for bar in configured.bars), Decimal(0))
                            amt = sum((bar.amount or Decimal(0) for bar in configured.bars), Decimal(0))
                            generated.append(
                                HistoricalDailyBar(
                                    trading_date=cursor,
                                    open=open_px,
                                    high=max(high_px, open_px),
                                    low=min(low_px, open_px),
                                    close=close_px,
                                    volume_shares=vol,
                                    amount=amt,
                                )
                            )
                        cursor += timedelta(days=1)
                        continue
                    generated.append(
                        HistoricalDailyBar(
                            trading_date=cursor,
                            open=base,
                            high=base + Decimal("0.20"),
                            low=base - Decimal("0.20"),
                            close=base,
                            volume_shares=Decimal(100_000),
                            amount=(base * Decimal(100_000)).quantize(Decimal("0.01")),
                        )
                    )
                cursor += timedelta(days=1)
            out[ident] = HistoricalDailyBars(ident, start_date, end_date, self._stamp(end_date), tuple(generated))
        return out

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        del deadline, stop
        out: dict[Security, CapitalChanges | Problem] = {}
        for security in securities:
            ident = self._ident(security)
            out[ident] = CapitalChanges(ident, self._stamp(), self.actions_by_sec.get(ident, ()))
        return out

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
            ident = self._ident(sec)
            entry = self.opening_auctions_by_key.get((ident, trading_date))
            if entry is not None:
                out[ident] = entry
        return out

    def dragon_board(
        self, day: date, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> DragonBoard:
        del as_of, deadline, stop
        return DragonBoard(self._stamp(day), day, frozenset())

    def limit_events(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> LimitEvents:
        del as_of, deadline, stop
        return LimitEvents(self._stamp(), frozenset(days), ())


class FineMatchingBench:
    def __init__(self, path: Path, *, now: datetime | None = None) -> None:
        self.path = path
        self.clock = _BenchClock(now or datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
        self.market_cap = _FineMarketCap(self.clock)
        self.sources_cap = MemoryBacktestSourcesCap(STOCK_SH)
        self.wake = Event()
        self.plugins = setup_memory_backtest_plugins(path, self.market_cap, self.sources_cap)

    @contextmanager
    def open(self):
        with (
            open_workbench(
                self.path,
                port=9001,
                clock=self.clock,
                plugins=self.plugins,
                scheduler_wake=self.wake,
                synchronous="OFF",
            ) as app,
            TestClient(
                app,
                base_url=BASE + "/api/workbench/",
                client=("127.0.0.1", 1122),
                headers={"Origin": BASE},
            ) as http,
        ):
            yield http


def test_fine_matching_reuses_intraday_books_and_drops_previous_session() -> None:
    matcher = FineBacktestMatcher()
    sandbox = MagicMock()
    read = sandbox.pit_market.fine_matching_day_context
    read.side_effect = [
        FineMatchingDayContext(sec, day, None, None, None, None, None, suspended=True)
        for sec, day in ((STOCK_SH, D1), (STOCK_SZ, D1), (STOCK_SH, D2))
    ]
    first = datetime.combine(D1, time(10), BEIJING)
    book = matcher._get_day_book(sandbox, STOCK_SH, D1, first)
    matcher._get_day_book(sandbox, STOCK_SZ, D1, first)
    assert matcher._get_day_book(sandbox, STOCK_SH, D1, first + timedelta(hours=1)) is book
    next_day = matcher._get_day_book(sandbox, STOCK_SH, D2, datetime.combine(D2, time(10), BEIJING))
    assert next_day.trading_date == D2
    assert tuple(matcher._day_books.values()) == (next_day,)
    assert read.call_count == 3


def test_fine_auction_ignores_later_ticks_even_if_mislabeled_as_opening_matches() -> None:
    auction = datetime.combine(D1, time(9, 25), BEIJING)
    afternoon = datetime.combine(D1, time(13), BEIJING)
    trades = HistoricalTrades(
        STOCK_SH,
        D1,
        Stamp("trades", afternoon, None, D1, "memory"),
        Decimal(10),
        (
            HistoricalTradeTick(1, afternoon, Decimal(10), 1000, "neutral", "opening_match"),
            HistoricalTradeTick(2, afternoon, Decimal(10), 1000, "neutral", "continuous"),
        ),
        timestamp_precision="minute",
    )
    sandbox = MagicMock()
    sandbox.pit_market.fine_matching_day_context.return_value = FineMatchingDayContext(
        STOCK_SH, D1, trades, None, None, None, None, None
    )
    plan = MagicMock(side="buy", shares=200, limit_price=Decimal("10.20"))
    plan.position.security = STOCK_SH
    order = MagicMock(termination="open", remaining_shares=200, effective_at=auction.replace(minute=18))
    sandbox.active_orders_before.return_value = ((plan, order),)
    matcher = FineBacktestMatcher()
    matcher.on_open_auction(sandbox, auction)
    matcher.on_continuous_tick(sandbox, auction.replace(minute=31))
    sandbox.record_order_fill.assert_not_called()
    sandbox.record_minute_precision_trade_day.assert_not_called()
    end = afternoon + timedelta(minutes=1)
    matcher.on_continuous_tick(sandbox, end)
    sandbox.record_order_fill.assert_called_once()
    assert sandbox.record_order_fill.call_args.kwargs["filled_at"] == end
    sandbox.record_minute_precision_trade_day.assert_called_once_with(D1)


def test_fine_matching_lazy_pull_cache_reuse_default_zero_slippage_and_after_hours_exclusion(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice1_lazy_fine")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_unused = Security("SH", "601318")
    sec_star = Security("SH", "688001")

    bench.sources_cap.members_by_strategy["morning_pick"] = (STOCK_SH, STOCK_SZ, STOCK_UNUSED)

    bench.market_cap.intraday_by_key[(sec_unused, D1)] = HistoricalIntraday(
        security=sec_unused,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("50.00"),
        open_price=Decimal("50.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("50.00")),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("12.00"),
        open_price=Decimal("12.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("12.00")),
    )
    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("10.05")),
    )
    bench.market_cap.daily_by_sec[sec_star] = [
        HistoricalDailyBar(
            trading_date=date(2024, 5, 31),
            open=Decimal("20.00"),
            high=Decimal("20.20"),
            low=Decimal("19.80"),
            close=Decimal("20.00"),
            volume_shares=Decimal(100_000),
            amount=Decimal("2000000.00"),
        )
    ]
    bench.market_cap.intraday_by_key[(sec_star, D1)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("19.80"),
        bars=_build_minute_bars(D1, default_price=Decimal("20.10")),
    )

    bench.market_cap.trades_by_key[(sec_sh, D1)] = HistoricalTrades(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 30, tzinfo=BEIJING),
                price=Decimal("9.90"),
                shares=4000,
                side="sell",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 3, 9, 31, tzinfo=BEIJING),
                price=Decimal("9.95"),
                shares=4000,
                side="sell",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=2,
                timestamp=datetime(2024, 6, 3, 9, 32, tzinfo=BEIJING),
                price=Decimal("10.03"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
    )

    bench.market_cap.trades_by_key[(sec_star, D1)] = HistoricalTrades(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("20.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 25, tzinfo=BEIJING),
                price=Decimal("19.80"),
                shares=800,
                side="neutral",
                kind="opening_match",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 3, 9, 35, tzinfo=BEIJING),
                price=Decimal("20.10"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=2,
                timestamp=datetime(2024, 6, 3, 15, 0, tzinfo=BEIJING),
                price=Decimal("19.90"),
                shares=800,
                side="neutral",
                kind="closing_match",
            ),
            HistoricalTradeTick(
                index=3,
                timestamp=datetime(2024, 6, 3, 15, 5, tzinfo=BEIJING),
                price=Decimal("19.90"),
                shares=4000,
                side="neutral",
                kind="after_hours_fixed",
            ),
            HistoricalTradeTick(
                index=4,
                timestamp=datetime(2024, 6, 3, 15, 30, tzinfo=BEIJING),
                price=Decimal("19.90"),
                shares=4000,
                side="neutral",
                kind="after_hours_fixed",
            ),
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "精细撮合单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "精细模式按需拉取与盘后剔除验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0920_star",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘前报单科创板",
                        "schedule": {"mode": "daily", "times": ["09:20:00"]},
                    },
                },
                {
                    "node_id": "sec_star_node",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "688001"}],
                    },
                },
                {
                    "node_id": "buy_star",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 600, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 20.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_0931_pick",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931选股买入",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "src_candidates",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "source",
                        "plugin_id": "mem_sources",
                        "strategy_id": "morning_pick",
                    },
                },
                {
                    "node_id": "route_low_price",
                    "x": 280,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "rules": [
                            {
                                "port_id": "low_px",
                                "name": "低价股",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "lt",
                                                "threshold": {"kind": "constant", "value": 15.0, "unit": "yuan"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "sort_low_price",
                    "x": 420,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "direction": "ascending",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "take_top1",
                    "x": 560,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "take", "count": 1},
                },
                {
                    "node_id": "buy_sh",
                    "x": 700,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 300, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0920_star",
                    "source_port_id": "start",
                    "target_node_id": "sec_star_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_star_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_star",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_0931_pick",
                    "source_port_id": "start",
                    "target_node_id": "src_candidates",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "src_candidates",
                    "source_port_id": "out",
                    "target_node_id": "route_low_price",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "route_low_price",
                    "source_port_id": "low_px",
                    "target_node_id": "sort_low_price",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "sort_low_price",
                    "source_port_id": "out",
                    "target_node_id": "take_top1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "take_top1",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert summary["matching"]["matching_mode"] == "fine"
        assert Decimal(summary["matching"]["slippage_value"]) == Decimal(0)
        assert summary["assumptions"]["fine_degraded_order_count"] == 0
        assert summary["assumptions"]["fine_degradations"] == []

        assert bench.market_cap.historical_trades_calls == [(sec_star, D1), (sec_sh, D1)]

        fills_by_code: dict[str, list[dict]] = {}
        for fill in summary["fills"]:
            fills_by_code.setdefault(fill["position"]["security"]["code"], []).append(fill)

        sh_fills = fills_by_code["600519"]
        assert len(sh_fills) == 1
        assert sh_fills[0]["shares"] == 300
        assert Decimal(sh_fills[0]["price"]) == Decimal("10.03")
        assert datetime.fromisoformat(sh_fills[0]["filled_at"]).astimezone(BEIJING) == datetime(
            2024, 6, 3, 9, 32, tzinfo=BEIJING
        )

        star_fills = fills_by_code["688001"]
        assert [(f["shares"], Decimal(f["price"])) for f in star_fills] == [
            (200, Decimal("19.80")),
            (200, Decimal("19.90")),
        ]
        orders_by_code = {
            plan["position"]["security"]["code"]: next(o for o in summary["orders"] if o["plan_id"] == plan["plan_id"])
            for plan in summary["plans"]
        }
        assert orders_by_code["600519"]["termination"] == "filled"
        assert orders_by_code["688001"]["filled_shares"] == 400
        assert orders_by_code["688001"]["remaining_shares"] == 0
        assert orders_by_code["688001"]["termination"] == "remainder_cancelled"

        resp2 = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine"},
            },
        )
        assert resp2.status_code == 200, resp2.text
        assert bench.market_cap.historical_trades_calls == [(sec_star, D1), (sec_sh, D1)]

        cache_status = http.get("market/history-cache").json()
        assert cache_status["size_bytes"] > 0


def test_fine_matching_limit_up_and_limit_down_seal_protection_vs_board_open_fill(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice2_seal_protection")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_reseal = Security("SH", "601318")

    def _sealed_up_trades(sec: Security, day: date) -> HistoricalTrades:
        return HistoricalTrades(
            security=sec,
            trading_date=day,
            stamp=bench.market_cap._stamp(day),
            previous_close=Decimal("10.00"),
            ticks=(
                HistoricalTradeTick(
                    index=0,
                    timestamp=datetime.combine(day, time(9, 30), BEIJING),
                    price=Decimal("10.80"),
                    shares=4000,
                    side="buy",
                    kind="continuous",
                ),
                HistoricalTradeTick(
                    index=1,
                    timestamp=datetime.combine(day, time(9, 32), BEIJING),
                    price=Decimal("11.00"),
                    shares=8000,
                    side="buy",
                    kind="continuous",
                ),
                HistoricalTradeTick(
                    index=2,
                    timestamp=datetime.combine(day, time(15, 0), BEIJING),
                    price=Decimal("11.00"),
                    shares=8000,
                    side="neutral",
                    kind="closing_match",
                ),
                HistoricalTradeTick(
                    index=3,
                    timestamp=datetime.combine(day, time(15, 10), BEIJING),
                    price=Decimal("10.95"),
                    shares=4000,
                    side="neutral",
                    kind="after_hours_fixed",
                ),
            ),
        )

    def _resealed_up_trades(sec: Security, day: date) -> HistoricalTrades:
        return HistoricalTrades(
            security=sec,
            trading_date=day,
            stamp=bench.market_cap._stamp(day),
            previous_close=Decimal("10.00"),
            ticks=(
                HistoricalTradeTick(
                    index=0,
                    timestamp=datetime.combine(day, time(9, 35), BEIJING),
                    price=Decimal("10.90"),
                    shares=4000,
                    side="buy",
                    kind="continuous",
                ),
                HistoricalTradeTick(
                    index=1,
                    timestamp=datetime.combine(day, time(9, 50), BEIJING),
                    price=Decimal("11.00"),
                    shares=4000,
                    side="buy",
                    kind="continuous",
                ),
                HistoricalTradeTick(
                    index=2,
                    timestamp=datetime.combine(day, time(10, 5), BEIJING),
                    price=Decimal("11.00"),
                    shares=8000,
                    side="buy",
                    kind="continuous",
                ),
                HistoricalTradeTick(
                    index=3,
                    timestamp=datetime.combine(day, time(15, 0), BEIJING),
                    price=Decimal("11.00"),
                    shares=8000,
                    side="neutral",
                    kind="closing_match",
                ),
            ),
        )

    bench.market_cap.trades_by_key[(sec_sh, D1)] = _sealed_up_trades(sec_sh, D1)
    bench.market_cap.trades_by_key[(sec_sz, D1)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 32, tzinfo=BEIJING),
                price=Decimal("10.00"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
    )
    bench.market_cap.trades_by_key[(sec_reseal, D1)] = _resealed_up_trades(sec_reseal, D1)

    bench.market_cap.trades_by_key[(sec_sh, D2)] = HistoricalTrades(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 4, 9, 32, tzinfo=BEIJING),
                price=Decimal("11.00"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 4, 9, 35, tzinfo=BEIJING),
                price=Decimal("10.92"),
                shares=4000,
                side="sell",
                kind="continuous",
            ),
        ),
    )
    bench.market_cap.trades_by_key[(sec_sz, D2)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 4, 9, 32, tzinfo=BEIJING),
                price=Decimal("9.00"),
                shares=8000,
                side="sell",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 4, 15, 0, tzinfo=BEIJING),
                price=Decimal("9.00"),
                shares=8000,
                side="neutral",
                kind="closing_match",
            ),
        ),
    )
    bench.market_cap.trades_by_key[(sec_reseal, D2)] = _resealed_up_trades(sec_reseal, D2)

    bench.market_cap.trades_by_key[(sec_sh, D3)] = _sealed_up_trades(sec_sh, D3)
    bench.market_cap.trades_by_key[(sec_reseal, D3)] = _resealed_up_trades(sec_reseal, D3)
    bench.market_cap.trades_by_key[(sec_sz, D3)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 5, 9, 32, tzinfo=BEIJING),
                price=Decimal("9.00"),
                shares=4000,
                side="sell",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 5, 9, 40, tzinfo=BEIJING),
                price=Decimal("9.08"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "封板保护测试单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "精细模式封板保护与开板成交验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0931",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931挂单",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "sec_buy_targets",
                    "x": 140,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SZ", "code": "000001"},
                        ],
                    },
                },
                {
                    "node_id": "pos_existing",
                    "x": 140,
                    "y": 40,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [uid]},
                },
                {
                    "node_id": "diff_unheld",
                    "x": 260,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_unheld_11",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 11.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_0933_sell",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931卖出深股",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "pos_held_for_sell",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [uid]},
                },
                {
                    "node_id": "sec_sz_only",
                    "x": 140,
                    "y": 210,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "inter_sz_held",
                    "x": 280,
                    "y": 160,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "intersection"},
                },
                {
                    "node_id": "sell_sz_9",
                    "x": 420,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 9.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_1000_reseal",
                    "x": 0,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000追买回封股",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "sec_reseal_node",
                    "x": 160,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "601318"}],
                    },
                },
                {
                    "node_id": "buy_reseal_11",
                    "x": 320,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 11.0, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0931",
                    "source_port_id": "start",
                    "target_node_id": "sec_buy_targets",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "trig_0931",
                    "source_port_id": "start",
                    "target_node_id": "pos_existing",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "sec_buy_targets",
                    "source_port_id": "out",
                    "target_node_id": "diff_unheld",
                    "target_port_id": "minuend",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "pos_existing",
                    "source_port_id": "out",
                    "target_node_id": "diff_unheld",
                    "target_port_id": "subtrahend",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "diff_unheld",
                    "source_port_id": "out",
                    "target_node_id": "buy_unheld_11",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "trig_0933_sell",
                    "source_port_id": "start",
                    "target_node_id": "pos_held_for_sell",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "trig_0933_sell",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_only",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "pos_held_for_sell",
                    "source_port_id": "out",
                    "target_node_id": "inter_sz_held",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "sec_sz_only",
                    "source_port_id": "out",
                    "target_node_id": "inter_sz_held",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "inter_sz_held",
                    "source_port_id": "out",
                    "target_node_id": "sell_sz_9",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e11",
                    "source_node_id": "trig_1000_reseal",
                    "source_port_id": "start",
                    "target_node_id": "sec_reseal_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e12",
                    "source_node_id": "sec_reseal_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_reseal_11",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D3.isoformat(),
                "matching": {"matching_mode": "fine"},
                "approximations": {"book_pricing": True, "static_facts": True, "non_pit_sources": False},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        fills_summary = [
            (
                f["trading_date"],
                f["position"]["security"]["code"],
                f["side"],
                f["shares"],
                Decimal(f["price"]),
                f["filled_at"],
            )
            for f in summary["fills"]
        ]
        assert fills_summary == [
            (D1.isoformat(), "000001", "buy", 200, Decimal("10.00"), "2024-06-03T09:32:00+08:00"),
            (D2.isoformat(), "600519", "buy", 200, Decimal("10.92"), "2024-06-04T09:35:00+08:00"),
            (D3.isoformat(), "000001", "sell", 200, Decimal("9.08"), "2024-06-05T09:40:00+08:00"),
        ]

        cancel_before_open_graph = {
            "nodes": [
                {
                    "node_id": "trig_0931_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931买入挂单",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_only",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "buy_sh_11",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 11.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_0934_cancel",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0934开板前撤单",
                        "schedule": {"mode": "daily", "times": ["09:34:00"]},
                    },
                },
                {
                    "node_id": "open_orders_sh",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [uid]},
                },
                {
                    "node_id": "cancel_sh",
                    "x": 280,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "scope": "current_workflow",
                        "side": "buy",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "ce1",
                    "source_node_id": "trig_0931_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_only",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "ce2",
                    "source_node_id": "sec_sh_only",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_11",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "ce3",
                    "source_node_id": "trig_0934_cancel",
                    "source_port_id": "start",
                    "target_node_id": "open_orders_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "ce4",
                    "source_node_id": "open_orders_sh",
                    "source_port_id": "out",
                    "target_node_id": "cancel_sh",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        cancel_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": cancel_before_open_graph,
                "start_date": D2.isoformat(),
                "end_date": D2.isoformat(),
                "matching": {"matching_mode": "fine"},
                "approximations": {"book_pricing": True, "static_facts": True, "non_pit_sources": False},
            },
        )
        assert cancel_resp.status_code == 200, cancel_resp.text
        cancel_summary = cancel_resp.json()
        assert cancel_summary["fills"] == []
        assert cancel_summary["cancelled_order_count"] == 1


def test_fine_matching_multi_tick_partial_fills_unit_liquidity_custom_slippage_and_eom_order_events(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice3_multitick_events")
    sec_etf = Security("SH", "510300")
    sec_sh = Security("SH", "600519")

    bench.market_cap.intraday_by_key[(sec_etf, D1)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.450"),
        open_price=Decimal("3.450"),
        bars=_build_minute_bars(D1, default_price=Decimal("3.450")),
    )
    bench.market_cap.trades_by_key[(sec_etf, D1)] = HistoricalTrades(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("3.450"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 31, 10, tzinfo=BEIJING),
                price=Decimal("3.440"),
                shares=800,
                side="sell",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 3, 9, 31, 30, tzinfo=BEIJING),
                price=Decimal("3.445"),
                shares=1200,
                side="buy",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=2,
                timestamp=datetime(2024, 6, 3, 9, 31, 50, tzinfo=BEIJING),
                price=Decimal("3.449"),
                shares=1600,
                side="buy",
                kind="continuous",
            ),
        ),
    )

    bench.market_cap.trades_by_key[(sec_sh, D1)] = HistoricalTrades(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 32, tzinfo=BEIJING),
                price=Decimal("10.00"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
    )

    with bench.open() as http:
        u1 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "精细单元甲", "max_holdings": 5},
        ).json()["unit_id"]
        u2 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "精细单元乙", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "分笔累计部分成交与分钟末事件聚合验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0930_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0930双单元挂买ETF",
                        "schedule": {"mode": "daily", "times": ["09:30:00"]},
                    },
                },
                {
                    "node_id": "sec_etf_node",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "510300"}],
                    },
                },
                {
                    "node_id": "buy_etf_700",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1, u2],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 700, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 3.45, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_ev_first",
                    "x": 0,
                    "y": 120,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "首次成交事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "first_fill",
                            "scope": "units",
                            "unit_ids": [u1],
                        },
                    },
                },
                {
                    "node_id": "pos_on_first_fill",
                    "x": 160,
                    "y": 120,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "trig_ev_each",
                    "x": 0,
                    "y": 220,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "逐笔成交事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "each_fill",
                            "scope": "units",
                            "unit_ids": [u1],
                        },
                    },
                },
                {
                    "node_id": "pos_on_each_fill",
                    "x": 160,
                    "y": 220,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "trig_ev_all",
                    "x": 0,
                    "y": 320,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "全部成交事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "all_filled",
                            "scope": "units",
                            "unit_ids": [u1],
                        },
                    },
                },
                {
                    "node_id": "pos_on_all_filled",
                    "x": 160,
                    "y": 320,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0930_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_etf_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_etf_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_etf_700",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_ev_first",
                    "source_port_id": "start",
                    "target_node_id": "pos_on_first_fill",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "trig_ev_each",
                    "source_port_id": "start",
                    "target_node_id": "pos_on_each_fill",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "trig_ev_all",
                    "source_port_id": "start",
                    "target_node_id": "pos_on_all_filled",
                    "target_port_id": "start",
                    "kind": "start",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {
                    "matching_mode": "fine",
                    "slippage_mode": "ticks",
                    "slippage_value": "2",
                    "volume_participation_cap": "0.25",
                },
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()
        session_id = summary["session_id"]

        for target_uid in (u1, u2):
            u_fills = [f for f in summary["fills"] if f["position"]["unit_id"] == target_uid]
            assert [(f["shares"], Decimal(f["price"]), Decimal(f["fee"])) for f in u_fills] == [
                (200, Decimal("3.442"), Decimal("5.00")),
                (300, Decimal("3.447"), Decimal("0.00")),
                (200, Decimal("3.450"), Decimal("0.00")),
            ]
            assert [datetime.fromisoformat(f["filled_at"]).astimezone(BEIJING).time() for f in u_fills] == [
                time(9, 31, 10),
                time(9, 31, 30),
                time(9, 31, 50),
            ]

        event_rounds = [r for r in summary["days"][0]["rounds"] if r["trigger_kind"] == "order_event"]
        assert [r["entry_id"] for r in event_rounds] == [
            "trig_ev_each",
            "trig_ev_first",
            "trig_ev_each",
            "trig_ev_each",
            "trig_ev_all",
        ]
        for rnd in event_rounds:
            assert datetime.fromisoformat(rnd["virtual_time"]).astimezone(BEIJING) == datetime(
                2024, 6, 3, 9, 32, tzinfo=BEIJING
            )

        first_fill_round_id = next(r["run_id"] for r in event_rounds if r["entry_id"] == "trig_ev_first")
        members_page = http.get(
            f"workflows/{wid}/replay/{session_id}/runs/{first_fill_round_id}/nodes/pos_on_first_fill/ports/out/members"
        ).json()
        assert len(members_page["items"]) == 1
        assert members_page["items"][0]["shares"] == 700

        bps_graph = {
            "nodes": [
                {
                    "node_id": "trig_0931_sh",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931买茅台测基点滑点",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_node",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "buy_sh_bps",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0931_sh",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_bps",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        bps_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": bps_graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {
                    "matching_mode": "fine",
                    "slippage_mode": "bps",
                    "slippage_value": "15",
                },
            },
        )
        assert bps_resp.status_code == 200, bps_resp.text
        bps_fills = bps_resp.json()["fills"]
        assert len(bps_fills) == 1
        assert Decimal(bps_fills[0]["price"]) == Decimal("10.02")


def test_fine_matching_missing_trades_default_downgrade_discloses_counts_and_ignores_suspended_days(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice4_downgrade")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_star = Security("SH", "688001")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.50"),
            default_volume=Decimal(4000),
            overrides={
                time(9, 32): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(800),
                ),
                time(9, 33): (
                    Decimal("10.00"),
                    Decimal("10.06"),
                    Decimal("9.99"),
                    Decimal("10.03"),
                    Decimal(800),
                ),
                time(10, 1): (
                    Decimal("10.00"),
                    Decimal("10.04"),
                    Decimal("9.98"),
                    Decimal("10.01"),
                    Decimal(4000),
                ),
            },
        ),
    )
    bench.market_cap.trades_by_key[(sec_sh, D1)] = Problem("missing_input", "远期日期无历史分笔数据", subject=sec_sh)

    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.50"),
            default_volume=Decimal(4000),
            overrides={
                time(9, 32): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(4000),
                ),
            },
        ),
    )
    bench.market_cap.trades_by_key[(sec_sz, D1)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 15, 10, tzinfo=BEIJING),
                price=Decimal("10.00"),
                shares=4000,
                side="neutral",
                kind="after_hours_fixed",
            ),
        ),
    )

    bench.market_cap.intraday_by_key[(sec_star, D1)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=None,
        bars=(),
    )
    bench.market_cap.trades_by_key[(sec_star, D1)] = Problem("missing_input", "证券停牌无历史分笔", subject=sec_star)
    sec_no_intraday = Security("SH", "601318")
    bench.market_cap.intraday_by_key[(sec_no_intraday, D1)] = HistoricalIntraday(
        security=sec_no_intraday,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="tick_series",
        previous_close=Decimal("10.00"),
        open_price=None,
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.00"),
            default_volume=Decimal(0),
            series_kind="tick_series",
        ),
    )
    bench.market_cap.trades_by_key[(sec_no_intraday, D1)] = Problem(
        "missing_input", "全天零成交无历史分笔", subject=sec_no_intraday
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "降级披露单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "精细模式缺分笔自动降级披露验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0931",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931首轮挂单",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_node",
                    "x": 140,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "buy_sh_400",
                    "x": 280,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 400, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "sec_sz_node",
                    "x": 140,
                    "y": 20,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "buy_sz_200",
                    "x": 280,
                    "y": 20,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_0920_star",
                    "x": 0,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘前挂单停牌股",
                        "schedule": {"mode": "daily", "times": ["09:20:00"]},
                    },
                },
                {
                    "node_id": "sec_star_node",
                    "x": 140,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "688001"},
                            {"market": "SH", "code": "601318"},
                        ],
                    },
                },
                {
                    "node_id": "buy_star_200",
                    "x": 280,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_1000",
                    "x": 0,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000加仓茅台",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_add",
                    "x": 140,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "buy_sh_200",
                    "x": 280,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0931",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_400",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_0931",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "sec_sz_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4b",
                    "source_node_id": "trig_0920_star",
                    "source_port_id": "start",
                    "target_node_id": "sec_star_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4c",
                    "source_node_id": "sec_star_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_star_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "trig_1000",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_add",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "sec_sh_add",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert [(f["position"]["security"]["code"], f["shares"], Decimal(f["price"])) for f in summary["fills"]] == [
            ("600519", 200, Decimal("10.00")),
            ("000001", 200, Decimal("10.00")),
            ("600519", 200, Decimal("10.00")),
            ("600519", 200, Decimal("10.00")),
        ]

        assumptions = summary["assumptions"]
        assert assumptions["fine_degraded_order_count"] == 3
        degradations = assumptions["fine_degradations"]
        assert [
            (d["security"]["market"], d["security"]["code"], d["trading_date"], d["order_count"]) for d in degradations
        ] == [
            ("SH", "600519", D1.isoformat(), 2),
            ("SZ", "000001", D1.isoformat(), 1),
        ]
        assert "远期日期无历史分笔数据" in degradations[0]["reason"]
        assert degradations[1]["reason"]

        code_by_plan = {p["plan_id"]: p["position"]["security"]["code"] for p in summary["plans"]}
        for sec in (sec_no_intraday, sec_star):
            order = next(o for o in summary["orders"] if code_by_plan[o["plan_id"]] == sec.code)
            assert order["filled_shares"] == 0
            assert order["termination"] == "remainder_cancelled"
        assert bench.market_cap.historical_trades_calls.count((sec_star, D1)) == 1


def test_fine_matching_missing_trades_strict_fails_order_releases_reservation_and_fires_terminal_events(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice4_strict")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_star = Security("SH", "688001")

    bench.market_cap.trades_by_key[(sec_sh, D1)] = Problem("missing_input", "无历史分笔数据", subject=sec_sh)
    bench.market_cap.trades_by_key[(sec_sh, D2)] = Problem("missing_input", "无历史分笔数据", subject=sec_sh)

    bench.market_cap.trades_by_key[(sec_sz, D1)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 33, tzinfo=BEIJING),
                price=Decimal("10.00"),
                shares=8000,
                side="buy",
                kind="continuous",
            ),
        ),
    )
    bench.market_cap.trades_by_key[(sec_sz, D2)] = Problem("missing_input", "次日分笔缺失", subject=sec_sz)

    sec_no_intraday = Security("SH", "601318")
    for day in (D1, D2):
        bench.market_cap.intraday_by_key[(sec_star, day)] = HistoricalIntraday(
            security=sec_star,
            trading_date=day,
            stamp=bench.market_cap._stamp(day),
            series_kind="ohlc",
            previous_close=Decimal("20.00"),
            open_price=None,
            bars=(),
        )
        bench.market_cap.trades_by_key[(sec_star, day)] = Problem("missing_input", "停牌无分笔", subject=sec_star)
        bench.market_cap.intraday_by_key[(sec_no_intraday, day)] = HistoricalIntraday(
            security=sec_no_intraday,
            trading_date=day,
            stamp=bench.market_cap._stamp(day),
            series_kind="tick_series",
            previous_close=Decimal("10.00"),
            open_price=None,
            bars=_build_minute_bars(
                day,
                default_price=Decimal("10.00"),
                default_volume=Decimal(0),
                series_kind="tick_series",
            ),
        )
        bench.market_cap.trades_by_key[(sec_no_intraday, day)] = Problem(
            "missing_input", "全天零成交无分笔", subject=sec_no_intraday
        )

    with bench.open() as http:
        u1 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "严格回测单元", "max_holdings": 1},
        ).json()["unit_id"]
        u2 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "停牌对照单元", "max_holdings": 2},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "精细模式严格策略失败与释放预占验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0931_buy_sh",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931尝试买茅台与停牌股",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_node",
                    "x": 140,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "buy_sh_1000",
                    "x": 440,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 1000, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_0920_star_strict",
                    "x": 0,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘前挂单停牌股对照",
                        "schedule": {"mode": "daily", "times": ["09:20:00"]},
                    },
                },
                {
                    "node_id": "sec_no_intraday_node",
                    "x": 140,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "601318"}],
                    },
                },
                {
                    "node_id": "buy_star_u2",
                    "x": 300,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u2],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_on_rejected",
                    "x": 0,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "拒单后释放资金改买平安",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "rejected_or_unsent",
                            "scope": "current_workflow",
                            "node_ids": ["buy_sh_1000"],
                        },
                    },
                },
                {
                    "node_id": "sec_sz_fallback",
                    "x": 180,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "buy_sz_1000",
                    "x": 340,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 1000, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_on_any_terminal",
                    "x": 0,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "任意终结事件监听",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "any_terminal",
                            "scope": "units",
                            "unit_ids": [u1],
                        },
                    },
                },
                {
                    "node_id": "pos_on_terminal",
                    "x": 180,
                    "y": 300,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "trig_0935_sell_d2",
                    "x": 0,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "次日尝试卖出平安",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "pos_u1_sell",
                    "x": 160,
                    "y": 400,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "sell_sz_all",
                    "x": 320,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [u1],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0931_buy_sh",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "trig_0920_star_strict",
                    "source_port_id": "start",
                    "target_node_id": "sec_no_intraday_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "sec_no_intraday_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_star_u2",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "trig_on_rejected",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_fallback",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "sec_sz_fallback",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "trig_on_any_terminal",
                    "source_port_id": "start",
                    "target_node_id": "pos_on_terminal",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "trig_0935_sell_d2",
                    "source_port_id": "start",
                    "target_node_id": "pos_u1_sell",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "pos_u1_sell",
                    "source_port_id": "out",
                    "target_node_id": "sell_sz_all",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
                "unit_overrides": {u1: {"initial_capital": "10500.00"}},
                "matching": {"matching_mode": "fine", "fine_fallback": "strict"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert summary["assumptions"]["fine_degraded_order_count"] == 0
        assert summary["assumptions"]["fine_degradations"] == []

        plans_by_id = {p["plan_id"]: p for p in summary["plans"]}
        sh_orders = [
            o for o in summary["orders"] if plans_by_id[o["plan_id"]]["position"]["security"]["code"] == "600519"
        ]
        assert len(sh_orders) == 1
        assert sh_orders[0]["termination"] == "rejected"
        assert sh_orders[0]["acceptance"] == "rejected"
        assert sh_orders[0]["reconciliation"] == "reconciled"
        assert sh_orders[0]["remaining_shares"] == 0
        assert "无历史分笔数据" in (sh_orders[0]["waiting_reason"] or "")

        assert [(f["trading_date"], f["position"]["security"]["code"], f["shares"]) for f in summary["fills"]] == [
            (D1.isoformat(), "000001", 1000),
        ]

        d1_event_entries = [r["entry_id"] for r in summary["days"][0]["rounds"] if r["trigger_kind"] == "order_event"]
        assert "trig_on_rejected" in d1_event_entries
        assert d1_event_entries.count("trig_on_any_terminal") == 2

        sz_sell_orders = [
            o
            for o in summary["orders"]
            if plans_by_id[o["plan_id"]]["position"]["security"]["code"] == "000001"
            and plans_by_id[o["plan_id"]]["side"] == "sell"
        ]
        assert len(sz_sell_orders) == 1
        assert sz_sell_orders[0]["termination"] == "rejected"

        u1_summary = next(u for u in summary["units"] if u["config"]["unit_id"] == u1)
        assert Decimal(u1_summary["reserved_cash"]) == Decimal(0)
        assert len(u1_summary["positions"]) == 1
        assert u1_summary["positions"][0]["shares"] == 1000
        assert u1_summary["positions"][0]["sellable_shares"] == 1000
        assert u1_summary["positions"][0]["reserved_shares"] == 0

        no_intraday_orders = [
            o for o in summary["orders"] if plans_by_id[o["plan_id"]]["position"]["security"]["code"] == "601318"
        ]
        assert len(no_intraday_orders) == 2
        assert all(o["termination"] == "remainder_cancelled" for o in no_intraday_orders)


def test_fine_matching_close_auction_eligibility_and_slippage_defaults_across_modes(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice5_close_and_defaults")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")

    bench.market_cap.trades_by_key[(sec_sh, D1)] = HistoricalTrades(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 14, 59, 58, tzinfo=BEIJING),
                price=Decimal("10.00"),
                shares=4000,
                side="neutral",
                kind="continuous",
            ),
        ),
    )
    bench.market_cap.trades_by_key[(sec_sz, D1)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 15, 0, tzinfo=BEIJING),
                price=Decimal("10.00"),
                shares=4000,
                side="neutral",
                kind="closing_match",
            ),
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "收盘竞价资格单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "收盘竞价资格与滑点默认值验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_1458",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1458收盘竞价报单",
                        "schedule": {"mode": "daily", "times": ["14:58:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_allow_close",
                    "x": 160,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "buy_sh_close_allowed",
                    "x": 320,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.05, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "sec_sz_forbid_close",
                    "x": 160,
                    "y": 50,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "buy_sz_close_forbidden",
                    "x": 320,
                    "y": 50,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "counterparty"},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_1458",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_allow_close",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_allow_close",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_close_allowed",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_1458",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_forbid_close",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "sec_sz_forbid_close",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_close_forbidden",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        fine_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine"},
            },
        )
        assert fine_resp.status_code == 200, fine_resp.text
        fine_summary = fine_resp.json()
        assert Decimal(fine_summary["matching"]["slippage_value"]) == Decimal(0)
        assert [
            (f["position"]["security"]["code"], f["shares"], Decimal(f["price"])) for f in fine_summary["fills"]
        ] == [
            ("600519", 200, Decimal("10.00")),
        ]
        assert bench.market_cap.historical_trades_calls == [(sec_sh, D1)]

        std_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
            },
        )
        assert std_resp.status_code == 200, std_resp.text
        std_summary = std_resp.json()
        assert std_summary["matching"]["matching_mode"] == "standard"
        assert Decimal(std_summary["matching"]["slippage_value"]) == Decimal(1)

        fine_explicit_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine", "slippage_value": "1"},
            },
        )
        assert fine_explicit_resp.status_code == 200, fine_explicit_resp.text
        assert Decimal(fine_explicit_resp.json()["matching"]["slippage_value"]) == Decimal(1)


def test_resolve_tick_fill_price_ignores_contradictory_dirty_limits_and_preserves_seals() -> None:
    from typing import Literal

    from tradedag.trading.models import BacktestMatchingConfig
    from tradedag.trading.venues.sim_historical import _PreparedFineTick, _resolve_tick_fill_price

    ts = datetime(2024, 6, 3, 9, 35, tzinfo=BEIJING)
    cfg_zero = BacktestMatchingConfig(matching_mode="fine", slippage_value=Decimal(0))
    cfg_slip = BacktestMatchingConfig(matching_mode="fine", slippage_mode="ticks", slippage_value=Decimal(2))

    def _entry(
        px: str,
        kind: Literal["opening_match", "continuous", "closing_match", "after_hours_fixed"] = "continuous",
    ) -> _PreparedFineTick:
        return _PreparedFineTick(
            tick=HistoricalTradeTick(index=0, timestamp=ts, price=Decimal(px), shares=1000, side="neutral", kind=kind),
            effective_timestamp_bj=ts,
        )

    buy_dirty_lo, err1 = _resolve_tick_fill_price(
        side="buy",
        limit_price=Decimal("10.30"),
        tick_entry=_entry("10.20"),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("89.19"),
        tick_unit=Decimal("0.01"),
        config=cfg_zero,
        mode="continuous",
    )
    assert err1 is None and buy_dirty_lo == Decimal("10.20")

    sell_dirty_hi, err2 = _resolve_tick_fill_price(
        side="sell",
        limit_price=Decimal("10.10"),
        tick_entry=_entry("10.20"),
        upper_limit=Decimal("5.00"),
        lower_limit=Decimal("9.00"),
        tick_unit=Decimal("0.01"),
        config=cfg_zero,
        mode="continuous",
    )
    assert err2 is None and sell_dirty_hi == Decimal("10.20")

    px_up, err_up = _resolve_tick_fill_price(
        side="buy",
        limit_price=Decimal("11.00"),
        tick_entry=_entry("11.00"),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick_unit=Decimal("0.01"),
        config=cfg_slip,
        mode="continuous",
    )
    assert px_up is None and err_up is not None and "涨停封板" in err_up

    px_dn, err_dn = _resolve_tick_fill_price(
        side="sell",
        limit_price=Decimal("9.00"),
        tick_entry=_entry("9.00"),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick_unit=Decimal("0.01"),
        config=cfg_slip,
        mode="open_auction",
    )
    assert px_dn is None and err_dn is not None and "跌停封板" in err_dn

    slipped_buy, err_sb = _resolve_tick_fill_price(
        side="buy",
        limit_price=Decimal("11.00"),
        tick_entry=_entry("10.99"),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick_unit=Decimal("0.01"),
        config=cfg_slip,
        mode="continuous",
    )
    assert err_sb is None and slipped_buy == Decimal("11.00")

    slipped_sell, err_ss = _resolve_tick_fill_price(
        side="sell",
        limit_price=Decimal("9.00"),
        tick_entry=_entry("9.01"),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick_unit=Decimal("0.01"),
        config=cfg_slip,
        mode="continuous",
    )
    assert err_ss is None and slipped_sell == Decimal("9.00")


def test_fine_matching_minute_precision_interpolation_no_peek_and_tail_ticks(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice_minute_precision_interpolation")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_star = Security("SH", "688001")

    sh_ticks: list[HistoricalTradeTick] = [
        HistoricalTradeTick(
            index=0,
            timestamp=datetime(2024, 6, 3, 9, 30, tzinfo=BEIJING),
            price=Decimal("10.50"),
            shares=4000,
            side="buy",
            kind="continuous",
        )
    ]
    for k in range(20):
        if k < 10:
            px = Decimal("10.10")
        elif k < 19:
            px = Decimal("10.30")
        else:
            px = Decimal("11.00")
        sh_ticks.append(
            HistoricalTradeTick(
                index=k + 1,
                timestamp=datetime(2024, 6, 3, 9, 31, tzinfo=BEIJING),
                price=px,
                shares=4000,
                side="buy",
                kind="continuous",
            )
        )

    bench.market_cap.trades_by_key[(sec_sh, D1)] = HistoricalTrades(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=tuple(sh_ticks),
        timestamp_precision="minute",
    )
    bench.market_cap.trades_by_key[(sec_sz, D1)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 11, 30, tzinfo=BEIJING),
                price=Decimal("10.34"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
        timestamp_precision="minute",
    )
    bench.market_cap.daily_by_sec[sec_star] = [
        HistoricalDailyBar(
            trading_date=date(2024, 5, 31),
            open=Decimal("20.00"),
            high=Decimal("20.20"),
            low=Decimal("19.80"),
            close=Decimal("20.00"),
            volume_shares=Decimal(100_000),
            amount=Decimal("2000000.00"),
        )
    ]
    bench.market_cap.intraday_by_key[(sec_star, D1)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("20.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("20.50")),
    )
    bench.market_cap.trades_by_key[(sec_star, D1)] = HistoricalTrades(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("20.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 14, 57, tzinfo=BEIJING),
                price=Decimal("20.45"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
        timestamp_precision="minute",
    )

    with bench.open() as http:
        uid_early = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "早挂防偷看单元", "max_holdings": 5},
        ).json()["unit_id"]
        uid_093102 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "093102下单单元", "max_holdings": 5},
        ).json()["unit_id"]
        uid_093130 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "093130下单单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "分钟精度插值与尾分保护验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0920_rest",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘前挂单",
                        "schedule": {"mode": "daily", "times": ["09:20:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_early",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_sh_early",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_early],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.2, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_093100_cancel",
                    "x": 0,
                    "y": 80,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0931整分撤单",
                        "schedule": {"mode": "daily", "times": ["09:31:00"]},
                    },
                },
                {
                    "node_id": "open_early",
                    "x": 140,
                    "y": 80,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [uid_early]},
                },
                {
                    "node_id": "cancel_early",
                    "x": 280,
                    "y": 80,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_early],
                        "scope": "current_workflow",
                        "side": "buy",
                    },
                },
                {
                    "node_id": "trig_093102",
                    "x": 0,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "093102买单",
                        "schedule": {"mode": "daily", "times": ["09:31:02"]},
                    },
                },
                {
                    "node_id": "sec_sh_093102",
                    "x": 140,
                    "y": 160,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_sh_093102",
                    "x": 280,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_093102],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 11.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_093130",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "093130买单",
                        "schedule": {"mode": "daily", "times": ["09:31:30"]},
                    },
                },
                {
                    "node_id": "sec_sh_093130",
                    "x": 140,
                    "y": 240,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_sh_093130",
                    "x": 280,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_093130],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 11.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_112900",
                    "x": 0,
                    "y": 320,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1129尾分买单",
                        "schedule": {"mode": "daily", "times": ["11:29:00"]},
                    },
                },
                {
                    "node_id": "sec_sz_1129",
                    "x": 140,
                    "y": 320,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "buy_sz_1129",
                    "x": 280,
                    "y": 320,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_093102],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.5, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_145600",
                    "x": 0,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1456尾分买单",
                        "schedule": {"mode": "daily", "times": ["14:56:00"]},
                    },
                },
                {
                    "node_id": "sec_star_1456",
                    "x": 140,
                    "y": 400,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "688001"}]},
                },
                {
                    "node_id": "buy_star_1456",
                    "x": 280,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_093130],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 21.0, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0920_rest",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_early",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_early",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_early",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_093100_cancel",
                    "source_port_id": "start",
                    "target_node_id": "open_early",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "open_early",
                    "source_port_id": "out",
                    "target_node_id": "cancel_early",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "trig_093102",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_093102",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "sec_sh_093102",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_093102",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "trig_093130",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_093130",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "sec_sh_093130",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_093130",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "trig_112900",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_1129",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "sec_sz_1129",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_1129",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e11",
                    "source_node_id": "trig_145600",
                    "source_port_id": "start",
                    "target_node_id": "sec_star_1456",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e12",
                    "source_node_id": "sec_star_1456",
                    "source_port_id": "out",
                    "target_node_id": "buy_star_1456",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert summary["assumptions"]["minute_precision_trade_days"] == [D1.isoformat()]

        plans_by_key = {(p["position"]["unit_id"], p["position"]["security"]["code"]): p for p in summary["plans"]}
        orders_by_plan = {o["plan_id"]: o for o in summary["orders"]}

        early_order = orders_by_plan[plans_by_key[(uid_early, "600519")]["plan_id"]]
        assert early_order["filled_shares"] == 0
        assert early_order["termination"] == "remainder_cancelled"

        fills_info = [
            (
                f["position"]["unit_id"],
                f["position"]["security"]["code"],
                f["shares"],
                Decimal(f["price"]),
                f["filled_at"],
            )
            for f in summary["fills"]
        ]
        assert fills_info == [
            (uid_093102, "600519", 100, Decimal("10.10"), "2024-06-03T09:31:03+08:00"),
            (uid_093130, "600519", 100, Decimal("10.30"), "2024-06-03T09:31:33+08:00"),
            (uid_093102, "000001", 100, Decimal("10.34"), "2024-06-03T11:30:00+08:00"),
            (uid_093130, "688001", 200, Decimal("20.45"), "2024-06-03T14:57:00+08:00"),
        ]


def test_fine_matching_second_precision_subminute_trigger_advances_cursor_before_cancel(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice_second_precision_subminute_advance")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")

    bench.market_cap.trades_by_key[(sec_sh, D1)] = HistoricalTrades(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 31, 1, tzinfo=BEIJING),
                price=Decimal("10.05"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2024, 6, 3, 9, 31, 5, tzinfo=BEIJING),
                price=Decimal("10.20"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
        timestamp_precision="second",
    )
    bench.market_cap.trades_by_key[(sec_sz, D1)] = HistoricalTrades(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2024, 6, 3, 9, 31, 5, tzinfo=BEIJING),
                price=Decimal("10.05"),
                shares=4000,
                side="buy",
                kind="continuous",
            ),
        ),
        timestamp_precision="second",
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "秒级分笔游标单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "秒级分笔亚分钟触发先行撮合再撤单验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_093000",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "开盘挂单",
                        "schedule": {"mode": "daily", "times": ["09:30:00"]},
                    },
                },
                {
                    "node_id": "sec_both",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SZ", "code": "000001"},
                        ],
                    },
                },
                {
                    "node_id": "buy_both",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_093102_cancel",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "093102撤单",
                        "schedule": {"mode": "daily", "times": ["09:31:02"]},
                    },
                },
                {
                    "node_id": "open_orders_node",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [uid]},
                },
                {
                    "node_id": "cancel_node",
                    "x": 280,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "scope": "current_workflow",
                        "side": "buy",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_093000",
                    "source_port_id": "start",
                    "target_node_id": "sec_both",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_both",
                    "source_port_id": "out",
                    "target_node_id": "buy_both",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_093102_cancel",
                    "source_port_id": "start",
                    "target_node_id": "open_orders_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "open_orders_node",
                    "source_port_id": "out",
                    "target_node_id": "cancel_node",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {"matching_mode": "fine"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert summary["assumptions"]["minute_precision_trade_days"] == []

        plans_by_code = {p["position"]["security"]["code"]: p for p in summary["plans"]}
        orders_by_plan = {o["plan_id"]: o for o in summary["orders"]}

        sh_order = orders_by_plan[plans_by_code["600519"]["plan_id"]]
        assert sh_order["termination"] == "filled"
        assert sh_order["filled_shares"] == 100

        sz_order = orders_by_plan[plans_by_code["000001"]["plan_id"]]
        assert sz_order["termination"] == "remainder_cancelled"
        assert sz_order["filled_shares"] == 0

        fills_info = [
            (f["position"]["security"]["code"], f["shares"], Decimal(f["price"]), f["filled_at"])
            for f in summary["fills"]
        ]
        assert fills_info == [
            ("600519", 100, Decimal("10.05"), "2024-06-03T09:31:01+08:00"),
        ]


def test_fine_matching_missing_trades_standard_fallback_subminute_order_defers_to_next_full_minute(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = FineMatchingBench(tmp_path / "slice_fine_fallback_subminute_defer")
    sec_sh = Security("SH", "600519")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.40"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 31): (
                    Decimal("9.40"),
                    Decimal("9.50"),
                    Decimal("9.35"),
                    Decimal("9.45"),
                    Decimal(10000),
                ),
                time(9, 32): (
                    Decimal("9.50"),
                    Decimal("9.60"),
                    Decimal("9.45"),
                    Decimal("9.55"),
                    Decimal(10000),
                ),
                time(9, 33): (
                    Decimal("10.18"),
                    Decimal("10.25"),
                    Decimal("10.15"),
                    Decimal("10.20"),
                    Decimal(10000),
                ),
            },
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "精细降级防偷看单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "精细缺分笔降级标准模式亚分钟顺延验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_093102",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "093102触发",
                        "schedule": {"mode": "daily", "times": ["09:31:02"]},
                    },
                },
                {
                    "node_id": "sec_sh",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_sh",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.5, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_093102",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
                "matching": {
                    "matching_mode": "fine",
                    "fine_fallback": "downgrade",
                    "slippage_value": "0",
                },
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert summary["assumptions"]["fine_degraded_order_count"] == 1
        assert summary["assumptions"]["minute_precision_trade_days"] == []

        orders_by_plan = {o["plan_id"]: o for o in summary["orders"]}
        plans_by_code = {p["position"]["security"]["code"]: p for p in summary["plans"]}

        sh_order = orders_by_plan[plans_by_code["600519"]["plan_id"]]
        assert sh_order["effective_at"] == "2024-06-03T09:31:02+08:00"
        assert sh_order["termination"] == "filled"

        fills_info = [
            (f["position"]["security"]["code"], f["shares"], Decimal(f["price"]), f["filled_at"])
            for f in summary["fills"]
        ]
        assert fills_info == [
            ("600519", 100, Decimal("10.18"), "2024-06-03T09:33:00+08:00"),
        ]
