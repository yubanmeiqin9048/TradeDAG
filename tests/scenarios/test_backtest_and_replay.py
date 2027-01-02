from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from typing import Any, cast
from uuid import uuid4
from weakref import ref

import pytest
from starlette.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    CapitalChanges,
    CorporateAction,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalOpeningAuction,
    History,
    InputSpec,
    LimitEvents,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
    is_etf_security,
    is_ordinary_stock,
)
from tradedag_sdk.market import DragonBoard, MarketCapability, StopSignal
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceReadMode, SourcesCapability, SourceStrategy
from tradedag_sdk.types import Side

from tests.support.backtest_helpers import BenchClock, setup_memory_backtest_plugins
from tradedag.backtest import (
    BacktestMatchingConfig,
    BacktestRunner,
    LockedWorkflowSpec,
    SourcesBackendAdapter,
    prepare_backtest_config,
)
from tradedag.kernel.calendar import XshgCalendar
from tradedag.market.models import ApproximationUsageTracker
from tradedag.market.service import MarketService
from tradedag.runtime.workbench import open_workbench
from tradedag.trading.models import Pricing, TradeRule
from tradedag.trading.rules import price_at
from tradedag.trading.venues.sim_historical import HistoricalMatchHost

BASE = "http://127.0.0.1:9001"
STOCK_SH = Security("SH", "600519", "贵州茅台")
STOCK_SZ = Security("SZ", "000001", "平安银行")
ETF_SH = Security("SH", "510300", "沪深300ETF")
D1 = date(2024, 6, 3)
D2 = date(2024, 6, 4)
D3 = date(2024, 6, 5)


def _historical_quote(
    security: Security,
    at: datetime,
    *,
    last: Decimal | None,
    previous_close: Decimal = Decimal("10.00"),
) -> Quote:
    stamp = Stamp("q-pit", at, at, at.date(), "mem_market")
    return Quote(
        security=security,
        stamp=stamp,
        last=last,
        open=last,
        previous_close=previous_close,
        change_rate=None,
        bids=(),
        asks=(),
        book_stamp=None,
        high=last,
        volume_shares=Decimal(10000) if last is not None else None,
        amount=(last * Decimal(10000)) if last is not None else None,
        low=last,
        problems=(),
    )


def _historical_facts(
    security: Security,
    at: datetime,
    *,
    is_etf: bool = False,
    lower_limit: Decimal | None = Decimal("9.00"),
    upper_limit: Decimal | None = Decimal("11.00"),
) -> SecurityFacts:
    stamp = Stamp("f-pit", at, at, at.date(), "mem_market")
    return SecurityFacts(
        security=security,
        stamp=stamp,
        ordinary_a_share=not is_etf,
        st=False,
        suspended=False,
        exchange_traded_etf=is_etf,
        t_plus_zero=False if not is_etf else None,
        upper_limit=upper_limit,
        lower_limit=lower_limit,
    )


def test_book_pricing_approximation_handles_sides_ticks_offsets_clamping_and_toggle() -> None:
    at_1030 = datetime(2024, 6, 3, 10, 30, tzinfo=BEIJING)
    quote = _historical_quote(STOCK_SH, at_1030, last=Decimal("10.00"))
    facts = _historical_facts(STOCK_SH, at_1030)
    tracker = ApproximationUsageTracker()

    with pytest.raises(Rejected) as disabled_exc:
        price_at(
            STOCK_SH,
            TradeRule(0, Pricing("counterparty", rank=2)),
            quote,
            facts,
            at_1030,
            side="buy",
            allow_book_approximation=False,
            on_book_approximation=tracker.record_book_pricing,
        )
    assert disabled_exc.value.problem.code == "missing_input"
    assert tracker.snapshot().book_pricing_count == 0

    at_0920 = datetime(2024, 6, 3, 9, 20, tzinfo=BEIJING)
    pre_open_quote = _historical_quote(STOCK_SH, at_0920, last=None)
    pre_open_facts = _historical_facts(STOCK_SH, at_0920)
    with pytest.raises(Rejected) as pre_open_exc:
        price_at(
            STOCK_SH,
            TradeRule(0, Pricing("counterparty", rank=1)),
            pre_open_quote,
            pre_open_facts,
            at_0920,
            side="buy",
            allow_book_approximation=True,
            on_book_approximation=tracker.record_book_pricing,
        )
    assert pre_open_exc.value.problem.code == "blocked"
    assert tracker.snapshot().book_pricing_count == 0

    no_last_quote = _historical_quote(STOCK_SH, at_1030, last=None)
    with pytest.raises(Rejected) as no_last_exc:
        price_at(
            STOCK_SH,
            TradeRule(0, Pricing("counterparty", rank=1)),
            no_last_quote,
            facts,
            at_1030,
            side="buy",
            allow_book_approximation=True,
            on_book_approximation=tracker.record_book_pricing,
        )
    assert no_last_exc.value.problem.code == "missing_input"
    assert tracker.snapshot().book_pricing_count == 0

    cases: list[tuple[Side, Pricing, Decimal]] = [
        ("buy", Pricing("counterparty", rank=3), Decimal("10.02")),
        ("buy", Pricing("same_side", rank=2), Decimal("9.99")),
        ("sell", Pricing("counterparty", rank=4), Decimal("9.97")),
        ("sell", Pricing("same_side", rank=5), Decimal("10.04")),
        ("buy", Pricing("counterparty", rank=2), Decimal("10.01")),
        ("sell", Pricing("counterparty", rank=2), Decimal("9.99")),
    ]
    for side, pricing, expected in cases:
        res = price_at(
            STOCK_SH,
            TradeRule(0, pricing),
            quote,
            facts,
            at_1030,
            side=side,
            allow_book_approximation=True,
            on_book_approximation=tracker.record_book_pricing,
        )
        assert res.price == expected
        assert res.source_kind == "realtime"
    assert tracker.snapshot().book_pricing_count == len(cases)

    near_high = _historical_quote(STOCK_SH, at_1030, last=Decimal("10.99"))
    clamped_hi = price_at(
        STOCK_SH,
        TradeRule(0, Pricing("counterparty", rank=5, offset_mode="amount", offset_value=Decimal("0.05"))),
        near_high,
        facts,
        at_1030,
        side="buy",
        allow_book_approximation=True,
        on_book_approximation=tracker.record_book_pricing,
    )
    assert clamped_hi.price == Decimal("11.00")

    near_low = _historical_quote(STOCK_SH, at_1030, last=Decimal("9.01"))
    clamped_lo = price_at(
        STOCK_SH,
        TradeRule(0, Pricing("counterparty", rank=5)),
        near_low,
        facts,
        at_1030,
        side="sell",
        allow_book_approximation=True,
        on_book_approximation=tracker.record_book_pricing,
    )
    assert clamped_lo.price == Decimal("9.00")

    etf_quote = _historical_quote(
        ETF_SH,
        at_1030,
        last=Decimal("3.456"),
        previous_close=Decimal("3.450"),
    )
    etf_facts = _historical_facts(ETF_SH, at_1030, is_etf=True, lower_limit=None, upper_limit=None)
    etf_buy = price_at(
        ETF_SH,
        TradeRule(0, Pricing("counterparty", rank=3)),
        etf_quote,
        etf_facts,
        at_1030,
        side="buy",
        allow_book_approximation=True,
        on_book_approximation=tracker.record_book_pricing,
    )
    assert etf_buy.price == Decimal("3.458")
    etf_sell = price_at(
        ETF_SH,
        TradeRule(0, Pricing("counterparty", rank=3, offset_mode="amount", offset_value=Decimal("-0.005"))),
        etf_quote,
        etf_facts,
        at_1030,
        side="sell",
        allow_book_approximation=True,
        on_book_approximation=tracker.record_book_pricing,
    )
    assert etf_sell.price == Decimal("3.449")


def _make_day_minute_bars(
    day: date,
    *,
    base_price: Decimal = Decimal("10.00"),
    step_price: Decimal = Decimal("0.01"),
    volume_shares: Decimal = Decimal(10000),
) -> tuple[HistoricalMinuteBar, ...]:
    bars: list[HistoricalMinuteBar] = []
    idx = 0
    for start_t in (time(9, 30), time(13, 0)):
        session_start = datetime.combine(day, start_t, BEIJING)
        for offset in range(120):
            start = session_start + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            px = base_price + Decimal(idx % 20) * step_price
            bars.append(
                HistoricalMinuteBar(
                    start=start,
                    end=end,
                    open=px,
                    high=px + step_price * 2,
                    low=max(step_price, px - step_price),
                    close=px + step_price,
                    volume_shares=volume_shares,
                    amount=(px * volume_shares).quantize(Decimal("0.01")),
                )
            )
            idx += 1
    return tuple(bars)


class _ReplayMarketCap(MarketCapability):
    def __init__(self, clock: BenchClock) -> None:
        self.clock = clock
        self.intraday_calls: list[tuple[Security, date]] = []
        self.intraday_by_key: dict[tuple[Security, date], HistoricalIntraday] = {}
        self.daily_by_sec: dict[Security, list[HistoricalDailyBar]] = {}
        self.opening_auctions_by_key: dict[tuple[Security, date], HistoricalOpeningAuction] = {}
        self.actions_by_sec: dict[Security, tuple[CorporateAction, ...]] = {}
        self.static_by_sec: dict[Security, SecurityFacts] = {}
        self.intraday_enter_events: dict[date, Event] = {}
        self.intraday_gate_events: dict[date, Event] = {}

    @staticmethod
    def _ident(sec: Security) -> Security:
        return Security(sec.market, sec.code)

    def _stamp(self) -> Stamp:
        now = self.clock.now()
        return Stamp(uuid4().hex, now, now, now.date(), "mem_market")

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
                industry="白酒" if ordinary else None,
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
            self.intraday_calls.append((ident, trading_date))
            enter_ev = self.intraday_enter_events.get(trading_date)
            if enter_ev is not None:
                enter_ev.set()
            gate_ev = self.intraday_gate_events.get(trading_date)
            if gate_ev is not None:
                gate_ev.wait(timeout=5.0)
            configured = self.intraday_by_key.get((ident, trading_date))
            if configured is not None:
                out[ident] = configured
                continue
            step = Decimal("0.001") if is_etf_security(security) else Decimal("0.01")
            base = Decimal("3.450") if is_etf_security(security) else Decimal("10.00")
            out[ident] = HistoricalIntraday(
                security=ident,
                trading_date=trading_date,
                stamp=self._stamp(),
                series_kind="ohlc",
                previous_close=base,
                open_price=base,
                bars=_make_day_minute_bars(trading_date, base_price=base, step_price=step),
            )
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
            ident = self._ident(security)
            if ident in self.daily_by_sec:
                bars = tuple(b for b in self.daily_by_sec[ident] if start_date <= b.trading_date <= end_date)
                out[ident] = HistoricalDailyBars(ident, start_date, end_date, self._stamp(), bars)
                continue
            base = Decimal("3.450") if is_etf_security(ident) else Decimal("10.00")
            generated: list[HistoricalDailyBar] = []
            cursor = max(start_date, end_date - timedelta(days=260))
            while cursor <= end_date:
                if cursor.weekday() < 5:
                    configured = self.intraday_by_key.get((ident, cursor))
                    if configured is not None:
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
            out[ident] = HistoricalDailyBars(ident, start_date, end_date, self._stamp(), tuple(generated))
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
        return DragonBoard(self._stamp(), day, frozenset())

    def limit_events(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> LimitEvents:
        del as_of, deadline, stop
        return LimitEvents(self._stamp(), frozenset(days), ())


class _ReplaySourcesCap(SourcesCapability):
    def __init__(self) -> None:
        self.catalog: tuple[SourceStrategy, ...] = (
            SourceStrategy("morning_pick", "早盘精选", point_in_time=True),
            SourceStrategy("midday_pick", "午盘精选", point_in_time=True),
            SourceStrategy("static_board", "静态板块", point_in_time=False),
        )
        self.reads: list[tuple[str, date, datetime]] = []
        self.members_by_strategy: dict[str, tuple[Security, ...]] = {
            "morning_pick": (STOCK_SH,),
            "midday_pick": (STOCK_SZ,),
            "static_board": (STOCK_SH, ETF_SH),
        }
        self.publish_times: dict[str, time] = {
            "morning_pick": time(9, 25),
            "midday_pick": time(10, 30),
        }

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return self.catalog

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
        del deadline, observed, mode, stop
        local_as_of = as_of.astimezone(BEIJING)
        self.reads.append((strategy_id, trading_date, local_as_of))
        pub_t = self.publish_times.get(strategy_id)
        ready_at = datetime.combine(trading_date, pub_t, BEIJING) if pub_t is not None else local_as_of
        if pub_t is not None and local_as_of < ready_at:
            return SourceObservation(
                "pending",
                members=(),
                received_at=local_as_of,
                next_check_at=ready_at,
                cutoff=ready_at,
                replace=False,
            )
        return SourceObservation(
            "complete",
            members=self.members_by_strategy.get(strategy_id, ()),
            received_at=local_as_of,
            available_at=ready_at,
            replace=True,
        )


class ReplayBench:
    def __init__(self, path: Path, *, now: datetime | None = None) -> None:
        self.path = path
        self.clock = BenchClock(now or datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
        self.market_cap = _ReplayMarketCap(self.clock)
        self.sources_cap = _ReplaySourcesCap()
        self.wake = Event()
        self.plugins = setup_memory_backtest_plugins(path, self.market_cap, self.sources_cap)

    @contextmanager
    def open(self) -> Generator[TestClient]:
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


def test_canvas_replay_prestart_validations_unit_mapping_isolation_and_http_lifecycle(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = ReplayBench(tmp_path / "replay_lifecycle")
    with bench.open() as http:
        live_a = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "实盘甲", "max_holdings": 5},
        ).json()["unit_id"]
        live_b = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "实盘乙", "max_holdings": 5},
        ).json()["unit_id"]
        sim_c = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={
                "environment": "simulated",
                "name": "模拟丙",
                "max_holdings": 4,
                "initial_cash": "250000.00",
            },
        ).json()["unit_id"]
        wl = http.post(
            "watchlists",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "正式观察池", "lifetime": "permanent"},
        ).json()
        wl_id = wl["watchlist_id"]
        http.post(
            f"watchlists/{wl_id}/members",
            headers={"Idempotency-Key": uuid4().hex},
            json={"securities": [{"market": "SZ", "code": "000001"}]},
        )

        wf = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "回放草案"},
        ).json()
        wid = wf["workflow_id"]

        manual_only_graph = {
            "nodes": [
                {
                    "node_id": "trig_manual",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "sec_1",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_1",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_a],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}},
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_manual",
                    "source_port_id": "start",
                    "target_node_id": "sec_1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_1",
                    "source_port_id": "out",
                    "target_node_id": "buy_1",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        res_no_trigger = http.post(
            f"workflows/{wid}/replay",
            json={"graph": manual_only_graph, "start_date": "2024-06-03", "end_date": "2024-06-04"},
        )
        assert res_no_trigger.status_code == 422
        assert res_no_trigger.json()["code"] == "invalid"

        timed_base_trigger = {
            "node_id": "trig_daily",
            "x": 0,
            "y": 0,
            "enabled": True,
            "config": {
                "kind": "trigger",
                "name": "早盘触发",
                "schedule": {"mode": "daily", "times": ["09:35:00"]},
            },
        }
        draft_graph: dict[str, Any] = {
            "nodes": [
                timed_base_trigger,
                {
                    "node_id": "src_1",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "morning_pick"},
                },
                {
                    "node_id": "cmp_1",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "double_px",
                                "unit": "yuan",
                                "value": {"kind": "expression", "text": "C * 2"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_live_a",
                    "x": 350,
                    "y": -60,
                    "enabled": True,
                    "name": "甲单元买入",
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_a],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 2}},
                    },
                },
                {
                    "node_id": "buy_live_b_sim_c",
                    "x": 350,
                    "y": 60,
                    "enabled": True,
                    "name": "乙丙单元买入",
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_b, sim_c],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}},
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_daily",
                    "source_port_id": "start",
                    "target_node_id": "src_1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "src_1",
                    "source_port_id": "out",
                    "target_node_id": "cmp_1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "cmp_1",
                    "source_port_id": "out",
                    "target_node_id": "buy_live_a",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "cmp_1",
                    "source_port_id": "out",
                    "target_node_id": "buy_live_b_sim_c",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        for bad_payload in (
            {"graph": draft_graph, "start_date": "2024-06-05", "end_date": "2024-06-03"},
            {"graph": draft_graph, "start_date": "2026-11-21", "end_date": "2026-11-25"},
            {"graph": draft_graph, "start_date": "2024-06-01", "end_date": "2024-06-02"},
            {
                "graph": draft_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "unit_overrides": {live_a: {"initial_capital": "0"}},
            },
            {
                "graph": draft_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "unit_overrides": {live_a: {"initial_capital": "10000.123"}},
            },
        ):
            bad_res = http.post(f"workflows/{wid}/replay", json=bad_payload)
            assert bad_res.status_code == 422, bad_res.text

        empty_fixed_graph = {
            **draft_graph,
            "nodes": [
                *draft_graph["nodes"][:3],
                {
                    **draft_graph["nodes"][3],
                    "config": {**draft_graph["nodes"][3]["config"], "unit_ids": []},
                },
                draft_graph["nodes"][4],
            ],
        }
        assert (
            http.post(
                f"workflows/{wid}/replay",
                json={"graph": empty_fixed_graph, "start_date": "2024-06-03", "end_date": "2024-06-03"},
            ).status_code
            == 422
        )

        no_provenance_inherit_graph = {
            **draft_graph,
            "nodes": [
                *draft_graph["nodes"][:3],
                {
                    **draft_graph["nodes"][3],
                    "config": {
                        **draft_graph["nodes"][3]["config"],
                        "unit_scope": "inherit",
                        "unit_ids": [],
                    },
                },
                draft_graph["nodes"][4],
            ],
        }
        assert (
            http.post(
                f"workflows/{wid}/replay",
                json={"graph": no_provenance_inherit_graph, "start_date": "2024-06-03", "end_date": "2024-06-03"},
            ).status_code
            == 422
        )

        unknown_unit_graph = {
            **draft_graph,
            "nodes": [
                *draft_graph["nodes"][:3],
                {
                    **draft_graph["nodes"][3],
                    "config": {**draft_graph["nodes"][3]["config"], "unit_ids": ["nonexistent_unit"]},
                },
                draft_graph["nodes"][4],
            ],
        }
        assert (
            http.post(
                f"workflows/{wid}/replay",
                json={"graph": unknown_unit_graph, "start_date": "2024-06-03", "end_date": "2024-06-03"},
            ).status_code
            == 422
        )

        custom_fee = {
            "commission_rate": "0.0003",
            "minimum_commission": "6.00",
            "transfer_fee_rate": "0.00001",
            "stamp_tax_rate": "0.0005",
            "etf_commission_rate": "0.00015",
            "etf_minimum_commission": "1.00",
        }
        replay_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": draft_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
                "unit_overrides": {
                    live_a: {"fee_rule": custom_fee},
                    live_b: {"initial_capital": "80000.00"},
                },
            },
        )
        assert replay_resp.status_code == 200, replay_resp.text
        summary = replay_resp.json()
        session_id = summary["session_id"]
        assert summary["workflow_id"] == wid
        assert summary["source_kind"] == "draft"
        assert summary["trading_days"] == ["2024-06-03", "2024-06-04"]
        assert Decimal(summary["initial_capital"]) == Decimal("430000.00")
        assert summary["total_rounds"] == 2
        assert summary["order_count"] == 6
        assert "book_pricing" in summary["assumptions"]["used_approximations"]
        assert summary["assumptions"]["book_pricing_count"] == 6

        units_by_id = {u["config"]["unit_id"]: u for u in summary["units"]}
        assert Decimal(units_by_id[live_a]["config"]["initial_capital"]) == Decimal("100000.00")
        assert Decimal(units_by_id[live_a]["config"]["fee_rule"]["minimum_commission"]) == Decimal("6.00")
        assert Decimal(units_by_id[live_a]["config"]["fee_rule"]["etf_minimum_commission"]) == Decimal("1.00")
        assert Decimal(units_by_id[live_b]["config"]["initial_capital"]) == Decimal("80000.00")
        assert Decimal(units_by_id[sim_c]["config"]["initial_capital"]) == Decimal("250000.00")

        fetched_summary = http.get(f"workflows/{wid}/replay/{session_id}")
        assert fetched_summary.status_code == 200
        assert fetched_summary.json()["session_id"] == session_id

        first_run_id = summary["days"][0]["rounds"][0]["run_id"]
        run_detail_resp = http.get(f"workflows/{wid}/replay/{session_id}/runs/{first_run_id}")
        assert run_detail_resp.status_code == 200, run_detail_resp.text
        run_detail = run_detail_resp.json()
        assert run_detail["run"]["run_id"] == first_run_id
        assert len(run_detail["graph"]["nodes"]) == 5
        assert len(run_detail["plans"]) == 3
        assert len(run_detail["orders"]) == 3
        results_by_node = {r["node_id"]: r for r in run_detail["node_results"]}
        assert results_by_node["src_1"]["total"] == 1
        assert results_by_node["cmp_1"]["input_total"] == 1
        assert results_by_node["cmp_1"]["total"] == 1

        members_resp = http.get(
            f"workflows/{wid}/replay/{session_id}/runs/{first_run_id}/nodes/cmp_1/ports/out/members"
        )
        assert members_resp.status_code == 200
        members = members_resp.json()["items"]
        assert len(members) == 1
        assert members[0]["computed_fields"][0]["name"] == "double_px"
        assert members[0]["computed_fields"][0]["value"] is not None

        trace_resp = http.get(
            f"workflows/{wid}/replay/{session_id}/runs/{first_run_id}/trace",
            params={"query": "600519"},
        )
        assert trace_resp.status_code == 200
        trace_data = trace_resp.json()
        assert trace_data["detail_state"] == "available"
        assert len(trace_data["matches"]) == 1
        assert set(trace_data["matches"][0]["visited_node_ids"]) == {
            "src_1",
            "cmp_1",
            "buy_live_a",
            "buy_live_b_sim_c",
        }
        assert len(trace_data["matches"][0]["units"]) == 3

        mtrace_resp = http.get(
            f"workflows/{wid}/replay/{session_id}/runs/{first_run_id}/member-trace",
            params={"market": "SH", "code": "600519"},
        )
        assert mtrace_resp.status_code == 200
        assert "cmp_1" in mtrace_resp.json()["node_ids"]

        assert http.get("runs").json()["total"] == 0
        assert http.get("plans").json()["total"] == 0
        assert http.get("orders").json()["total"] == 0
        formal_units = {u["unit_id"]: u for u in http.get("units").json()["items"]}
        assert Decimal(formal_units[live_a]["cash"]) == Decimal(0)
        assert Decimal(formal_units[sim_c]["cash"]) == Decimal("250000.00")
        assert http.get(f"watchlists/{wl_id}").json()["member_count"] == 1
        assert bench.clock.now() == datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING)

        del_resp = http.delete(f"workflows/{wid}/replay/{session_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["cleared"] is True
        assert http.get(f"workflows/{wid}/replay/{session_id}").status_code == 404


def test_replay_trigger_alignment_subminute_coalescing_condition_history_and_manual_schedules(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = ReplayBench(tmp_path / "replay_triggers")
    bars_d1 = list(_make_day_minute_bars(D1, base_price=Decimal("10.05"), step_price=Decimal("0.01")))
    adjusted_bars: list[HistoricalMinuteBar] = []
    for bar in bars_d1:
        if bar.start.time() == time(9, 30):
            adjusted_bars.append(replace(bar, open=Decimal("10.10"), close=Decimal("10.11"), high=Decimal("10.12")))
        elif bar.start.time() == time(10, 30):
            adjusted_bars.append(replace(bar, open=Decimal("10.75"), close=Decimal("10.77"), high=Decimal("10.78")))
        elif bar.start.time() == time(10, 31):
            adjusted_bars.append(replace(bar, open=Decimal("10.95"), close=Decimal("10.99"), high=Decimal("11.00")))
        else:
            adjusted_bars.append(bar)
    stamp_d1 = Stamp("pit-d1", datetime(2024, 6, 3, 15, 0, tzinfo=BEIJING), None, D1, "mem_market")
    bench.market_cap.intraday_by_key[(Security("SH", "600519"), D1)] = HistoricalIntraday(
        security=Security("SH", "600519"),
        trading_date=D1,
        stamp=stamp_d1,
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.55"),
        bars=tuple(adjusted_bars),
    )
    bench.market_cap.opening_auctions_by_key[(Security("SH", "600519"), D1)] = HistoricalOpeningAuction(
        security=Security("SH", "600519"),
        trading_date=D1,
        stamp=stamp_d1,
        price=Decimal("10.55"),
        matched_shares=50000,
    )
    stamp_d2 = Stamp("pit-d2", datetime(2024, 6, 4, 15, 0, tzinfo=BEIJING), None, D2, "mem_market")
    bench.market_cap.intraday_by_key[(Security("SH", "600519"), D2)] = HistoricalIntraday(
        security=Security("SH", "600519"),
        trading_date=D2,
        stamp=stamp_d2,
        series_kind="ohlc",
        previous_close=Decimal("10.20"),
        open_price=Decimal("10.25"),
        bars=_make_day_minute_bars(D2, base_price=Decimal("10.25"), step_price=Decimal("0.01")),
    )

    with bench.open() as http:
        unit_resp = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "趋势实盘单元", "environment": "live", "max_holdings": 5, "max_single_position_pct": "0.5"},
        )
        assert unit_resp.status_code in (200, 201), unit_resp.text
        live_uid = unit_resp.json()["unit_id"]

        wf_graph = {
            "nodes": [
                {
                    "node_id": "trig_submin",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "15秒轮询",
                        "schedule": {
                            "mode": "interval",
                            "seconds": 15,
                            "windows": [{"start": "09:30:00", "end": "09:34:00"}],
                        },
                    },
                },
                {
                    "node_id": "sec_submin",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "route_streak",
                    "x": 220,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "rules": [
                            {
                                "port_id": "matched",
                                "name": "达标",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "gt",
                                                "threshold": {"kind": "constant", "value": 10.0, "unit": "yuan"},
                                            },
                                        }
                                    ],
                                },
                                "confirmation": {"mode": "consecutive_count", "count": 3},
                                "pass_mode": "first_match",
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_streak",
                    "x": 360,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                        },
                    },
                },
                {
                    "node_id": "trig_auction",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "竞价后秒级定时",
                        "schedule": {"mode": "daily", "times": ["09:25:20"]},
                    },
                },
                {
                    "node_id": "sec_auction",
                    "x": 100,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "cmp_auction",
                    "x": 220,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "obs_px",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "trig_ceil",
                    "x": 0,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘中带秒定时",
                        "schedule": {"mode": "daily", "times": ["10:30:20"]},
                    },
                },
                {
                    "node_id": "sec_ceil",
                    "x": 100,
                    "y": 280,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "cmp_ceil",
                    "x": 220,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "obs_px",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "trig_manual",
                    "x": 0,
                    "y": 420,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "尾盘手动检查", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "sec_manual",
                    "x": 100,
                    "y": 420,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_submin",
                    "source_port_id": "start",
                    "target_node_id": "sec_submin",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_submin",
                    "source_port_id": "out",
                    "target_node_id": "route_streak",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "route_streak",
                    "source_port_id": "matched",
                    "target_node_id": "buy_streak",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "trig_auction",
                    "source_port_id": "start",
                    "target_node_id": "sec_auction",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "sec_auction",
                    "source_port_id": "out",
                    "target_node_id": "cmp_auction",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "trig_ceil",
                    "source_port_id": "start",
                    "target_node_id": "sec_ceil",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "sec_ceil",
                    "source_port_id": "out",
                    "target_node_id": "cmp_ceil",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "trig_manual",
                    "source_port_id": "start",
                    "target_node_id": "sec_manual",
                    "target_port_id": "start",
                    "kind": "start",
                },
            ],
        }
        wf_created = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "触发对齐与连续确认工作流"},
        ).json()
        wid = wf_created["workflow_id"]
        saved_rev = http.post(
            f"workflows/{wid}/revisions",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expected_revision_id": wf_created["revision_id"], "graph": wf_graph},
        )
        assert saved_rev.status_code in (200, 201), saved_rev.text

        bad_manual = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "revision",
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "manual_schedules": {"trig_auction": ["14:00:00"]},
            },
        )
        assert bad_manual.status_code == 422

        no_manual_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "revision",
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
            },
        )
        assert no_manual_resp.status_code == 200, no_manual_resp.text
        no_manual_summary = no_manual_resp.json()
        assert all(r["entry_id"] != "trig_manual" for day_tl in no_manual_summary["days"] for r in day_tl["rounds"])

        replay_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "revision",
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
                "manual_schedules": {"trig_manual": ["09:24:59", "09:29:59", "14:00:15", "14:59:59"]},
            },
        )
        assert replay_resp.status_code == 200, replay_resp.text
        summary = replay_resp.json()
        sid = summary["session_id"]

        coalesced = summary["assumptions"]["coalesced_triggers"]
        assert len(coalesced) == 1
        assert coalesced[0]["workflow_id"] == wid
        assert coalesced[0]["node_id"] == "trig_submin"
        assert coalesced[0]["original_seconds"] == 15
        assert coalesced[0]["coalesced_seconds"] == 60

        assert len(summary["days"]) == 2
        for day_idx, day_str in enumerate(("2024-06-03", "2024-06-04")):
            day_rounds = summary["days"][day_idx]["rounds"]
            schedule_pairs = [
                (r["entry_id"], datetime.fromisoformat(r["virtual_time"]).astimezone(BEIJING).strftime("%H:%M:%S"))
                for r in day_rounds
            ]
            assert schedule_pairs == [
                ("trig_manual", "09:24:59"),
                ("trig_auction", "09:25:20"),
                ("trig_manual", "09:29:59"),
                ("trig_submin", "09:30:00"),
                ("trig_submin", "09:31:00"),
                ("trig_submin", "09:32:00"),
                ("trig_submin", "09:33:00"),
                ("trig_ceil", "10:30:20"),
                ("trig_manual", "14:00:15"),
                ("trig_manual", "14:59:59"),
            ], f"Unexpected schedule on {day_str}: {schedule_pairs}"

            submin_rounds = [r for r in day_rounds if r["entry_id"] == "trig_submin"]
            expected = [0, 0, 1, 0] if day_idx == 0 else [0, 0, 0, 1]
            assert [r["submitted_order_count"] for r in submin_rounds] == expected

        d1_rounds = {r["entry_id"]: r for r in summary["days"][0]["rounds"] if r["entry_id"] != "trig_submin"}
        auc_members = http.get(
            f"workflows/{wid}/replay/{sid}/runs/{d1_rounds['trig_auction']['run_id']}/nodes/cmp_auction/ports/out/members"
        ).json()["items"]
        assert Decimal(str(auc_members[0]["computed_fields"][0]["value"])) == Decimal("10.55")

        ceil_members = http.get(
            f"workflows/{wid}/replay/{sid}/runs/{d1_rounds['trig_ceil']['run_id']}/nodes/cmp_ceil/ports/out/members"
        ).json()["items"]
        assert Decimal(str(ceil_members[0]["computed_fields"][0]["value"])) == Decimal("10.25")


def test_replay_watchlists_causal_ordering_loop_protection_book_pricing_toggle_and_live_unit_conflict_isolation(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = ReplayBench(tmp_path / "replay_causal")
    for d, px in ((D1, Decimal("10.20")), (D2, Decimal("10.80"))):
        stamp = Stamp(f"pit-{d}", datetime.combine(d, time(15, 0), BEIJING), None, d, "mem_market")
        bench.market_cap.intraday_by_key[(Security("SH", "600519"), d)] = HistoricalIntraday(
            security=Security("SH", "600519"),
            trading_date=d,
            stamp=stamp,
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=px,
            bars=_make_day_minute_bars(d, base_price=px, step_price=Decimal(0)),
        )

    with bench.open() as http:
        live_buyer = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "实盘买方单元", "environment": "live", "max_holdings": 5, "max_single_position_pct": "1.0"},
        ).json()["unit_id"]
        live_seller = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "实盘卖方单元", "environment": "live", "max_holdings": 5, "max_single_position_pct": "1.0"},
        ).json()["unit_id"]

        wl_daily = http.post(
            "watchlists",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "当日观察池", "lifetime": "trading_day"},
        ).json()["watchlist_id"]
        wl_perm = http.post(
            "watchlists",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "跨日持仓观察池", "lifetime": "permanent"},
        ).json()["watchlist_id"]
        wl_loop = http.post(
            "watchlists",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "防环测试池", "lifetime": "trading_day"},
        ).json()["watchlist_id"]

        book_graph = {
            "nodes": [
                {
                    "node_id": "trig_book",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘口定价触发",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "sec_mix",
                    "x": 120,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SH", "code": "510300"},
                        ],
                    },
                },
                {
                    "node_id": "buy_book",
                    "x": 260,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_buyer],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "counterparty", "rank": 2},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "eb1",
                    "source_node_id": "trig_book",
                    "source_port_id": "start",
                    "target_node_id": "sec_mix",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "eb2",
                    "source_node_id": "sec_mix",
                    "source_port_id": "out",
                    "target_node_id": "buy_book",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        wf_created = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "盘口近似开关工作流"},
        ).json()
        wid_book = wf_created["workflow_id"]
        saved_book = http.post(
            f"workflows/{wid_book}/revisions",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expected_revision_id": wf_created["revision_id"], "graph": book_graph},
        )
        assert saved_book.status_code in (200, 201), saved_book.text
        rev_v1 = http.get(f"workflows/{wid_book}").json()["revision_id"]

        off_resp = http.post(
            f"workflows/{wid_book}/replay",
            json={
                "source_kind": "revision",
                "revision_id": rev_v1,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "approximations": {"book_pricing": False},
            },
        )
        assert off_resp.status_code == 200, off_resp.text
        off_summary = off_resp.json()
        assert off_summary["order_count"] == 0
        assert off_summary["days"][0]["rounds"][0]["skip_count"] == 2
        assert "book_pricing" not in off_summary["assumptions"]["used_approximations"]
        off_run_id = off_summary["days"][0]["rounds"][0]["run_id"]
        off_detail = http.get(f"workflows/{wid_book}/replay/{off_summary['session_id']}/runs/{off_run_id}").json()
        assert len(off_detail["skips"]) == 2
        assert all("盘口" in sk["reason"] for sk in off_detail["skips"])

        on_resp = http.post(
            f"workflows/{wid_book}/replay",
            json={
                "source_kind": "revision",
                "revision_id": rev_v1,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "approximations": {"book_pricing": True},
            },
        )
        assert on_resp.status_code == 200, on_resp.text
        on_summary = on_resp.json()
        assert on_summary["order_count"] == 2
        assert "book_pricing" in on_summary["assumptions"]["used_approximations"]
        on_run_id = on_summary["days"][0]["rounds"][0]["run_id"]
        on_detail = http.get(f"workflows/{wid_book}/replay/{on_summary['session_id']}/runs/{on_run_id}").json()
        prices_by_code = {p["position"]["security"]["code"]: Decimal(p["limit_price"]) for p in on_detail["plans"]}
        assert prices_by_code["600519"] == Decimal("10.21")
        assert prices_by_code["510300"].as_tuple().exponent == -3

        wl_causal_graph = {
            "nodes": [
                {
                    "node_id": "trig_d1_seed",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "早盘入池与挂单",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_sh",
                    "x": 120,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "write_daily",
                    "x": 260,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_daily,
                        "operation": "add",
                        "update_existing": False,
                    },
                },
                {
                    "node_id": "write_perm",
                    "x": 260,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_perm,
                        "operation": "add",
                        "update_existing": False,
                    },
                },
                {
                    "node_id": "buy_unfilled",
                    "x": 260,
                    "y": 60,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_buyer],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "lower_limit"},
                            },
                        },
                    },
                },
                {
                    "node_id": "trig_update_only",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘中仅更新既有成员",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_upd",
                    "x": 120,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "upd_daily",
                    "x": 260,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_daily,
                        "operation": "add",
                        "update_existing": True,
                    },
                },
                {
                    "node_id": "trig_check_pools",
                    "x": 0,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "盘前检查跨日股票池",
                        "schedule": {"mode": "daily", "times": ["09:20:00"]},
                    },
                },
                {
                    "node_id": "read_daily",
                    "x": 120,
                    "y": 260,
                    "enabled": True,
                    "config": {"kind": "watchlist", "watchlist_id": wl_daily},
                },
                {
                    "node_id": "read_perm",
                    "x": 120,
                    "y": 310,
                    "enabled": True,
                    "config": {"kind": "watchlist", "watchlist_id": wl_perm},
                },
                {
                    "node_id": "trig_eod_order_ev",
                    "x": 0,
                    "y": 420,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "委托终结事件入口",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "any_terminal",
                            "scope": "units",
                            "unit_ids": [live_buyer],
                        },
                    },
                },
                {
                    "node_id": "cmp_order_ev",
                    "x": 140,
                    "y": 420,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "tag",
                                "unit": "number",
                                "value": {"kind": "constant", "value": 1.0, "unit": "number"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "trig_1500_timed",
                    "x": 0,
                    "y": 540,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "15点定时入口",
                        "schedule": {"mode": "daily", "times": ["15:00:00"]},
                    },
                },
                {
                    "node_id": "sec_sz_1500",
                    "x": 120,
                    "y": 540,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "write_daily_1500",
                    "x": 260,
                    "y": 540,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_daily,
                        "operation": "add",
                        "update_existing": False,
                    },
                },
                {
                    "node_id": "trig_wl_ev",
                    "x": 0,
                    "y": 660,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "当日池入池事件入口",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_daily, "change": "joined"},
                    },
                },
                {
                    "node_id": "cmp_wl_ev",
                    "x": 140,
                    "y": 660,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "tag",
                                "unit": "number",
                                "value": {"kind": "constant", "value": 2.0, "unit": "number"},
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "c1",
                    "source_node_id": "trig_d1_seed",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "c2",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "write_daily",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "c3",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "write_perm",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "c4",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "buy_unfilled",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "c5",
                    "source_node_id": "trig_update_only",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_upd",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "c6",
                    "source_node_id": "sec_sh_upd",
                    "source_port_id": "out",
                    "target_node_id": "upd_daily",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "c7",
                    "source_node_id": "trig_check_pools",
                    "source_port_id": "start",
                    "target_node_id": "read_daily",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "c8",
                    "source_node_id": "trig_check_pools",
                    "source_port_id": "start",
                    "target_node_id": "read_perm",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "c_oe",
                    "source_node_id": "trig_eod_order_ev",
                    "source_port_id": "out",
                    "target_node_id": "cmp_order_ev",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "c9",
                    "source_node_id": "trig_1500_timed",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_1500",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "c10",
                    "source_node_id": "sec_sz_1500",
                    "source_port_id": "out",
                    "target_node_id": "write_daily_1500",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "c_we",
                    "source_node_id": "trig_wl_ev",
                    "source_port_id": "out",
                    "target_node_id": "cmp_wl_ev",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        causal_resp = http.post(
            f"workflows/{wid_book}/replay",
            json={
                "source_kind": "draft",
                "graph": wl_causal_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
                "approximations": {"book_pricing": True, "static_facts": True, "non_pit_sources": False},
            },
        )
        assert causal_resp.status_code == 200, causal_resp.text
        causal_summary = causal_resp.json()
        csid = causal_summary["session_id"]

        d1_rounds = causal_summary["days"][0]["rounds"]
        rounds_at_1000 = [
            r
            for r in d1_rounds
            if datetime.fromisoformat(r["virtual_time"]).astimezone(BEIJING).strftime("%H:%M:%S") == "10:00:00"
        ]
        assert [r["entry_id"] for r in rounds_at_1000] == ["trig_update_only"]

        rounds_at_1500 = [
            r
            for r in d1_rounds
            if datetime.fromisoformat(r["virtual_time"]).astimezone(BEIJING).strftime("%H:%M:%S") == "15:00:00"
        ]
        assert [r["trigger_kind"] for r in rounds_at_1500] == ["order_event", "daily", "watchlist_event"]
        assert [r["entry_id"] for r in rounds_at_1500] == ["trig_eod_order_ev", "trig_1500_timed", "trig_wl_ev"]

        d2_check_round = next(r for r in causal_summary["days"][1]["rounds"] if r["entry_id"] == "trig_check_pools")
        d2_detail = http.get(f"workflows/{wid_book}/replay/{csid}/runs/{d2_check_round['run_id']}").json()
        d2_nodes = {nr["node_id"]: nr for nr in d2_detail["node_results"]}
        assert d2_nodes["read_daily"]["total"] == 0
        assert d2_nodes["read_perm"]["total"] == 1
        perm_members = http.get(
            f"workflows/{wid_book}/replay/{csid}/runs/{d2_check_round['run_id']}/nodes/read_perm/ports/out/members"
        ).json()["items"]
        assert Decimal(perm_members[0]["watchlist_snapshot"]["entry_price"]) == Decimal("10.20")

        assert http.get(f"watchlists/{wl_daily}").json()["member_count"] == 0
        assert http.get(f"watchlists/{wl_perm}").json()["member_count"] == 0

        loop_graph = {
            "nodes": [
                {
                    "node_id": "trig_seed_loop",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "启动环路种子",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_loop_a",
                    "x": 120,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "write_loop_seed",
                    "x": 260,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_loop,
                        "operation": "add",
                        "update_existing": False,
                    },
                },
                {
                    "node_id": "trig_loop_ev",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "环路池入池事件",
                        "schedule": {
                            "mode": "watchlist_event",
                            "watchlist_id": wl_loop,
                            "change": "joined",
                        },
                    },
                },
                {
                    "node_id": "sec_loop_b",
                    "x": 120,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "replace_loop",
                    "x": 260,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_loop,
                        "operation": "replace",
                        "update_existing": True,
                    },
                },
                {
                    "node_id": "trig_loop_rem_ev",
                    "x": 0,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "环路池移出事件",
                        "schedule": {
                            "mode": "watchlist_event",
                            "watchlist_id": wl_loop,
                            "change": "removed",
                        },
                    },
                },
                {
                    "node_id": "sec_loop_a2",
                    "x": 120,
                    "y": 280,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "replace_loop_back",
                    "x": 260,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_loop,
                        "operation": "replace",
                        "update_existing": True,
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "l1",
                    "source_node_id": "trig_seed_loop",
                    "source_port_id": "start",
                    "target_node_id": "sec_loop_a",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "l2",
                    "source_node_id": "sec_loop_a",
                    "source_port_id": "out",
                    "target_node_id": "write_loop_seed",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "l3",
                    "source_node_id": "trig_loop_ev",
                    "source_port_id": "start",
                    "target_node_id": "sec_loop_b",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "l4",
                    "source_node_id": "sec_loop_b",
                    "source_port_id": "out",
                    "target_node_id": "replace_loop",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "l5",
                    "source_node_id": "trig_loop_rem_ev",
                    "source_port_id": "start",
                    "target_node_id": "sec_loop_a2",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "l6",
                    "source_node_id": "sec_loop_a2",
                    "source_port_id": "out",
                    "target_node_id": "replace_loop_back",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        loop_resp = http.post(
            f"workflows/{wid_book}/replay",
            json={
                "source_kind": "draft",
                "graph": loop_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
            },
        )
        assert loop_resp.status_code == 200, loop_resp.text
        loop_rounds = loop_resp.json()["days"][0]["rounds"]
        assert 2 <= len(loop_rounds) <= 14

        seen_effective_checks: list[tuple[datetime, int]] = []

        class _NextTickFillMatcher:
            def __init__(self, config: BacktestMatchingConfig) -> None:
                self._config = config

            @property
            def config(self) -> BacktestMatchingConfig:
                return self._config

            def on_open_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
                del sandbox, at

            def on_continuous_tick(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
                eligible = sandbox.active_orders_before(at)
                seen_effective_checks.append((at, len(eligible)))
                for plan, order in eligible:
                    rem = order.remaining_shares or 0
                    if rem > 0:
                        sandbox.record_order_fill(order.order_id, shares=rem, price=plan.limit_price, filled_at=at)

            def on_close_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
                del sandbox, at

        replay_mgr = cast(Any, http.app).state.canvas_replay
        replay_mgr._matcher_factory = lambda cfg: _NextTickFillMatcher(cfg)
        try:
            two_live_graph = {
                "nodes": [
                    {
                        "node_id": "trig_0935_seed_seller",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "trigger",
                            "name": "首日实盘卖方建仓",
                            "schedule": {"mode": "daily", "times": ["09:35:00"]},
                        },
                    },
                    {
                        "node_id": "sec_seed",
                        "x": 120,
                        "y": 0,
                        "enabled": True,
                        "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                    },
                    {
                        "node_id": "buy_seller_seed",
                        "x": 260,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "trade",
                            "action": "buy",
                            "unit_scope": "fixed",
                            "unit_ids": [live_seller],
                            "sizing": {
                                "mode": "fixed_shares",
                                "value": {"kind": "constant", "value": 100, "unit": "shares"},
                            },
                            "rule": {
                                "priority": 0,
                                "pricing": {
                                    "mode": "value",
                                    "value": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                            },
                        },
                    },
                    {
                        "node_id": "trig_1000_opposite",
                        "x": 0,
                        "y": 140,
                        "enabled": True,
                        "config": {
                            "kind": "trigger",
                            "name": "两实盘映射单元反向同轮意图",
                            "schedule": {"mode": "daily", "times": ["10:00:00"]},
                        },
                    },
                    {
                        "node_id": "pos_seller",
                        "x": 120,
                        "y": 110,
                        "enabled": True,
                        "config": {"kind": "positions", "unit_ids": [live_seller]},
                    },
                    {
                        "node_id": "sell_seller",
                        "x": 260,
                        "y": 110,
                        "enabled": True,
                        "config": {
                            "kind": "trade",
                            "action": "sell",
                            "unit_scope": "inherit",
                            "unit_ids": [],
                            "sizing": {
                                "mode": "fixed_shares",
                                "value": {"kind": "constant", "value": 100, "unit": "shares"},
                            },
                            "rule": {
                                "priority": 0,
                                "pricing": {
                                    "mode": "value",
                                    "value": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                            },
                        },
                    },
                    {
                        "node_id": "sec_buyer",
                        "x": 120,
                        "y": 180,
                        "enabled": True,
                        "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                    },
                    {
                        "node_id": "buy_buyer",
                        "x": 260,
                        "y": 180,
                        "enabled": True,
                        "config": {
                            "kind": "trade",
                            "action": "buy",
                            "unit_scope": "fixed",
                            "unit_ids": [live_buyer],
                            "sizing": {
                                "mode": "fixed_shares",
                                "value": {"kind": "constant", "value": 100, "unit": "shares"},
                            },
                            "rule": {
                                "priority": 0,
                                "pricing": {
                                    "mode": "value",
                                    "value": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                            },
                        },
                    },
                ],
                "edges": [
                    {
                        "edge_id": "tl1",
                        "source_node_id": "trig_0935_seed_seller",
                        "source_port_id": "start",
                        "target_node_id": "sec_seed",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "tl2",
                        "source_node_id": "sec_seed",
                        "source_port_id": "out",
                        "target_node_id": "buy_seller_seed",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                    {
                        "edge_id": "tl3",
                        "source_node_id": "trig_1000_opposite",
                        "source_port_id": "start",
                        "target_node_id": "pos_seller",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "tl4",
                        "source_node_id": "pos_seller",
                        "source_port_id": "out",
                        "target_node_id": "sell_seller",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                    {
                        "edge_id": "tl5",
                        "source_node_id": "trig_1000_opposite",
                        "source_port_id": "start",
                        "target_node_id": "sec_buyer",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "tl6",
                        "source_node_id": "sec_buyer",
                        "source_port_id": "out",
                        "target_node_id": "buy_buyer",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                ],
            }
            opp_resp = http.post(
                f"workflows/{wid_book}/replay",
                json={
                    "source_kind": "draft",
                    "graph": two_live_graph,
                    "start_date": "2024-06-03",
                    "end_date": "2024-06-04",
                },
            )
            assert opp_resp.status_code == 200, opp_resp.text
            opp_summary = opp_resp.json()
            osid = opp_summary["session_id"]

            assert (datetime(2024, 6, 3, 9, 36, tzinfo=BEIJING), 1) in seen_effective_checks
            assert (datetime(2024, 6, 3, 9, 35, tzinfo=BEIJING), 1) not in seen_effective_checks

            d2_opp_round = next(r for r in opp_summary["days"][1]["rounds"] if r["entry_id"] == "trig_1000_opposite")
            assert d2_opp_round["plan_count"] == 2
            assert d2_opp_round["submitted_order_count"] == 2
            assert d2_opp_round["skip_count"] == 0
            d2_opp_detail = http.get(f"workflows/{wid_book}/replay/{osid}/runs/{d2_opp_round['run_id']}").json()
            sides_by_unit = {p["position"]["unit_id"]: p["side"] for p in d2_opp_detail["plans"]}
            assert sides_by_unit == {live_buyer: "buy", live_seller: "sell"}
        finally:
            replay_mgr._matcher_factory = None


def test_multi_workflow_sandbox_coordinates_shared_units_and_cross_workflow_watchlist_events(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = ReplayBench(tmp_path / "multi_wf")
    with bench.open() as http:
        shared_uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "多图协同单元", "environment": "live", "max_holdings": 5},
        ).json()["unit_id"]
        wl_shared = http.post(
            "watchlists",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "选股到执行池", "lifetime": "trading_day"},
        ).json()["watchlist_id"]

        wf_pick = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "选股入池图"},
        ).json()
        wid_pick = wf_pick["workflow_id"]
        pick_graph = {
            "nodes": [
                {
                    "node_id": "trig_pick",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "早盘选股",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_pick",
                    "x": 120,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "write_pick",
                    "x": 260,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_shared,
                        "operation": "add",
                        "update_existing": False,
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "p1",
                    "source_node_id": "trig_pick",
                    "source_port_id": "start",
                    "target_node_id": "sec_pick",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "p2",
                    "source_node_id": "sec_pick",
                    "source_port_id": "out",
                    "target_node_id": "write_pick",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        assert http.post(
            f"workflows/{wid_pick}/revisions",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expected_revision_id": wf_pick["revision_id"], "graph": pick_graph},
        ).status_code in (200, 201)
        rev_pick_id = http.get(f"workflows/{wid_pick}").json()["revision_id"]

        wf_exec = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "监听执行图"},
        ).json()
        wid_exec = wf_exec["workflow_id"]
        exec_graph = {
            "nodes": [
                {
                    "node_id": "trig_exec_wl",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "入池即买",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_shared, "change": "joined"},
                    },
                },
                {
                    "node_id": "buy_exec",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [shared_uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "x1",
                    "source_node_id": "trig_exec_wl",
                    "source_port_id": "out",
                    "target_node_id": "buy_exec",
                    "target_port_id": "in",
                    "kind": "data",
                }
            ],
        }
        assert http.post(
            f"workflows/{wid_exec}/revisions",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expected_revision_id": wf_exec["revision_id"], "graph": exec_graph},
        ).status_code in (200, 201)
        rev_exec_id = http.get(f"workflows/{wid_exec}").json()["revision_id"]

        app_state = cast(Any, http.app).state
        wf_svc = app_state.workflows
        replay_mgr = app_state.canvas_replay
        calendar = XshgCalendar()
        rev_pick = wf_svc.get_revision(wid_pick, rev_pick_id)
        rev_exec = wf_svc.get_revision(wid_exec, rev_exec_id)
        sources_backend = SourcesBackendAdapter(app_state.sources)
        prepared = prepare_backtest_config(
            uow=wf_svc.uow,
            workflows=(
                LockedWorkflowSpec(wid_pick, rev_pick.revision_id, rev_pick.graph),
                LockedWorkflowSpec(wid_exec, rev_exec.revision_id, rev_exec.graph),
            ),
            formulas=app_state.formulas,
            ledger=app_state.ledger,
            watchlists=wf_svc.watchlists,
            sources=sources_backend,
            calendar=calendar,
            real_clock=bench.clock,
            start_date=D1,
            end_date=D1,
        )
        assert replay_mgr._market_cache is not None
        runner = BacktestRunner(
            prepared,
            market_cache=replay_mgr._market_cache,
            sources_backend=sources_backend,
            formulas=app_state.formulas,
            calendar=calendar,
        )
        artifact = runner.run()

        runner_ref = ref(runner)
        market_ref = ref(runner.pit_market)
        del runner
        assert runner_ref() is None
        assert market_ref() is None
        assert [(r.workflow_id, r.summary.trigger_kind) for r in artifact.rounds] == [
            (wid_pick, "daily"),
            (wid_exec, "watchlist_event"),
        ]
        assert len(artifact.orders) == 1
        unit_summary = artifact.unit_summaries[0]
        assert unit_summary.config.unit_id == shared_uid
        assert unit_summary.order_count == 1


def test_end_date_live_today_pre_market_rejection_and_intraday_1030_ceiling_no_lookahead(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = ReplayBench(
        tmp_path / "replay_live_today_ceiling",
        now=datetime(2024, 6, 4, 9, 10, tzinfo=BEIJING),
    )
    sec_sh = Security("SH", "600519")
    sec_bench = Security("SH", "000300")

    d2_bars: list[HistoricalMinuteBar] = []
    for session_start in (time(9, 30), time(13, 0)):
        base_dt = datetime.combine(D2, session_start, BEIJING)
        for offset in range(120):
            start = base_dt + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            if end.time() <= time(10, 29):
                px = Decimal("10.00")
            elif end.time() == time(10, 30):
                px = Decimal("10.20")
            else:
                px = Decimal("11.00")
            d2_bars.append(
                HistoricalMinuteBar(
                    start=start,
                    end=end,
                    open=px,
                    high=px,
                    low=px,
                    close=px,
                    volume_shares=Decimal(10000),
                    amount=(px * Decimal(10000)).quantize(Decimal("0.01")),
                )
            )

    bench.market_cap.intraday_by_key[(sec_sh, D2)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=tuple(d2_bars),
    )

    bench_d2_bars: list[HistoricalMinuteBar] = []
    for session_start in (time(9, 30), time(13, 0)):
        base_dt = datetime.combine(D2, session_start, BEIJING)
        for offset in range(120):
            start = base_dt + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            px = Decimal("3535.00") if end.time() <= time(10, 30) else Decimal("9999.00")
            bench_d2_bars.append(
                HistoricalMinuteBar(
                    start=start,
                    end=end,
                    open=px,
                    high=px,
                    low=px,
                    close=px,
                    volume_shares=Decimal(100000),
                    amount=(px * Decimal(100000)).quantize(Decimal("0.01")),
                )
            )
    bench.market_cap.intraday_by_key[(sec_bench, D2)] = HistoricalIntraday(
        security=sec_bench,
        trading_date=D2,
        stamp=bench.market_cap._stamp(),
        series_kind="ohlc",
        previous_close=Decimal("3500.00"),
        open_price=Decimal("3500.00"),
        bars=tuple(bench_d2_bars),
    )
    bench.market_cap.daily_by_sec[sec_bench] = [
        HistoricalDailyBar(
            date(2024, 5, 31),
            Decimal("3500.00"),
            Decimal("3500.00"),
            Decimal("3500.00"),
            Decimal("3500.00"),
            Decimal(1_000_000),
            Decimal("3500000000.00"),
        ),
        HistoricalDailyBar(
            D1,
            Decimal("3500.00"),
            Decimal("3500.00"),
            Decimal("3500.00"),
            Decimal("3500.00"),
            Decimal(1_000_000),
            Decimal("3500000000.00"),
        ),
        HistoricalDailyBar(
            D2,
            Decimal("3500.00"),
            Decimal("9999.00"),
            Decimal("3500.00"),
            Decimal("9999.00"),
            Decimal(1_000_000),
            Decimal("9999000000.00"),
        ),
    ]

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={
                "environment": "simulated",
                "name": "盘中边界回测单元",
                "max_holdings": 5,
                "initial_cash": "100000.00",
            },
        ).json()["unit_id"]
        wf = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "当日盘中10:30边界工作流"},
        ).json()
        wid = wf["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "早盘0935买入",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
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
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_1030",
                    "x": 0,
                    "y": 120,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1030检查点",
                        "schedule": {"mode": "daily", "times": ["10:30:00"]},
                    },
                },
                {
                    "node_id": "pos_check_1030",
                    "x": 140,
                    "y": 120,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [uid]},
                },
                {
                    "node_id": "trig_1400_future",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1400午后轮次",
                        "schedule": {"mode": "daily", "times": ["14:00:00"]},
                    },
                },
                {
                    "node_id": "sec_sz_future",
                    "x": 140,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "buy_sz_future",
                    "x": 280,
                    "y": 240,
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
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_node",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_node",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_1030",
                    "source_port_id": "start",
                    "target_node_id": "pos_check_1030",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "trig_1400_future",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_future",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "sec_sz_future",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_future",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        rev_resp = http.post(
            f"workflows/{wid}/revisions",
            headers={"Idempotency-Key": uuid4().hex},
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert rev_resp.status_code in (200, 201), rev_resp.text

        pre_open_replay = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "revision",
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
            },
        )
        assert pre_open_replay.status_code == 422, pre_open_replay.text
        assert pre_open_replay.json()["code"] == "invalid"

        pre_open_bt = http.post(
            "backtests",
            json={
                "workflows": [{"workflow_id": wid}],
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
            },
        )
        assert pre_open_bt.status_code == 422, pre_open_bt.text
        assert pre_open_bt.json()["code"] == "invalid"

        bench.clock.at = datetime(2024, 6, 4, 10, 30, tzinfo=BEIJING)
        replay_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "revision",
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
                "matching": {"matching_mode": "standard", "slippage_value": "0"},
            },
        )
        assert replay_resp.status_code == 200, replay_resp.text
        replay_summary = replay_resp.json()
        days_by_date = {d["trading_date"]: d for d in replay_summary["days"]}
        assert [r["entry_id"] for r in days_by_date[D1.isoformat()]["rounds"]] == [
            "trig_0935",
            "trig_1030",
            "trig_1400_future",
        ]
        assert [r["entry_id"] for r in days_by_date[D2.isoformat()]["rounds"]] == [
            "trig_0935",
            "trig_1030",
        ]
        for r in days_by_date[D2.isoformat()]["rounds"]:
            assert datetime.fromisoformat(r["virtual_time"]).astimezone(BEIJING) <= datetime(
                2024, 6, 4, 10, 30, tzinfo=BEIJING
            )
        assert [
            f["position"]["security"]["code"] for f in replay_summary["fills"] if f["trading_date"] == D2.isoformat()
        ] == ["600519"]
        sh_holding = next(h for h in replay_summary["units"][0]["holdings"] if h["security"]["code"] == "600519")
        assert sh_holding["shares"] == 200
        assert Decimal(sh_holding["valuation_price"]) == Decimal("10.20")

        bt_resp = http.post(
            "backtests",
            json={
                "workflows": [{"workflow_id": wid}],
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
                "benchmark": "SH000300",
                "matching": {"matching_mode": "standard", "slippage_value": "0"},
            },
        )
        assert bt_resp.status_code == 200, bt_resp.text
        report_id = bt_resp.json()["report_id"]
        deadline = monotonic() + 5.0
        bt_detail = None
        while monotonic() < deadline:
            cur = http.get(f"backtests/{report_id}").json()
            if cur["summary"]["status"] in ("completed", "failed", "cancelled", "interrupted"):
                bt_detail = cur
                break
            sleep(0.02)
        assert bt_detail is not None
        assert bt_detail["summary"]["status"] == "completed", bt_detail
        d2_curve_pt = next(pt for pt in bt_detail["portfolio"]["equity_curve"] if pt["trading_date"] == D2.isoformat())
        assert Decimal(d2_curve_pt["benchmark_nav"]) == Decimal("1.010000")
        d2_positions = http.get(f"backtests/{report_id}/positions", params={"trading_date": D2.isoformat()}).json()[
            "items"
        ]
        sh_d2_pos = next(p for p in d2_positions if p["security"]["code"] == "600519")
        assert Decimal(sh_d2_pos["valuation_price"]) == Decimal("10.20")
        bench.clock.at = datetime(2024, 6, 4, 16, 0, tzinfo=BEIJING)
        other = Security("SZ", "399006")
        bench.market_cap.daily_by_sec[other] = bench.market_cap.daily_by_sec[sec_bench]
        bench.market_cap.intraday_by_key[(other, D2)] = replace(
            bench.market_cap.intraday_by_key[(sec_bench, D2)], security=other
        )
        bench.market_cap.daily_by_sec[sec_bench] = []
        bench.market_cap.intraday_by_key[(sec_bench, D2)] = replace(
            bench.market_cap.intraday_by_key[(sec_bench, D2)], bars=(), previous_close=None, open_price=None
        )
        bench.market_cap.intraday_calls.clear()
        assert http.delete("market/history-cache", headers={"Idempotency-Key": uuid4().hex}).is_success
        reopened = http.get(f"backtests/{report_id}").json()
        assert reopened["portfolio"] == bt_detail["portfolio"]
        assert reopened["units"] == bt_detail["units"]
        assert not bench.market_cap.intraday_calls
        switched = http.get(f"backtests/{report_id}", params={"benchmark": "SZ399006"}).json()
        assert switched["portfolio"]["equity_curve"] == bt_detail["portfolio"]["equity_curve"]


@pytest.mark.parametrize("action", ["cancel", "supersede", "swap"])
def test_canvas_replay_http_inflight_session_and_market_lease(
    tmp_path: Path, local_sessions: tuple[date, ...], action: str
) -> None:
    del local_sessions
    bench = ReplayBench(tmp_path / "replay_cancel_http")
    with bench.open() as http:
        wf = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "画布回放取消测试工作流"},
        ).json()
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "早盘观测",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_sh",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600519"}],
                    },
                },
                {
                    "node_id": "cmp_last",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "px",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "cmp_last",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        initial_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "session_id": "rep-keep",
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
            },
        )
        assert initial_resp.status_code == 200, initial_resp.text
        assert initial_resp.json()["trading_days"] == [D1.isoformat()]
        bench.clock.at = datetime(2024, 10, 10, 12, tzinfo=BEIJING)
        recent = http.get("backtests/trading-days").json()
        assert len(recent) == 10
        assert recent[-5:] == ["2024-09-26", "2024-09-27", "2024-09-30", "2024-10-08", "2024-10-09"]

        idle_cancel = http.post(f"workflows/{wid}/replay/cancel")
        assert idle_cancel.status_code == 200, idle_cancel.text
        assert idle_cancel.json() == {"workflow_id": wid, "session_id": None, "cancelled": False}

        d2_entered = Event()
        d2_release = Event()
        bench.market_cap.intraday_enter_events[D2] = d2_entered
        bench.market_cap.intraday_gate_events[D2] = d2_release
        bench.market_cap.intraday_calls.clear()

        inflight_responses: list[Any] = []

        def _run_long_replay() -> None:
            inflight_responses.append(
                http.post(
                    f"workflows/{wid}/replay",
                    json={
                        "source_kind": "draft",
                        "graph": graph,
                        "session_id": "rep-keep",
                        "start_date": D1.isoformat(),
                        "end_date": D3.isoformat(),
                    },
                )
            )

        worker = Thread(target=_run_long_replay, daemon=True)
        worker.start()
        assert d2_entered.wait(timeout=5.0)

        replacement = _ReplayMarketCap(bench.clock)
        short_request = {
            "source_kind": "draft",
            "graph": graph,
            "session_id": "rep-keep",
            "start_date": D1.isoformat(),
            "end_date": D1.isoformat(),
        }
        if action == "swap":
            router = cast(Any, http.app).state.admin.market_history_cache.market
            router.swap(MarketService(bench.clock, replacement, source="second_market"))
        elif action == "supersede":
            newer = http.post(f"workflows/{wid}/replay", json=short_request)
            assert newer.status_code == 200, newer.text
        else:
            cancel_resp = http.post(
                f"workflows/{wid}/replay/cancel",
                json={"session_id": "rep-keep"},
            )
            assert cancel_resp.status_code == 200, cancel_resp.text
            assert cancel_resp.json() == {"workflow_id": wid, "session_id": "rep-keep", "cancelled": True}

        d2_release.set()
        worker.join(timeout=5.0)
        assert not worker.is_alive()
        assert len(inflight_responses) == 1
        if action == "swap":
            assert inflight_responses[0].is_success, inflight_responses[0].text
            assert any(day == D3 for _, day in bench.market_cap.intraday_calls)
            assert not replacement.intraday_calls
            assert http.post(f"workflows/{wid}/replay", json=short_request).is_success
            assert any(day == D1 for _, day in replacement.intraday_calls)
            return
        aborted = inflight_responses[0]
        assert aborted.status_code == 409, aborted.text
        assert aborted.json()["code"] == "blocked"
        assert "取消" in aborted.json()["message"]

        assert not any(day == D3 for _sec, day in bench.market_cap.intraday_calls)
        preserved = http.get(f"workflows/{wid}/replay/rep-keep")
        assert preserved.status_code == 200, preserved.text
        assert preserved.json()["trading_days"] == [D1.isoformat()]


def test_compile_workflow_schedules_preserves_subminute_timestamps_and_coalesces_fast_interval() -> None:
    from tradedag.backtest.clock import compile_workflow_schedules
    from tradedag.workflow.models import (
        DailySchedule,
        Graph,
        IntervalSchedule,
        ManualSchedule,
        Node,
        ScheduleWindow,
        TriggerNode,
    )

    graph = Graph(
        nodes=(
            Node(
                "trig_daily",
                0.0,
                0.0,
                True,
                TriggerNode(
                    "trigger",
                    "全时段秒级定时",
                    DailySchedule(
                        "daily",
                        (
                            "09:15:30",
                            "09:25:20",
                            "09:30:01",
                            "10:30:20",
                            "11:29:59",
                            "13:00:01",
                            "14:56:59",
                            "14:57:10",
                            "14:59:59",
                        ),
                    ),
                ),
            ),
            Node(
                "trig_fast",
                0.0,
                100.0,
                True,
                TriggerNode(
                    "trigger",
                    "15秒轮询",
                    IntervalSchedule(
                        "interval",
                        15,
                        (ScheduleWindow("09:30:02", "09:33:00"),),
                    ),
                ),
            ),
            Node(
                "trig_slow",
                0.0,
                200.0,
                True,
                TriggerNode(
                    "trigger",
                    "90秒轮询",
                    IntervalSchedule(
                        "interval",
                        90,
                        (ScheduleWindow("13:00:05", "13:03:00"),),
                    ),
                ),
            ),
            Node(
                "trig_manual",
                0.0,
                300.0,
                True,
                TriggerNode("trigger", "手动入口", ManualSchedule("manual")),
            ),
        ),
        edges=(),
    )

    plan = compile_workflow_schedules(
        [("wf-sub", graph)],
        manual_schedules={
            ("wf-sub", "trig_manual"): ("09:24:59", "09:30:05", "14:00:15", "14:59:59"),
        },
    )

    assert len(plan.coalesced_triggers) == 1
    assert plan.coalesced_triggers[0].node_id == "trig_fast"
    assert plan.coalesced_triggers[0].original_seconds == 15
    assert plan.coalesced_triggers[0].coalesced_seconds == 60

    times_by_entry: dict[str, list[time]] = {}
    for trigger_t, dispatches in plan.triggers_by_time.items():
        for dispatch in dispatches:
            times_by_entry.setdefault(dispatch.entry_id, []).append(trigger_t)

    assert times_by_entry["trig_daily"] == [
        time(9, 15, 30),
        time(9, 25, 20),
        time(9, 30, 1),
        time(10, 30, 20),
        time(11, 29, 59),
        time(13, 0, 1),
        time(14, 56, 59),
        time(14, 57, 10),
        time(14, 59, 59),
    ]
    assert times_by_entry["trig_fast"] == [
        time(9, 30, 2),
        time(9, 31, 2),
        time(9, 32, 2),
    ]
    assert times_by_entry["trig_slow"] == [
        time(13, 0, 5),
        time(13, 1, 35),
    ]
    assert times_by_entry["trig_manual"] == [
        time(9, 24, 59),
        time(9, 30, 5),
        time(14, 0, 15),
        time(14, 59, 59),
    ]


def test_next_intraday_checkpoint_advances_subminute_active_orders_to_whole_minute_boundary() -> None:
    from tradedag.backtest.clock import next_intraday_checkpoint

    direct_cases = [
        (time(9, 30, 5), time(9, 31, 0)),
        (time(9, 31, 2), time(9, 32, 0)),
        (time(11, 29, 45), time(11, 30, 0)),
        (time(13, 0, 10), time(13, 1, 0)),
        (time(13, 1, 5), time(13, 2, 0)),
        (time(14, 56, 40), time(14, 57, 0)),
    ]
    for current, expected in direct_cases:
        assert next_intraday_checkpoint(current, (), has_active_orders=True) == expected

    assert next_intraday_checkpoint(
        time(9, 30, 5),
        (),
        has_active_orders=True,
        extra_checkpoints=(time(9, 30, 20),),
    ) == time(9, 30, 20)
    assert next_intraday_checkpoint(
        time(9, 30, 20),
        (),
        has_active_orders=True,
    ) == time(9, 31, 0)
    assert next_intraday_checkpoint(
        time(9, 31, 0),
        (),
        has_active_orders=True,
        extra_checkpoints=(time(9, 31, 15),),
    ) == time(9, 31, 15)
    assert next_intraday_checkpoint(
        time(9, 31, 15),
        (),
        has_active_orders=True,
    ) == time(9, 32, 0)
    assert next_intraday_checkpoint(
        time(13, 0, 10),
        (),
        has_active_orders=True,
        extra_checkpoints=(time(13, 0, 30),),
    ) == time(13, 0, 30)
    assert next_intraday_checkpoint(
        time(13, 0, 30),
        (),
        has_active_orders=True,
    ) == time(13, 1, 0)
    assert next_intraday_checkpoint(
        time(13, 1, 0),
        (),
        has_active_orders=True,
        extra_checkpoints=(time(13, 1, 25),),
    ) == time(13, 1, 25)
    assert next_intraday_checkpoint(
        time(13, 1, 25),
        (),
        has_active_orders=True,
    ) == time(13, 2, 0)


def test_backtest_source_suspends_across_virtual_time_with_entry_mutex_and_timeout(tmp_path: Path) -> None:
    from tradedag.backtest.clock import compile_workflow_schedules
    from tradedag.backtest.models import BacktestUnitConfig
    from tradedag.backtest.runner import PreparedBacktestConfig
    from tradedag.formula.models import Formulas
    from tradedag.kernel.types import HistoricalApproximations
    from tradedag.market.historical_cache import HistoricalMarketCache
    from tradedag.trading.models import DEFAULT_SIMULATION_FEE
    from tradedag.workflow.graph import analyze, entry_scopes
    from tradedag.workflow.models import (
        Edge,
        Graph,
        IntervalSchedule,
        Node,
        ScheduleWindow,
        SourceNode,
        TriggerNode,
    )

    class _FakeClock:
        def __init__(self, current: datetime) -> None:
            self._now = current

        def now(self) -> datetime:
            return self._now

        def monotonic(self) -> float:
            return self._now.timestamp()

    class _SteppedSources(SourcesCapability):
        def __init__(
            self,
            *,
            ready_time: time,
            cutoff_time: time,
            poll_step_seconds: int | None = None,
        ) -> None:
            self._ready_time = ready_time
            self._cutoff_time = cutoff_time
            self._poll_step_seconds = poll_step_seconds
            self.reads: list[tuple[date, time]] = []

        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("pre_open_pick", "盘前选股", point_in_time=True),)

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
            del strategy_id, deadline, observed, mode, stop
            local_as_of = as_of.astimezone(BEIJING)
            self.reads.append((trading_date, local_as_of.time()))
            ready_at = datetime.combine(trading_date, self._ready_time, BEIJING)
            cutoff_at = datetime.combine(trading_date, self._cutoff_time, BEIJING)
            if local_as_of < ready_at:
                next_at = (
                    min(ready_at, local_as_of + timedelta(seconds=self._poll_step_seconds))
                    if self._poll_step_seconds is not None
                    else ready_at
                )
                return SourceObservation(
                    "pending",
                    members=(),
                    received_at=local_as_of,
                    next_check_at=next_at,
                    cutoff=cutoff_at,
                    replace=False,
                )
            return SourceObservation(
                "complete",
                members=(STOCK_SH,),
                received_at=local_as_of,
                available_at=ready_at,
                replace=True,
            )

    class _NoopSourcesAdapter:
        def __init__(self, cap: _SteppedSources) -> None:
            self._cap = cap

        def strategies(self) -> tuple[Any, ...]:
            from tradedag.sources.models import Strategy

            return tuple(
                Strategy("mem_sources", s.strategy_id, s.name, s.point_in_time) for s in self._cap.strategies()
            )

        def strategy_groups(self) -> tuple[Any, ...]:
            return ()

        def candidates_at(
            self,
            plugin_id: str,
            strategy_id: str,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            ephemeral: Any,
        ) -> Any:
            from tradedag.sources.models import SourceResult

            obs = self._cap.read(strategy_id, trading_date, as_of, deadline)
            received_at = obs.received_at or as_of
            if obs.status == "pending":
                return SourceResult(
                    plugin_id,
                    strategy_id,
                    trading_date,
                    "pending",
                    (),
                    received_at,
                    obs.cutoff,
                    next_check_at=obs.next_check_at,
                )
            return SourceResult(
                plugin_id,
                strategy_id,
                trading_date,
                "complete",
                obs.members,
                received_at,
                None,
                snapshot_id=f"snap-{trading_date.isoformat()}",
            )

    def _run_case(
        *,
        run_seconds: int,
        ready_time: time,
        cutoff_time: time,
        poll_step_seconds: int | None = None,
        trading_days: tuple[date, ...] = (D1,),
        virtual_ceiling: datetime | None = None,
    ) -> tuple[Any, _SteppedSources]:
        graph = Graph(
            nodes=(
                Node(
                    "trig",
                    0.0,
                    0.0,
                    True,
                    TriggerNode(
                        "trigger",
                        "盘前10秒轮询",
                        IntervalSchedule(
                            "interval",
                            10,
                            (ScheduleWindow("09:28:00", "09:30:00"),),
                        ),
                        run_seconds=run_seconds,
                    ),
                ),
                Node("src", 120.0, 0.0, True, SourceNode("source", "mem_sources", "pre_open_pick")),
            ),
            edges=(Edge("e1", "trig", "start", "src", "start", "start"),),
        )
        steps = analyze(graph)
        scopes = entry_scopes(graph, steps)
        prepared = PreparedBacktestConfig(
            workflows=(LockedWorkflowSpec("wf-susp", "rev-1", graph, workflow_name="盘前挂起图"),),
            workflow_steps={"wf-susp": steps},
            entry_steps={("wf-susp", "trig"): scopes["trig"]},
            formula_snapshots={},
            units=(
                BacktestUnitConfig(
                    unit_id="u1",
                    name="测试单元",
                    source_environment="simulated",
                    max_holdings=5,
                    max_single_position_pct=None,
                    initial_capital=Decimal("100000.00"),
                    fee_rule=DEFAULT_SIMULATION_FEE,
                ),
            ),
            watchlists=(),
            trading_days=trading_days,
            schedule_plan=compile_workflow_schedules([("wf-susp", graph)]),
            matching=BacktestMatchingConfig(),
            approximations=HistoricalApproximations(),
            virtual_ceiling=virtual_ceiling,
        )
        from tradedag.market import MarketHistoryCacheStore

        real_clock = _FakeClock(datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
        market_cap = _ReplayMarketCap(BenchClock(real_clock.now()))
        cache_dir = tmp_path / f"cache-{uuid4().hex}"
        cache_dir.mkdir(parents=True, exist_ok=True)
        store = MarketHistoryCacheStore(cache_dir)
        cache = HistoricalMarketCache(
            MarketService(real_clock, market_cap, source="mem_market"),
            store,
            real_clock,
        )
        sources_cap = _SteppedSources(
            ready_time=ready_time,
            cutoff_time=cutoff_time,
            poll_step_seconds=poll_step_seconds,
        )
        runner = BacktestRunner(
            prepared,
            market_cache=cache,
            sources_backend=cast(Any, _NoopSourcesAdapter(sources_cap)),
            formulas=cast(Formulas, object()),
            calendar=XshgCalendar(),
        )
        return runner.run(), sources_cap

    artifact_ok, cap_ok = _run_case(
        run_seconds=180,
        ready_time=time(9, 29, 10),
        cutoff_time=time(9, 30, 0),
    )
    assert cap_ok.reads == [(D1, time(9, 28, 0)), (D1, time(9, 29, 10))]
    assert len(artifact_ok.rounds) == 1
    (coverage,) = artifact_ok.assumptions.source_coverage
    assert (coverage.read_count, coverage.pending_count, coverage.result_count) == (2, 1, 1)
    round_ok = artifact_ok.rounds[0]
    assert round_ok.summary.status == "succeeded"
    assert round_ok.run.started_at == datetime.combine(D1, time(9, 28, 0), BEIJING)
    assert round_ok.run.ended_at == datetime.combine(D1, time(9, 29, 10), BEIJING)
    assert round_ok.summary.virtual_time == datetime.combine(D1, time(9, 29, 10), BEIJING)
    assert round_ok.port_deliveries[("src", "out")].delivered[0].security == STOCK_SH

    artifact_timeout, cap_timeout = _run_case(
        run_seconds=30,
        ready_time=time(9, 29, 10),
        cutoff_time=time(9, 30, 0),
        poll_step_seconds=10,
    )
    assert cap_timeout.reads == [
        (D1, time(9, 28, 0)),
        (D1, time(9, 28, 10)),
        (D1, time(9, 28, 20)),
        (D1, time(9, 29, 0)),
        (D1, time(9, 29, 10)),
    ]
    assert len(artifact_timeout.rounds) == 2
    (coverage,) = artifact_timeout.assumptions.source_coverage
    assert (coverage.read_count, coverage.pending_count, coverage.result_count) == (5, 4, 1)
    timed_round = artifact_timeout.rounds[0]
    assert timed_round.summary.status == "failed"
    assert timed_round.summary.problem is not None
    assert timed_round.summary.problem.code == "timeout"
    assert timed_round.run.started_at == datetime.combine(D1, time(9, 28, 0), BEIJING)
    assert timed_round.run.ended_at == datetime.combine(D1, time(9, 28, 20), BEIJING)
    assert artifact_timeout.rounds[1].summary.status == "succeeded"

    artifact_ceiling, _ = _run_case(
        run_seconds=180,
        ready_time=time(9, 29, 10),
        cutoff_time=time(9, 30, 0),
        trading_days=(D1, D2),
        virtual_ceiling=datetime.combine(D1, time(9, 29, 0), BEIJING),
    )
    d1_rounds = [r for r in artifact_ceiling.rounds if r.summary.trading_date == D1]
    assert len(d1_rounds) == 1
    assert d1_rounds[0].summary.status == "timed_out"
    assert d1_rounds[0].summary.problem is not None
    assert d1_rounds[0].summary.problem.code == "timeout"
    assert all(r.summary.trading_date != D2 for r in artifact_ceiling.rounds)
    assert [day.trading_date for day in artifact_ceiling.days] == [D1]
    assert d1_rounds[0].run.ended_at == datetime.combine(D1, time(9, 29), BEIJING)
    (coverage,) = artifact_ceiling.assumptions.source_coverage
    assert coverage.read_count == coverage.pending_count == 1
