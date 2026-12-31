from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from uuid import uuid4

from starlette.testclient import TestClient
from tradedag_sdk.data import (
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDayFacts,
    HistoricalIntraday,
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
from tradedag.formula.models import ConstantValue
from tradedag.kernel.types import BEIJING, PositionKey, Problem, Security, is_etf_security, is_ordinary_stock
from tradedag.runtime.workbench import open_workbench
from tradedag.trading.models import Batch, Lot, Order, OrderActions, Plan, Reservation
from tradedag.workflow.models import Pricing, TradeRule

BASE = "http://127.0.0.1:9001"
STOCK_SH = Security("SH", "600519", "贵州茅台")
STOCK_SZ = Security("SZ", "000001", "平安银行")
STOCK_STAR = Security("SH", "688001", "华兴源创")
ETF_SH = Security("SH", "510300", "沪深300ETF")
D1 = date(2024, 6, 3)
D2 = date(2024, 6, 4)
D3 = date(2024, 6, 5)


class _MatchingMarketCap(MarketCapability):
    def __init__(self, clock: _BenchClock) -> None:
        self.clock = clock
        self.intraday_by_key: dict[tuple[Security, date], HistoricalIntraday] = {}
        self.daily_by_sec: dict[Security, list[HistoricalDailyBar]] = {}
        self.day_facts_by_key: dict[tuple[Security, date], HistoricalDayFacts] = {}
        self.actions_by_sec: dict[Security, tuple[CorporateAction, ...]] = {}
        self.static_by_sec: dict[Security, SecurityFacts] = {}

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

    def historical_day_facts(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDayFacts | Problem]:
        del deadline, stop
        out: dict[Security, HistoricalDayFacts | Problem] = {}
        for sec in securities:
            ident = self._ident(sec)
            entry = self.day_facts_by_key.get((ident, trading_date))
            if entry is not None:
                out[ident] = entry
            elif is_ordinary_stock(ident):
                out[ident] = HistoricalDayFacts(ident, trading_date, self._stamp(), st=False)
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


class StandardMatchingBench:
    def __init__(self, path: Path, *, now: datetime | None = None) -> None:
        self.path = path
        self.clock = _BenchClock(now or datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
        self.market_cap = _MatchingMarketCap(self.clock)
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


def test_effective_at_causality_open_orders_visibility_and_continuous_1m_ohlc_matching(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = StandardMatchingBench(tmp_path / "slice1_ohlc")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.20"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.30"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 35): (
                    Decimal("9.80"),
                    Decimal("10.25"),
                    Decimal("9.80"),
                    Decimal("10.20"),
                    Decimal(20000),
                ),
                time(9, 36): (
                    Decimal("10.20"),
                    Decimal("10.22"),
                    Decimal("10.05"),
                    Decimal("10.10"),
                    Decimal(10000),
                ),
                time(9, 37): (
                    Decimal("10.10"),
                    Decimal("10.12"),
                    Decimal("9.98"),
                    Decimal("10.04"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.20"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.20"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 36): (
                    Decimal("9.95"),
                    Decimal("10.05"),
                    Decimal("9.92"),
                    Decimal("10.02"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sh, D2)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.30"),
        open_price=Decimal("10.30"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("10.30"),
            default_volume=Decimal(10000),
            overrides={
                time(10, 1): (
                    Decimal("10.30"),
                    Decimal("10.42"),
                    Decimal("10.28"),
                    Decimal("10.38"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D2)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.20"),
        open_price=Decimal("10.50"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("10.50"),
            default_volume=Decimal(10000),
            overrides={
                time(10, 1): (
                    Decimal("10.50"),
                    Decimal("10.55"),
                    Decimal("10.45"),
                    Decimal("10.52"),
                    Decimal(10000),
                ),
            },
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "标准撮合单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "标准连续竞价验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935买入",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_candidates",
                    "x": 120,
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
                    "x": 120,
                    "y": 40,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [uid]},
                },
                {
                    "node_id": "diff_unheld",
                    "x": 220,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_unheld",
                    "x": 340,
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
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_0936_inspect",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0936查看在途",
                        "schedule": {"mode": "daily", "times": ["09:36:00"]},
                    },
                },
                {
                    "node_id": "open_orders_0936",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [uid], "scope": "current_workflow"},
                },
                {
                    "node_id": "trig_1000_sell",
                    "x": 0,
                    "y": 260,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000卖出可卖持仓",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "pos_all",
                    "x": 140,
                    "y": 260,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [uid]},
                },
                {
                    "node_id": "sell_at_1040",
                    "x": 280,
                    "y": 260,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.4, "unit": "yuan"}},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_candidates",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "trig_0935_buy",
                    "source_port_id": "start",
                    "target_node_id": "pos_existing",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "sec_candidates",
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
                    "target_node_id": "buy_unheld",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "trig_0936_inspect",
                    "source_port_id": "start",
                    "target_node_id": "open_orders_0936",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "trig_1000_sell",
                    "source_port_id": "start",
                    "target_node_id": "pos_all",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "pos_all",
                    "source_port_id": "out",
                    "target_node_id": "sell_at_1040",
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
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()
        sid = summary["session_id"]

        d1_inspect = next(r for r in summary["days"][0]["rounds"] if r["entry_id"] == "trig_0936_inspect")
        open_members = http.get(
            f"workflows/{wid}/replay/{sid}/runs/{d1_inspect['run_id']}/nodes/open_orders_0936/ports/out/members"
        ).json()["items"]
        assert [m["subject"]["code"] for m in open_members] == ["600519"]
        sh_open_info = open_members[0]["open_orders"][0]
        assert sh_open_info["remaining_shares"] == 200
        assert sh_open_info["filled_shares"] == 0
        assert sh_open_info["wait_seconds"] == 60.0

        d1_fills = [f for f in summary["fills"] if f["trading_date"] == "2024-06-03"]
        assert len(d1_fills) == 2
        fills_d1_by_code = {f["position"]["security"]["code"]: f for f in d1_fills}
        assert datetime.fromisoformat(fills_d1_by_code["000001"]["filled_at"]) == datetime(
            2024, 6, 3, 9, 36, tzinfo=BEIJING
        )
        assert Decimal(fills_d1_by_code["000001"]["price"]) == Decimal("9.96")
        assert fills_d1_by_code["000001"]["shares"] == 200

        assert datetime.fromisoformat(fills_d1_by_code["600519"]["filled_at"]) == datetime(
            2024, 6, 3, 9, 37, tzinfo=BEIJING
        )
        assert Decimal(fills_d1_by_code["600519"]["price"]) == Decimal("10.00")
        assert fills_d1_by_code["600519"]["shares"] == 200

        d2_sell_fills = [f for f in summary["fills"] if f["trading_date"] == "2024-06-04" and f["side"] == "sell"]
        assert len(d2_sell_fills) == 2
        sells_d2_by_code = {f["position"]["security"]["code"]: f for f in d2_sell_fills}
        assert Decimal(sells_d2_by_code["600519"]["price"]) == Decimal("10.40")
        assert Decimal(sells_d2_by_code["000001"]["price"]) == Decimal("10.49")


def test_tick_series_envelope_zero_volume_and_one_word_limit_seal_protection(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = StandardMatchingBench(tmp_path / "slice2_envelope_seals")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="tick_series",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.15"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.15"),
            default_volume=Decimal(10000),
            series_kind="tick_series",
            overrides={
                time(9, 36): (
                    Decimal("10.02"),
                    Decimal("10.02"),
                    Decimal("10.02"),
                    Decimal("10.02"),
                    Decimal(10000),
                ),
                time(9, 37): (
                    Decimal("9.95"),
                    Decimal("9.95"),
                    Decimal("9.95"),
                    Decimal("9.95"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.10"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.10"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 36): (
                    Decimal("9.90"),
                    Decimal("9.95"),
                    Decimal("9.88"),
                    Decimal("9.92"),
                    Decimal(0),
                ),
                time(9, 37): (
                    Decimal("9.90"),
                    Decimal("9.95"),
                    Decimal("9.88"),
                    Decimal("9.92"),
                    None,
                ),
                time(9, 38): (
                    Decimal("9.90"),
                    Decimal("9.95"),
                    Decimal("9.88"),
                    Decimal("9.92"),
                    Decimal(8000),
                ),
            },
        ),
    )

    d2_sh_overrides: dict[time, tuple[Decimal, Decimal, Decimal, Decimal, Decimal | None]] = {}
    for offset in range(1, 36):
        t_end = (datetime.combine(D2, time(9, 30), BEIJING) + timedelta(minutes=offset)).time()
        d2_sh_overrides[t_end] = (
            Decimal("9.00"),
            Decimal("9.00"),
            Decimal("9.00"),
            Decimal("9.00"),
            Decimal(10000),
        )
    d2_sh_overrides[time(10, 6)] = (
        Decimal("9.00"),
        Decimal("9.08"),
        Decimal("9.00"),
        Decimal("9.05"),
        Decimal(10000),
    )
    bench.market_cap.intraday_by_key[(sec_sh, D2)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("9.00"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("9.05"),
            default_volume=Decimal(10000),
            overrides=d2_sh_overrides,
        ),
    )
    bench.market_cap.day_facts_by_key[(sec_sh, D2)] = HistoricalDayFacts(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
    )

    bench.market_cap.intraday_by_key[(sec_sz, D2)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("11.00"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("11.00"),
            default_volume=Decimal(10000),
        ),
    )
    bench.market_cap.day_facts_by_key[(sec_sz, D2)] = HistoricalDayFacts(
        security=sec_sz,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
    )

    bench.market_cap.intraday_by_key[(sec_sh, D3)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("9.05"),
        open_price=None,
        bars=(),
    )

    with bench.open() as http:
        u_holder = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "持仓卖方单元", "max_holdings": 5},
        ).json()["unit_id"]
        u_chaser = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "追板买方单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "分时包络与一字封板验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935触发",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_both",
                    "x": 120,
                    "y": -60,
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
                    "node_id": "pos_holder",
                    "x": 120,
                    "y": 20,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_holder]},
                },
                {
                    "node_id": "diff_holder_buy",
                    "x": 220,
                    "y": -60,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_holder_d1",
                    "x": 340,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u_holder],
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
                    "node_id": "sell_holder_d2",
                    "x": 340,
                    "y": 20,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "all"},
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
                    "node_id": "route_limit_board",
                    "x": 220,
                    "y": 110,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "rules": [
                            {
                                "port_id": "at_upper",
                                "name": "涨停板",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {
                                                    "kind": "field",
                                                    "namespace": "market",
                                                    "field": "upper_limit",
                                                },
                                            },
                                        }
                                    ],
                                },
                            },
                            {
                                "port_id": "at_lower",
                                "name": "跌停板",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "le",
                                                "threshold": {
                                                    "kind": "field",
                                                    "namespace": "market",
                                                    "field": "lower_limit",
                                                },
                                            },
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                },
                {
                    "node_id": "buy_chaser_upper",
                    "x": 360,
                    "y": 90,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u_chaser],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "upper_limit"},
                            },
                        },
                    },
                },
                {
                    "node_id": "buy_chaser_lower",
                    "x": 360,
                    "y": 150,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u_chaser],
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
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_both",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "pos_holder",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "sec_both",
                    "source_port_id": "out",
                    "target_node_id": "diff_holder_buy",
                    "target_port_id": "minuend",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "pos_holder",
                    "source_port_id": "out",
                    "target_node_id": "diff_holder_buy",
                    "target_port_id": "subtrahend",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "diff_holder_buy",
                    "source_port_id": "out",
                    "target_node_id": "buy_holder_d1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "pos_holder",
                    "source_port_id": "out",
                    "target_node_id": "sell_holder_d2",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "sec_both",
                    "source_port_id": "out",
                    "target_node_id": "route_limit_board",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "route_limit_board",
                    "source_port_id": "at_upper",
                    "target_node_id": "buy_chaser_upper",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "route_limit_board",
                    "source_port_id": "at_lower",
                    "target_node_id": "buy_chaser_lower",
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
                "start_date": "2024-06-03",
                "end_date": "2024-06-05",
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        assert "2024-06-03" in summary["assumptions"]["tick_series_days"]

        d1_fills = {f["position"]["security"]["code"]: f for f in summary["fills"] if f["trading_date"] == "2024-06-03"}
        assert datetime.fromisoformat(d1_fills["600519"]["filled_at"]) == datetime(2024, 6, 3, 9, 37, tzinfo=BEIJING)
        assert Decimal(d1_fills["600519"]["price"]) == Decimal("10.00")

        assert datetime.fromisoformat(d1_fills["000001"]["filled_at"]) == datetime(2024, 6, 3, 9, 38, tzinfo=BEIJING)
        assert Decimal(d1_fills["000001"]["price"]) == Decimal("9.91")

        d2_holder_sells = {
            f["position"]["security"]["code"]: f
            for f in summary["fills"]
            if f["trading_date"] == "2024-06-04" and f["position"]["unit_id"] == u_holder
        }
        assert datetime.fromisoformat(d2_holder_sells["000001"]["filled_at"]) == datetime(
            2024, 6, 4, 9, 36, tzinfo=BEIJING
        )
        assert Decimal(d2_holder_sells["000001"]["price"]) == Decimal("10.99")

        assert datetime.fromisoformat(d2_holder_sells["600519"]["filled_at"]) == datetime(
            2024, 6, 4, 10, 6, tzinfo=BEIJING
        )
        assert Decimal(d2_holder_sells["600519"]["price"]) == Decimal("9.00")

        d2_chaser_fills = [
            f for f in summary["fills"] if f["trading_date"] == "2024-06-04" and f["position"]["unit_id"] == u_chaser
        ]
        assert len(d2_chaser_fills) == 1
        assert d2_chaser_fills[0]["position"]["security"]["code"] == "600519"
        assert datetime.fromisoformat(d2_chaser_fills[0]["filled_at"]) == datetime(2024, 6, 4, 9, 36, tzinfo=BEIJING)
        assert Decimal(d2_chaser_fills[0]["price"]) == Decimal("9.00")

        chaser_sz_orders = [
            o
            for o, p in zip(summary["orders"], summary["plans"], strict=False)
            if p["position"]["unit_id"] == u_chaser and p["position"]["security"]["code"] == "000001"
        ]
        assert any(o["filled_shares"] == 0 and o["termination"] == "remainder_cancelled" for o in chaser_sz_orders)
        units_by_id = {u["config"]["unit_id"]: u for u in summary["units"]}
        assert Decimal(units_by_id[u_chaser]["reserved_cash"]) == Decimal(0)


def test_open_and_close_auctions_no_cancel_window_deferral_immediate_cancel_and_eod_release(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = StandardMatchingBench(tmp_path / "slice3_auctions_cancels")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")

    bench.market_cap.day_facts_by_key[(sec_sh, D1)] = HistoricalDayFacts(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        opening_auction_price=Decimal("10.10"),
        opening_auction_shares=1200,
    )
    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.10"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.30"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 31): (
                    Decimal("10.15"),
                    Decimal("10.22"),
                    Decimal("10.12"),
                    Decimal("10.18"),
                    Decimal(8000),
                ),
                time(15, 0): (
                    Decimal("10.35"),
                    Decimal("10.35"),
                    Decimal("10.35"),
                    Decimal("10.35"),
                    Decimal(1200),
                ),
            },
        ),
    )

    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("9.95"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.15"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 31): (
                    Decimal("9.95"),
                    Decimal("10.05"),
                    Decimal("9.94"),
                    Decimal("10.02"),
                    Decimal(2000),
                ),
            },
        ),
    )

    bench.market_cap.day_facts_by_key[(sec_sh, D2)] = HistoricalDayFacts(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        upper_limit=Decimal("11.39"),
        lower_limit=Decimal("9.32"),
        opening_auction_price=Decimal("11.39"),
        opening_auction_shares=8000,
        opening_auction_unmatched_shares=25000,
    )
    bench.market_cap.intraday_by_key[(sec_sh, D2)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.35"),
        open_price=Decimal("11.39"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("11.10"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 31): (
                    Decimal("11.20"),
                    Decimal("11.39"),
                    Decimal("11.05"),
                    Decimal("11.15"),
                    Decimal(10000),
                ),
            },
        ),
    )

    with bench.open() as http:
        unit_a = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "竞价禁撤单元甲", "max_holdings": 5},
        ).json()["unit_id"]
        unit_b = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "竞价续挂单元乙", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "开收盘竞价与禁撤顺延验证"},
        ).json()["workflow_id"]

        d1_graph = {
            "nodes": [
                {
                    "node_id": "trig_0918",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0918开盘竞价报单",
                        "schedule": {"mode": "daily", "times": ["09:18:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_0918",
                    "x": 120,
                    "y": -40,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_a_open",
                    "x": 260,
                    "y": -80,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_a],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 800, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.2, "unit": "yuan"}},
                            "opening_auction": True,
                        },
                    },
                },
                {
                    "node_id": "buy_b_open",
                    "x": 260,
                    "y": -10,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_b],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 500, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.2, "unit": "yuan"}},
                            "opening_auction": True,
                        },
                    },
                },
                {
                    "node_id": "sec_sz_0918",
                    "x": 120,
                    "y": 50,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "buy_b_sz_fallback",
                    "x": 260,
                    "y": 50,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_b],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 600, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "opening_auction": True,
                        },
                    },
                },
                {
                    "node_id": "trig_0922_cancel",
                    "x": 0,
                    "y": 150,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0922禁撤期撤单",
                        "schedule": {"mode": "daily", "times": ["09:22:00"]},
                    },
                },
                {
                    "node_id": "open_a_0922",
                    "x": 140,
                    "y": 150,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [unit_a], "scope": "current_workflow"},
                },
                {
                    "node_id": "cancel_a_0922",
                    "x": 280,
                    "y": 150,
                    "enabled": True,
                    "config": {"kind": "cancel", "unit_scope": "inherit", "scope": "current_workflow"},
                },
                {
                    "node_id": "trig_0950_low_buy",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0950低价挂单",
                        "schedule": {"mode": "daily", "times": ["09:50:00"]},
                    },
                },
                {
                    "node_id": "sec_sz_0950",
                    "x": 140,
                    "y": 240,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "buy_a_low_0950",
                    "x": 280,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_a],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 9.5, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_1000_imm_cancel",
                    "x": 0,
                    "y": 330,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000立即撤单",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "open_a_1000",
                    "x": 140,
                    "y": 330,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [unit_a], "scope": "current_workflow"},
                },
                {
                    "node_id": "cancel_a_1000",
                    "x": 280,
                    "y": 330,
                    "enabled": True,
                    "config": {"kind": "cancel", "unit_scope": "inherit", "scope": "current_workflow"},
                },
                {
                    "node_id": "trig_1450_eod_hang",
                    "x": 0,
                    "y": 420,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1450尾盘未成挂单",
                        "schedule": {"mode": "daily", "times": ["14:50:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_1450",
                    "x": 140,
                    "y": 420,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_b_eod_hang",
                    "x": 280,
                    "y": 420,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_b],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 9.4, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_1458_close_buy",
                    "x": 0,
                    "y": 510,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1458收盘竞价报单",
                        "schedule": {"mode": "daily", "times": ["14:58:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_1458",
                    "x": 140,
                    "y": 510,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_a_close_1458",
                    "x": 280,
                    "y": 510,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_a],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 600, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.4, "unit": "yuan"}},
                            "closing_auction": True,
                        },
                    },
                },
                {
                    "node_id": "trig_1459_close_cancel",
                    "x": 0,
                    "y": 600,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1459禁撤期撤单",
                        "schedule": {"mode": "daily", "times": ["14:59:00"]},
                    },
                },
                {
                    "node_id": "open_a_1459",
                    "x": 140,
                    "y": 600,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [unit_a], "scope": "current_workflow"},
                },
                {
                    "node_id": "cancel_a_1459",
                    "x": 280,
                    "y": 600,
                    "enabled": True,
                    "config": {"kind": "cancel", "unit_scope": "inherit", "scope": "current_workflow"},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0918",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_0918",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh_0918",
                    "source_port_id": "out",
                    "target_node_id": "buy_a_open",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "sec_sh_0918",
                    "source_port_id": "out",
                    "target_node_id": "buy_b_open",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "trig_0918",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_0918",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "sec_sz_0918",
                    "source_port_id": "out",
                    "target_node_id": "buy_b_sz_fallback",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "trig_0922_cancel",
                    "source_port_id": "start",
                    "target_node_id": "open_a_0922",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "open_a_0922",
                    "source_port_id": "out",
                    "target_node_id": "cancel_a_0922",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "trig_0950_low_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_0950",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "sec_sz_0950",
                    "source_port_id": "out",
                    "target_node_id": "buy_a_low_0950",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "trig_1000_imm_cancel",
                    "source_port_id": "start",
                    "target_node_id": "open_a_1000",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e11",
                    "source_node_id": "open_a_1000",
                    "source_port_id": "out",
                    "target_node_id": "cancel_a_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e12",
                    "source_node_id": "trig_1450_eod_hang",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_1450",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e13",
                    "source_node_id": "sec_sh_1450",
                    "source_port_id": "out",
                    "target_node_id": "buy_b_eod_hang",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e14",
                    "source_node_id": "trig_1458_close_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_1458",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e15",
                    "source_node_id": "sec_sh_1458",
                    "source_port_id": "out",
                    "target_node_id": "buy_a_close_1458",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e16",
                    "source_node_id": "trig_1459_close_cancel",
                    "source_port_id": "start",
                    "target_node_id": "open_a_1459",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e17",
                    "source_node_id": "open_a_1459",
                    "source_port_id": "out",
                    "target_node_id": "cancel_a_1459",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": d1_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        cancels_by_node = {c["node_id"]: c for c in summary["cancels"]}
        assert cancels_by_node["cancel_a_0922"]["outcome"] == "deferred_after_auction"
        assert cancels_by_node["cancel_a_0922"]["cancelled_shares"] == 0
        assert cancels_by_node["cancel_a_1000"]["outcome"] == "confirmed"
        assert cancels_by_node["cancel_a_1000"]["cancelled_shares"] == 200
        assert cancels_by_node["cancel_a_1459"]["outcome"] == "deferred_after_auction"
        assert cancels_by_node["cancel_a_1459"]["cancelled_shares"] == 0

        plans_by_id = {p["plan_id"]: p for p in summary["plans"]}
        orders_by_node = {plans_by_id[o["plan_id"]]["main_node_id"]: o for o in summary["orders"]}

        ord_a_open = orders_by_node["buy_a_open"]
        assert ord_a_open["filled_shares"] == 300
        assert ord_a_open["remaining_shares"] == 0
        assert ord_a_open["termination"] == "remainder_cancelled"
        assert ord_a_open["cancel_state"] == "confirmed"

        ord_b_open = orders_by_node["buy_b_open"]
        assert ord_b_open["filled_shares"] == 500
        assert ord_b_open["termination"] == "filled"
        b_open_fills = [f for f in summary["fills"] if f["order_id"] == ord_b_open["order_id"]]
        assert [
            (
                datetime.fromisoformat(f["filled_at"]).astimezone(BEIJING).strftime("%H:%M"),
                f["shares"],
                Decimal(f["price"]),
            )
            for f in b_open_fills
        ] == [
            ("09:25", 300, Decimal("10.10")),
            ("09:31", 200, Decimal("10.16")),
        ]

        ord_b_sz = orders_by_node["buy_b_sz_fallback"]
        assert ord_b_sz["filled_shares"] == 500
        assert ord_b_sz["termination"] == "remainder_cancelled"
        sz_fill = next(f for f in summary["fills"] if f["order_id"] == ord_b_sz["order_id"])
        assert datetime.fromisoformat(sz_fill["filled_at"]) == datetime(2024, 6, 3, 9, 25, tzinfo=BEIJING)
        assert Decimal(sz_fill["price"]) == Decimal("9.95")

        ord_a_low = orders_by_node["buy_a_low_0950"]
        assert ord_a_low["filled_shares"] == 0
        assert ord_a_low["termination"] == "remainder_cancelled"
        assert ord_a_low["cancel_state"] == "confirmed"

        ord_a_close = orders_by_node["buy_a_close_1458"]
        assert ord_a_close["filled_shares"] == 300
        assert ord_a_close["remaining_shares"] == 0
        assert ord_a_close["termination"] == "remainder_cancelled"
        assert ord_a_close["cancel_state"] == "confirmed"
        close_fill = next(f for f in summary["fills"] if f["order_id"] == ord_a_close["order_id"])
        assert datetime.fromisoformat(close_fill["filled_at"]) == datetime(2024, 6, 3, 15, 0, tzinfo=BEIJING)
        assert Decimal(close_fill["price"]) == Decimal("10.35")

        ord_b_hang = orders_by_node["buy_b_eod_hang"]
        assert ord_b_hang["filled_shares"] == 0
        assert ord_b_hang["remaining_shares"] == 0
        assert ord_b_hang["termination"] == "remainder_cancelled"
        assert ord_b_hang["cancel_state"] == "none"

        for u in summary["units"]:
            assert Decimal(u["reserved_cash"]) == Decimal(0)

        d2_seal_graph = {
            "nodes": [
                {
                    "node_id": "trig_0918_seal",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0918涨停竞价测试",
                        "schedule": {"mode": "daily", "times": ["09:18:00"]},
                    },
                },
                {
                    "node_id": "sec_sh_seal",
                    "x": 140,
                    "y": -40,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "pos_b_seal",
                    "x": 140,
                    "y": 50,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [unit_b]},
                },
                {
                    "node_id": "diff_b_buy",
                    "x": 240,
                    "y": -40,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_b_seed_d1",
                    "x": 360,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_b],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "upper_limit"},
                            },
                            "opening_auction": True,
                        },
                    },
                },
                {
                    "node_id": "sell_b_open_d2",
                    "x": 360,
                    "y": 50,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "lower_limit"},
                            },
                            "opening_auction": True,
                        },
                    },
                },
                {
                    "node_id": "buy_a_open_seal",
                    "x": 360,
                    "y": 130,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [unit_a],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "upper_limit"},
                            },
                            "opening_auction": True,
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "s1",
                    "source_node_id": "trig_0918_seal",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh_seal",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "s2",
                    "source_node_id": "trig_0918_seal",
                    "source_port_id": "start",
                    "target_node_id": "pos_b_seal",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "s3",
                    "source_node_id": "sec_sh_seal",
                    "source_port_id": "out",
                    "target_node_id": "diff_b_buy",
                    "target_port_id": "minuend",
                    "kind": "data",
                },
                {
                    "edge_id": "s4",
                    "source_node_id": "pos_b_seal",
                    "source_port_id": "out",
                    "target_node_id": "diff_b_buy",
                    "target_port_id": "subtrahend",
                    "kind": "data",
                },
                {
                    "edge_id": "s5",
                    "source_node_id": "diff_b_buy",
                    "source_port_id": "out",
                    "target_node_id": "buy_b_seed_d1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s6",
                    "source_node_id": "pos_b_seal",
                    "source_port_id": "out",
                    "target_node_id": "sell_b_open_d2",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s7",
                    "source_node_id": "sec_sh_seal",
                    "source_port_id": "out",
                    "target_node_id": "buy_a_open_seal",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        seal_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": d2_seal_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
            },
        )
        assert seal_resp.status_code == 200, seal_resp.text
        seal_summary = seal_resp.json()
        d2_fills = [f for f in seal_summary["fills"] if f["trading_date"] == "2024-06-04"]
        d2_by_unit = {f["position"]["unit_id"]: f for f in d2_fills}

        assert datetime.fromisoformat(d2_by_unit[unit_b]["filled_at"]) == datetime(2024, 6, 4, 9, 25, tzinfo=BEIJING)
        assert Decimal(d2_by_unit[unit_b]["price"]) == Decimal("11.39")
        assert d2_by_unit[unit_b]["side"] == "sell"

        assert datetime.fromisoformat(d2_by_unit[unit_a]["filled_at"]) == datetime(2024, 6, 4, 9, 31, tzinfo=BEIJING)
        assert Decimal(d2_by_unit[unit_a]["price"]) == Decimal("11.21")
        assert d2_by_unit[unit_a]["side"] == "buy"


def test_slippage_ticks_and_bps_stock_vs_etf_volume_cap_lot_rules_and_cumulative_fees(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = StandardMatchingBench(tmp_path / "slice4_slippage_cap_fees")
    sec_sh = Security("SH", "600519")
    sec_star = Security("SH", "688001")
    sec_etf = Security("SH", "510300")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.00"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 36): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(900),
                ),
                time(9, 37): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(300),
                ),
                time(9, 38): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(800),
                ),
                time(9, 39): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(800),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sh, D2)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.02"),
        open_price=Decimal("10.30"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("10.30"),
            default_volume=Decimal(10000),
            overrides={
                time(10, 1): (
                    Decimal("10.30"),
                    Decimal("10.35"),
                    Decimal("10.25"),
                    Decimal("10.32"),
                    Decimal(10000),
                ),
            },
        ),
    )

    bench.market_cap.intraday_by_key[(sec_etf, D1)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.450"),
        open_price=Decimal("3.450"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("3.450"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 36): (
                    Decimal("3.450"),
                    Decimal("3.455"),
                    Decimal("3.448"),
                    Decimal("3.452"),
                    Decimal(800),
                ),
                time(9, 37): (
                    Decimal("3.450"),
                    Decimal("3.455"),
                    Decimal("3.448"),
                    Decimal("3.452"),
                    Decimal(800),
                ),
            },
        ),
    )
    bench.market_cap.day_facts_by_key[(sec_etf, D1)] = HistoricalDayFacts(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        upper_limit=Decimal("3.795"),
        lower_limit=Decimal("3.105"),
    )
    bench.market_cap.intraday_by_key[(sec_etf, D2)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("3.452"),
        open_price=Decimal("3.500"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("3.500"),
            default_volume=Decimal(10000),
            overrides={
                time(10, 1): (
                    Decimal("3.500"),
                    Decimal("3.505"),
                    Decimal("3.495"),
                    Decimal("3.502"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.day_facts_by_key[(sec_etf, D2)] = HistoricalDayFacts(
        security=sec_etf,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        upper_limit=Decimal("3.797"),
        lower_limit=Decimal("3.107"),
    )

    bench.market_cap.intraday_by_key[(sec_star, D1)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.00"),
            default_volume=Decimal(10000),
            overrides={
                time(9, 36): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(500),
                ),
                time(9, 37): (
                    Decimal("10.00"),
                    Decimal("10.05"),
                    Decimal("9.98"),
                    Decimal("10.02"),
                    Decimal(500),
                ),
            },
        ),
    )

    custom_fee = {
        "commission_rate": "0.0003",
        "minimum_commission": "5.00",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
        "etf_commission_rate": "0.0002",
        "etf_minimum_commission": "1.00",
    }

    with bench.open() as http:
        u1 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "主回测单元", "max_holdings": 5},
        ).json()["unit_id"]
        u2 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "并行独立单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "滑点量比与累计费用验证"},
        ).json()["workflow_id"]

        cap_graph = {
            "nodes": [
                {
                    "node_id": "trig_0935_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935多品种建仓",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "pos_u1_exist",
                    "x": 100,
                    "y": -100,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "sec_sh",
                    "x": 100,
                    "y": -30,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "diff_sh",
                    "x": 200,
                    "y": -30,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_sh_both_units",
                    "x": 320,
                    "y": -30,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1, u2],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 500, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "sec_etf",
                    "x": 100,
                    "y": 50,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "510300"}]},
                },
                {
                    "node_id": "diff_etf",
                    "x": 200,
                    "y": 50,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_etf_u1",
                    "x": 320,
                    "y": 50,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 300, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 3.46, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "sec_star",
                    "x": 100,
                    "y": 130,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "688001"}]},
                },
                {
                    "node_id": "diff_star",
                    "x": 200,
                    "y": 130,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "difference"},
                },
                {
                    "node_id": "buy_star_u1",
                    "x": 320,
                    "y": 130,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 205, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.1, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_1000_sell",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "次日1000清仓",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "pos_u1_sell",
                    "x": 140,
                    "y": 240,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "sell_u1_all",
                    "x": 280,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "lower_limit"},
                            },
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935_buy",
                    "source_port_id": "start",
                    "target_node_id": "pos_u1_exist",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "trig_0935_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "diff_sh",
                    "target_port_id": "minuend",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "pos_u1_exist",
                    "source_port_id": "out",
                    "target_node_id": "diff_sh",
                    "target_port_id": "subtrahend",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "diff_sh",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_both_units",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "trig_0935_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_etf",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "sec_etf",
                    "source_port_id": "out",
                    "target_node_id": "diff_etf",
                    "target_port_id": "minuend",
                    "kind": "data",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "pos_u1_exist",
                    "source_port_id": "out",
                    "target_node_id": "diff_etf",
                    "target_port_id": "subtrahend",
                    "kind": "data",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "diff_etf",
                    "source_port_id": "out",
                    "target_node_id": "buy_etf_u1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "trig_0935_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_star",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e11",
                    "source_node_id": "sec_star",
                    "source_port_id": "out",
                    "target_node_id": "diff_star",
                    "target_port_id": "minuend",
                    "kind": "data",
                },
                {
                    "edge_id": "e12",
                    "source_node_id": "pos_u1_exist",
                    "source_port_id": "out",
                    "target_node_id": "diff_star",
                    "target_port_id": "subtrahend",
                    "kind": "data",
                },
                {
                    "edge_id": "e13",
                    "source_node_id": "diff_star",
                    "source_port_id": "out",
                    "target_node_id": "buy_star_u1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e14",
                    "source_node_id": "trig_1000_sell",
                    "source_port_id": "start",
                    "target_node_id": "pos_u1_sell",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e15",
                    "source_node_id": "pos_u1_sell",
                    "source_port_id": "out",
                    "target_node_id": "sell_u1_all",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        bps_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": cap_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
                "unit_overrides": {
                    u1: {"fee_rule": custom_fee},
                    u2: {"fee_rule": custom_fee},
                },
                "matching": {
                    "matching_mode": "standard",
                    "slippage_mode": "bps",
                    "slippage_value": "5",
                    "volume_participation_cap": "0.25",
                },
            },
        )
        assert bps_resp.status_code == 200, bps_resp.text
        bps_summary = bps_resp.json()

        u1_sh_buys = [
            f
            for f in bps_summary["fills"]
            if f["trading_date"] == "2024-06-03"
            and f["position"]["unit_id"] == u1
            and f["position"]["security"]["code"] == "600519"
        ]
        u2_sh_buys = [
            f
            for f in bps_summary["fills"]
            if f["trading_date"] == "2024-06-03"
            and f["position"]["unit_id"] == u2
            and f["position"]["security"]["code"] == "600519"
        ]
        assert [
            (
                datetime.fromisoformat(f["filled_at"]).astimezone(BEIJING).strftime("%H:%M"),
                f["shares"],
                Decimal(f["price"]),
                Decimal(f["amount"]),
                Decimal(f["fee"]),
            )
            for f in u1_sh_buys
        ] == [
            ("09:36", 200, Decimal("10.01"), Decimal("2002.00"), Decimal("5.02")),
            ("09:38", 200, Decimal("10.01"), Decimal("2002.00"), Decimal("0.02")),
            ("09:39", 100, Decimal("10.01"), Decimal("1001.00"), Decimal("0.01")),
        ]
        assert [(f["shares"], Decimal(f["price"])) for f in u2_sh_buys] == [
            (200, Decimal("10.01")),
            (200, Decimal("10.01")),
            (100, Decimal("10.01")),
        ]

        u1_etf_buys = [
            f
            for f in bps_summary["fills"]
            if f["trading_date"] == "2024-06-03"
            and f["position"]["unit_id"] == u1
            and f["position"]["security"]["code"] == "510300"
        ]
        assert [(f["shares"], Decimal(f["price"]), Decimal(f["amount"]), Decimal(f["fee"])) for f in u1_etf_buys] == [
            (200, Decimal("3.452"), Decimal("690.40"), Decimal("1.00")),
            (100, Decimal("3.452"), Decimal("345.20"), Decimal("0.00")),
        ]

        u1_star_buys = [
            f
            for f in bps_summary["fills"]
            if f["trading_date"] == "2024-06-03"
            and f["position"]["unit_id"] == u1
            and f["position"]["security"]["code"] == "688001"
        ]
        assert [(f["shares"], Decimal(f["price"]), Decimal(f["amount"]), Decimal(f["fee"])) for f in u1_star_buys] == [
            (125, Decimal("10.01"), Decimal("1251.25"), Decimal("5.01")),
            (80, Decimal("10.01"), Decimal("800.80"), Decimal("0.01")),
        ]

        d2_sells = {
            f["position"]["security"]["code"]: f
            for f in bps_summary["fills"]
            if f["trading_date"] == "2024-06-04" and f["position"]["unit_id"] == u1 and f["side"] == "sell"
        }
        assert Decimal(d2_sells["600519"]["price"]) == Decimal("10.29")
        assert Decimal(d2_sells["600519"]["amount"]) == Decimal("5145.00")
        assert Decimal(d2_sells["600519"]["fee"]) == Decimal("7.62")

        assert Decimal(d2_sells["510300"]["price"]) == Decimal("3.498")
        assert Decimal(d2_sells["510300"]["amount"]) == Decimal("1049.40")
        assert Decimal(d2_sells["510300"]["fee"]) == Decimal("1.00")

        ticks_uncapped_resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": cap_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "matching": {
                    "matching_mode": "standard",
                    "slippage_mode": "ticks",
                    "slippage_value": "2",
                    "volume_participation_cap": None,
                },
            },
        )
        assert ticks_uncapped_resp.status_code == 200, ticks_uncapped_resp.text
        uncapped = ticks_uncapped_resp.json()
        u1_uncapped_by_code = {
            f["position"]["security"]["code"]: f for f in uncapped["fills"] if f["position"]["unit_id"] == u1
        }
        assert u1_uncapped_by_code["600519"]["shares"] == 500
        assert Decimal(u1_uncapped_by_code["600519"]["price"]) == Decimal("10.02")
        assert u1_uncapped_by_code["510300"]["shares"] == 300
        assert Decimal(u1_uncapped_by_code["510300"]["price"]) == Decimal("3.452")


def test_same_unit_liquidity_sharing_and_odd_lot_sell_cent_rounding(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = StandardMatchingBench(tmp_path / "slice4b_same_unit_odd_lot")
    sec_sh = Security("SH", "600519")
    sec_etf = Security("SH", "510300")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.00"),
            default_volume=Decimal(1200),
        ),
    )
    bench.market_cap.intraday_by_key[(sec_etf, D1)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.451"),
        open_price=Decimal("3.451"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("3.451"),
            default_volume=Decimal(400),
            overrides={
                time(9, 36): (
                    Decimal("3.451"),
                    Decimal("3.455"),
                    Decimal("3.450"),
                    Decimal("3.451"),
                    Decimal(100),
                ),
                time(9, 37): (
                    Decimal("3.451"),
                    Decimal("3.455"),
                    Decimal("3.450"),
                    Decimal("3.451"),
                    Decimal(200),
                ),
            },
        ),
    )
    bench.market_cap.day_facts_by_key[(sec_etf, D1)] = HistoricalDayFacts(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        upper_limit=Decimal("3.796"),
        lower_limit=Decimal("3.106"),
    )

    with bench.open() as http:
        u1 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "共享流动性单元", "max_holdings": 5},
        ).json()["unit_id"]
        u2 = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "独立单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "零股清仓与同单元共享流动性验证"},
        ).json()["workflow_id"]

        def seed_hook(sandbox, trading_date: date) -> None:
            if trading_date != D1:
                return
            sandbox.ledger.add_lot(
                Lot(
                    lot_id="lot-odd-etf",
                    position=PositionKey(u1, sec_etf),
                    trading_date=date(2024, 5, 31),
                    remaining_shares=35,
                    remaining_amount=Decimal("120.00"),
                    remaining_fee=Decimal("1.00"),
                    fill_id="seed-fill",
                    same_day_sellable=False,
                )
            )
            eff = datetime(2024, 6, 3, 9, 30, tzinfo=BEIJING)
            batch = Batch(
                batch_id="batch-seed",
                workflow_id=wid,
                run_id="run-seed",
                intents=(),
            )
            with sandbox._uow.write() as tx:
                sandbox._planning_store.save_batch(tx, batch)
                for tag, target_uid, qty in (("u1a", u1, 200), ("u1b", u1, 300), ("u2a", u2, 300)):
                    unit_target = sandbox.ledger.get_unit(target_uid)
                    assert unit_target.fee_rule is not None
                    fee = sandbox.ledger.cumulative_fee(
                        unit_target.fee_rule, "buy", Decimal("10.00") * Decimal(qty), sec_sh
                    )
                    plan = Plan(
                        plan_id=f"plan-{tag}",
                        batch_id=batch.batch_id,
                        intent_ids=(),
                        main_node_id="seed_buy",
                        position=PositionKey(target_uid, sec_sh),
                        side="buy",
                        limit_price=Decimal("10.00"),
                        shares=qty,
                        estimated_fee=fee,
                        fee_rule=unit_target.fee_rule,
                        rule=TradeRule(0, Pricing("value", value=ConstantValue(10.0, "yuan"))),
                        input_ids=(),
                        generated_at=eff,
                        deadline=eff + timedelta(hours=4),
                        status="submitted",
                        reason=None,
                        cycle_id=unit_target.cycle_id,
                        environment="simulated",
                    )
                    order = Order(
                        order_id=f"ord-{tag}",
                        plan_id=plan.plan_id,
                        external_order_id=f"ord-{tag}",
                        send_state="terminal_received",
                        acceptance="accepted",
                        termination="open",
                        cancel_state="none",
                        filled_shares=0,
                        filled_amount=Decimal(0),
                        calculated_fee=Decimal(0),
                        reconciliation="tracking",
                        environment="simulated",
                        effective_at=eff,
                        remaining_shares=qty,
                        waiting_reason="等待撮合",
                        actions=OrderActions(can_cancel=True),
                    )
                    entry = sandbox.ledger._units[target_uid]
                    entry.reservations[order.order_id] = Reservation(
                        reservation_id=f"res-{tag}",
                        order_id=order.order_id,
                        position=plan.position,
                        cash=Decimal("10.00") * Decimal(qty) + fee,
                        shares=0,
                        status="active",
                    )
                    entry.reservation_plans[order.order_id] = plan
                    sandbox._planning_store.save_plan(tx, plan)
                    sandbox._planning_store.save_order(tx, order)

        odd_lot_sell_graph = {
            "nodes": [
                {
                    "node_id": "trig_0935_odd_sell",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935卖出ETF零股",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "pos_u1",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u1]},
                },
                {
                    "node_id": "sell_odd_all",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 3.451, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "sec_u2_ref",
                    "x": 140,
                    "y": 90,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u2]},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935_odd_sell",
                    "source_port_id": "start",
                    "target_node_id": "pos_u1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "pos_u1",
                    "source_port_id": "out",
                    "target_node_id": "sell_odd_all",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_0935_odd_sell",
                    "source_port_id": "start",
                    "target_node_id": "sec_u2_ref",
                    "target_port_id": "start",
                    "kind": "start",
                },
            ],
        }

        replay_mgr = http.app.state.canvas_replay
        replay_mgr._pre_open_hook = seed_hook
        try:
            resp = http.post(
                f"workflows/{wid}/replay",
                json={
                    "source_kind": "draft",
                    "graph": odd_lot_sell_graph,
                    "start_date": "2024-06-03",
                    "end_date": "2024-06-03",
                    "matching": {
                        "matching_mode": "standard",
                        "slippage_mode": "ticks",
                        "slippage_value": "0",
                        "volume_participation_cap": "0.25",
                    },
                },
            )
        finally:
            replay_mgr._pre_open_hook = None

        assert resp.status_code == 200, resp.text
        summary = resp.json()

        fills_0931 = [
            (f["order_id"], f["shares"])
            for f in summary["fills"]
            if datetime.fromisoformat(f["filled_at"]) == datetime(2024, 6, 3, 9, 31, tzinfo=BEIJING)
        ]
        assert fills_0931 == [("ord-u1a", 200), ("ord-u1b", 100), ("ord-u2a", 300)]

        fills_0932 = [
            (f["order_id"], f["shares"])
            for f in summary["fills"]
            if datetime.fromisoformat(f["filled_at"]) == datetime(2024, 6, 3, 9, 32, tzinfo=BEIJING)
        ]
        assert fills_0932 == [("ord-u1b", 200)]

        etf_sell_fills = [
            f for f in summary["fills"] if f["position"]["security"]["code"] == "510300" and f["side"] == "sell"
        ]
        assert len(etf_sell_fills) == 1
        assert datetime.fromisoformat(etf_sell_fills[0]["filled_at"]) == datetime(2024, 6, 3, 9, 37, tzinfo=BEIJING)
        assert etf_sell_fills[0]["shares"] == 35
        assert Decimal(etf_sell_fills[0]["price"]) == Decimal("3.451")
        assert Decimal(etf_sell_fills[0]["amount"]) == Decimal("120.79")


def test_order_event_loop_chaining_stop_loss_pool_and_timeout_cancel_resubmit(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    del local_sessions
    bench = StandardMatchingBench(tmp_path / "slice5_order_events")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.00"),
            default_volume=Decimal(800),
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.20"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.20"),
            default_volume=Decimal(10000),
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "委托事件闭环单元", "max_holdings": 5},
        ).json()["unit_id"]
        wl_stoploss = http.post(
            "watchlists",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "持仓止损监控池", "lifetime": "permanent"},
        ).json()["watchlist_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "委托事件全闭环工作流"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935_init",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935初始发单",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_sh",
                    "x": 120,
                    "y": -40,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "buy_sh_partial",
                    "x": 260,
                    "y": -40,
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
                    "node_id": "sec_sz",
                    "x": 120,
                    "y": 40,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "buy_sz_low",
                    "x": 260,
                    "y": 40,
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
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 9.8, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "trig_poll_timeout",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "挂单超时巡检",
                        "schedule": {
                            "mode": "interval",
                            "seconds": 60,
                            "windows": [{"start": "09:36:00", "end": "09:41:00"}],
                        },
                    },
                },
                {
                    "node_id": "open_orders_poll",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "open_orders", "unit_ids": [uid], "scope": "current_workflow"},
                },
                {
                    "node_id": "route_timeout_180s",
                    "x": 260,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "rules": [
                            {
                                "port_id": "timed_out",
                                "name": "满3分钟未成",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "open_order",
                                                "field": "wait_seconds",
                                            },
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {
                                                    "kind": "constant",
                                                    "value": 180.0,
                                                    "unit": "seconds",
                                                },
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "cancel_timed_out",
                    "x": 400,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "cancel", "unit_scope": "inherit", "scope": "current_workflow"},
                },
                {
                    "node_id": "trig_ev_first_fill",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "首次成交事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "first_fill",
                            "scope": "current_workflow",
                            "node_ids": ["buy_sh_partial"],
                        },
                    },
                },
                {
                    "node_id": "cmp_first_fill",
                    "x": 160,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "seen_first",
                                "unit": "number",
                                "value": {"kind": "constant", "value": 1.0, "unit": "number"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "trig_ev_each_fill",
                    "x": 0,
                    "y": 320,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "逐笔成交事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "each_fill",
                            "scope": "current_workflow",
                            "node_ids": ["buy_sh_partial"],
                        },
                    },
                },
                {
                    "node_id": "cmp_each_fill",
                    "x": 160,
                    "y": 320,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "seen_each",
                                "unit": "number",
                                "value": {"kind": "constant", "value": 1.0, "unit": "number"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "trig_ev_all_filled",
                    "x": 0,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "全部成交入止损池",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "all_filled",
                            "scope": "current_workflow",
                            "side": "buy",
                        },
                    },
                },
                {
                    "node_id": "write_stoploss",
                    "x": 180,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_stoploss,
                        "operation": "add",
                        "update_existing": True,
                    },
                },
                {
                    "node_id": "trig_wl_stoploss",
                    "x": 0,
                    "y": 480,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "止损池入池通知",
                        "schedule": {
                            "mode": "watchlist_event",
                            "watchlist_id": wl_stoploss,
                            "change": "joined",
                        },
                    },
                },
                {
                    "node_id": "cmp_stoploss_joined",
                    "x": 180,
                    "y": 480,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "joined_flag",
                                "unit": "number",
                                "value": {"kind": "constant", "value": 1.0, "unit": "number"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "trig_ev_cancelled_resubmit",
                    "x": 0,
                    "y": 560,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "撤余重报事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "cancelled_remainder",
                            "scope": "current_workflow",
                            "node_ids": ["buy_sz_low"],
                        },
                    },
                },
                {
                    "node_id": "buy_sz_resubmit",
                    "x": 180,
                    "y": 560,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200, "unit": "shares"},
                        },
                        "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}},
                    },
                },
                {
                    "node_id": "trig_ev_any_terminal",
                    "x": 0,
                    "y": 640,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "任意终结事件",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "any_terminal",
                            "scope": "units",
                            "unit_ids": [uid],
                        },
                    },
                },
                {
                    "node_id": "cmp_any_terminal",
                    "x": 180,
                    "y": 640,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "term_flag",
                                "unit": "number",
                                "value": {"kind": "constant", "value": 1.0, "unit": "number"},
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_0935_init",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_partial",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_0935_init",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "sec_sz",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_low",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "trig_poll_timeout",
                    "source_port_id": "start",
                    "target_node_id": "open_orders_poll",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "open_orders_poll",
                    "source_port_id": "out",
                    "target_node_id": "route_timeout_180s",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "route_timeout_180s",
                    "source_port_id": "timed_out",
                    "target_node_id": "cancel_timed_out",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "trig_ev_first_fill",
                    "source_port_id": "out",
                    "target_node_id": "cmp_first_fill",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "trig_ev_each_fill",
                    "source_port_id": "out",
                    "target_node_id": "cmp_each_fill",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "trig_ev_all_filled",
                    "source_port_id": "out",
                    "target_node_id": "write_stoploss",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e11",
                    "source_node_id": "trig_wl_stoploss",
                    "source_port_id": "out",
                    "target_node_id": "cmp_stoploss_joined",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e12",
                    "source_node_id": "trig_ev_cancelled_resubmit",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_resubmit",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e13",
                    "source_node_id": "trig_ev_any_terminal",
                    "source_port_id": "out",
                    "target_node_id": "cmp_any_terminal",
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
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "matching": {
                    "matching_mode": "standard",
                    "slippage_mode": "ticks",
                    "slippage_value": "0",
                    "volume_participation_cap": "0.25",
                },
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()
        sid = summary["session_id"]
        rounds = summary["days"][0]["rounds"]

        def rounds_for(entry_id: str) -> list[tuple[str, dict]]:
            return [
                (
                    datetime.fromisoformat(r["virtual_time"]).astimezone(BEIJING).strftime("%H:%M:%S"),
                    r,
                )
                for r in rounds
                if r["entry_id"] == entry_id
            ]

        assert [t for t, _ in rounds_for("trig_ev_first_fill")] == ["09:36:00"]
        each_rounds = rounds_for("trig_ev_each_fill")
        assert [t for t, _ in each_rounds] == ["09:36:00", "09:37:00"]
        second_each_members = http.get(
            f"workflows/{wid}/replay/{sid}/runs/{each_rounds[1][1]['run_id']}/nodes/trig_ev_each_fill/ports/out/members"
        ).json()["items"]
        assert second_each_members[0]["order_event"]["fill_shares"] == 200
        assert second_each_members[0]["order_event"]["cumulative_filled_shares"] == 400
        assert Decimal(second_each_members[0]["order_event"]["fill_price"]) == Decimal("10.00")

        assert [t for t, _ in rounds_for("trig_ev_all_filled")] == ["09:37:00", "09:39:00"]
        assert [t for t, _ in rounds_for("trig_wl_stoploss")] == ["09:37:00", "09:39:00"]

        resubmit_rounds = rounds_for("trig_ev_cancelled_resubmit")
        assert [t for t, _ in resubmit_rounds] == ["09:38:00"]
        assert resubmit_rounds[0][1]["submitted_order_count"] == 1

        assert [t for t, _ in rounds_for("trig_ev_any_terminal")] == ["09:37:00", "09:38:00", "09:39:00"]

        sz_fills = [f for f in summary["fills"] if f["position"]["security"]["code"] == "000001"]
        assert len(sz_fills) == 1
        assert datetime.fromisoformat(sz_fills[0]["filled_at"]) == datetime(2024, 6, 3, 9, 39, tzinfo=BEIJING)
        assert sz_fills[0]["shares"] == 200
        assert Decimal(sz_fills[0]["price"]) == Decimal("10.20")


def test_discrete_1130_and_1457_continuous_checkpoints_allow_book_pricing_and_respect_close_auction(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    import pytest

    from tradedag.kernel.types import Rejected
    from tradedag.trading.rules import phase_end

    del local_sessions
    book_rule = TradeRule(pricing=Pricing(mode="counterparty"))
    with pytest.raises(Rejected) as live_1130:
        phase_end(datetime(2024, 6, 3, 11, 30, tzinfo=BEIJING), book_rule)
    assert live_1130.value.problem.code == "blocked"
    with pytest.raises(Rejected) as live_1457:
        phase_end(datetime(2024, 6, 3, 14, 57, tzinfo=BEIJING), book_rule)
    assert live_1457.value.problem.code == "blocked"

    bench = StandardMatchingBench(tmp_path / "slice_discrete_1130_1457")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_etf = Security("SH", "510300")

    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.20"),
            default_volume=Decimal(10000),
            overrides={
                time(11, 30): (
                    Decimal("10.00"),
                    Decimal("10.10"),
                    Decimal("10.00"),
                    Decimal("10.10"),
                    Decimal(10000),
                ),
                time(13, 1): (
                    Decimal("10.05"),
                    Decimal("10.10"),
                    Decimal("10.05"),
                    Decimal("10.08"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.00"),
            default_volume=Decimal(10000),
            overrides={
                time(14, 57): (
                    Decimal("10.00"),
                    Decimal("10.02"),
                    Decimal("9.98"),
                    Decimal("10.00"),
                    Decimal(10000),
                ),
                time(15, 0): (
                    Decimal("9.98"),
                    Decimal("9.98"),
                    Decimal("9.98"),
                    Decimal("9.98"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_etf, D1)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.500"),
        open_price=Decimal("3.500"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("3.500"),
            default_volume=Decimal(10000),
            overrides={
                time(14, 57): (
                    Decimal("3.500"),
                    Decimal("3.505"),
                    Decimal("3.495"),
                    Decimal("3.500"),
                    Decimal(10000),
                ),
                time(15, 0): (
                    Decimal("3.490"),
                    Decimal("3.490"),
                    Decimal("3.490"),
                    Decimal("3.490"),
                    Decimal(10000),
                ),
            },
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "连续收盘边界测试单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "11:30与14:57离散连续竞价检查点验证"},
        ).json()["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trig_113000",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "早盘收盘检查点触发",
                        "schedule": {"mode": "daily", "times": ["11:30:00"]},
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
                    "node_id": "buy_sh_1130_book",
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
                            "pricing": {"mode": "counterparty"},
                        },
                    },
                },
                {
                    "node_id": "trig_145700",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "午盘连续收盘检查点触发",
                        "schedule": {"mode": "daily", "times": ["14:57:00"]},
                    },
                },
                {
                    "node_id": "sec_sz_close_ok",
                    "x": 140,
                    "y": 120,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "buy_sz_1457_close_ok",
                    "x": 280,
                    "y": 120,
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
                            "closing_auction": True,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                        },
                    },
                },
                {
                    "node_id": "sec_etf_no_close",
                    "x": 140,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "510300"}],
                    },
                },
                {
                    "node_id": "buy_etf_1457_no_close",
                    "x": 280,
                    "y": 200,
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
                            "closing_auction": False,
                            "pricing": {"mode": "counterparty"},
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "trig_113000",
                    "source_port_id": "start",
                    "target_node_id": "sec_sh",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_sh",
                    "source_port_id": "out",
                    "target_node_id": "buy_sh_1130_book",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_145700",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz_close_ok",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "sec_sz_close_ok",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_1457_close_ok",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "trig_145700",
                    "source_port_id": "start",
                    "target_node_id": "sec_etf_no_close",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "sec_etf_no_close",
                    "source_port_id": "out",
                    "target_node_id": "buy_etf_1457_no_close",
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
                "matching": {"matching_mode": "standard", "slippage_value": "0"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()
        assert summary["order_count"] == 3
        orders_by_plan = {o["plan_id"]: o for o in summary["orders"]}
        plans_by_code = {p["position"]["security"]["code"]: p for p in summary["plans"]}

        sh_order = orders_by_plan[plans_by_code["600519"]["plan_id"]]
        assert sh_order["effective_at"] == "2024-06-03T11:30:00+08:00"
        assert sh_order["termination"] == "filled"

        sz_order = orders_by_plan[plans_by_code["000001"]["plan_id"]]
        assert sz_order["effective_at"] == "2024-06-03T14:57:00+08:00"
        assert sz_order["termination"] == "filled"

        etf_order = orders_by_plan[plans_by_code["510300"]["plan_id"]]
        assert etf_order["effective_at"] == "2024-06-03T14:57:00+08:00"
        assert etf_order["termination"] == "remainder_cancelled"
        assert etf_order["filled_shares"] == 0

        fills_info = [
            (f["position"]["security"]["code"], f["shares"], Decimal(f["price"]), f["filled_at"])
            for f in summary["fills"]
        ]
        assert fills_info == [
            ("600519", 100, Decimal("10.05"), "2024-06-03T13:01:00+08:00"),
            ("000001", 100, Decimal("9.98"), "2024-06-03T15:00:00+08:00"),
        ]


def test_resolve_continuous_fill_price_ignores_contradictory_dirty_limits_and_preserves_seals() -> None:
    from tradedag_sdk.data import HistoricalMinuteBar

    from tradedag.trading.models import BacktestMatchingConfig
    from tradedag.trading.venues.sim_historical import _resolve_continuous_fill_price

    cfg_zero = BacktestMatchingConfig(slippage_value=Decimal(0))
    cfg_slip = BacktestMatchingConfig(slippage_mode="ticks", slippage_value=Decimal(2))
    start = datetime(2024, 6, 3, 9, 30, tzinfo=BEIJING)
    bar = HistoricalMinuteBar(
        start=start,
        end=start + timedelta(minutes=1),
        open=Decimal("10.20"),
        high=Decimal("10.50"),
        low=Decimal("10.00"),
        close=Decimal("10.30"),
        volume_shares=Decimal(10000),
        amount=Decimal(103000),
    )

    buy_dirty_lo, err1 = _resolve_continuous_fill_price(
        side="buy",
        limit_price=Decimal("10.30"),
        bar=bar,
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("89.19"),
        tick=Decimal("0.01"),
        config=cfg_zero,
    )
    assert err1 is None and buy_dirty_lo == Decimal("10.20")

    sell_dirty_lo, err2 = _resolve_continuous_fill_price(
        side="sell",
        limit_price=Decimal("10.10"),
        bar=bar,
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("89.19"),
        tick=Decimal("0.01"),
        config=cfg_zero,
    )
    assert err2 is None and sell_dirty_lo == Decimal("10.20")

    sell_dirty_hi, err3 = _resolve_continuous_fill_price(
        side="sell",
        limit_price=Decimal("10.10"),
        bar=bar,
        upper_limit=Decimal("5.00"),
        lower_limit=Decimal("9.00"),
        tick=Decimal("0.01"),
        config=cfg_zero,
    )
    assert err3 is None and sell_dirty_hi == Decimal("10.20")

    buy_dirty_hi, err4 = _resolve_continuous_fill_price(
        side="buy",
        limit_price=Decimal("10.30"),
        bar=bar,
        upper_limit=Decimal("5.00"),
        lower_limit=Decimal("9.00"),
        tick=Decimal("0.01"),
        config=cfg_zero,
    )
    assert err4 is None and buy_dirty_hi == Decimal("10.20")

    seal_up = replace(bar, open=Decimal("11.00"), high=Decimal("11.00"), low=Decimal("11.00"), close=Decimal("11.00"))
    px_up, err_up = _resolve_continuous_fill_price(
        side="buy",
        limit_price=Decimal("11.00"),
        bar=seal_up,
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick=Decimal("0.01"),
        config=cfg_slip,
    )
    assert px_up is None and err_up is not None and "涨停封板" in err_up

    seal_dn = replace(bar, open=Decimal("9.00"), high=Decimal("9.00"), low=Decimal("9.00"), close=Decimal("9.00"))
    px_dn, err_dn = _resolve_continuous_fill_price(
        side="sell",
        limit_price=Decimal("9.00"),
        bar=seal_dn,
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick=Decimal("0.01"),
        config=cfg_slip,
    )
    assert px_dn is None and err_dn is not None and "跌停封板" in err_dn

    near_hi = replace(bar, open=Decimal("10.99"), high=Decimal("11.00"), low=Decimal("10.95"), close=Decimal("11.00"))
    clamped_hi, err_hi = _resolve_continuous_fill_price(
        side="buy",
        limit_price=Decimal("11.00"),
        bar=near_hi,
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
        tick=Decimal("0.01"),
        config=cfg_slip,
    )
    assert err_hi is None and clamped_hi == Decimal("11.00")


def test_standard_mode_subminute_continuous_triggers_preserve_seconds_and_defer_current_minute_bar(
    tmp_path: Path, local_sessions: tuple[date, ...]
) -> None:
    from tradedag.backtest.clock import compile_workflow_schedules, next_intraday_checkpoint
    from tradedag.workflow.models import (
        DailySchedule,
        Graph,
        IntervalSchedule,
        ManualSchedule,
        Node,
        ScheduleWindow,
        TriggerNode,
    )

    del local_sessions

    assert next_intraday_checkpoint(time(9, 31, 0), (), has_active_orders=True) == time(9, 32, 0)
    assert next_intraday_checkpoint(time(9, 31, 2), (), has_active_orders=True) == time(9, 32, 0)
    assert next_intraday_checkpoint(time(11, 29, 30), (), has_active_orders=True) == time(11, 30, 0)
    assert next_intraday_checkpoint(time(13, 1, 5), (), has_active_orders=True) == time(13, 2, 0)
    assert next_intraday_checkpoint(time(14, 56, 45), (), has_active_orders=True) == time(14, 57, 0)

    sample_graph = Graph(
        nodes=(
            Node(
                node_id="t_daily",
                x=0,
                y=0,
                enabled=True,
                name="秒级定时",
                config=TriggerNode(
                    kind="trigger",
                    name="秒级定时",
                    schedule=DailySchedule(mode="daily", times=("09:31:02", "09:31:45")),
                ),
            ),
            Node(
                node_id="t_interval",
                x=0,
                y=80,
                enabled=True,
                name="亚分钟间隔",
                config=TriggerNode(
                    kind="trigger",
                    name="亚分钟间隔",
                    schedule=IntervalSchedule(
                        mode="interval",
                        seconds=15,
                        windows=(ScheduleWindow(start="09:30:02", end="09:32:00"),),
                    ),
                ),
            ),
            Node(
                node_id="t_manual",
                x=0,
                y=160,
                enabled=True,
                name="模拟手动",
                config=TriggerNode(
                    kind="trigger",
                    name="模拟手动",
                    schedule=ManualSchedule(mode="manual"),
                ),
            ),
        ),
        edges=(),
    )
    compiled = compile_workflow_schedules(
        [("wf_sub", sample_graph)],
        manual_schedules={("wf_sub", "t_manual"): ("11:29:30",)},
    )
    assert compiled.scheduled_times == (
        time(9, 30, 2),
        time(9, 31, 2),
        time(9, 31, 45),
        time(11, 29, 30),
    )
    assert len(compiled.coalesced_triggers) == 1
    assert compiled.coalesced_triggers[0].original_seconds == 15
    assert compiled.coalesced_triggers[0].coalesced_seconds == 60

    bench = StandardMatchingBench(tmp_path / "slice_standard_subminute_triggers")
    sec_sh = Security("SH", "600519")
    sec_sz = Security("SZ", "000001")
    sec_etf = Security("SH", "510300")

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
                time(9, 32): (
                    Decimal("9.50"),
                    Decimal("9.60"),
                    Decimal("9.40"),
                    Decimal("9.55"),
                    Decimal(10000),
                ),
                time(9, 33): (
                    Decimal("10.12"),
                    Decimal("10.20"),
                    Decimal("10.10"),
                    Decimal("10.15"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_sz, D1)] = HistoricalIntraday(
        security=sec_sz,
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
                time(11, 30): (
                    Decimal("9.60"),
                    Decimal("9.70"),
                    Decimal("9.55"),
                    Decimal("9.65"),
                    Decimal(10000),
                ),
                time(13, 1): (
                    Decimal("10.25"),
                    Decimal("10.30"),
                    Decimal("10.20"),
                    Decimal("10.28"),
                    Decimal(10000),
                ),
            },
        ),
    )
    bench.market_cap.intraday_by_key[(sec_etf, D1)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.500"),
        open_price=Decimal("3.500"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("3.500"),
            default_volume=Decimal(10000),
            overrides={
                time(14, 57): (
                    Decimal("3.400"),
                    Decimal("3.410"),
                    Decimal("3.390"),
                    Decimal("3.405"),
                    Decimal(10000),
                ),
                time(15, 0): (
                    Decimal("3.520"),
                    Decimal("3.520"),
                    Decimal("3.520"),
                    Decimal("3.520"),
                    Decimal(10000),
                ),
            },
        ),
    )

    with bench.open() as http:
        uid = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "标准模式秒级触发测试单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "标准模式亚分钟连续触发防回看验证"},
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
                        "name": "早盘秒级触发",
                        "schedule": {"mode": "daily", "times": ["09:31:02"]},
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
                    "node_id": "buy_sh_093102",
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
                {
                    "node_id": "trig_112930",
                    "x": 0,
                    "y": 100,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "早盘尾分秒级触发",
                        "schedule": {"mode": "daily", "times": ["11:29:30"]},
                    },
                },
                {
                    "node_id": "sec_sz",
                    "x": 140,
                    "y": 100,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001"}],
                    },
                },
                {
                    "node_id": "buy_sz_112930",
                    "x": 280,
                    "y": 100,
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
                {
                    "node_id": "trig_145645",
                    "x": 0,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "午盘尾分秒级触发",
                        "schedule": {"mode": "daily", "times": ["14:56:45"]},
                    },
                },
                {
                    "node_id": "sec_etf",
                    "x": 140,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "510300"}],
                    },
                },
                {
                    "node_id": "buy_etf_145645",
                    "x": 280,
                    "y": 200,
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
                            "closing_auction": False,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 3.6, "unit": "yuan"}},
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
                    "target_node_id": "buy_sh_093102",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "trig_112930",
                    "source_port_id": "start",
                    "target_node_id": "sec_sz",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "sec_sz",
                    "source_port_id": "out",
                    "target_node_id": "buy_sz_112930",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "trig_145645",
                    "source_port_id": "start",
                    "target_node_id": "sec_etf",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "sec_etf",
                    "source_port_id": "out",
                    "target_node_id": "buy_etf_145645",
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
                "matching": {"matching_mode": "standard", "slippage_value": "0"},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        orders_by_plan = {o["plan_id"]: o for o in summary["orders"]}
        plans_by_code = {p["position"]["security"]["code"]: p for p in summary["plans"]}

        sh_order = orders_by_plan[plans_by_code["600519"]["plan_id"]]
        assert sh_order["effective_at"] == "2024-06-03T09:31:02+08:00"
        assert sh_order["termination"] == "filled"

        sz_order = orders_by_plan[plans_by_code["000001"]["plan_id"]]
        assert sz_order["effective_at"] == "2024-06-03T11:29:30+08:00"
        assert sz_order["termination"] == "filled"

        etf_order = orders_by_plan[plans_by_code["510300"]["plan_id"]]
        assert etf_order["effective_at"] == "2024-06-03T14:56:45+08:00"
        assert etf_order["termination"] == "filled"

        fills_info = [
            (f["position"]["security"]["code"], f["shares"], Decimal(f["price"]), f["filled_at"])
            for f in summary["fills"]
        ]
        assert fills_info == [
            ("600519", 100, Decimal("10.12"), "2024-06-03T09:33:00+08:00"),
            ("000001", 100, Decimal("10.25"), "2024-06-03T13:01:00+08:00"),
            ("510300", 100, Decimal("3.520"), "2024-06-03T15:00:00+08:00"),
        ]
