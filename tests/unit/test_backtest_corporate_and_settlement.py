from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from starlette.testclient import TestClient
from tradedag_sdk.data import (
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalOpeningAuction,
    History,
    InputSpec,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MarketCapability, StopSignal

from tests.support.backtest_helpers import BenchClock as _BenchClock
from tests.support.backtest_helpers import MemoryBacktestSourcesCap, build_minute_bars, setup_memory_backtest_plugins
from tradedag.kernel.types import BEIJING, Problem, Security, is_etf_security, is_ordinary_stock
from tradedag.runtime.workbench import open_workbench

BASE = "http://127.0.0.1:9001"
STOCK_SH = Security("SH", "600519", "贵州茅台")
STOCK_SZ = Security("SZ", "000001", "平安银行")
STOCK_STAR = Security("SH", "688001", "华兴源创")
ETF_T0 = Security("SH", "518880", "黄金ETF")
ETF_T1 = Security("SH", "510300", "沪深300ETF")
D1 = date(2024, 6, 3)
D2 = date(2024, 6, 4)
D3 = date(2024, 6, 5)


def _build_minute_bars(
    day: date,
    *,
    default_price: Decimal = Decimal("10.00"),
    default_volume: Decimal | None = Decimal(20000),
    overrides: Mapping[time, tuple[Decimal, Decimal, Decimal, Decimal, Decimal | None]] | None = None,
) -> tuple[HistoricalMinuteBar, ...]:
    return build_minute_bars(
        day,
        default_price=default_price,
        default_volume=default_volume,
        overrides=overrides,
    )


class _SettlementMarketCap(MarketCapability):
    def __init__(self, clock: _BenchClock) -> None:
        self.clock = clock
        self.intraday_by_key: dict[tuple[Security, date], HistoricalIntraday | Problem] = {}
        self.daily_by_sec: dict[Security, tuple[tuple[HistoricalDailyBar, ...], bool]] = {}
        self.opening_auctions_by_key: dict[tuple[Security, date], HistoricalOpeningAuction] = {}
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
            px = Decimal("5.000") if is_etf_security(ident) else Decimal("10.00")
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
                volume_shares=Decimal(20000),
                amount=px * Decimal(20000),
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
            px = Decimal("5.000") if etf else Decimal("10.00")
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
            base = Decimal("5.000") if is_etf_security(security) else Decimal("10.00")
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
                all_bars, delisted = self.daily_by_sec[ident]
                bars = tuple(b for b in all_bars if start_date <= b.trading_date <= end_date)
                out[ident] = HistoricalDailyBars(
                    ident, start_date, end_date, self._stamp(end_date), bars, delisted=delisted
                )
                continue
            base = Decimal("5.000") if is_etf_security(ident) else Decimal("10.00")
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


class SettlementBench:
    def __init__(self, path: Path, *, now: datetime | None = None) -> None:
        self.path = path
        self.clock = _BenchClock(now or datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
        self.market_cap = _SettlementMarketCap(self.clock)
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


def _computed_by_name(member: dict) -> dict[str, float | None]:
    return {item["name"]: item["value"] for item in member["computed_fields"]}


def test_pre_open_corporate_actions_nav_continuity_bonus_sellability_lot_remainder_and_rights_abandonment(
    tmp_path: Path,
) -> None:
    bench = SettlementBench(tmp_path / "slice1_corporate_actions")
    sec_sh = Security("SH", "600519")
    sec_star = Security("SH", "688001")
    sec_rights = Security("SZ", "000001")

    bench.market_cap.daily_by_sec[sec_sh] = (
        (
            HistoricalDailyBar(
                D1,
                Decimal("20.00"),
                Decimal("20.00"),
                Decimal("20.00"),
                Decimal("20.00"),
                Decimal(100000),
                Decimal("2000000.00"),
            ),
            HistoricalDailyBar(
                D2,
                Decimal("9.50"),
                Decimal("9.50"),
                Decimal("9.50"),
                Decimal("9.50"),
                Decimal(200000),
                Decimal("1900000.00"),
            ),
            HistoricalDailyBar(
                D3,
                Decimal("9.50"),
                Decimal("9.50"),
                Decimal("9.50"),
                Decimal("9.50"),
                Decimal(200000),
                Decimal("1900000.00"),
            ),
        ),
        False,
    )
    bench.market_cap.intraday_by_key[(sec_sh, D1)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("20.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("20.00")),
    )
    bench.market_cap.intraday_by_key[(sec_sh, D2)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("9.50"),
        bars=_build_minute_bars(D2, default_price=Decimal("9.50")),
    )
    bench.market_cap.intraday_by_key[(sec_sh, D3)] = HistoricalIntraday(
        security=sec_sh,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("9.50"),
        open_price=Decimal("9.50"),
        bars=_build_minute_bars(D3, default_price=Decimal("9.50")),
    )
    bench.market_cap.actions_by_sec[sec_sh] = (
        CorporateAction(
            ex_date=D2,
            cash_dividend_per_10=Decimal("10.00"),
            bonus_shares_per_10=Decimal(10),
        ),
    )

    bench.market_cap.daily_by_sec[sec_star] = (
        (
            HistoricalDailyBar(
                D1,
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal(100000),
                Decimal("1000000.00"),
            ),
            HistoricalDailyBar(
                D2,
                Decimal("11.00"),
                Decimal("11.00"),
                Decimal("11.00"),
                Decimal("11.00"),
                Decimal(100000),
                Decimal("1100000.00"),
            ),
            HistoricalDailyBar(
                D3,
                Decimal("8.00"),
                Decimal("8.00"),
                Decimal("8.00"),
                Decimal("8.00"),
                Decimal(150000),
                Decimal("1200000.00"),
            ),
        ),
        False,
    )
    bench.market_cap.intraday_by_key[(sec_star, D1)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("10.00")),
    )
    bench.market_cap.intraday_by_key[(sec_star, D2)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("11.00"),
        bars=_build_minute_bars(D2, default_price=Decimal("11.00")),
    )
    bench.market_cap.intraday_by_key[(sec_star, D3)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("11.00"),
        open_price=Decimal("8.00"),
        bars=_build_minute_bars(D3, default_price=Decimal("8.00")),
    )
    bench.market_cap.actions_by_sec[sec_star] = (
        CorporateAction(
            ex_date=D3,
            cash_dividend_per_10=Decimal(0),
            bonus_shares_per_10=Decimal(5),
        ),
    )

    bench.market_cap.daily_by_sec[sec_rights] = (
        (
            HistoricalDailyBar(
                D1,
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal(100000),
                Decimal("1000000.00"),
            ),
            HistoricalDailyBar(
                D2,
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal(100000),
                Decimal("1000000.00"),
            ),
            HistoricalDailyBar(
                D3,
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal("10.00"),
                Decimal(100000),
                Decimal("1000000.00"),
            ),
        ),
        False,
    )
    for d in (D1, D2, D3):
        bench.market_cap.intraday_by_key[(sec_rights, d)] = HistoricalIntraday(
            security=sec_rights,
            trading_date=d,
            stamp=bench.market_cap._stamp(d),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=Decimal("10.00"),
            bars=_build_minute_bars(d, default_price=Decimal("10.00")),
        )
    bench.market_cap.actions_by_sec[sec_rights] = (
        CorporateAction(
            ex_date=D2,
            rights_shares_per_10=Decimal(3),
            rights_price=Decimal("7.00"),
        ),
    )

    known_fee = {
        "commission_rate": "0.0002",
        "minimum_commission": "5.00",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
        "etf_commission_rate": "0.0001",
        "etf_minimum_commission": "0.20",
    }

    with bench.open() as http:
        u_hold = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "高送转持有净值单元", "max_holdings": 5},
        ).json()["unit_id"]
        u_sell = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "除权日送转股即卖单元", "max_holdings": 5},
        ).json()["unit_id"]
        u_rem = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "多批取整余数与放弃配股单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "除权除息结算与批次延续验证"},
        ).json()["workflow_id"]

        def cmp_eq(ns: str, fld: str, val: float) -> dict:
            return {
                "kind": "group",
                "combine": "all",
                "items": [
                    {
                        "kind": "compare",
                        "left": {"kind": "field", "namespace": ns, "field": fld},
                        "comparison": {"operator": "eq", "threshold": {"kind": "constant", "value": val}},
                    }
                ],
            }

        def cmp_lt(ns: str, fld: str, val: float) -> dict:
            return {
                "kind": "group",
                "combine": "all",
                "items": [
                    {
                        "kind": "compare",
                        "left": {"kind": "field", "namespace": ns, "field": fld},
                        "comparison": {"operator": "lt", "threshold": {"kind": "constant", "value": val}},
                    }
                ],
            }

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935建仓与分批调测",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_sh",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "route_sh_unheld",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_hold, u_sell],
                        "rules": [
                            {
                                "port_id": "unheld",
                                "name": "仅首日空仓建仓",
                                "condition": cmp_eq("position", "shares", 0),
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_sh_initial",
                    "x": 480,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000}},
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
                    "node_id": "sec_rights",
                    "x": 160,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "route_rights_unheld",
                    "x": 320,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_rem],
                        "rules": [
                            {
                                "port_id": "unheld",
                                "name": "首日买配股标的",
                                "condition": cmp_eq("position", "shares", 0),
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_rights_initial",
                    "x": 480,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000}},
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
                    "node_id": "sec_star",
                    "x": 160,
                    "y": 280,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "688001"}]},
                },
                {
                    "node_id": "route_star_stage",
                    "x": 320,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_rem],
                        "rules": [
                            {
                                "port_id": "buy_lot",
                                "name": "前两日各买201股",
                                "condition": cmp_lt("position", "shares", 400),
                            },
                            {
                                "port_id": "sell_first_301",
                                "name": "送股后603股时先卖301股留首笔1股余数",
                                "condition": cmp_eq("position", "shares", 603),
                            },
                        ],
                    },
                },
                {
                    "node_id": "buy_star_201",
                    "x": 480,
                    "y": 260,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 201}},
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
                    "node_id": "sell_star_301",
                    "x": 480,
                    "y": 340,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 301}},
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
                    "node_id": "trig_1000",
                    "x": 0,
                    "y": 460,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000核查持仓与除权日全卖",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "pos_hold",
                    "x": 160,
                    "y": 440,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_hold]},
                },
                {
                    "node_id": "comp_hold",
                    "x": 320,
                    "y": 440,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "shares",
                                "value": {"kind": "field", "namespace": "position", "field": "shares"},
                            },
                            {
                                "kind": "field",
                                "name": "sellable",
                                "value": {"kind": "field", "namespace": "position", "field": "sellable_shares"},
                            },
                            {
                                "kind": "field",
                                "name": "cost",
                                "value": {"kind": "field", "namespace": "position", "field": "cost_price"},
                            },
                            {
                                "kind": "field",
                                "name": "held_days",
                                "value": {"kind": "field", "namespace": "position", "field": "held_days"},
                            },
                        ],
                    },
                },
                {
                    "node_id": "pos_sell",
                    "x": 160,
                    "y": 540,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_sell]},
                },
                {
                    "node_id": "route_sell_on_ex",
                    "x": 320,
                    "y": 540,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "ex_ready",
                                "name": "送转到账2000股后全仓卖出",
                                "condition": cmp_eq("position", "sellable_shares", 2000),
                            }
                        ],
                    },
                },
                {
                    "node_id": "sell_all_bonus",
                    "x": 480,
                    "y": 540,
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
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                        },
                    },
                },
                {
                    "node_id": "pos_rem_1000",
                    "x": 160,
                    "y": 640,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_rem]},
                },
                {
                    "node_id": "comp_rem_1000",
                    "x": 320,
                    "y": 640,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "shares",
                                "value": {"kind": "field", "namespace": "position", "field": "shares"},
                            },
                            {
                                "kind": "field",
                                "name": "held_days",
                                "value": {"kind": "field", "namespace": "position", "field": "held_days"},
                            },
                            {
                                "kind": "field",
                                "name": "cost",
                                "value": {"kind": "field", "namespace": "position", "field": "cost_price"},
                            },
                        ],
                    },
                },
                {
                    "node_id": "route_star_after_301",
                    "x": 480,
                    "y": 640,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "consume_lot0",
                                "name": "余302股时再卖200股耗尽首笔余数",
                                "condition": cmp_eq("position", "shares", 302),
                            }
                        ],
                    },
                },
                {
                    "node_id": "sell_star_200",
                    "x": 640,
                    "y": 640,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200}},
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
                    "node_id": "trig_1030",
                    "x": 0,
                    "y": 760,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1030核查耗尽首笔批次后持有天数",
                        "schedule": {"mode": "daily", "times": ["10:30:00"]},
                    },
                },
                {
                    "node_id": "pos_rem_1030",
                    "x": 160,
                    "y": 760,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_rem]},
                },
                {
                    "node_id": "comp_rem_1030",
                    "x": 320,
                    "y": 760,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "shares",
                                "value": {"kind": "field", "namespace": "position", "field": "shares"},
                            },
                            {
                                "kind": "field",
                                "name": "held_days",
                                "value": {"kind": "field", "namespace": "position", "field": "held_days"},
                            },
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
                    "target_node_id": "route_sh_unheld",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "route_sh_unheld",
                    "source_port_id": "unheld",
                    "target_node_id": "buy_sh_initial",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_rights",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "sec_rights",
                    "source_port_id": "out",
                    "target_node_id": "route_rights_unheld",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "route_rights_unheld",
                    "source_port_id": "unheld",
                    "target_node_id": "buy_rights_initial",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_star",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e8",
                    "source_node_id": "sec_star",
                    "source_port_id": "out",
                    "target_node_id": "route_star_stage",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e9",
                    "source_node_id": "route_star_stage",
                    "source_port_id": "buy_lot",
                    "target_node_id": "buy_star_201",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e10",
                    "source_node_id": "route_star_stage",
                    "source_port_id": "sell_first_301",
                    "target_node_id": "sell_star_301",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e11",
                    "source_node_id": "trig_1000",
                    "source_port_id": "start",
                    "target_node_id": "pos_hold",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e12",
                    "source_node_id": "pos_hold",
                    "source_port_id": "out",
                    "target_node_id": "comp_hold",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e13",
                    "source_node_id": "trig_1000",
                    "source_port_id": "start",
                    "target_node_id": "pos_sell",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e14",
                    "source_node_id": "pos_sell",
                    "source_port_id": "out",
                    "target_node_id": "route_sell_on_ex",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e15",
                    "source_node_id": "route_sell_on_ex",
                    "source_port_id": "ex_ready",
                    "target_node_id": "sell_all_bonus",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e16",
                    "source_node_id": "trig_1000",
                    "source_port_id": "start",
                    "target_node_id": "pos_rem_1000",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e17",
                    "source_node_id": "pos_rem_1000",
                    "source_port_id": "out",
                    "target_node_id": "comp_rem_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e18",
                    "source_node_id": "comp_rem_1000",
                    "source_port_id": "out",
                    "target_node_id": "route_star_after_301",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e19",
                    "source_node_id": "route_star_after_301",
                    "source_port_id": "consume_lot0",
                    "target_node_id": "sell_star_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e20",
                    "source_node_id": "trig_1030",
                    "source_port_id": "start",
                    "target_node_id": "pos_rem_1030",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e21",
                    "source_node_id": "pos_rem_1030",
                    "source_port_id": "out",
                    "target_node_id": "comp_rem_1030",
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
                "matching": {"matching_mode": "standard", "slippage_mode": "ticks", "slippage_value": "0"},
                "unit_overrides": {
                    u_hold: {"initial_capital": "100000.00", "fee_rule": known_fee},
                    u_sell: {"initial_capital": "100000.00", "fee_rule": known_fee},
                    u_rem: {"initial_capital": "100000.00", "fee_rule": known_fee},
                },
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()
        session_id = summary["session_id"]

        dividends = summary["dividends"]
        assert len(dividends) == 3
        divs_by_unit_sec = {(d["unit_id"], d["security"]["code"], d["ex_date"]): d for d in dividends}

        for uid in (u_hold, u_sell):
            div_rec = divs_by_unit_sec[(uid, "600519", "2024-06-04")]
            assert div_rec["base_shares"] == 1000
            assert Decimal(div_rec["cash_dividend_per_10"]) == Decimal("10.00")
            assert Decimal(div_rec["bonus_shares_per_10"]) == Decimal(10)
            assert Decimal(div_rec["cash_payout"]) == Decimal("1000.00")
            assert div_rec["added_shares"] == 1000

        star_div = divs_by_unit_sec[(u_rem, "688001", "2024-06-05")]
        assert star_div["base_shares"] == 402
        assert Decimal(star_div["cash_dividend_per_10"]) == Decimal(0)
        assert Decimal(star_div["bonus_shares_per_10"]) == Decimal(5)
        assert Decimal(star_div["cash_payout"]) == Decimal("0.00")
        assert star_div["added_shares"] == 201
        assert not any(d["security"]["code"] == "000001" for d in dividends)

        units_by_id = {u["config"]["unit_id"]: u for u in summary["units"]}
        hold_daily = {s["trading_date"]: s for s in units_by_id[u_hold]["daily_snapshots"]}
        assert Decimal(hold_daily["2024-06-03"]["cash"]) == Decimal("79994.80")
        assert Decimal(hold_daily["2024-06-03"]["market_value"]) == Decimal("20000.00")
        assert Decimal(hold_daily["2024-06-03"]["total_equity"]) == Decimal("99994.80")
        assert Decimal(hold_daily["2024-06-04"]["cash"]) == Decimal("80994.80")
        assert Decimal(hold_daily["2024-06-04"]["market_value"]) == Decimal("19000.00")
        assert Decimal(hold_daily["2024-06-04"]["total_equity"]) == Decimal("99994.80")
        assert Decimal(hold_daily["2024-06-04"]["daily_pnl"]) == Decimal("0.00")
        assert Decimal(hold_daily["2024-06-04"]["daily_return"]) == Decimal("0.0000")
        assert Decimal(hold_daily["2024-06-04"]["nav"]) == Decimal(hold_daily["2024-06-03"]["nav"])

        d2_fills_sell_unit = [
            f for f in summary["fills"] if f["position"]["unit_id"] == u_sell and f["trading_date"] == "2024-06-04"
        ]
        assert len(d2_fills_sell_unit) == 1
        assert d2_fills_sell_unit[0]["side"] == "sell"
        assert d2_fills_sell_unit[0]["shares"] == 2000
        assert Decimal(d2_fills_sell_unit[0]["price"]) == Decimal("9.50")

        rounds_by_day_entry = {
            (day["trading_date"], r["entry_id"]): r["run_id"] for day in summary["days"] for r in day["rounds"]
        }

        d2_hold_members = http.get(
            f"workflows/{wid}/replay/{session_id}/runs/{rounds_by_day_entry[('2024-06-04', 'trig_1000')]}/nodes/comp_hold/ports/out/members"
        ).json()["items"]
        assert len(d2_hold_members) == 1
        d2_hold_vals = _computed_by_name(d2_hold_members[0])
        assert d2_hold_vals["shares"] == 2000.0
        assert d2_hold_vals["sellable"] == 2000.0
        assert d2_hold_vals["held_days"] == 1.0
        assert d2_hold_vals["cost"] == pytest.approx(10.0026, abs=1e-6)

        d3_hold_members = http.get(
            f"workflows/{wid}/replay/{session_id}/runs/{rounds_by_day_entry[('2024-06-05', 'trig_1000')]}/nodes/comp_hold/ports/out/members"
        ).json()["items"]
        d3_hold_vals = _computed_by_name(d3_hold_members[0])
        assert d3_hold_vals["held_days"] == 2.0
        assert d3_hold_vals["cost"] == pytest.approx(10.0026, abs=1e-6)

        d3_rem_1000 = {
            m["subject"]["code"]: _computed_by_name(m)
            for m in http.get(
                f"workflows/{wid}/replay/{session_id}/runs/{rounds_by_day_entry[('2024-06-05', 'trig_1000')]}/nodes/comp_rem_1000/ports/out/members"
            ).json()["items"]
        }
        assert d3_rem_1000["000001"]["shares"] == 1000.0
        assert d3_rem_1000["688001"]["shares"] == 302.0
        assert d3_rem_1000["688001"]["held_days"] == 2.0

        d3_rem_1030 = {
            m["subject"]["code"]: _computed_by_name(m)
            for m in http.get(
                f"workflows/{wid}/replay/{session_id}/runs/{rounds_by_day_entry[('2024-06-05', 'trig_1030')]}/nodes/comp_rem_1030/ports/out/members"
            ).json()["items"]
        }
        assert d3_rem_1030["688001"]["shares"] == 102.0
        assert d3_rem_1030["688001"]["held_days"] == 1.0


def test_t_plus_one_vs_etf_t_plus_zero_fifo_consumption_and_daily_trade_counters(
    tmp_path: Path,
) -> None:
    bench = SettlementBench(tmp_path / "slice2_t1_t0_fifo")
    sec_stock = Security("SH", "600519")
    sec_etf_t0 = Security("SH", "518880")
    sec_etf_t1 = Security("SH", "510300")

    bench.market_cap.static_by_sec[sec_etf_t0] = SecurityFacts(
        security=Security("SH", "518880", "黄金ETF"),
        stamp=bench.market_cap._stamp(),
        ordinary_a_share=False,
        st=False,
        suspended=False,
        listing_date=date(2015, 1, 5),
        exchange_traded_etf=True,
        t_plus_zero=True,
    )
    bench.market_cap.static_by_sec[sec_etf_t1] = SecurityFacts(
        security=Security("SH", "510300", "沪深300ETF"),
        stamp=bench.market_cap._stamp(),
        ordinary_a_share=False,
        st=False,
        suspended=False,
        listing_date=date(2015, 1, 5),
        exchange_traded_etf=True,
        t_plus_zero=False,
    )

    for d, px in ((D1, Decimal("10.00")), (D2, Decimal("10.20"))):
        bench.market_cap.intraday_by_key[(sec_stock, d)] = HistoricalIntraday(
            security=sec_stock,
            trading_date=d,
            stamp=bench.market_cap._stamp(d),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=px,
            bars=_build_minute_bars(d, default_price=px, default_volume=Decimal(10000)),
        )
    for d, px in ((D1, Decimal("3.500")), (D2, Decimal("3.550"))):
        bench.market_cap.intraday_by_key[(sec_etf_t1, d)] = HistoricalIntraday(
            security=sec_etf_t1,
            trading_date=d,
            stamp=bench.market_cap._stamp(d),
            series_kind="ohlc",
            previous_close=Decimal("3.500"),
            open_price=px,
            bars=_build_minute_bars(d, default_price=px, default_volume=Decimal(10000)),
        )

    bench.market_cap.intraday_by_key[(sec_etf_t0, D1)] = HistoricalIntraday(
        security=sec_etf_t0,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("5.000"),
        open_price=Decimal("5.000"),
        bars=_build_minute_bars(D1, default_price=Decimal("5.000"), default_volume=Decimal(10000)),
    )
    bench.market_cap.intraday_by_key[(sec_etf_t0, D2)] = HistoricalIntraday(
        security=sec_etf_t0,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("5.000"),
        open_price=Decimal("5.100"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("5.300"),
            default_volume=Decimal(800),
            overrides={
                time(9, 35): (Decimal("5.100"), Decimal("5.100"), Decimal("5.100"), Decimal("5.100"), Decimal(800)),
                time(9, 36): (Decimal("5.100"), Decimal("5.100"), Decimal("5.100"), Decimal("5.100"), Decimal(800)),
                time(9, 37): (Decimal("5.100"), Decimal("5.100"), Decimal("5.100"), Decimal("5.100"), Decimal(800)),
                time(9, 45): (Decimal("5.200"), Decimal("5.200"), Decimal("5.200"), Decimal("5.200"), Decimal(800)),
                time(9, 46): (Decimal("5.200"), Decimal("5.200"), Decimal("5.200"), Decimal("5.200"), Decimal(800)),
                time(10, 0): (Decimal("5.300"), Decimal("5.300"), Decimal("5.300"), Decimal("5.300"), Decimal(800)),
                time(10, 1): (Decimal("5.300"), Decimal("5.300"), Decimal("5.300"), Decimal("5.300"), Decimal(800)),
                time(10, 2): (Decimal("5.300"), Decimal("5.300"), Decimal("5.300"), Decimal("5.300"), Decimal(800)),
            },
        ),
    )

    zero_fee = {
        "commission_rate": "0",
        "minimum_commission": "0",
        "transfer_fee_rate": "0",
        "stamp_tax_rate": "0",
        "etf_commission_rate": "0",
        "etf_minimum_commission": "0",
    }

    with bench.open() as http:
        u_gate = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "交收门控单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid_gate = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "普通股T+1与ETF同日回转门控"},
        ).json()["workflow_id"]

        gate_graph = {
            "nodes": [
                {
                    "node_id": "trig_buy_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935买入三品种",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_all_three",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SH", "code": "510300"},
                            {"market": "SH", "code": "518880"},
                        ],
                    },
                },
                {
                    "node_id": "buy_three",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u_gate],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200}},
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
                    "node_id": "trig_sell_1000",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000尝试同日回转卖出",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "pos_gate",
                    "x": 160,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_gate]},
                },
                {
                    "node_id": "sell_gate",
                    "x": 320,
                    "y": 140,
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
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                        },
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "g1",
                    "source_node_id": "trig_buy_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_all_three",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "g2",
                    "source_node_id": "sec_all_three",
                    "source_port_id": "out",
                    "target_node_id": "buy_three",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "g3",
                    "source_node_id": "trig_sell_1000",
                    "source_port_id": "start",
                    "target_node_id": "pos_gate",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "g4",
                    "source_node_id": "pos_gate",
                    "source_port_id": "out",
                    "target_node_id": "sell_gate",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        off_resp = http.post(
            f"workflows/{wid_gate}/replay",
            json={
                "source_kind": "draft",
                "graph": gate_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
                "matching": {"matching_mode": "standard", "slippage_mode": "ticks", "slippage_value": "0"},
                "approximations": {"book_pricing": True, "static_facts": False, "non_pit_sources": False},
                "unit_overrides": {u_gate: {"initial_capital": "100000.00", "fee_rule": zero_fee}},
            },
        )
        assert off_resp.status_code == 200, off_resp.text
        off_summary = off_resp.json()
        d1_off_sells = [f for f in off_summary["fills"] if f["trading_date"] == "2024-06-03" and f["side"] == "sell"]
        assert d1_off_sells == []
        d2_off_sells = {
            f["position"]["security"]["code"]
            for f in off_summary["fills"]
            if f["trading_date"] == "2024-06-04" and f["side"] == "sell"
        }
        assert d2_off_sells == {"600519", "510300", "518880"}

        on_resp = http.post(
            f"workflows/{wid_gate}/replay",
            json={
                "source_kind": "draft",
                "graph": gate_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-03",
                "matching": {"matching_mode": "standard", "slippage_mode": "ticks", "slippage_value": "0"},
                "approximations": {"book_pricing": True, "static_facts": True, "non_pit_sources": False},
                "unit_overrides": {u_gate: {"initial_capital": "100000.00", "fee_rule": zero_fee}},
            },
        )
        assert on_resp.status_code == 200, on_resp.text
        on_summary = on_resp.json()
        assert "static_facts" in on_summary["assumptions"]["used_approximations"]
        d1_on_sells = [f for f in on_summary["fills"] if f["trading_date"] == "2024-06-03" and f["side"] == "sell"]
        assert [f["position"]["security"]["code"] for f in d1_on_sells] == ["518880"]
        assert d1_on_sells[0]["shares"] == 200

        u_fifo = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "FIFO与当日买卖次数单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid_fifo = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "T+0全仓FIFO消耗与当日成交委托计数"},
        ).json()["workflow_id"]

        def cmp_cond(ns: str, fld: str, op: str, val: float) -> dict:
            return {
                "kind": "group",
                "combine": "all",
                "items": [
                    {
                        "kind": "compare",
                        "left": {"kind": "field", "namespace": ns, "field": fld},
                        "comparison": {"operator": op, "threshold": {"kind": "constant", "value": val}},
                    }
                ],
            }

        fifo_graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935首单买入",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_t0",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "518880"}]},
                },
                {
                    "node_id": "route_0935",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_fifo],
                        "rules": [
                            {
                                "port_id": "d1_init",
                                "name": "首日买200份老仓",
                                "condition": cmp_cond("position", "shares", "eq", 0),
                            },
                            {
                                "port_id": "d2_ord1",
                                "name": "次日首笔买300份跨两分钟部分成交",
                                "condition": cmp_cond("position", "shares", "eq", 200),
                            },
                        ],
                    },
                },
                {
                    "node_id": "buy_d1_200",
                    "x": 440,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200}},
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
                    "node_id": "buy_d2_300",
                    "x": 440,
                    "y": 40,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 300}},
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
                    "node_id": "trig_0945",
                    "x": 0,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0945次日第二单买入200份",
                        "schedule": {"mode": "daily", "times": ["09:45:00"]},
                    },
                },
                {
                    "node_id": "pos_0945",
                    "x": 140,
                    "y": 160,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_fifo]},
                },
                {
                    "node_id": "route_0945",
                    "x": 280,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "d2_ord2",
                                "name": "持500份时再买200份",
                                "condition": cmp_cond("position", "shares", "eq", 500),
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_d2_200",
                    "x": 440,
                    "y": 160,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200}},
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
                    "node_id": "trig_1000",
                    "x": 0,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1000卖出400份跨两分钟成交",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                    },
                },
                {
                    "node_id": "pos_1000",
                    "x": 140,
                    "y": 300,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_fifo]},
                },
                {
                    "node_id": "route_1000",
                    "x": 280,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "d2_sell",
                                "name": "持700份可卖时卖400份",
                                "condition": cmp_cond("position", "sellable_shares", "eq", 700),
                            }
                        ],
                    },
                },
                {
                    "node_id": "sell_d2_400",
                    "x": 440,
                    "y": 300,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 400}},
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
                    "node_id": "trig_1015",
                    "x": 0,
                    "y": 440,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "1015核验FIFO与当日成交次数",
                        "schedule": {"mode": "daily", "times": ["10:15:00"]},
                    },
                },
                {
                    "node_id": "pos_1015",
                    "x": 140,
                    "y": 440,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_fifo]},
                },
                {
                    "node_id": "comp_1015",
                    "x": 300,
                    "y": 440,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "shares",
                                "value": {"kind": "field", "namespace": "position", "field": "shares"},
                            },
                            {
                                "kind": "field",
                                "name": "sellable",
                                "value": {"kind": "field", "namespace": "position", "field": "sellable_shares"},
                            },
                            {
                                "kind": "field",
                                "name": "held_days",
                                "value": {"kind": "field", "namespace": "position", "field": "held_days"},
                            },
                            {
                                "kind": "field",
                                "name": "cost",
                                "value": {"kind": "field", "namespace": "position", "field": "cost_price"},
                            },
                            {
                                "kind": "field",
                                "name": "buy_cnt",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_buy_count"},
                            },
                            {
                                "kind": "field",
                                "name": "sell_cnt",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_sell_count"},
                            },
                            {
                                "kind": "field",
                                "name": "buy_shares",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_buy_shares"},
                            },
                            {
                                "kind": "field",
                                "name": "sell_shares",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_sell_shares"},
                            },
                            {
                                "kind": "field",
                                "name": "last_buy_px",
                                "value": {"kind": "field", "namespace": "trade", "field": "last_buy_price"},
                            },
                            {
                                "kind": "field",
                                "name": "last_sell_px",
                                "value": {"kind": "field", "namespace": "trade", "field": "last_sell_price"},
                            },
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "f1",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_t0",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "f2",
                    "source_node_id": "sec_t0",
                    "source_port_id": "out",
                    "target_node_id": "route_0935",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f3",
                    "source_node_id": "route_0935",
                    "source_port_id": "d1_init",
                    "target_node_id": "buy_d1_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f4",
                    "source_node_id": "route_0935",
                    "source_port_id": "d2_ord1",
                    "target_node_id": "buy_d2_300",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f5",
                    "source_node_id": "trig_0945",
                    "source_port_id": "start",
                    "target_node_id": "pos_0945",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "f6",
                    "source_node_id": "pos_0945",
                    "source_port_id": "out",
                    "target_node_id": "route_0945",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f7",
                    "source_node_id": "route_0945",
                    "source_port_id": "d2_ord2",
                    "target_node_id": "buy_d2_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f8",
                    "source_node_id": "trig_1000",
                    "source_port_id": "start",
                    "target_node_id": "pos_1000",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "f9",
                    "source_node_id": "pos_1000",
                    "source_port_id": "out",
                    "target_node_id": "route_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f10",
                    "source_node_id": "route_1000",
                    "source_port_id": "d2_sell",
                    "target_node_id": "sell_d2_400",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "f11",
                    "source_node_id": "trig_1015",
                    "source_port_id": "start",
                    "target_node_id": "pos_1015",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "f12",
                    "source_node_id": "pos_1015",
                    "source_port_id": "out",
                    "target_node_id": "comp_1015",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        fifo_resp = http.post(
            f"workflows/{wid_fifo}/replay",
            json={
                "source_kind": "draft",
                "graph": fifo_graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-04",
                "matching": {
                    "matching_mode": "standard",
                    "slippage_mode": "ticks",
                    "slippage_value": "0",
                    "volume_participation_cap": "0.25",
                },
                "approximations": {"book_pricing": True, "static_facts": True, "non_pit_sources": False},
                "unit_overrides": {u_fifo: {"initial_capital": "100000.00", "fee_rule": zero_fee}},
            },
        )
        assert fifo_resp.status_code == 200, fifo_resp.text
        fifo_summary = fifo_resp.json()
        d2_fills = [f for f in fifo_summary["fills"] if f["trading_date"] == "2024-06-04"]
        assert len([f for f in d2_fills if f["side"] == "buy"]) == 3
        assert len([f for f in d2_fills if f["side"] == "sell"]) == 2

        d2_run_1015 = next(
            r["run_id"]
            for day in fifo_summary["days"]
            if day["trading_date"] == "2024-06-04"
            for r in day["rounds"]
            if r["entry_id"] == "trig_1015"
        )
        m_1015 = http.get(
            f"workflows/{wid_fifo}/replay/{fifo_summary['session_id']}/runs/{d2_run_1015}/nodes/comp_1015/ports/out/members"
        ).json()["items"][0]
        vals = _computed_by_name(m_1015)
        assert vals["shares"] == 300.0
        assert vals["sellable"] == 300.0
        assert vals["held_days"] == 0.0
        assert vals["cost"] == pytest.approx(1550.0 / 300.0, abs=1e-6)
        assert vals["buy_cnt"] == 2.0
        assert vals["sell_cnt"] == 1.0
        assert vals["buy_shares"] == 500.0
        assert vals["sell_shares"] == 400.0
        assert vals["last_buy_px"] == pytest.approx(5.200, abs=1e-6)
        assert vals["last_sell_px"] == pytest.approx(5.300, abs=1e-6)


def test_suspended_ex_date_valuation_order_release_and_delisted_unsettled_warnings(
    tmp_path: Path,
) -> None:
    bench = SettlementBench(tmp_path / "slice3_valuation_warnings")
    sec_susp = Security("SH", "600519", "贵州茅台")
    sec_delist = Security("SZ", "000001", "平安银行")
    sec_nodata = Security("SH", "688001", "华兴源创")
    sec_normal = Security("SH", "510300", "沪深300ETF")

    bench.market_cap.daily_by_sec[sec_susp] = ((), False)
    bench.market_cap.intraday_by_key[(sec_susp, D1)] = HistoricalIntraday(
        security=sec_susp,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("20.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("20.00")),
    )
    for d in (D2, D3):
        bench.market_cap.intraday_by_key[(sec_susp, d)] = HistoricalIntraday(
            security=sec_susp,
            trading_date=d,
            stamp=bench.market_cap._stamp(d),
            series_kind="ohlc",
            previous_close=None,
            open_price=None,
            bars=(),
        )
    bench.market_cap.actions_by_sec[sec_susp] = (
        CorporateAction(
            ex_date=D2,
            cash_dividend_per_10=Decimal("10.00"),
            bonus_shares_per_10=Decimal(10),
        ),
    )

    bench.market_cap.daily_by_sec[sec_delist] = (
        (
            HistoricalDailyBar(
                D1,
                Decimal("10.00"),
                Decimal("10.60"),
                Decimal("10.00"),
                Decimal("10.50"),
                Decimal(100000),
                Decimal("1030000.00"),
            ),
        ),
        True,
    )
    bench.market_cap.intraday_by_key[(sec_delist, D1)] = HistoricalIntraday(
        security=sec_delist,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("10.50"),
            overrides={
                time(9, 36): (Decimal("10.00"), Decimal("10.00"), Decimal("10.00"), Decimal("10.00"), Decimal(20000)),
            },
        ),
    )
    for d in (D2, D3):
        bench.market_cap.intraday_by_key[(sec_delist, d)] = Problem(
            "missing_input", "证券已退市无分时行情", subject=sec_delist
        )

    bench.market_cap.daily_by_sec[sec_nodata] = (
        (
            HistoricalDailyBar(
                D1,
                Decimal("15.00"),
                Decimal("15.80"),
                Decimal("15.00"),
                Decimal("15.60"),
                Decimal(80000),
                Decimal("1220000.00"),
            ),
        ),
        False,
    )
    bench.market_cap.intraday_by_key[(sec_nodata, D1)] = HistoricalIntraday(
        security=sec_nodata,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("15.00"),
        open_price=Decimal("15.00"),
        bars=_build_minute_bars(
            D1,
            default_price=Decimal("15.60"),
            overrides={
                time(9, 36): (Decimal("15.00"), Decimal("15.00"), Decimal("15.00"), Decimal("15.00"), Decimal(20000)),
            },
        ),
    )
    for d in (D2, D3):
        bench.market_cap.intraday_by_key[(sec_nodata, d)] = Problem(
            "missing_input", "后续缺失历史分时记录", subject=sec_nodata
        )

    bench.market_cap.daily_by_sec[sec_normal] = (
        (
            HistoricalDailyBar(
                D1,
                Decimal("3.500"),
                Decimal("3.500"),
                Decimal("3.500"),
                Decimal("3.500"),
                Decimal(200000),
                Decimal("700000.00"),
            ),
            HistoricalDailyBar(
                D2,
                Decimal("3.520"),
                Decimal("3.520"),
                Decimal("3.520"),
                Decimal("3.520"),
                Decimal(20000),
                Decimal("70400.00"),
            ),
            HistoricalDailyBar(
                D3,
                Decimal("3.600"),
                Decimal("3.600"),
                Decimal("3.600"),
                Decimal("3.600"),
                Decimal(200000),
                Decimal("720000.00"),
            ),
        ),
        False,
    )
    bench.market_cap.intraday_by_key[(sec_normal, D1)] = HistoricalIntraday(
        security=sec_normal,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.500"),
        open_price=Decimal("3.500"),
        bars=_build_minute_bars(D1, default_price=Decimal("3.500")),
    )
    d2_halted_overrides: dict[time, tuple[Decimal, Decimal, Decimal, Decimal, Decimal | None]] = {}
    for t_min in (time(9, 31), time(9, 32), time(9, 33), time(9, 34), time(9, 35)):
        d2_halted_overrides[t_min] = (
            Decimal("3.520"),
            Decimal("3.520"),
            Decimal("3.520"),
            Decimal("3.520"),
            Decimal(5000),
        )
    bench.market_cap.intraday_by_key[(sec_normal, D2)] = HistoricalIntraday(
        security=sec_normal,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=Decimal("3.500"),
        open_price=Decimal("3.520"),
        bars=_build_minute_bars(
            D2,
            default_price=Decimal("3.520"),
            default_volume=Decimal(0),
            overrides=d2_halted_overrides,
        ),
    )
    bench.market_cap.intraday_by_key[(sec_normal, D3)] = HistoricalIntraday(
        security=sec_normal,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("3.520"),
        open_price=Decimal("3.600"),
        bars=_build_minute_bars(D3, default_price=Decimal("3.600")),
    )

    zero_fee = {
        "commission_rate": "0",
        "minimum_commission": "0",
        "transfer_fee_rate": "0",
        "stamp_tax_rate": "0",
        "etf_commission_rate": "0",
        "etf_minimum_commission": "0",
    }

    with bench.open() as http:
        u_val = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "停牌退市估值单元", "max_holdings": 6},
        ).json()["unit_id"]
        u_rel = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "停牌买单日终释放单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "停牌除权估值与退市尾部警示"},
        ).json()["workflow_id"]

        def cmp_cond(ns: str, fld: str, op: str, val: float) -> dict:
            return {
                "kind": "group",
                "combine": "all",
                "items": [
                    {
                        "kind": "compare",
                        "left": {"kind": "field", "namespace": ns, "field": fld},
                        "comparison": {"operator": op, "threshold": {"kind": "constant", "value": val}},
                    }
                ],
            }

        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935首日建仓与次日停牌挂单",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_1000_group",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SZ", "code": "000001"},
                            {"market": "SH", "code": "510300"},
                        ],
                    },
                },
                {
                    "node_id": "route_unheld_1000",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_val],
                        "rules": [
                            {
                                "port_id": "unheld",
                                "name": "首日空仓买1000股",
                                "condition": cmp_cond("position", "shares", "eq", 0),
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_1000",
                    "x": 480,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000}},
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "open"},
                            },
                        },
                    },
                },
                {
                    "node_id": "sec_star_200",
                    "x": 160,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "688001"}]},
                },
                {
                    "node_id": "route_unheld_200",
                    "x": 320,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_val],
                        "rules": [
                            {
                                "port_id": "unheld",
                                "name": "首日空仓买200股",
                                "condition": cmp_cond("position", "shares", "eq", 0),
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_200",
                    "x": 480,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200}},
                        "rule": {
                            "priority": 0,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "open"},
                            },
                        },
                    },
                },
                {
                    "node_id": "pos_d2_halted_sell",
                    "x": 160,
                    "y": 280,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [u_val]},
                },
                {
                    "node_id": "route_d2_etf_halt",
                    "x": 320,
                    "y": 280,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "on_d2",
                                "name": "仅D2停牌日挂卖单与尝试卖全天停牌股",
                                "condition": cmp_cond("position", "held_days", "eq", 1),
                            }
                        ],
                    },
                },
                {
                    "node_id": "sell_on_d2",
                    "x": 480,
                    "y": 280,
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
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                        },
                    },
                },
                {
                    "node_id": "sec_rel_etf",
                    "x": 160,
                    "y": 420,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "510300"}]},
                },
                {
                    "node_id": "route_rel_d2_only",
                    "x": 320,
                    "y": 420,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_rel],
                        "rules": [
                            {
                                "port_id": "on_d2_px",
                                "name": "D2盘中停牌前挂买单",
                                "condition": cmp_cond("market", "last", "eq", 3.52),
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_rel_d2",
                    "x": 480,
                    "y": 420,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000}},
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
                    "edge_id": "s1",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_1000_group",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "s2",
                    "source_node_id": "sec_1000_group",
                    "source_port_id": "out",
                    "target_node_id": "route_unheld_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s3",
                    "source_node_id": "route_unheld_1000",
                    "source_port_id": "unheld",
                    "target_node_id": "buy_1000",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s4",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_star_200",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "s5",
                    "source_node_id": "sec_star_200",
                    "source_port_id": "out",
                    "target_node_id": "route_unheld_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s6",
                    "source_node_id": "route_unheld_200",
                    "source_port_id": "unheld",
                    "target_node_id": "buy_200",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s7",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "pos_d2_halted_sell",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "s8",
                    "source_node_id": "pos_d2_halted_sell",
                    "source_port_id": "out",
                    "target_node_id": "route_d2_etf_halt",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s9",
                    "source_node_id": "route_d2_etf_halt",
                    "source_port_id": "on_d2",
                    "target_node_id": "sell_on_d2",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s10",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_rel_etf",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "s11",
                    "source_node_id": "sec_rel_etf",
                    "source_port_id": "out",
                    "target_node_id": "route_rel_d2_only",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "s12",
                    "source_node_id": "route_rel_d2_only",
                    "source_port_id": "on_d2_px",
                    "target_node_id": "buy_rel_d2",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        suspended = bench.market_cap.intraday_by_key[(sec_susp, D2)]
        bench.market_cap.intraday_by_key[(sec_susp, D2)] = Problem("timeout", "收盘行情读取超时")
        failed = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-05",
                "unit_overrides": {
                    u_val: {"initial_capital": "200000.00", "fee_rule": zero_fee},
                    u_rel: {"initial_capital": "50000.00", "fee_rule": zero_fee},
                },
            },
        )
        assert failed.is_error and failed.json()["code"] == "timeout", failed.text
        bench.market_cap.intraday_by_key[(sec_susp, D2)] = suspended

        resp = http.post(
            f"workflows/{wid}/replay",
            json={
                "source_kind": "draft",
                "graph": graph,
                "start_date": "2024-06-03",
                "end_date": "2024-06-05",
                "matching": {"matching_mode": "standard", "slippage_mode": "ticks", "slippage_value": "0"},
                "unit_overrides": {
                    u_val: {"initial_capital": "200000.00", "fee_rule": zero_fee},
                    u_rel: {"initial_capital": "50000.00", "fee_rule": zero_fee},
                },
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        units_by_id = {u["config"]["unit_id"]: u for u in summary["units"]}
        val_snaps = {s["trading_date"]: s for s in units_by_id[u_val]["daily_snapshots"]}

        assert Decimal(val_snaps["2024-06-03"]["cash"]) == Decimal("163500.00")
        assert Decimal(val_snaps["2024-06-03"]["market_value"]) == Decimal("37120.00")
        assert Decimal(val_snaps["2024-06-03"]["total_equity"]) == Decimal("200620.00")

        assert Decimal(val_snaps["2024-06-04"]["cash"]) == Decimal("164500.00")
        assert Decimal(val_snaps["2024-06-04"]["reserved_cash"]) == Decimal("0.00")
        assert Decimal(val_snaps["2024-06-04"]["market_value"]) == Decimal("36140.00")
        assert Decimal(val_snaps["2024-06-04"]["total_equity"]) == Decimal("200640.00")

        assert Decimal(val_snaps["2024-06-05"]["cash"]) == Decimal("164500.00")
        assert Decimal(val_snaps["2024-06-05"]["market_value"]) == Decimal("36220.00")
        assert Decimal(val_snaps["2024-06-05"]["total_equity"]) == Decimal("200720.00")

        rel_snaps = {s["trading_date"]: s for s in units_by_id[u_rel]["daily_snapshots"]}
        assert Decimal(rel_snaps["2024-06-04"]["reserved_cash"]) == Decimal("0.00")
        assert Decimal(rel_snaps["2024-06-04"]["cash"]) == Decimal("50000.00")

        d2_orders = [
            (p, o)
            for p, o in zip(summary["plans"], summary["orders"], strict=False)
            if p["generated_at"].startswith("2024-06-04")
        ]
        assert len(d2_orders) == 2
        for _plan, ord_rec in d2_orders:
            assert ord_rec["filled_shares"] == 0
            assert ord_rec["termination"] == "remainder_cancelled"

        for p in units_by_id[u_val]["positions"]:
            assert p["reserved_shares"] == 0

        warnings = summary["assumptions"]["unsettled_holdings"]
        assert len(warnings) == 3
        warn_by_code = {w["security"]["code"]: w for w in warnings}
        assert set(warn_by_code) == {"600519", "000001", "688001"}

        w_susp = warn_by_code["600519"]
        assert w_susp["unit_id"] == u_val
        assert w_susp["status"] == "suspended"
        assert w_susp["shares"] == 2000
        assert Decimal(w_susp["last_valuation_price"]) == Decimal("9.50")
        assert Decimal(w_susp["market_value"]) == Decimal("19000.00")
        assert w_susp["last_price_date"] == "2024-06-03"

        w_delist = warn_by_code["000001"]
        assert w_delist["unit_id"] == u_val
        assert w_delist["status"] == "delisted"
        assert w_delist["shares"] == 1000
        assert Decimal(w_delist["last_valuation_price"]) == Decimal("10.50")
        assert Decimal(w_delist["market_value"]) == Decimal("10500.00")
        assert w_delist["last_price_date"] == "2024-06-03"

        w_nodata = warn_by_code["688001"]
        assert w_nodata["unit_id"] == u_val
        assert w_nodata["status"] == "no_subsequent_data"
        assert w_nodata["shares"] == 200
        assert Decimal(w_nodata["last_valuation_price"]) == Decimal("15.60")
        assert Decimal(w_nodata["market_value"]) == Decimal("3120.00")
        assert w_nodata["last_price_date"] == "2024-06-03"

        assert units_by_id[u_val]["unsettled_holdings"] == warnings
        assert units_by_id[u_rel]["unsettled_holdings"] == []

        holdings_by_code = {h["security"]["code"]: h for h in units_by_id[u_val]["holdings"]}
        assert set(holdings_by_code) == {"600519", "000001", "688001", "510300"}
        assert holdings_by_code["600519"]["valuation_status"] == "suspended"
        assert holdings_by_code["600519"]["held_days"] == 2
        assert Decimal(holdings_by_code["600519"]["cost_price"]) == Decimal("10.00")
        assert Decimal(holdings_by_code["600519"]["valuation_price"]) == Decimal("9.50")
        assert holdings_by_code["000001"]["valuation_status"] == "delisted"
        assert holdings_by_code["688001"]["valuation_status"] == "no_subsequent_data"
        assert holdings_by_code["510300"]["valuation_status"] == "normal"
        assert holdings_by_code["510300"]["warning_reason"] is None
        assert holdings_by_code["510300"]["last_price_date"] == "2024-06-05"


def test_rounding_half_up_floor_etf_three_decimal_ex_dividend_and_post_suspension_resumption(
    tmp_path: Path,
) -> None:
    bench = SettlementBench(tmp_path / "slice4_rounding_etf_resumption")
    sec_star = Security("SH", "688001", "华兴源创")
    sec_etf = Security("SH", "510300", "沪深300ETF")

    bench.market_cap.daily_by_sec[sec_star] = ((), False)
    bench.market_cap.intraday_by_key[(sec_star, D1)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("20.00"),
        open_price=Decimal("20.00"),
        bars=_build_minute_bars(D1, default_price=Decimal("20.00")),
    )
    bench.market_cap.intraday_by_key[(sec_star, D2)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=None,
        open_price=None,
        bars=(),
    )
    bench.market_cap.intraday_by_key[(sec_star, D3)] = HistoricalIntraday(
        security=sec_star,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("14.94"),
        open_price=Decimal("15.20"),
        bars=_build_minute_bars(D3, default_price=Decimal("15.20")),
    )
    bench.market_cap.actions_by_sec[sec_star] = (
        CorporateAction(ex_date=D2, cash_dividend_per_10=Decimal("1.25")),
        CorporateAction(
            ex_date=D2,
            bonus_shares_per_10=Decimal("3.3"),
            rights_shares_per_10=Decimal(2),
            rights_price=Decimal("8.00"),
        ),
    )

    bench.market_cap.daily_by_sec[sec_etf] = ((), False)
    bench.market_cap.intraday_by_key[(sec_etf, D1)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D1,
        stamp=bench.market_cap._stamp(D1),
        series_kind="ohlc",
        previous_close=Decimal("3.500"),
        open_price=Decimal("3.500"),
        bars=_build_minute_bars(D1, default_price=Decimal("3.500")),
    )
    bench.market_cap.intraday_by_key[(sec_etf, D2)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D2,
        stamp=bench.market_cap._stamp(D2),
        series_kind="ohlc",
        previous_close=None,
        open_price=None,
        bars=(),
    )
    bench.market_cap.intraday_by_key[(sec_etf, D3)] = HistoricalIntraday(
        security=sec_etf,
        trading_date=D3,
        stamp=bench.market_cap._stamp(D3),
        series_kind="ohlc",
        previous_close=Decimal("3.445"),
        open_price=Decimal("3.445"),
        bars=_build_minute_bars(D3, default_price=Decimal("3.445")),
    )
    bench.market_cap.actions_by_sec[sec_etf] = (CorporateAction(ex_date=D2, cash_dividend_per_10=Decimal("0.55")),)

    zero_fee = {
        "commission_rate": "0",
        "minimum_commission": "0",
        "transfer_fee_rate": "0",
        "stamp_tax_rate": "0",
        "etf_commission_rate": "0",
        "etf_minimum_commission": "0",
    }

    with bench.open() as http:
        u_main = http.post(
            "units",
            headers={"Idempotency-Key": uuid4().hex},
            json={"environment": "live", "name": "精度与复牌单元", "max_holdings": 5},
        ).json()["unit_id"]
        wid = http.post(
            "workflows",
            headers={"Idempotency-Key": uuid4().hex},
            json={"name": "分红取整精度与停牌后复牌清除警示"},
        ).json()["workflow_id"]

        unheld_cond = {
            "kind": "group",
            "combine": "all",
            "items": [
                {
                    "kind": "compare",
                    "left": {"kind": "field", "namespace": "position", "field": "shares"},
                    "comparison": {"operator": "eq", "threshold": {"kind": "constant", "value": 0}},
                }
            ],
        }
        graph = {
            "nodes": [
                {
                    "node_id": "trig_0935",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "0935首日买入",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                    },
                },
                {
                    "node_id": "sec_star",
                    "x": 140,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "688001"}]},
                },
                {
                    "node_id": "route_star",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_main],
                        "rules": [{"port_id": "unheld", "name": "未持仓", "condition": unheld_cond}],
                    },
                },
                {
                    "node_id": "buy_star_205",
                    "x": 440,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 205}},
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
                    "node_id": "sec_etf",
                    "x": 140,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "510300"}]},
                },
                {
                    "node_id": "route_etf",
                    "x": 280,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "unit_ids": [u_main],
                        "rules": [{"port_id": "unheld", "name": "未持仓", "condition": unheld_cond}],
                    },
                },
                {
                    "node_id": "buy_etf_1000",
                    "x": 440,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000}},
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
                    "edge_id": "r1",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_star",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "r2",
                    "source_node_id": "sec_star",
                    "source_port_id": "out",
                    "target_node_id": "route_star",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "r3",
                    "source_node_id": "route_star",
                    "source_port_id": "unheld",
                    "target_node_id": "buy_star_205",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "r4",
                    "source_node_id": "trig_0935",
                    "source_port_id": "start",
                    "target_node_id": "sec_etf",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "r5",
                    "source_node_id": "sec_etf",
                    "source_port_id": "out",
                    "target_node_id": "route_etf",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "r6",
                    "source_node_id": "route_etf",
                    "source_port_id": "unheld",
                    "target_node_id": "buy_etf_1000",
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
                "matching": {"matching_mode": "standard", "slippage_mode": "ticks", "slippage_value": "0"},
                "unit_overrides": {u_main: {"initial_capital": "50000.00", "fee_rule": zero_fee}},
            },
        )
        assert resp.status_code == 200, resp.text
        summary = resp.json()

        divs = {d["security"]["code"]: d for d in summary["dividends"]}
        assert divs["688001"]["base_shares"] == 205
        assert Decimal(divs["688001"]["cash_payout"]) == Decimal("25.63")
        assert divs["688001"]["added_shares"] == 67

        assert divs["510300"]["base_shares"] == 1000
        assert Decimal(divs["510300"]["cash_payout"]) == Decimal("55.00")
        assert divs["510300"]["added_shares"] == 0

        snaps = {s["trading_date"]: s for s in summary["units"][0]["daily_snapshots"]}
        assert Decimal(snaps["2024-06-03"]["cash"]) == Decimal("42400.00")
        assert Decimal(snaps["2024-06-04"]["cash"]) == Decimal("42480.63")
        assert Decimal(snaps["2024-06-04"]["market_value"]) == Decimal("7508.68")

        assert summary["assumptions"]["unsettled_holdings"] == []
        holdings = {h["security"]["code"]: h for h in summary["units"][0]["holdings"]}
        assert holdings["688001"]["shares"] == 272
        assert holdings["688001"]["valuation_status"] == "normal"
        assert holdings["688001"]["last_price_date"] == "2024-06-05"
        assert holdings["510300"]["valuation_status"] == "normal"
        assert Decimal(holdings["510300"]["valuation_price"]) == Decimal("3.445")
