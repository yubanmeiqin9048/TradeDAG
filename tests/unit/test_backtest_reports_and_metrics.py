from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Lock
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from starlette.testclient import TestClient
from tradedag_sdk import FRAMEWORK_VERSION, ConfigField, ConfigValue, Plugin, PluginDescriptor, PluginManifest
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
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability, StopSignal
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)

from tradedag.kernel.types import (
    BEIJING,
    ChangeTopic,
    Problem,
    Security,
    is_etf_security,
    is_index_security,
    is_ordinary_stock,
)
from tradedag.platform.db.cluster import SCHEMA_VERSION, Settings, WorkbenchDatabase
from tradedag.platform.events import ChangeFeed
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench

BASE = "http://127.0.0.1:9001"
STOCK_SH = Security("SH", "600519", "贵州茅台")
STOCK_SZ = Security("SZ", "000001", "平安银行")
ETF_SH = Security("SH", "510300", "沪深300ETF")
BENCH_HS300 = Security("SH", "000300", "沪深300")
BENCH_CHINEXT = Security("SZ", "399006", "创业板指")
D1 = date(2024, 6, 3)
D2 = date(2024, 6, 4)
D3 = date(2024, 6, 5)
D4 = date(2024, 6, 6)
D5 = date(2024, 6, 7)


class _BenchClock:
    def __init__(self, current: datetime) -> None:
        self.at = current

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


def _make_uniform_minute_bars(
    day: date,
    *,
    price: Decimal,
    low_offset: Decimal = Decimal("0.00"),
    high_offset: Decimal = Decimal("0.00"),
    volume_shares: Decimal = Decimal(20_000),
) -> tuple[HistoricalMinuteBar, ...]:
    bars: list[HistoricalMinuteBar] = []
    for start_t in (time(9, 30), time(13, 0)):
        session_start = datetime.combine(day, start_t, BEIJING)
        for offset in range(120):
            start = session_start + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            bars.append(
                HistoricalMinuteBar(
                    start=start,
                    end=end,
                    open=price,
                    high=price + high_offset,
                    low=price - low_offset,
                    close=price,
                    volume_shares=volume_shares,
                    amount=(price * volume_shares).quantize(Decimal("0.01")),
                )
            )
    return tuple(bars)


class _RecordingChangeFeed(ChangeFeed):
    def __init__(self) -> None:
        super().__init__()
        self._rec_lock = Lock()
        self.published: list[tuple[ChangeTopic, ...]] = []

    def publish(self, topics: tuple[ChangeTopic, ...]) -> None:
        with self._rec_lock:
            self.published.append(topics)
        super().publish(topics)


class _BacktestMarketDouble(MarketCapability):
    def __init__(self, clock: _BenchClock) -> None:
        self.clock = clock
        self._lock = Lock()
        self.intraday_by_key: dict[tuple[Security, date], HistoricalIntraday] = {}
        self.daily_by_sec: dict[Security, list[HistoricalDailyBar]] = {}
        self.opening_auctions_by_key: dict[tuple[Security, date], HistoricalOpeningAuction] = {}
        self.actions_by_sec: dict[Security, tuple[CorporateAction, ...]] = {}
        self.static_by_sec: dict[Security, SecurityFacts] = {}
        self.day_enter_events: dict[date, Event] = {}
        self.day_gate_events: dict[date, Event] = {}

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
            px = Decimal("3.500") if is_etf_security(ident) else Decimal("10.00")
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
            px = Decimal("3.500") if etf else Decimal("10.00")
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
        del deadline
        enter_ev = self.day_enter_events.get(trading_date)
        if enter_ev is not None:
            enter_ev.set()
        gate_ev = self.day_gate_events.get(trading_date)
        if gate_ev is not None:
            wait_deadline = monotonic() + 2.0
            while not gate_ev.is_set() and monotonic() < wait_deadline:
                if stop is not None and stop.is_set():
                    break
                gate_ev.wait(timeout=0.02)
        out: dict[Security, HistoricalIntraday | Problem] = {}
        for security in securities:
            ident = self._ident(security)
            configured = self.intraday_by_key.get((ident, trading_date))
            if configured is not None:
                out[ident] = configured
                continue
            base = Decimal("3.500") if is_etf_security(ident) else Decimal("10.00")
            out[ident] = HistoricalIntraday(
                security=ident,
                trading_date=trading_date,
                stamp=self._stamp(),
                series_kind="ohlc",
                previous_close=base,
                open_price=base,
                bars=_make_uniform_minute_bars(trading_date, price=base),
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
            base = (
                Decimal("3500.00")
                if is_index_security(ident)
                else (Decimal("3.500") if is_etf_security(ident) else Decimal("10.00"))
            )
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
                            high=base,
                            low=base,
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


class _BacktestSourcesDouble(SourcesCapability):
    def __init__(self) -> None:
        self.catalog: tuple[SourceStrategy, ...] = (
            SourceStrategy("morning_pick", "早盘精选", point_in_time=True),
            SourceStrategy("midday_pick", "午盘精选", point_in_time=True),
        )
        self.members_by_strategy: dict[str, tuple[Security, ...]] = {
            "morning_pick": (STOCK_SH,),
            "midday_pick": (STOCK_SZ,),
        }
        self.members_by_strategy_and_day: dict[tuple[str, date], tuple[Security, ...]] = {}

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
        members = self.members_by_strategy_and_day.get(
            (strategy_id, trading_date),
            self.members_by_strategy.get(strategy_id, ()),
        )
        return SourceObservation(
            "complete",
            members=members,
            received_at=local_as_of,
            available_at=local_as_of,
            replace=True,
        )


class BacktestHarness:
    def __init__(self, path: Path, *, now: datetime | None = None) -> None:
        self.path = path
        self.clock = _BenchClock(now or datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
        self.market_cap = _BacktestMarketDouble(self.clock)
        self.sources_cap = _BacktestSourcesDouble()
        self.wake = Event()
        market_cap = self.market_cap
        sources_cap = self.sources_cap

        class _MarketPlugin(Plugin):
            @classmethod
            def config_fields(cls) -> tuple[ConfigField, ...]:
                return ()

            @classmethod
            def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
                return dict(config)

            def start(self) -> None:
                return None

            def capability(self, capability_id: str) -> object | None:
                return market_cap if capability_id == MARKET_CAPABILITY_ID else None

            def close(self) -> None:
                return None

        class _SourcesPlugin(Plugin):
            @classmethod
            def config_fields(cls) -> tuple[ConfigField, ...]:
                return ()

            @classmethod
            def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
                return dict(config)

            def start(self) -> None:
                return None

            def capability(self, capability_id: str) -> object | None:
                return sources_cap if capability_id == SOURCES_CAPABILITY_ID else None

            def close(self) -> None:
                return None

        self.plugins: tuple[PluginDescriptor, ...] = (
            PluginDescriptor(
                manifest=PluginManifest(
                    plugin_id="mem_market",
                    name="内存历史行情",
                    version="1.0.0",
                    framework_version=FRAMEWORK_VERSION,
                    requires_python=">=3.14",
                    capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
                ),
                plugin_class=_MarketPlugin,
            ),
            PluginDescriptor(
                manifest=PluginManifest(
                    plugin_id="mem_sources",
                    name="内存历史选股",
                    version="1.0.0",
                    framework_version=FRAMEWORK_VERSION,
                    requires_python=">=3.14",
                    capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
                ),
                plugin_class=_SourcesPlugin,
            ),
        )
        settings = Settings(
            replace(WorkbenchDatabase.initialize(path, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
        )
        settings.save_plugin_config("mem_market", {})
        settings.set_single_selection(MARKET_CAPABILITY_ID, "mem_market")
        settings.save_plugin_config("mem_sources", {})
        settings.set_multiple_selection(SOURCES_CAPABILITY_ID, ("mem_sources",))

    @contextmanager
    def open(self, *, feed: ChangeFeed | None = None):
        active_feed = feed if feed is not None else _RecordingChangeFeed()
        with (
            open_workbench(
                self.path,
                port=9001,
                clock=self.clock,
                plugins=self.plugins,
                change_feed=active_feed,
                scheduler_interval=3600.0,
                reconciliation_interval=3600.0,
                scheduler_wake=self.wake,
                synchronous="OFF",
            ) as app,
            TestClient(
                app,
                base_url=BASE,
                client=("127.0.0.1", 51313),
                headers={"Origin": BASE},
            ) as http,
        ):
            yield http, active_feed


def _wait_report_terminal(
    http: TestClient,
    report_id: str,
    *,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    deadline = monotonic() + timeout_s
    last: dict[str, Any] | None = None
    while monotonic() < deadline:
        resp = http.get(f"{BASE}/api/workbench/backtests/{report_id}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        last = body
        status = body["summary"]["status"]
        if status in ("completed", "cancelled", "failed", "interrupted"):
            return body
        sleep(0.02)
    raise AssertionError(f"等待回测报告终态超时: last={last!r}")


def _node(node_id: str, config: dict[str, Any], *, name: str = "", x: float = 0.0, y: float = 0.0) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": name or node_id,
        "x": x,
        "y": y,
        "enabled": True,
        "config": config,
    }


def _edge(
    edge_id: str,
    source_node_id: str,
    source_port_id: str,
    target_node_id: str,
    target_port_id: str,
    kind: str = "data",
) -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "source_node_id": source_node_id,
        "source_port_id": source_port_id,
        "target_node_id": target_node_id,
        "target_port_id": target_port_id,
        "kind": kind,
    }


def test_multi_workflow_async_backtest_preview_immutability_sse_backup_exclusion_and_crud(
    tmp_path: Path,
) -> None:
    assert SCHEMA_VERSION == 26
    harness = BacktestHarness(tmp_path / "wb_multi")

    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D1)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D2)] = ()
    for day, px in ((D1, Decimal("10.00")), (D2, Decimal("10.80"))):
        harness.market_cap.intraday_by_key[(Security("SH", "600519"), day)] = HistoricalIntraday(
            security=Security("SH", "600519"),
            trading_date=day,
            stamp=Stamp(f"intra-{day}", harness.clock.now(), harness.clock.now(), day, "mem_market"),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=px,
            bars=_make_uniform_minute_bars(day, price=px),
        )

    feed = _RecordingChangeFeed()
    with harness.open(feed=feed) as (http, rec_feed):
        catalog_resp = http.get("/api/workbench/field-catalog")
        assert catalog_resp.status_code == 200
        assert "backtests" in catalog_resp.json()["change_topics"]

        u1_resp = http.post(
            "/api/workbench/units",
            json={
                "name": "模拟进取单元",
                "environment": "simulated",
                "initial_cash": "200000.00",
                "max_holdings": 5,
            },
        )
        assert u1_resp.status_code == 200, u1_resp.text
        uid1 = u1_resp.json()["unit_id"]

        u2_resp = http.post(
            "/api/workbench/units",
            json={
                "name": "实盘映射单元",
                "environment": "live",
                "max_holdings": 3,
            },
        )
        assert u2_resp.status_code == 200, u2_resp.text
        uid2 = u2_resp.json()["unit_id"]

        wl_resp = http.post(
            "/api/workbench/watchlists",
            json={"name": "协同持仓观察池", "lifetime": "permanent"},
        )
        assert wl_resp.status_code == 200, wl_resp.text
        wl_id = wl_resp.json()["watchlist_id"]

        fm_resp = http.put(
            "/api/workbench/formulas/exit_signal_v1",
            json={
                "formula_id": "exit_signal_v1",
                "name": "卖出阈值公式",
                "text": "价:DYNAINFO(7);",
                "parameters": [],
                "outputs": [{"name": "价", "kind": "number"}],
            },
        )
        assert fm_resp.status_code == 200, fm_resp.text

        wf1 = http.post("/api/workbench/workflows", json={"name": "早盘建仓入池图"}).json()
        wf1_id = wf1["workflow_id"]
        graph1 = {
            "nodes": [
                _node(
                    "trig_morning",
                    {
                        "kind": "trigger",
                        "name": "早盘0935定时",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                    name="早盘0935定时",
                ),
                _node(
                    "src_pick",
                    {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "morning_pick"},
                    name="早盘选股",
                ),
                _node(
                    "wl_write",
                    {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_id,
                        "operation": "add",
                        "update_existing": True,
                        "capture_fields": [],
                    },
                    name="写入协同池",
                ),
                _node(
                    "buy_dual",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid1, uid2],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "manual",
                            "shortage_policy": "skip",
                        },
                    },
                    name="双单元买入",
                ),
            ],
            "edges": [
                _edge("e1", "trig_morning", "start", "src_pick", "start", "start"),
                _edge("e2", "src_pick", "out", "wl_write", "in"),
                _edge("e3", "src_pick", "out", "buy_dual", "in"),
            ],
        }
        rev1_resp = http.post(
            f"/api/workbench/workflows/{wf1_id}/revisions",
            json={"expected_revision_id": wf1["revision_id"], "graph": graph1},
        )
        assert rev1_resp.status_code == 200, rev1_resp.text
        wf1_rev = rev1_resp.json()["revision_id"]

        wf2 = http.post("/api/workbench/workflows", json={"name": "午后手动止盈图"}).json()
        wf2_id = wf2["workflow_id"]
        formula_use = {
            "formula_id": "exit_signal_v1",
            "outputs": ["价"],
            "parameters": {},
            "inputs": None,
        }
        graph2 = {
            "nodes": [
                _node(
                    "trig_manual_exit",
                    {
                        "kind": "trigger",
                        "name": "午后手动止盈入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                    name="午后手动止盈入口",
                ),
                _node("wl_read", {"kind": "watchlist", "watchlist_id": wl_id}, name="读取协同池"),
                _node(
                    "route_profit",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": False,
                        "rules": [
                            {
                                "port_id": "hit",
                                "name": "达到止盈价",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "formula", "use": formula_use, "output": "价"},
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 10.5},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                    name="止盈公式判定",
                ),
                _node(
                    "sell_u1",
                    {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [uid1],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="单元1全部止盈",
                ),
            ],
            "edges": [
                _edge("e2_1", "trig_manual_exit", "start", "wl_read", "start", "start"),
                _edge("e2_2", "wl_read", "out", "route_profit", "in"),
                _edge("e2_3", "route_profit", "hit", "sell_u1", "in"),
            ],
        }
        rev2_resp = http.post(
            f"/api/workbench/workflows/{wf2_id}/revisions",
            json={"expected_revision_id": wf2["revision_id"], "graph": graph2},
        )
        assert rev2_resp.status_code == 200, rev2_resp.text
        wf2_rev = rev2_resp.json()["revision_id"]

        preview_resp = http.post(
            "/api/workbench/backtests/preview",
            json={"workflows": [{"workflow_id": wf1_id}, {"workflow_id": wf2_id}]},
        )
        assert preview_resp.status_code == 200, preview_resp.text
        preview = preview_resp.json()
        assert [u["unit_id"] for u in preview["units"]] == [uid1, uid2]
        assert Decimal(preview["units"][0]["initial_capital"]) == Decimal("200000.00")
        assert Decimal(preview["units"][1]["initial_capital"]) == Decimal("100000.00")
        assert len(preview["manual_entries"]) == 1
        assert preview["manual_entries"][0]["workflow_id"] == wf2_id
        assert preview["manual_entries"][0]["entry_id"] == "trig_manual_exit"

        create_resp = http.post(
            "/api/workbench/backtests",
            json={
                "name": "双图协同回测V1",
                "notes": "早盘建仓+午后止盈",
                "workflows": [{"workflow_id": wf1_id}, {"workflow_id": wf2_id}],
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
                "unit_overrides": {
                    uid1: {"initial_capital": "100000.00"},
                    uid2: {"initial_capital": "50000.00"},
                },
                "manual_schedules": {f"{wf2_id}:trig_manual_exit": ["14:00:00"]},
            },
        )
        assert create_resp.status_code == 200, create_resp.text
        created = create_resp.json()
        report_id = created["report_id"]

        mut_fm = http.put(
            "/api/workbench/formulas/exit_signal_v1",
            json={
                "formula_id": "exit_signal_v1",
                "name": "被篡改后的公式",
                "text": "价:DYNAINFO(7)*0;",
                "parameters": [],
                "outputs": [{"name": "价", "kind": "number"}],
            },
        )
        assert mut_fm.status_code == 200
        mut_graph2 = {
            **graph2,
            "nodes": [{**n, "name": f"{n['name']}_已篡改"} for n in graph2["nodes"]],
        }
        mut_rev2 = http.post(
            f"/api/workbench/workflows/{wf2_id}/revisions",
            json={"expected_revision_id": wf2_rev, "graph": mut_graph2},
        )
        assert mut_rev2.status_code == 200

        detail = _wait_report_terminal(http, report_id)
        assert detail["summary"]["status"] == "completed"
        assert detail["assumptions"]["source_coverage"] == [
            {
                "plugin_id": "mem_sources",
                "strategy_id": "morning_pick",
                "strategy_name": "早盘精选",
                "read_count": 2,
                "result_count": 1,
                "empty_count": 1,
                "pending_count": 0,
                "missing_count": 0,
                "error_count": 0,
                "approximate_count": 0,
            }
        ]
        assert (harness.path / "backtest.sqlite3").exists()
        assert any("backtests" in topics for topics in rec_feed.published)

        locked_wfs = {w["workflow_id"]: w for w in detail["locked_config"]["workflows"]}
        assert locked_wfs[wf1_id]["revision_id"] == wf1_rev
        assert locked_wfs[wf2_id]["revision_id"] == wf2_rev

        fills_resp = http.get(f"/api/workbench/backtests/{report_id}/fills")
        assert fills_resp.status_code == 200, fills_resp.text
        fills = fills_resp.json()["items"]
        sell_fills = [f for f in fills if f["side"] == "sell"]
        assert len(sell_fills) == 1
        assert sell_fills[0]["position"]["unit_id"] == uid1
        assert sell_fills[0]["trading_date"] == D2.isoformat()

        assert Decimal(detail["portfolio"]["initial_capital"]) == Decimal("150000.00")
        assert len(detail["units"]) == 2

        backup_dir = tmp_path / "backup_out"
        b_resp = http.post("/api/workbench/backups", json={"destination": str(backup_dir)})
        assert b_resp.status_code == 200, b_resp.text
        backed_up_files = {p.name for p in backup_dir.rglob("*") if p.is_file()}
        assert "backtest.sqlite3" not in backed_up_files

        patch_resp = http.patch(
            f"/api/workbench/backtests/{report_id}",
            json={"name": "双图协同回测_已重命名", "notes": "新备注说明"},
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert patch_resp.json()["name"] == "双图协同回测_已重命名"
        assert patch_resp.json()["notes"] == "新备注说明"

        list_resp = http.get("/api/workbench/backtests", params={"query": "已重命名"})
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1

        del_resp = http.delete(f"/api/workbench/backtests/{report_id}")
        assert del_resp.status_code == 200, del_resp.text
        assert del_resp.json()["deleted"] is True
        assert http.get(f"/api/workbench/backtests/{report_id}").status_code == 404


def test_async_backtest_cooperative_cancel_and_restart_interrupted_convergence(
    tmp_path: Path,
) -> None:
    harness = BacktestHarness(tmp_path / "wb_lifecycle")
    for day, px in ((D1, Decimal("10.00")), (D2, Decimal("10.20")), (D3, Decimal("10.40"))):
        harness.sources_cap.members_by_strategy_and_day[("morning_pick", day)] = (STOCK_SH,)
        harness.market_cap.intraday_by_key[(Security("SH", "600519"), day)] = HistoricalIntraday(
            security=Security("SH", "600519"),
            trading_date=day,
            stamp=Stamp(f"intra-{day}", harness.clock.now(), harness.clock.now(), day, "mem_market"),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=px,
            bars=_make_uniform_minute_bars(day, price=px),
        )

    d2_entered = Event()
    d2_gate = Event()
    harness.market_cap.day_enter_events[D2] = d2_entered
    harness.market_cap.day_gate_events[D2] = d2_gate

    with harness.open() as (http, rec_feed):
        u_resp = http.post(
            "/api/workbench/units",
            json={
                "name": "生命周期测试单元",
                "environment": "simulated",
                "initial_cash": "100000.00",
                "max_holdings": 5,
            },
        )
        uid = u_resp.json()["unit_id"]
        wf = http.post("/api/workbench/workflows", json={"name": "三日定投工作流"}).json()
        wf_id = wf["workflow_id"]
        graph = {
            "nodes": [
                _node(
                    "trig",
                    {
                        "kind": "trigger",
                        "name": "早盘0935",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node("src", {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "morning_pick"}),
                _node(
                    "buy",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "auto",
                            "shortage_policy": "skip",
                        },
                    },
                ),
            ],
            "edges": [
                _edge("e1", "trig", "start", "src", "start", "start"),
                _edge("e2", "src", "out", "buy", "in"),
            ],
        }
        rev_resp = http.post(
            f"/api/workbench/workflows/{wf_id}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert rev_resp.status_code == 200

        cancel_task = http.post(
            "/api/workbench/backtests",
            json={
                "name": "中途取消任务",
                "workflows": [{"workflow_id": wf_id}],
                "start_date": D1.isoformat(),
                "end_date": D3.isoformat(),
            },
        ).json()
        cancel_id = cancel_task["report_id"]

        assert d2_entered.wait(timeout=5.0)
        mid_summary = http.get(f"/api/workbench/backtests/{cancel_id}").json()["summary"]
        assert mid_summary["status"] == "running"
        assert mid_summary["progress"]["completed_days"] == 1
        assert mid_summary["progress"]["total_days"] == 3
        assert mid_summary["progress"]["current_trading_date"] == D1.isoformat()
        assert mid_summary["progress"]["run_count"] == 1
        assert mid_summary["progress"]["order_count"] == 1
        assert mid_summary["progress"]["fill_count"] == 1
        assert http.get(f"/api/workbench/backtests/{cancel_id}/runs").json()["total"] == 0

        blocked_del = http.delete(f"/api/workbench/backtests/{cancel_id}")
        assert blocked_del.status_code == 409

        task_config = {"workflows": [{"workflow_id": wf_id}], "start_date": D1.isoformat(), "end_date": D3.isoformat()}
        second = http.post("/api/workbench/backtests", json={**task_config, "name": "占用另一执行线程"}).json()
        cancelled_ids: list[str] = []
        for index in range(4):
            queued = http.post("/api/workbench/backtests", json={**task_config, "name": f"排队取消{index}"}).json()
            path = f"/api/workbench/backtests/{queued['report_id']}"
            assert http.get(path).json()["summary"]["status"] == "queued"
            assert http.post(f"{path}/cancel").json()["status"] == "cancelled"
            cancelled_ids.append(queued["report_id"])

        blocked_batch = http.post(
            "/api/workbench/backtests/batch-delete",
            json={"report_ids": [cancel_id, cancelled_ids[0]]},
        )
        assert blocked_batch.status_code == 409
        assert http.get(f"/api/workbench/backtests/{cancelled_ids[0]}").status_code == 200

        empty_batch = http.post("/api/workbench/backtests/batch-delete", json={"report_ids": []})
        assert empty_batch.status_code == 422

        batch_resp = http.post(
            "/api/workbench/backtests/batch-delete",
            json={"report_ids": [*cancelled_ids[:2], cancelled_ids[0], "bt-missing-id"]},
        )
        assert batch_resp.status_code == 200, batch_resp.text
        assert batch_resp.json() == {
            "deleted_ids": cancelled_ids[:2],
            "missing_ids": ["bt-missing-id"],
        }
        for deleted_id in cancelled_ids[:2]:
            assert http.get(f"/api/workbench/backtests/{deleted_id}").status_code == 404
        assert http.get(f"/api/workbench/backtests/{cancelled_ids[2]}").status_code == 200

        assert http.post(f"/api/workbench/backtests/{second['report_id']}/cancel").is_success
        cancel_resp = http.post(f"/api/workbench/backtests/{cancel_id}/cancel")
        assert cancel_resp.status_code == 200, cancel_resp.text
        d2_gate.set()

        cancelled_detail = _wait_report_terminal(http, cancel_id)
        assert cancelled_detail["summary"]["status"] == "cancelled"
        assert cancelled_detail["summary"]["progress"]["completed_days"] == 1
        assert cancelled_detail["summary"]["progress"]["total_days"] == 3
        assert cancelled_detail["summary"]["progress"]["current_trading_date"] == D1.isoformat()
        assert cancelled_detail["summary"]["progress"]["run_count"] == 1
        assert cancelled_detail["summary"]["progress"]["order_count"] == 1
        assert cancelled_detail["summary"]["progress"]["fill_count"] == 1
        assert any("backtests" in t for t in rec_feed.published)

        idempotent_cancel = http.post(f"/api/workbench/backtests/{cancel_id}/cancel")
        assert idempotent_cancel.status_code == 200
        assert idempotent_cancel.json()["status"] == "cancelled"

        crash_d2_entered = Event()
        crash_d2_gate = Event()
        harness.market_cap.day_enter_events[D2] = crash_d2_entered
        harness.market_cap.day_gate_events[D2] = crash_d2_gate
        http.delete("/api/workbench/market/history-cache", headers={"Idempotency-Key": uuid4().hex})

        crash_task = http.post(
            "/api/workbench/backtests",
            json={
                "name": "模拟崩溃遗留任务",
                "workflows": [{"workflow_id": wf_id}],
                "start_date": D1.isoformat(),
                "end_date": D3.isoformat(),
            },
        ).json()
        crash_id = crash_task["report_id"]
        assert crash_d2_entered.wait(timeout=5.0)
        crash_mid = http.get(f"/api/workbench/backtests/{crash_id}").json()["summary"]
        assert crash_mid["status"] == "running"
        assert crash_mid["progress"]["completed_days"] == 1
        shutdown_started = monotonic()

    shutdown_elapsed = monotonic() - shutdown_started
    assert shutdown_elapsed < 1.0, f"宿主退出阻塞了在途历史读取: {shutdown_elapsed:.2f}s"

    harness.market_cap.day_enter_events.clear()
    harness.market_cap.day_gate_events.clear()

    with harness.open() as (http2, _):
        status_resp = http2.get("/api/workbench/status")
        assert status_resp.status_code == 200

        recovered = http2.get(f"/api/workbench/backtests/{crash_id}")
        assert recovered.status_code == 200, recovered.text
        rec_summary = recovered.json()["summary"]
        assert rec_summary["status"] == "interrupted"
        assert rec_summary["progress"]["completed_days"] == 1
        assert rec_summary["progress"]["total_days"] == 3
        assert rec_summary["progress"]["current_trading_date"] == D1.isoformat()
        assert rec_summary["progress"]["run_count"] == 1
        assert rec_summary["progress"]["order_count"] == 1
        assert rec_summary["progress"]["fill_count"] == 1
        for report_id in (cancel_id, crash_id):
            assert http2.get(f"/api/workbench/backtests/{report_id}/runs").json()["total"] == 0

        blocked_cancel_after = http2.post(f"/api/workbench/backtests/{crash_id}/cancel")
        assert blocked_cancel_after.status_code == 409


def test_formal_rounds_release_before_next_day_and_publish_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from weakref import ReferenceType, ref

    from tradedag.backtest._retention import ReportRounds
    from tradedag.backtest.runner import RecordedRoundTrace

    first_round: list[ReferenceType[object]] = []
    released: list[bool] = []
    append = ReportRounds.append

    def observe(rounds: ReportRounds, trace: RecordedRoundTrace) -> None:
        if rounds.count == 0:
            first_round[:] = [ref(trace), ref(trace.summary), ref(trace.node_results[0])]
        if rounds.count == 2:
            released.append(all(item() is None for item in first_round))
        append(rounds, trace)

    monkeypatch.setattr(ReportRounds, "append", observe)
    harness = BacktestHarness(tmp_path / "staged")
    with harness.open() as (http, _), closing(sqlite3.connect(harness.path / "backtest.sqlite3")) as db:
        wf = http.post("/api/workbench/workflows", json={"name": "逐轮交接"}).json()
        graph = {
            "nodes": [
                _node(
                    "t",
                    {
                        "kind": "trigger",
                        "name": "早盘",
                        "schedule": {"mode": "daily", "times": ["09:35:00", "09:36:00"]},
                    },
                ),
                _node("s", {"kind": "securities", "securities": [vars(STOCK_SH)]}),
            ],
            "edges": [_edge("start", "t", "start", "s", "start", "start")],
        }
        revision = http.post(
            f"/api/workbench/workflows/{wf['workflow_id']}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert revision.is_success, revision.text
        config = {
            "workflows": [{"workflow_id": wf["workflow_id"]}],
            "start_date": D1.isoformat(),
            "end_date": D2.isoformat(),
            "retain_all_node_traces": True,
        }
        db.execute(
            """
            CREATE TRIGGER fail_publication BEFORE INSERT ON backtest_round_port_members
            BEGIN SELECT RAISE(ABORT, '模拟逐股明细写入失败'); END
            """
        )
        failed = http.post("/api/workbench/backtests", json=config).json()["report_id"]
        summary = _wait_report_terminal(http, failed)["summary"]
        assert summary["status"] == "failed"
        assert summary["progress"]["run_count"] == 4
        for table in (
            "backtest_benchmarks",
            "backtest_daily_snapshots",
            "backtest_rounds",
            "backtest_round_port_members",
        ):
            assert db.execute(f"SELECT 1 FROM {table} WHERE report_id = ?", (failed,)).fetchone() is None

        db.execute("DROP TRIGGER fail_publication")
        saved = http.post("/api/workbench/backtests", json=config).json()["report_id"]
        detail = _wait_report_terminal(http, saved)
        assert detail["summary"]["status"] == "completed"
        assert released == [True, True]
        (entry,) = detail["assumptions"]["entry_activity"]
        assert entry["runs"] == entry["detail_runs"] == 4

    with harness.open() as (http, _):
        assert http.get(f"/api/workbench/backtests/{failed}/runs").json()["total"] == 0
        runs = http.get(f"/api/workbench/backtests/{saved}/runs", params={"offset": 1, "limit": 2}).json()
        assert runs["total"] == 4
        assert [item["sequence"] for item in runs["items"]] == [2, 3]
        assert [item["trading_date"] for item in runs["items"]] == [D1.isoformat(), D2.isoformat()]


def test_position_limit_decisions_trace_skips_and_restore_next_day(tmp_path: Path) -> None:
    harness = BacktestHarness(tmp_path / "limits")
    with harness.open() as (http, _):
        uid = http.post(
            "/api/workbench/units",
            json={
                "name": "动态仓位",
                "environment": "simulated",
                "initial_cash": "100000",
                "max_holdings": 5,
                "base_position_limit_pct": "0.8",
            },
        ).json()["unit_id"]
        workflow = http.post("/api/workbench/workflows", json={"name": "盘前风控"}).json()
        wid = workflow["workflow_id"]
        graph = {
            "nodes": [
                _node(
                    "entry", {"kind": "trigger", "name": "早盘", "schedule": {"mode": "daily", "times": ["09:35:00"]}}
                ),
                _node(
                    "limit",
                    {
                        "kind": "position_limit",
                        "unit_ids": [uid],
                        "duration": "today",
                        "value": {"kind": "constant", "value": 0, "unit": "percent"},
                    },
                ),
                _node("stocks", {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]}),
                _node(
                    "buy",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_ids": [uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 0,
                            "confirmation": "auto",
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10, "unit": "yuan"}},
                        },
                    },
                ),
            ],
            "edges": [
                _edge("limit-start", "entry", "start", "limit", "start", "start"),
                _edge("stock-start", "entry", "start", "stocks", "start", "start"),
                _edge("buy-input", "stocks", "out", "buy", "in"),
            ],
        }
        saved = http.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": workflow["revision_id"], "graph": graph},
        )
        assert saved.is_success, saved.text
        report = http.post(
            "/api/workbench/backtests",
            json={
                "name": "仓位调整与拦截",
                "workflows": [{"workflow_id": wid}],
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
            },
        ).json()
        report_id = report["report_id"]
        detail = _wait_report_terminal(http, report_id)
        assert detail["summary"]["status"] == "completed"
        (entry,) = detail["assumptions"]["entry_activity"]
        (reason,) = entry["skip_reasons"]
        assert entry["runs"] == entry["skip_runs"] == entry["detail_runs"] == 2
        assert detail["assumptions"]["planning_skip_count"] == 2
        assert reason["count"] == entry["skips"] == 2
        assert "仓位上限为 0%" in reason["reason"]
        endpoint = f"/api/workbench/backtests/{report_id}/decisions"
        filters = {"category": "planning", "reason": reason["reason"], "workflow_id": wid, "entry_id": "entry"}
        skips = http.get(endpoint, params={**filters, "offset": 1, "limit": 1}).json()
        assert skips["total"] == 2
        (skip,) = skips["items"]
        assert skip["kind"] == "blocked" and skip["node_id"] == "buy" and skip["security"]["code"] == "000001"
        assert http.get(endpoint, params={**filters, "workflow_id": "unrelated"}).json()["total"] == 0
        assert http.get(endpoint, params={"category": "limits", "unit_id": uid}).json()["total"] == 5
        assert http.get(endpoint, params={"category": "blocked", "unit_id": "other"}).json()["total"] == 0
        changes = http.get(endpoint, params={"category": "changes"}).json()["items"]
        assert [row["kind"] for row in changes] == ["today", "reset", "today"]
        reset = changes[1]
        assert reset["source"] == skip["source"] == changes[2]["source"]
        assert reset["trading_date"] == D2.isoformat() and reset["source"]["trading_date"] == D1.isoformat()
        assert Decimal(reset["previous_limit"]) == 0 and Decimal(reset["applied_limit"]) == Decimal("0.8")


def test_graded_trace_retention_locked_canvas_review_and_ledger_filters(
    tmp_path: Path,
) -> None:
    harness = BacktestHarness(tmp_path / "wb_retention")
    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D1)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D2)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D3)] = (STOCK_SH,)

    for day, px in ((D1, Decimal("10.00")), (D2, Decimal("9.50")), (D3, Decimal("10.20"))):
        harness.market_cap.intraday_by_key[(Security("SH", "600519"), day)] = HistoricalIntraday(
            security=Security("SH", "600519"),
            trading_date=day,
            stamp=Stamp(f"intra-{day}", harness.clock.now(), harness.clock.now(), day, "mem_market"),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=px,
            bars=_make_uniform_minute_bars(day, price=px),
        )
    harness.market_cap.actions_by_sec[Security("SH", "600519")] = (
        CorporateAction(ex_date=D2, cash_dividend_per_10=Decimal("5.00")),
    )

    with harness.open() as (http, _):
        u_resp = http.post(
            "/api/workbench/units",
            json={
                "name": "分级保留单元",
                "environment": "simulated",
                "initial_cash": "1500.00",
                "max_holdings": 5,
            },
        )
        uid = u_resp.json()["unit_id"]

        fm_resp = http.put(
            "/api/workbench/formulas/entry_filter_v1",
            json={
                "formula_id": "entry_filter_v1",
                "name": "入场价公式V1",
                "text": "现价:DYNAINFO(7);",
                "parameters": [],
                "outputs": [{"name": "现价", "kind": "number"}],
            },
        )
        assert fm_resp.status_code == 200

        wf = http.post("/api/workbench/workflows", json={"name": "分级保留工作流"}).json()
        wf_id = wf["workflow_id"]
        f_use = {
            "formula_id": "entry_filter_v1",
            "outputs": ["现价"],
            "parameters": {},
            "inputs": None,
        }
        graph = {
            "nodes": [
                _node(
                    "trig_0935",
                    {
                        "kind": "trigger",
                        "name": "早盘0935",
                        "schedule": {"mode": "daily", "times": ["09:35:00"]},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                    name="早盘0935",
                ),
                _node(
                    "src",
                    {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "morning_pick"},
                    name="选股节点V1",
                ),
                _node(
                    "calc",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "翻倍价",
                                "value": {
                                    "kind": "expression",
                                    "text": "DYNAINFO(7) * 2",
                                },
                                "unit": "yuan",
                            }
                        ],
                    },
                    name="计算节点V1",
                ),
                _node(
                    "route",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "rules": [
                            {
                                "port_id": "pass",
                                "name": "价格达标",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "formula", "use": f_use, "output": "现价"},
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 9.90},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                    name="分流节点V1",
                ),
                _node(
                    "buy",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "auto",
                            "shortage_policy": "skip",
                        },
                    },
                    name="买入节点V1",
                ),
            ],
            "edges": [
                _edge("e1", "trig_0935", "start", "src", "start", "start"),
                _edge("e2", "src", "out", "calc", "in"),
                _edge("e3", "calc", "out", "route", "in"),
                _edge("e4", "route", "pass", "buy", "in"),
            ],
        }
        saved_rev = http.post(
            f"/api/workbench/workflows/{wf_id}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        ).json()
        rev_v1 = saved_rev["revision_id"]

        default_rep = http.post(
            "/api/workbench/backtests",
            json={
                "name": "默认分级保留报告",
                "workflows": [{"workflow_id": wf_id}],
                "start_date": D1.isoformat(),
                "end_date": D3.isoformat(),
                "retain_all_node_traces": False,
            },
        ).json()
        full_rep = http.post(
            "/api/workbench/backtests",
            json={
                "name": "全量明细保留报告",
                "workflows": [{"workflow_id": wf_id}],
                "start_date": D1.isoformat(),
                "end_date": D3.isoformat(),
                "retain_all_node_traces": True,
            },
        ).json()

        http.put(
            "/api/workbench/formulas/entry_filter_v1",
            json={
                "formula_id": "entry_filter_v1",
                "name": "入场价公式V2_已修改",
                "text": "现价:DYNAINFO(7)+100;",
                "parameters": [],
                "outputs": [{"name": "现价", "kind": "number"}],
            },
        )
        graph_v2 = {
            **graph,
            "nodes": [{**n, "name": f"{n['name']}_V2"} for n in graph["nodes"]],
        }
        http.post(
            f"/api/workbench/workflows/{wf_id}/revisions",
            json={"expected_revision_id": rev_v1, "graph": graph_v2},
        )

        det_default = _wait_report_terminal(http, default_rep["report_id"])
        det_full = _wait_report_terminal(http, full_rep["report_id"])
        assert det_default["summary"]["status"] == "completed"
        assert det_full["summary"]["status"] == "completed"

        runs_def = http.get(f"/api/workbench/backtests/{default_rep['report_id']}/runs").json()["items"]
        assert len(runs_def) == 3
        r_d1, r_d2, r_d3 = runs_def[0], runs_def[1], runs_def[2]

        exposure = det_default["portfolio"]["equity_curve"][0]["exposure"]
        assert exposure["restricted_stocks"] == 100 and exposure["restricted_etfs"] == 0
        assert det_default["portfolio"]["equity_curve"][1]["exposure"]["restricted_stocks"] == 0
        assert r_d1["trading_date"] == D1.isoformat()
        assert r_d1["submitted_order_count"] == 1
        assert r_d1["has_trade_action"] is True
        assert r_d1["trace_detail_state"] == "available"

        assert r_d2["trading_date"] == D2.isoformat()
        assert r_d2["has_trade_action"] is False
        assert r_d2["trace_detail_state"] == "summary_only"

        assert r_d3["trading_date"] == D3.isoformat()
        assert r_d3["skip_count"] == 1
        assert r_d3["has_trade_action"] is False
        assert r_d3["trace_detail_state"] == "available"

        action_only_runs = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs",
            params={"has_trade_action": "true"},
        ).json()
        assert action_only_runs["total"] == 1
        assert [r["run_id"] for r in action_only_runs["items"]] == [r_d1["run_id"]]
        issue_runs = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs",
            params={"has_issue": "true"},
        ).json()
        issue_ids = [r["run_id"] for r in issue_runs["items"]]
        assert r_d3["run_id"] in issue_ids
        assert r_d2["run_id"] not in issue_ids
        clean_runs = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs",
            params={"has_issue": "false"},
        ).json()
        assert clean_runs["total"] + issue_runs["total"] == 3
        assert det_default["ledger_totals"]["trade_action_runs"] == 1
        assert det_default["summary"]["progress"]["trade_action_run_count"] == 1

        d1_detail = http.get(f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d1['run_id']}").json()
        assert d1_detail["revision_id"] == rev_v1
        assert any(n["name"] == "计算节点V1" for n in d1_detail["graph"]["nodes"])
        assert d1_detail["formula_snapshots"][0]["definition"]["text"] == "现价:DYNAINFO(7);"
        assert d1_detail["trace_detail_state"] == "available"
        assert d1_detail["trace_detail_notice"] is None

        d1_members = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d1['run_id']}/nodes/calc/ports/out/members"
        ).json()
        assert d1_members["total"] == 1
        assert d1_members["items"][0]["subject"]["code"] == "600519"

        d1_trace = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d1['run_id']}/trace",
            params={"query": "600519"},
        ).json()
        assert d1_trace["detail_state"] == "available"
        assert len(d1_trace["matches"]) == 1
        assert len(d1_trace["matches"][0]["units"][0]["orders"]) == 1

        d1_mtrace = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d1['run_id']}/member-trace",
            params={"market": "SH", "code": "600519"},
        ).json()
        assert "calc" in d1_mtrace["node_ids"]

        d3_trace = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d3['run_id']}/trace",
            params={"query": "600519"},
        ).json()
        assert d3_trace["detail_state"] == "available"
        assert len(d3_trace["matches"][0]["units"][0]["skips"]) == 1

        d2_detail = http.get(f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d2['run_id']}").json()
        assert d2_detail["trace_detail_state"] == "summary_only"
        assert d2_detail["trace_detail_notice"] == "仅保留摘要与交易轮次依据"
        d2_port_res = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d2['run_id']}/nodes/route/ports/other"
        ).json()
        assert d2_port_res["total"] == 1
        d2_members = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d2['run_id']}/nodes/route/ports/other/members"
        ).json()
        assert d2_members["total"] == 0
        assert d2_members["items"] == []
        d2_trace = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/runs/{r_d2['run_id']}/trace",
            params={"query": "600519"},
        ).json()
        assert d2_trace["detail_state"] == "pruned"
        assert d2_trace["details_pruned"] is True
        assert len(d2_trace["node_counts"]) == 4
        assert d2_trace["matches"] == []

        runs_full = http.get(f"/api/workbench/backtests/{full_rep['report_id']}/runs").json()["items"]
        r_d2_full = runs_full[1]
        assert r_d2_full["has_trade_action"] is False
        assert r_d2_full["trace_detail_state"] == "available"
        d2_full_members = http.get(
            f"/api/workbench/backtests/{full_rep['report_id']}/runs/{r_d2_full['run_id']}/nodes/route/ports/other/members"
        ).json()
        assert d2_full_members["total"] == 1
        d2_full_trace = http.get(
            f"/api/workbench/backtests/{full_rep['report_id']}/runs/{r_d2_full['run_id']}/trace",
            params={"query": "600519"},
        ).json()
        assert d2_full_trace["detail_state"] == "available"
        assert len(d2_full_trace["matches"]) == 1

        orders_d1 = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/orders",
            params={"unit_id": uid, "trading_date": D1.isoformat()},
        ).json()
        assert orders_d1["total"] == 1
        assert Decimal(orders_d1["items"][0]["limit_price"]) == Decimal("10.00")

        divs_d2 = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/dividends",
            params={"unit_id": uid, "trading_date": D2.isoformat()},
        ).json()
        assert divs_d2["total"] == 1
        assert Decimal(divs_d2["items"][0]["cash_payout"]) == Decimal("50.00")

        pos_all = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/positions",
            params={"unit_id": uid},
        ).json()
        assert pos_all["total"] == 3
        pos_d2 = http.get(
            f"/api/workbench/backtests/{default_rep['report_id']}/positions",
            params={"unit_id": uid, "trading_date": D2.isoformat()},
        ).json()
        assert pos_d2["total"] == 1
        assert Decimal(pos_d2["items"][0]["valuation_price"]) == Decimal("9.50")


def test_canvas_replay_one_click_save_report_promotion_idempotency_and_restart_persistence(
    tmp_path: Path,
) -> None:
    harness = BacktestHarness(tmp_path / "wb_promote")
    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D1)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("morning_pick", D2)] = ()

    for day, px in ((D1, Decimal("10.00")), (D2, Decimal("10.60"))):
        harness.market_cap.intraday_by_key[(Security("SH", "600519"), day)] = HistoricalIntraday(
            security=Security("SH", "600519"),
            trading_date=day,
            stamp=Stamp(f"intra-{day}", harness.clock.now(), harness.clock.now(), day, "mem_market"),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=px,
            bars=_make_uniform_minute_bars(day, price=px),
        )

    with harness.open() as (http, rec_feed):
        uid = http.post(
            "/api/workbench/units",
            json={
                "name": "回放转存单元",
                "environment": "simulated",
                "initial_cash": "50000.00",
                "max_holdings": 5,
            },
        ).json()["unit_id"]

        wf = http.post("/api/workbench/workflows", json={"name": "草稿回放工作流"}).json()
        wf_id = wf["workflow_id"]
        draft_graph = {
            "nodes": [
                _node(
                    "trig_draft_manual",
                    {
                        "kind": "trigger",
                        "name": "草稿手动入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                    name="草稿手动入口V1",
                ),
                _node(
                    "src_draft",
                    {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "morning_pick"},
                    name="草稿选股V1",
                ),
                _node(
                    "buy_draft",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "manual",
                            "shortage_policy": "skip",
                        },
                    },
                    name="草稿买入V1",
                ),
            ],
            "edges": [
                _edge("e1", "trig_draft_manual", "start", "src_draft", "start", "start"),
                _edge("e2", "src_draft", "out", "buy_draft", "in"),
            ],
        }

        replay_resp = http.post(
            f"/api/workbench/workflows/{wf_id}/replay",
            json={
                "source_kind": "draft",
                "graph": draft_graph,
                "start_date": D1.isoformat(),
                "end_date": D2.isoformat(),
                "manual_schedules": {"trig_draft_manual": ["10:00:00"]},
            },
        )
        assert replay_resp.status_code == 200, replay_resp.text
        session_id = replay_resp.json()["session_id"]
        coverage = replay_resp.json()["assumptions"]["source_coverage"]
        assert len(coverage) == 1 and coverage[0]["empty_count"] == coverage[0]["result_count"] == 1

        idem_key = f"promote-{uuid4().hex}"
        save_resp1 = http.post(
            f"/api/workbench/workflows/{wf_id}/replay/{session_id}/save-report",
            headers={"Idempotency-Key": idem_key},
            json={"name": "草稿满意转存报告", "notes": "回放验证通过"},
        )
        assert save_resp1.status_code == 200, save_resp1.text
        promoted = save_resp1.json()
        report_id = promoted["report_id"]
        assert promoted["origin"] == "canvas_replay"
        assert promoted["status"] == "completed"
        assert promoted["name"] == "草稿满意转存报告"
        assert promoted["retain_all_node_traces"] is True

        save_resp2 = http.post(
            f"/api/workbench/workflows/{wf_id}/replay/{session_id}/save-report",
            headers={"Idempotency-Key": idem_key},
            json={"name": "草稿满意转存报告", "notes": "回放验证通过"},
        )
        assert save_resp2.status_code == 200
        assert save_resp2.json()["report_id"] == report_id
        assert http.get("/api/workbench/backtests").json()["total"] == 1
        assert any("backtests" in t for t in rec_feed.published)

        del_replay = http.delete(f"/api/workbench/workflows/{wf_id}/replay/{session_id}")
        assert del_replay.status_code == 200

    with harness.open() as (http2, _):
        detail_resp = http2.get(f"/api/workbench/backtests/{report_id}")
        assert detail_resp.status_code == 200, detail_resp.text
        detail = detail_resp.json()
        assert detail["summary"]["origin"] == "canvas_replay"
        assert detail["assumptions"]["source_coverage"] == coverage
        assert detail["locked_config"]["workflows"][0]["source_kind"] == "draft"
        assert detail["locked_config"]["manual_schedules"] == {f"{wf_id}:trig_draft_manual": ["10:00:00"]}

        runs = http2.get(f"/api/workbench/backtests/{report_id}/runs").json()["items"]
        assert len(runs) == 2
        assert all(r["trace_detail_state"] == "available" for r in runs)
        r_d2 = runs[1]
        assert r_d2["has_trade_action"] is False
        d2_run_det = http2.get(f"/api/workbench/backtests/{report_id}/runs/{r_d2['run_id']}").json()
        assert d2_run_det["source_kind"] == "draft"
        assert any(n["name"] == "草稿选股V1" for n in d2_run_det["graph"]["nodes"])


def _daily_bar(day: date, open_px: str, close_px: str) -> HistoricalDailyBar:
    o = Decimal(open_px)
    c = Decimal(close_px)
    return HistoricalDailyBar(
        trading_date=day,
        open=o,
        high=max(o, c),
        low=min(o, c),
        close=c,
        volume_shares=Decimal(500_000),
        amount=(c * Decimal(500_000)).quantize(Decimal("0.01")),
    )


def test_dual_layer_nav_switchable_benchmark_exact_kpi_math_and_multi_report_comparison(
    tmp_path: Path,
) -> None:
    harness = BacktestHarness(tmp_path / "wb_metrics")
    prior_day = date(2024, 5, 31)

    stock_prices = {
        D1: (Decimal("100.00"), Decimal("100.00")),
        D2: (Decimal("100.00"), Decimal("90.00")),
        D3: (Decimal("90.00"), Decimal("110.00")),
        D4: (Decimal("110.00"), Decimal("95.00")),
    }
    for day, (prev_c, px) in stock_prices.items():
        harness.market_cap.intraday_by_key[(Security("SH", "600519"), day)] = HistoricalIntraday(
            security=Security("SH", "600519"),
            trading_date=day,
            stamp=Stamp(f"stk-{day}", harness.clock.now(), harness.clock.now(), day, "mem_market"),
            series_kind="ohlc",
            previous_close=prev_c,
            open_price=px,
            bars=_make_uniform_minute_bars(day, price=px, low_offset=Decimal("0.50"), high_offset=Decimal("0.50")),
        )

    etf_prices = {
        D1: (Decimal("4.000"), Decimal("4.000")),
        D2: (Decimal("4.000"), Decimal("4.000")),
        D3: (Decimal("4.000"), Decimal("4.000")),
        D4: (Decimal("4.000"), Decimal("3.800")),
    }
    for day, (prev_c, px) in etf_prices.items():
        harness.market_cap.intraday_by_key[(Security("SH", "510300"), day)] = HistoricalIntraday(
            security=Security("SH", "510300"),
            trading_date=day,
            stamp=Stamp(f"etf-{day}", harness.clock.now(), harness.clock.now(), day, "mem_market"),
            series_kind="ohlc",
            previous_close=prev_c,
            open_price=px,
            bars=_make_uniform_minute_bars(day, price=px, low_offset=Decimal("0.010"), high_offset=Decimal("0.010")),
        )

    harness.market_cap.daily_by_sec[Security("SH", "000300")] = [
        _daily_bar(prior_day, "3480.00", "3500.00"),
        _daily_bar(D1, "3500.00", "3535.00"),
        _daily_bar(D2, "3535.00", "3465.00"),
        _daily_bar(D3, "3465.00", "3570.00"),
        _daily_bar(D4, "3570.00", "3640.00"),
    ]
    harness.market_cap.daily_by_sec[Security("SZ", "399006")] = [
        _daily_bar(D1, "2000.00", "2020.00"),
        _daily_bar(D2, "2020.00", "1980.00"),
        _daily_bar(D3, "1980.00", "2060.00"),
        _daily_bar(D4, "2060.00", "1960.00"),
    ]
    harness.market_cap.daily_by_sec[Security("SH", "510300")] = [
        _daily_bar(prior_day, "4.000", "4.000"),
        _daily_bar(D1, "4.000", "4.000"),
        _daily_bar(D2, "4.000", "4.000"),
        _daily_bar(D3, "4.000", "4.000"),
        _daily_bar(D4, "4.000", "3.800"),
    ]

    harness.sources_cap.catalog = (
        SourceStrategy("buy_stock_d1", "首日买股", point_in_time=True),
        SourceStrategy("sell_stock_d3", "三日减仓", point_in_time=True),
        SourceStrategy("sell_stock_d4", "四日清仓", point_in_time=True),
        SourceStrategy("buy_etf_d3", "三日买基", point_in_time=True),
    )
    for strat in ("buy_stock_d1", "sell_stock_d3", "sell_stock_d4", "buy_etf_d3"):
        for d in (D1, D2, D3, D4):
            harness.sources_cap.members_by_strategy_and_day[(strat, d)] = ()
    harness.sources_cap.members_by_strategy_and_day[("buy_stock_d1", D1)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("sell_stock_d3", D3)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("sell_stock_d4", D4)] = (STOCK_SH,)
    harness.sources_cap.members_by_strategy_and_day[("buy_etf_d3", D3)] = (ETF_SH,)

    custom_fee = {
        "commission_rate": "0.001",
        "minimum_commission": "5.00",
        "stamp_tax_rate": "0.001",
        "transfer_fee_rate": "0.0001",
        "etf_commission_rate": "0.0005",
        "etf_minimum_commission": "1.00",
    }

    with harness.open() as (http, _):
        uid_stock = http.post(
            "/api/workbench/units",
            json={
                "name": "股票核算单元",
                "environment": "simulated",
                "initial_cash": "100000.00",
                "max_holdings": 5,
            },
        ).json()["unit_id"]
        uid_etf = http.post(
            "/api/workbench/units",
            json={
                "name": "ETF核算单元",
                "environment": "simulated",
                "initial_cash": "100000.00",
                "max_holdings": 5,
            },
        ).json()["unit_id"]

        wf_stock = http.post("/api/workbench/workflows", json={"name": "股票分批止盈止损图"}).json()
        wf_stock_id = wf_stock["workflow_id"]
        graph_stock = {
            "nodes": [
                _node(
                    "trig_s",
                    {
                        "kind": "trigger",
                        "name": "定时1000",
                        "schedule": {"mode": "daily", "times": ["10:00:00"]},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node("src_b1", {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "buy_stock_d1"}),
                _node(
                    "buy_500",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_stock],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 500}},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "auto",
                            "shortage_policy": "skip",
                        },
                    },
                ),
                _node("src_s3", {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "sell_stock_d3"}),
                _node(
                    "sell_300",
                    {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_stock],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 300}},
                        "rule": {
                            "priority": 20,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "auto",
                            "shortage_policy": "skip",
                        },
                    },
                ),
                _node("src_s4", {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "sell_stock_d4"}),
                _node(
                    "sell_all",
                    {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_stock],
                        "sizing": {"mode": "all"},
                        "rule": {
                            "priority": 30,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "auto",
                            "shortage_policy": "best_effort",
                        },
                    },
                ),
            ],
            "edges": [
                _edge("es1", "trig_s", "start", "src_b1", "start", "start"),
                _edge("es2", "src_b1", "out", "buy_500", "in"),
                _edge("es3", "trig_s", "start", "src_s3", "start", "start"),
                _edge("es4", "src_s3", "out", "sell_300", "in"),
                _edge("es5", "trig_s", "start", "src_s4", "start", "start"),
                _edge("es6", "src_s4", "out", "sell_all", "in"),
            ],
        }
        r_stk = http.post(
            f"/api/workbench/workflows/{wf_stock_id}/revisions",
            json={"expected_revision_id": wf_stock["revision_id"], "graph": graph_stock},
        )
        assert r_stk.status_code == 200, r_stk.text

        wf_etf = http.post("/api/workbench/workflows", json={"name": "ETF建仓图"}).json()
        wf_etf_id = wf_etf["workflow_id"]
        graph_etf = {
            "nodes": [
                _node(
                    "trig_e",
                    {
                        "kind": "trigger",
                        "name": "定时1030",
                        "schedule": {"mode": "daily", "times": ["10:30:00"]},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node("src_etf", {"kind": "source", "plugin_id": "mem_sources", "strategy_id": "buy_etf_d3"}),
                _node(
                    "buy_etf",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid_etf],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 10000}},
                        "rule": {
                            "priority": 10,
                            "pricing": {
                                "mode": "value",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                            },
                            "confirmation": "auto",
                            "shortage_policy": "skip",
                        },
                    },
                ),
            ],
            "edges": [
                _edge("ee1", "trig_e", "start", "src_etf", "start", "start"),
                _edge("ee2", "src_etf", "out", "buy_etf", "in"),
            ],
        }
        r_etf = http.post(
            f"/api/workbench/workflows/{wf_etf_id}/revisions",
            json={"expected_revision_id": wf_etf["revision_id"], "graph": graph_etf},
        )
        assert r_etf.status_code == 200, r_etf.text

        overrides = {
            uid_stock: {"initial_capital": "100000.00", "fee_rule": custom_fee},
            uid_etf: {"initial_capital": "100000.00", "fee_rule": custom_fee},
        }
        rep1_id = http.post(
            "/api/workbench/backtests",
            json={
                "name": "零滑点标准基准报告",
                "workflows": [{"workflow_id": wf_stock_id}, {"workflow_id": wf_etf_id}],
                "start_date": D1.isoformat(),
                "end_date": D4.isoformat(),
                "benchmark": "SH000300",
                "unit_overrides": overrides,
                "matching": {
                    "matching_mode": "standard",
                    "slippage_mode": "ticks",
                    "slippage_value": "0",
                    "volume_participation_cap": "1.0",
                },
            },
        ).json()["report_id"]

        rep2_id = http.post(
            "/api/workbench/backtests",
            json={
                "name": "双跳滑点对比报告",
                "workflows": [{"workflow_id": wf_stock_id}, {"workflow_id": wf_etf_id}],
                "start_date": D1.isoformat(),
                "end_date": D4.isoformat(),
                "benchmark": "SH000300",
                "unit_overrides": overrides,
                "matching": {
                    "matching_mode": "standard",
                    "slippage_mode": "ticks",
                    "slippage_value": "2",
                    "volume_participation_cap": "0.5",
                },
                "approximations": {"book_pricing": True, "static_facts": True, "non_pit_sources": False},
            },
        ).json()["report_id"]

        rep3_id = http.post(
            "/api/workbench/backtests",
            json={
                "name": "精细模式子区间报告",
                "workflows": [{"workflow_id": wf_stock_id}, {"workflow_id": wf_etf_id}],
                "start_date": D2.isoformat(),
                "end_date": D4.isoformat(),
                "benchmark": "SH000300",
                "unit_overrides": overrides,
                "matching": {
                    "matching_mode": "fine",
                    "fine_fallback": "downgrade",
                    "slippage_mode": "ticks",
                    "slippage_value": "0",
                },
            },
        ).json()["report_id"]

        det1 = _wait_report_terminal(http, rep1_id)
        det2 = _wait_report_terminal(http, rep2_id)
        det3 = _wait_report_terminal(http, rep3_id)
        assert det1["summary"]["status"] == "completed"
        assert det2["summary"]["status"] == "completed"
        assert det3["summary"]["status"] == "completed"

        units_by_id = {u["scope_id"]: u for u in det1["units"]}
        u1 = units_by_id[uid_stock]
        u2 = units_by_id[uid_etf]
        port = det1["portfolio"]

        assert [Decimal(pt["nav"]) for pt in u1["equity_curve"]] == [
            Decimal("0.999450"),
            Decimal("0.949450"),
            Decimal("1.048757"),
            Decimal("1.018358"),
        ]
        assert [Decimal(pt["drawdown"]) for pt in u1["equity_curve"]] == [
            Decimal("-0.000550"),
            Decimal("-0.050550"),
            Decimal("0.000000"),
            Decimal("-0.028986"),
        ]
        assert [Decimal(pt["benchmark_nav"]) for pt in u1["equity_curve"]] == [
            Decimal("1.010000"),
            Decimal("0.990000"),
            Decimal("1.020000"),
            Decimal("1.040000"),
        ]
        assert all("drawdown_pct" not in pt for pt in u1["equity_curve"])
        assert all("daily_return" in pt and "daily_return_pct" not in pt for pt in u1["equity_curve"])
        assert Decimal(det1["summary"]["progress"]["progress"]) == Decimal("1.0000")
        assert "progress_pct" not in det1["summary"]["progress"]
        for holding in u1["holdings"]:
            assert "return_rate" in holding and "return_pct" not in holding
        daily_positions_resp = http.get(f"/api/workbench/backtests/{rep1_id}/positions")
        assert daily_positions_resp.status_code == 200, daily_positions_resp.text
        pos_items = daily_positions_resp.json()["items"]
        assert pos_items
        for pos in pos_items:
            assert "return_rate" in pos and "weight" in pos
            assert "return_pct" not in pos and "weight_pct" not in pos
            assert Decimal(0) <= Decimal(pos["weight"]) <= Decimal(1)

        assert all(Decimal(point["cash_flow"]["difference"]) == 0 for point in port["equity_curve"])
        assert Decimal(port["equity_curve"][-1]["cash"]) == Decimal("161815.80")
        assert Decimal(port["equity_curve"][-1]["exposure"]["largest_ratio"]) == Decimal("0.190175")
        assert Decimal(port["analysis"]["fees"]["fee_turnover_bps"]) == Decimal("12.97")
        assert Decimal(port["analysis"]["orders"]["realized_pnl"]) == Decimal("1835.80")
        assert port["analysis"]["orders"]["count"] == 2
        assert Decimal(port["analysis"]["orders"]["avg_holding_days"]) == Decimal("2.50")
        assert Decimal(port["analysis"]["orders"]["avg_win_holding_days"]) == Decimal("2.00")
        assert Decimal(port["analysis"]["orders"]["avg_loss_holding_days"]) == Decimal("3.00")
        sell_nodes = [n for n in port["analysis"]["nodes"] if n["side"] == "sell" and n["realized"] is not None]
        assert sum(Decimal(n["realized"]["realized_pnl"]) for n in sell_nodes) == Decimal("1835.80")
        assert all(n["node_name"] for n in port["analysis"]["nodes"])
        buy_500_node = next(n for n in port["analysis"]["nodes"] if n["node_id"] == "buy_500" and n["side"] == "buy")
        assert buy_500_node["realized"] is not None
        assert Decimal(buy_500_node["realized"]["realized_pnl"]) == Decimal("1835.80")
        (closed_cycle,) = port["analysis"]["position_cycles"]["closed"]
        assert closed_cycle["open_node_id"] == "buy_500"
        assert closed_cycle["close_node_id"] == "sell_all"
        assert closed_cycle["open_run_id"] is not None and closed_cycle["close_run_id"] is not None
        (holding_cycle,) = port["analysis"]["position_cycles"]["holding"]
        assert holding_cycle["open_node_id"] == "buy_etf"
        assert holding_cycle["close_node_id"] is None and holding_cycle["close_run_id"] is None
        assert port["risk"]["downside_volatility"] is not None
        assert port["risk"]["rolling_short"] == []
        fees_by_asset = {r["asset"]: r for r in port["analysis"]["asset_fees"]}
        assert Decimal(fees_by_asset["etf"]["commission"]) == 20
        assert Decimal(fees_by_asset["stock"]["stamp_tax"]) == 52
        assert sum(Decimal(r["turnover"]) for r in port["analysis"]["sessions"]) == 142000
        assert port["analysis"]["execution"]["submitted_order_count"] == port["order_count"]
        assert sum(row["runs"] for row in det1["assumptions"]["entry_activity"]) == det1["ledger_totals"]["runs"]
        url = f"/api/workbench/backtests/{rep1_id}"
        full = http.get(f"{url}/attribution").json()
        assert Decimal(full["by_asset"]["stock"]["total_pnl"]) == Decimal("1835.80")
        assert Decimal(full["by_asset"]["etf"]["total_pnl"]) == Decimal("-2020.00")
        assert full["positive_security_count"] == 1
        assert full["negative_security_count"] == 1
        assert Decimal(full["ex_top_one_pnl"]) == Decimal("-2020.00")
        assert Decimal(full["ex_top_three_pnl"]) == Decimal("-2020.00")
        assert Decimal(full["ex_top_one_return"]) == Decimal("-0.010100")
        by_node_sell = [r for r in full["by_node"] if r["side"] == "sell"]
        assert sum(Decimal(r["stats"]["realized_pnl"]) for r in by_node_sell) == Decimal("1835.80")
        assert any(r["node_id"] == "buy_500" and r["workflow_name"] == "股票分批止盈止损图" for r in full["by_node"])
        for dimension in ("by_unit", "by_security"):
            assert sum(Decimal(r["total_pnl"]) for r in full[dimension]) == Decimal("-184.20")
            assert sum(Decimal(r["fees"]) for r in full[dimension]) == Decimal("184.20")
        interval = {"start_date": D4.isoformat(), "end_date": D4.isoformat()}
        last = http.get(f"{url}/attribution", params=interval).json()
        assert Decimal(last["total_pnl"]) == Decimal("-5039.90")
        assert {r["unit_id"]: Decimal(r["total_pnl"]) for r in last["by_unit"]} == {
            uid_stock: Decimal("-3039.90"),
            uid_etf: Decimal("-2000.00"),
        }
        single = http.get(f"{url}/attribution", params={**interval, "unit_id": uid_stock}).json()
        assert Decimal(single["total_pnl"]) == Decimal("-3039.90")
        assert len(single["by_security"]) == 1
        stock_filter = {**interval, "symbol": f"{STOCK_SH.market}.{STOCK_SH.code}"}
        stock_orders = http.get(f"{url}/orders", params=stock_filter).json()
        assert stock_orders["total"] == 1
        run_id = stock_orders["items"][0]["run_id"]
        runs = http.get(f"{url}/runs", params={"run_id": run_id}).json()
        assert runs["total"] == 1 and runs["items"][0]["run_id"] == run_id
        sale = http.get(f"{url}/fills", params=stock_filter).json()["items"][0]
        assert sale["matches"][0]["buy_date"] == D1.isoformat()
        assert sale["matches"][0]["held_days"] == 3
        assert sale["matches"][0]["buy_run_id"] != sale["run_id"]
        assert Decimal(sale["cost_removed"]) == sum(Decimal(r["cost"]) for r in sale["matches"])
        assert Decimal(sale["realized_pnl"]) == Decimal(sale["amount"]) - Decimal(sale["fee"]) - Decimal(
            sale["cost_removed"]
        )
        assert http.get(f"{url}/positions", params=stock_filter).json()["total"] == 0
        assert (
            http.get(
                f"{url}/attribution", params={"start_date": D4.isoformat(), "end_date": D1.isoformat()}
            ).status_code
            >= 400
        )

        m1 = u1["metrics"]
        assert Decimal(m1["total_return"]) == Decimal("0.018358")
        assert Decimal(m1["cagr"]) == Decimal("2.117310")
        assert Decimal(m1["benchmark_total_return"]) == Decimal("0.040000")
        assert Decimal(m1["excess_return"]) == Decimal("-0.021642")
        assert Decimal(m1["max_drawdown"]) == Decimal("0.050550")
        assert m1["max_drawdown_peak_date"] == D1.isoformat()
        assert m1["max_drawdown_trough_date"] == D2.isoformat()
        assert m1["max_drawdown_recovery_date"] == D3.isoformat()
        assert Decimal(m1["sharpe_ratio"]) == Decimal("1.4419")
        assert m1["sortino_ratio"] is not None
        assert Decimal(m1["calmar_ratio"]) == Decimal("41.8855")
        assert m1["active_trading_days"] == 4
        assert m1["positive_trading_days"] == 1
        assert Decimal(m1["daily_win_rate"]) == Decimal("0.250000")
        assert m1["closed_trade_count"] == 2
        assert m1["win_trade_count"] == 1
        assert m1["loss_trade_count"] == 1
        assert Decimal(m1["trade_win_rate"]) == Decimal("0.500000")
        assert Decimal(m1["profit_loss_ratio"]) == Decimal("2.7288")
        assert Decimal(m1["annualized_turnover"]) == Decimal("31.747889")
        assert Decimal(m1["commission_fees"]) == Decimal("102.00")
        assert Decimal(m1["stamp_tax_fees"]) == Decimal("52.00")
        assert Decimal(m1["transfer_fees"]) == Decimal("10.20")
        assert Decimal(m1["total_fees"]) == Decimal("164.20")

        m2 = u2["metrics"]
        assert Decimal(m2["total_return"]) == Decimal("-0.020200")
        assert Decimal(m2["max_drawdown"]) == Decimal("0.020200")
        assert m2["max_drawdown_peak_date"] == D2.isoformat()
        assert m2["max_drawdown_trough_date"] == D4.isoformat()
        assert m2["max_drawdown_recovery_date"] is None
        assert m2["active_trading_days"] == 2
        assert m2["positive_trading_days"] == 0
        assert Decimal(m2["daily_win_rate"]) == Decimal("0.000000")
        assert m2["trade_win_rate"] is None
        assert m2["profit_loss_ratio"] is None
        assert Decimal(m2["commission_fees"]) == Decimal("20.00")
        assert Decimal(m2["stamp_tax_fees"]) == Decimal("0.00")
        assert Decimal(m2["transfer_fees"]) == Decimal("0.00")
        assert Decimal(m2["total_fees"]) == Decimal("20.00")

        mp = port["metrics"]
        assert Decimal(port["initial_capital"]) == Decimal("200000.00")
        assert Decimal(port["ending_equity"]) == Decimal("199815.80")
        assert Decimal(mp["total_return"]) == Decimal("-0.000921")
        assert Decimal(mp["benchmark_total_return"]) == Decimal("0.040000")
        assert Decimal(mp["excess_return"]) == Decimal("-0.040921")
        assert Decimal(mp["total_fees"]) == Decimal("184.20")
        assert Decimal(mp["commission_fees"]) == Decimal("122.00")
        assert Decimal(mp["stamp_tax_fees"]) == Decimal("52.00")
        assert Decimal(mp["transfer_fees"]) == Decimal("10.20")

        chinext_resp = http.get(f"/api/workbench/backtests/{rep1_id}", params={"benchmark": "SZ399006"})
        assert chinext_resp.status_code == 200, chinext_resp.text
        chinext_det = chinext_resp.json()
        assert chinext_det["benchmark_security"]["market"] == "SZ"
        assert chinext_det["benchmark_security"]["code"] == "399006"
        assert [Decimal(pt["benchmark_nav"]) for pt in chinext_det["portfolio"]["equity_curve"]] == [
            Decimal("1.010000"),
            Decimal("0.990000"),
            Decimal("1.030000"),
            Decimal("0.980000"),
        ]
        assert Decimal(chinext_det["portfolio"]["metrics"]["benchmark_total_return"]) == Decimal("-0.020000")
        assert Decimal(chinext_det["portfolio"]["metrics"]["excess_return"]) == Decimal("0.019079")
        chinext_u1 = {u["scope_id"]: u for u in chinext_det["units"]}[uid_stock]
        assert Decimal(chinext_u1["metrics"]["excess_return"]) == Decimal("0.038358")

        etf_bench_det = http.get(f"/api/workbench/backtests/{rep1_id}", params={"benchmark": "510300"}).json()
        assert etf_bench_det["benchmark_security"]["code"] == "510300"
        assert Decimal(etf_bench_det["portfolio"]["metrics"]["benchmark_total_return"]) == Decimal("-0.050000")

        bad_bench = http.get(f"/api/workbench/backtests/{rep1_id}", params={"benchmark": "SH600519"})
        assert bad_bench.status_code == 422

        too_few = http.post("/api/workbench/backtests/compare", json={"report_ids": [rep1_id]})
        assert too_few.status_code == 422
        too_many = http.post(
            "/api/workbench/backtests/compare",
            json={"report_ids": ["r1", "r2", "r3", "r4", "r5", "r6"]},
        )
        assert too_many.status_code == 422

        cmp_resp = http.post(
            "/api/workbench/backtests/compare",
            json={"report_ids": [rep1_id, rep2_id, rep3_id], "benchmark": "SH000300"},
        )
        assert cmp_resp.status_code == 200, cmp_resp.text
        cmp_body = cmp_resp.json()
        assert [r["summary"]["report_id"] for r in cmp_body["reports"]] == [rep1_id, rep2_id, rep3_id]
        assert cmp_body["aligned_dates"] == [
            D1.isoformat(),
            D2.isoformat(),
            D3.isoformat(),
            D4.isoformat(),
        ]
        assert cmp_body["aligned_series"][0]["nav_by_report"][rep3_id] is None
        assert cmp_body["aligned_series"][1]["nav_by_report"][rep3_id] is not None
        (split,) = [
            row
            for row in cmp_body["common_period"]["fill_comparisons"]
            if row["unit_id"] == uid_etf and row["differences"]
        ]
        assert split["trading_date"] == D3.isoformat()
        assert split["split_only"] and split["differences"] == ["fill_count"]
        assert split["values"][rep2_id]["fill_count"] == 1
        assert split["values"][rep3_id]["fill_count"] == 2

        diffs_by_key = {row["key"]: row for row in cmp_body["config_diffs"]}
        assert diffs_by_key["workflows"]["has_diff"] is False
        assert diffs_by_key["unit_capital"]["has_diff"] is False
        assert diffs_by_key["fee_rules"]["has_diff"] is False
        assert diffs_by_key["date_range"]["has_diff"] is True
        assert diffs_by_key["matching_mode"]["has_diff"] is True
        assert diffs_by_key["slippage"]["has_diff"] is True
        assert diffs_by_key["volume_participation_cap"]["has_diff"] is True
        assert diffs_by_key["approximations"]["has_diff"] is True

        metrics_by_key = {row["key"]: row for row in cmp_body["metric_rows"]}
        metric_keys = [row["key"] for row in cmp_body["metric_rows"]]
        assert metric_keys[metric_keys.index("sharpe_ratio") + 1] == "sortino_ratio"
        assert Decimal(metrics_by_key["total_return"]["values"][rep1_id]) == Decimal("-0.000921")
        assert Decimal(metrics_by_key["total_fees"]["values"][rep1_id]) == Decimal("184.20")

        compare_url = "/api/workbench/backtests/compare"
        stock = {"report_id": rep1_id, "scope_id": uid_stock}
        etf = {"report_id": rep1_id, "scope_id": uid_etf}
        for invalid in ([stock, stock], [stock, {"report_id": rep1_id, "scope_id": "absent"}]):
            assert http.post(compare_url, json={"targets": invalid}).status_code == 422
        same_report = http.post(compare_url, json={"targets": [stock, etf, {"report_id": rep1_id}]})
        assert same_report.status_code == 200, same_report.text
        compared = same_report.json()
        keys = [entry["comparison_id"] for entry in compared["reports"]]
        assert len(set(keys)) == 3 and keys[2] == rep1_id
        assert list(compared["report_quality"]) == [rep1_id]
        all_runs = http.get(f"{url}/runs").json()
        assert len(all_runs["items"]) == all_runs["total"]
        assert compared["report_quality"][rep1_id]["planning_skip_runs"] == sum(
            run["skip_count"] > 0 for run in all_runs["items"]
        )
        for entry, scope in zip(compared["reports"], [u1, u2, port], strict=True):
            assert entry["summary"]["report_id"] == rep1_id
            assert entry["scope_id"] == scope["scope_id"] and entry["scope_name"] == scope["name"]
            assert entry["metrics"] == scope["metrics"]
            key = entry["comparison_id"]
            for series in (compared, compared["common_period"]):
                assert series["execution_by_target"][key] == scope["analysis"]["execution"]
                for point, expected in zip(series["aligned_series"], scope["equity_curve"], strict=True):
                    assert point["nav_by_report"][key] == expected["nav"]
                    assert point["drawdown_by_report"][key] == expected["drawdown"]
                rows = {row["key"]: row["values"][key] for row in series["metric_rows"]}
                assert rows["total_fees"] == scope["metrics"]["total_fees"]
                assert rows["initial_capital"] == scope["initial_capital"]
        config = {row["key"]: row["values"] for row in compared["config_diffs"]}
        assert u2["name"] not in config["unit_capital"][keys[0]]
        assert u1["name"] not in config["unit_capital"][keys[1]]
        comparisons = compared["common_period"]["fill_comparisons"]
        assert comparisons and all(d["unit_id"] is None for d in comparisons)
        for item in comparisons:
            values = item["values"]
            assert (values[keys[0]] is None) != (values[keys[1]] is None)
            assert values[keys[2]] == (values[keys[0]] or values[keys[1]])

        mixed = http.post(compare_url, json={"targets": [stock, {"report_id": rep3_id, "scope_id": uid_stock}, etf]})
        assert mixed.status_code == 200, mixed.text
        common = mixed.json()["common_period"]
        opening = next(row["values"] for row in common["metric_rows"] if row["key"] == "initial_capital")
        assert opening[keys[0]] == u1["equity_curve"][0]["total_equity"]
        assert opening[keys[1]] == u2["equity_curve"][0]["total_equity"]
        assert len(opening) == 3 and common["aligned_series"][0]["trading_date"] == D2.isoformat()
        for key, scope in zip(keys[:2], (u1, u2), strict=True):
            (excluded,) = common["outside_periods"][key]
            assert excluded["trading_dates"] == [D1.isoformat()]
            assert excluded["fill_count"] == scope["equity_curve"][0]["fill_count"]
            common_orders = common["execution_by_target"][key]["submitted_order_count"]
            assert excluded["order_count"] + common_orders == scope["order_count"]

        one_day_id = http.post(
            "/api/workbench/backtests",
            json={
                "name": "单日零成交边界报告",
                "workflows": [{"workflow_id": wf_etf_id}],
                "start_date": D1.isoformat(),
                "end_date": D1.isoformat(),
            },
        ).json()["report_id"]
        det_one = _wait_report_terminal(http, one_day_id)
        m_one = det_one["portfolio"]["metrics"]
        assert m_one["cagr"] is None
        assert m_one["sharpe_ratio"] is None
        assert m_one["sortino_ratio"] is None
        assert m_one["calmar_ratio"] is None
        assert m_one["daily_win_rate"] is None
        assert m_one["trade_win_rate"] is None
        assert m_one["profit_loss_ratio"] is None
        assert Decimal(m_one["annualized_turnover"]) == Decimal(0)
        assert http.get(f"/api/workbench/backtests/{one_day_id}/cancels").json()["total"] == 0


def test_data_issues_keep_causes_and_downstream_failures_before_detail_eviction(tmp_path: Path) -> None:
    def rule(field: str) -> dict[str, Any]:
        return {
            "port_id": field,
            "name": field,
            "condition": {
                "kind": "group",
                "combine": "all",
                "items": [
                    {
                        "kind": "compare",
                        "left": {"kind": "field", "namespace": "market", "field": field},
                        "comparison": {"operator": "ge", "threshold": {"kind": "constant", "value": 1}},
                    }
                ],
            },
        }

    with BacktestHarness(tmp_path / "issues").open() as (http, _):
        wf = http.post("/api/workbench/workflows", json={"name": "诊断追溯"}).json()
        pool = http.post("/api/workbench/watchlists", json={"name": "观察池", "lifetime": "permanent"}).json()
        other = http.post("/api/workbench/watchlists", json={"name": "备用池", "lifetime": "permanent"}).json()
        graph = {
            "nodes": [
                _node(
                    "t",
                    {
                        "kind": "trigger",
                        "name": "早盘",
                        "schedule": {"mode": "daily", "times": ["09:35:00", "09:36:00"]},
                    },
                ),
                _node("s", {"kind": "securities", "securities": [vars(STOCK_SH), vars(STOCK_SZ)]}),
                _node(
                    "filter",
                    {"kind": "route", "match_mode": "independent", "rules": [rule("iopv"), rule("premium_rate")]},
                    name="折溢价筛选",
                ),
                _node(
                    "write",
                    {"kind": "watchlist_write", "watchlist_id": pool["watchlist_id"], "operation": "replace"},
                    name="覆盖观察池",
                ),
                _node(
                    "compute",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "name": "价格",
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                                "unit": "yuan",
                            }
                        ],
                    },
                ),
                _node(
                    "blocked",
                    {"kind": "watchlist_write", "watchlist_id": other["watchlist_id"], "operation": "replace"},
                    name="覆盖备用池",
                ),
            ],
            "edges": [
                _edge("start", "t", "start", "s", "start", "start"),
                _edge("filter-in", "s", "out", "filter", "in"),
                _edge("write-in", "filter", "iopv", "write", "in"),
                _edge("compute-in", "filter", "premium_rate", "compute", "in"),
                _edge("blocked-in", "compute", "out", "blocked", "in"),
            ],
        }
        revision = http.post(
            f"/api/workbench/workflows/{wf['workflow_id']}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert revision.status_code == 200, revision.text
        for retain in (False, True):
            report = http.post(
                "/api/workbench/backtests",
                json={
                    "name": f"诊断保留 {retain}",
                    "workflows": [{"workflow_id": wf["workflow_id"]}],
                    "start_date": D1.isoformat(),
                    "end_date": D5.isoformat(),
                    "retain_all_node_traces": retain,
                },
            )
            assert report.status_code == 200, report.text
            report_id = report.json()["report_id"]
            detail = _wait_report_terminal(http, report_id)
            assert detail["summary"]["status"] == "completed", detail["summary"]
            issues = detail["assumptions"]["data_issues"]
            assert issues["root_count"] == 40
            assert issues["propagation_count"] == 40
            assert issues["blocked_node_count"] == 10
            assert issues["replace_failure_count"] == 10
            assert issues["affected_day_count"] == 5
            assert issues["affected_security_count"] == 2
            groups = {group["field"]: group for group in issues["groups"]}
            assert set(groups) == {"iopv", "premium_rate"}
            blocked = groups["premium_rate"]
            assert blocked["propagation_count"] == 20
            assert blocked["blocked_node_count"] == 10
            assert blocked["replace_failure_count"] == 0
            assert [impact["status"] for impact in blocked["samples"][0]["impacts"]] == ["not_computable", "blocked"]
            group = groups["iopv"]
            assert group["root_count"] == group["propagation_count"] == 20
            assert group["affected_day_count"] == 5
            assert group["affected_security_count"] == 2
            assert group["replace_failure_count"] == 10
            assert group["blocked_node_count"] == 0
            assert group["source_node_name"] == "折溢价筛选"
            assert len(group["samples"]) == 10
            sample = group["samples"][0]
            assert sample["trading_date"] == D1.isoformat()
            assert sample["security"]["code"] == STOCK_SH.code
            (impact,) = sample["impacts"]
            assert impact["node_name"] == "覆盖观察池"
            assert "2 只归属未知股票" in impact["reason"]
            assert "覆盖失败并保留原股票池" in impact["reason"]
            run = http.get(f"/api/workbench/backtests/{report_id}/runs/{sample['run_id']}").json()
            assert run["trace_detail_state"] == ("available" if retain else "summary_only")


def test_backtest_diagnostics_aggregation(tmp_path: Path) -> None:
    from typing import cast

    from tradedag.backtest.clock import compile_workflow_schedules
    from tradedag.backtest.models import (
        BacktestDiagnosticCount,
        BacktestMatchingConfig,
        BacktestUnitConfig,
        HistoricalApproximations,
        ReplayRoundSummary,
    )
    from tradedag.backtest.runner import (
        BacktestRunner,
        LockedWorkflowSpec,
        PreparedBacktestConfig,
        RecordedRoundTrace,
    )
    from tradedag.kernel.calendar import XshgCalendar
    from tradedag.market import MarketHistoryCacheStore
    from tradedag.market.historical_cache import HistoricalMarketCache
    from tradedag.market.service import MarketService
    from tradedag.trading.models import DEFAULT_SIMULATION_FEE
    from tradedag.workflow.graph import analyze, entry_scopes
    from tradedag.workflow.models import (
        DailySchedule,
        Edge,
        Graph,
        Member,
        Node,
        NodeResult,
        PortResult,
        Run,
        SecuritiesNode,
        TracePlanningSkip,
        TriggerNode,
    )
    from tradedag.workflow.nodes import PortDelivery

    graph = Graph(
        nodes=(
            Node("trig", 0.0, 0.0, True, TriggerNode("trigger", "日内", DailySchedule("daily", ("09:35:00",)))),
            Node("sec", 120.0, 0.0, True, SecuritiesNode("securities", (STOCK_SH,))),
        ),
        edges=(Edge("e1", "trig", "start", "sec", "start", "start"),),
    )
    steps = analyze(graph)
    scopes = entry_scopes(graph, steps)
    prepared = PreparedBacktestConfig(
        workflows=(LockedWorkflowSpec("wf-diag", "rev-1", graph, workflow_name="诊断测试图"),),
        workflow_steps={"wf-diag": steps},
        entry_steps={("wf-diag", "trig"): scopes["trig"]},
        formula_snapshots={},
        units=(
            BacktestUnitConfig(
                unit_id="u1",
                name="诊断单元",
                source_environment="simulated",
                max_holdings=5,
                max_single_position_pct=None,
                initial_capital=Decimal("100000.00"),
                fee_rule=DEFAULT_SIMULATION_FEE,
            ),
        ),
        watchlists=(),
        trading_days=(D1,),
        schedule_plan=compile_workflow_schedules([("wf-diag", graph)]),
        matching=BacktestMatchingConfig(),
        approximations=HistoricalApproximations(),
    )
    real_clock = _BenchClock(datetime(2026, 11, 20, 15, 30, tzinfo=BEIJING))
    market_cap = _BacktestMarketDouble(real_clock)
    cache_dir = tmp_path / f"diag-{uuid4().hex}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = HistoricalMarketCache(
        MarketService(real_clock, market_cap, source="mem_market"),
        MarketHistoryCacheStore(cache_dir),
        real_clock,
    )
    runner = BacktestRunner(
        prepared,
        market_cache=cache,
        sources_backend=cast(Any, _BacktestSourcesDouble()),
        formulas=cast(Any, object()),
        calendar=XshgCalendar(),
    )
    at_0935 = datetime.combine(D1, time(9, 35), BEIJING)
    skip_reasons = [f"跳过原因-{idx:02d}" for idx in range(25)]
    trace_skips = tuple(
        TracePlanningSkip(
            intent_id=f"i-{idx}",
            node_id="buy",
            node_name="买入节点",
            action="buy",
            reason=reason,
        )
        for idx, reason in enumerate(skip_reasons)
    ) + (
        TracePlanningSkip(intent_id="i-dup-1", node_id="sell", node_name="卖出节点", action="sell", reason="资金不足"),
        TracePlanningSkip(intent_id="i-dup-2", node_id="sell", node_name="卖出节点", action="sell", reason="资金不足"),
    )
    node_incomp = NodeResult(
        result_id="r-1",
        run_id="run-diag",
        node_id="comp_1",
        status="not_computable",
        total=0,
        deadline=at_0935,
        inputs=(),
        snapshot_ids=(),
        problem=Problem("missing_input", "成交额缺失", node_id="comp_1"),
        ports=(PortResult("r-1", "run-diag", "comp_1", "out", "not_computable", 0, 1),),
        skipped_total=1,
    )
    node_partial = NodeResult(
        result_id="r-2",
        run_id="run-diag",
        node_id="route_1",
        status="partial",
        total=1,
        deadline=at_0935,
        inputs=(),
        snapshot_ids=(),
        problem=None,
        ports=(
            PortResult("r-2", "run-diag", "route_1", "p1", "partial", 1, 1),
            PortResult("r-2", "run-diag", "route_1", "p2", "partial", 0, 1),
        ),
        skipped_total=1,
    )
    skipped_member = Member(
        subject=STOCK_SZ,
        source_ids=(),
        evaluations=(),
        score=None,
        rank=None,
        sort_node_id=None,
        shares=None,
        problem=Problem("missing_input", "停牌无分时数据", subject=STOCK_SZ),
    )
    runner._record_round(
        RecordedRoundTrace(
            summary=ReplayRoundSummary(
                run_id="run-diag",
                sequence=1,
                workflow_id="wf-diag",
                revision_id="rev-1",
                trading_date=D1,
                virtual_time=at_0935,
                entry_id="trig",
                entry_name="日内",
                trigger_kind="daily",
                status="partial",
                plan_count=0,
                submitted_order_count=0,
                skip_count=len(trace_skips),
                cancel_request_count=0,
                watchlist_change_count=0,
                has_trade_action=False,
            ),
            run=Run(
                run_id="run-diag",
                workflow_id="wf-diag",
                revision_id="rev-1",
                entry_id="trig",
                node_ids=("comp_1", "route_1"),
                run_seconds=60,
                result_seconds=60,
                plan_seconds=60,
                trigger_id="daily:0935",
                started_at=at_0935,
                deadline=at_0935,
                ended_at=at_0935,
                status="partial",
            ),
            workflow_id="wf-diag",
            revision_id="rev-1",
            graph=graph,
            formula_snapshots=(),
            node_results=(node_incomp, node_partial),
            port_deliveries={
                ("route_1", "p1"): PortDelivery("p1", delivered=(), skipped=(skipped_member,)),
                ("route_1", "p2"): PortDelivery("p2", delivered=(), skipped=(skipped_member,)),
            },
            plans=(),
            skips=(),
            trace_skips=trace_skips,
            order_ids=(),
            cancels=(),
            watchlist_diffs=(),
        )
    )
    artifact = runner._build_artifact()
    assumptions = artifact.assumptions
    assert assumptions.planning_skip_count == 27
    assert len(assumptions.planning_skip_reasons) == 20
    assert assumptions.planning_skip_reasons[0] == BacktestDiagnosticCount(reason="资金不足", count=2)
    assert assumptions.planning_skip_reasons[1] == BacktestDiagnosticCount(reason="跳过原因-00", count=1)
    assert assumptions.incomputable_node_count == 2
    assert assumptions.data_issue_reasons == (
        BacktestDiagnosticCount(reason="停牌无分时数据", count=1),
        BacktestDiagnosticCount(reason="成交额缺失", count=1),
    )

    from tradedag.backtest._sql import BacktestStore
    from tradedag.backtest.models import LockedBacktestConfig, LockedBacktestWorkflowMeta
    from tradedag.platform.db import canonical_json

    store = BacktestStore(tmp_path / f"diag-store-{uuid4().hex}", synchronous="OFF")
    try:
        assert store.path is not None
        locked_cfg = LockedBacktestConfig(
            workflows=(LockedBacktestWorkflowMeta("wf-diag", "诊断测试图", "rev-1", "revision"),),
            formula_snapshots=(),
            units=prepared.units,
            manual_schedules={},
            matching=prepared.matching,
            approximations=prepared.approximations,
            benchmark_security=BENCH_HS300,
            retain_all_node_traces=False,
        )
        store.create_task(
            report_id="rep-new",
            name="含诊断计数报告",
            notes="",
            origin="formal",
            status="completed",
            created_at=at_0935,
            start_date=D1,
            end_date=D1,
            total_days=1,
            initial_capital=Decimal("100000.00"),
            locked_config=locked_cfg,
            locked_workflows=(),
        )
        with closing(sqlite3.connect(store.path)) as conn:
            conn.execute(
                "UPDATE backtest_reports SET assumptions_json = ? WHERE report_id = ?",
                (canonical_json(assumptions), "rep-new"),
            )
            conn.commit()
        new_summary = store.get_summary("rep-new")
        assert new_summary is not None
        assert new_summary.planning_skip_count == 27
        assert new_summary.incomputable_node_count == 2
        listed = {item.report_id: item for item in store.list_summaries(refreshed_at=at_0935).items}
        assert listed["rep-new"].planning_skip_count == 27
        assert listed["rep-new"].incomputable_node_count == 2
    finally:
        store.close()


def test_list_backtests_multi_status_filter_and_pagination(tmp_path: Path) -> None:
    from fastapi import FastAPI

    from tradedag.backtest.models import (
        BacktestMatchingConfig,
        BacktestTaskStatus,
        HistoricalApproximations,
        LockedBacktestConfig,
        LockedBacktestWorkflowMeta,
    )

    harness = BacktestHarness(tmp_path / "wb_multi_status")
    locked_cfg = LockedBacktestConfig(
        workflows=(LockedBacktestWorkflowMeta("wf-status", "状态筛选图", "rev-1", "revision"),),
        formula_snapshots=(),
        units=(),
        manual_schedules={},
        matching=BacktestMatchingConfig(),
        approximations=HistoricalApproximations(),
        benchmark_security=BENCH_HS300,
        retain_all_node_traces=False,
    )
    entries: tuple[tuple[str, BacktestTaskStatus, int], ...] = (
        ("bt-c1", "completed", 1),
        ("bt-r1", "running", 2),
        ("bt-q1", "queued", 3),
        ("bt-f1", "failed", 4),
        ("bt-c2", "completed", 5),
        ("bt-i1", "interrupted", 6),
        ("bt-r2", "running", 7),
        ("bt-x1", "cancelled", 8),
    )

    with harness.open() as (http, _):
        assert isinstance(http.app, FastAPI)
        service = http.app.state.backtests
        store = service._store
        base_time = datetime(2026, 4, 10, 9, 0, tzinfo=BEIJING)
        for report_id, task_status, minute in entries:
            store.create_task(
                report_id=report_id,
                name=f"报告-{report_id}",
                notes="",
                origin="formal",
                status=task_status,
                created_at=base_time + timedelta(minutes=minute),
                start_date=D1,
                end_date=D1,
                total_days=1,
                initial_capital=Decimal("100000.00"),
                locked_config=locked_cfg,
                locked_workflows=(),
            )

        all_resp = http.get("/api/workbench/backtests")
        assert all_resp.status_code == 200, all_resp.text
        all_body = all_resp.json()
        assert all_body["total"] == 8
        assert [item["report_id"] for item in all_body["items"]] == [
            "bt-x1",
            "bt-r2",
            "bt-i1",
            "bt-c2",
            "bt-f1",
            "bt-q1",
            "bt-r1",
            "bt-c1",
        ]

        empty_service_page = service.list_reports(statuses=())
        assert empty_service_page.total == 8
        assert store.list_summaries(statuses=(), refreshed_at=base_time).total == 8

        single_resp = http.get("/api/workbench/backtests", params={"status": "completed"})
        assert single_resp.status_code == 200, single_resp.text
        assert single_resp.json()["total"] == 2
        assert [item["report_id"] for item in single_resp.json()["items"]] == ["bt-c2", "bt-c1"]

        active_resp = http.get("/api/workbench/backtests", params=[("status", "running"), ("status", "queued")])
        assert active_resp.status_code == 200, active_resp.text
        assert active_resp.json()["total"] == 3
        assert [item["report_id"] for item in active_resp.json()["items"]] == ["bt-r2", "bt-q1", "bt-r1"]

        err_resp = http.get("/api/workbench/backtests", params=[("status", "failed"), ("status", "interrupted")])
        assert err_resp.status_code == 200, err_resp.text
        assert err_resp.json()["total"] == 2
        assert [item["report_id"] for item in err_resp.json()["items"]] == ["bt-i1", "bt-f1"]

        dup_resp = http.get(
            "/api/workbench/backtests",
            params=[("status", "running"), ("status", "running"), ("status", "queued")],
        )
        assert dup_resp.status_code == 200, dup_resp.text
        assert dup_resp.json()["total"] == 3
        assert [item["report_id"] for item in dup_resp.json()["items"]] == ["bt-r2", "bt-q1", "bt-r1"]

        direct_store_page = store.list_summaries(statuses=("failed", "interrupted", "failed"), refreshed_at=base_time)
        assert direct_store_page.total == 2
        assert [item.report_id for item in direct_store_page.items] == ["bt-i1", "bt-f1"]

        page_params = [("status", "completed"), ("status", "running"), ("status", "queued")]
        p1 = http.get("/api/workbench/backtests", params=[*page_params, ("offset", "0"), ("limit", "2")]).json()
        p2 = http.get("/api/workbench/backtests", params=[*page_params, ("offset", "2"), ("limit", "2")]).json()
        p3 = http.get("/api/workbench/backtests", params=[*page_params, ("offset", "4"), ("limit", "2")]).json()
        assert p1["total"] == 5
        assert p2["total"] == 5
        assert p3["total"] == 5
        assert [item["report_id"] for item in p1["items"]] == ["bt-r2", "bt-c2"]
        assert [item["report_id"] for item in p2["items"]] == ["bt-q1", "bt-r1"]
        assert [item["report_id"] for item in p3["items"]] == ["bt-c1"]


def test_backtest_store_persists_and_reloads_minute_precision_trade_days(tmp_path: Path) -> None:
    from tradedag.backtest._sql import BacktestStore, StoredBenchmark
    from tradedag.backtest.models import (
        BacktestAssumptionsSummary,
        BacktestMatchingConfig,
        HistoricalApproximations,
        LockedBacktestConfig,
        LockedBacktestWorkflowMeta,
    )

    store_dir = tmp_path / f"min-prec-store-{uuid4().hex}"
    at_0935 = datetime.combine(D1, time(9, 35), BEIJING)
    locked_cfg = LockedBacktestConfig(
        workflows=(LockedBacktestWorkflowMeta("wf-min-prec", "分钟精度分笔图", "rev-1", "revision"),),
        formula_snapshots=(),
        units=(),
        manual_schedules={},
        matching=BacktestMatchingConfig(matching_mode="fine"),
        approximations=HistoricalApproximations(),
        benchmark_security=BENCH_HS300,
        retain_all_node_traces=False,
    )
    assumptions = BacktestAssumptionsSummary(
        approximations=HistoricalApproximations(),
        minute_precision_trade_days=(D1, D2),
        source_coverage=(),
    )

    store = BacktestStore(store_dir, synchronous="OFF")
    try:
        assert store.path is not None
        store.create_task(
            report_id="rep-min-prec",
            name="分钟级分笔插值持久化报告",
            notes="",
            origin="formal",
            status="running",
            created_at=at_0935,
            start_date=D1,
            end_date=D2,
            total_days=2,
            initial_capital=Decimal("100000.00"),
            locked_config=locked_cfg,
            locked_workflows=(),
        )
        completed = store.complete_report(
            "rep-min-prec",
            started_at=at_0935,
            ended_at=at_0935,
            assumptions=assumptions,
            benchmark=StoredBenchmark(valuation_at=at_0935, nav_by_day={}, available=False, carried_days=()),
            ending_equity=Decimal("100000.00"),
            ending_nav=Decimal("1.000000"),
            total_return=Decimal(0),
            cagr=None,
            max_drawdown=Decimal(0),
            sharpe_ratio=None,
            excess_return=None,
            daily_snapshots_by_scope={},
            daily_positions=(),
            orders=(),
            booked_fills_by_order={},
            fills=(),
            cancels=(),
            dividends=(),
            terminal_holdings_by_unit={},
            unsettled_holdings_by_unit={},
        )
        assert completed is not None
        assert completed.status == "completed"
        with closing(sqlite3.connect(store.path)) as conn:
            (user_ver,) = conn.execute("PRAGMA user_version").fetchone()
            assert user_ver == 6
    finally:
        store.close()

    reopened = BacktestStore(store_dir, synchronous="OFF")
    try:
        assert reopened.path is not None
        with closing(sqlite3.connect(reopened.path)) as conn:
            (reopened_ver,) = conn.execute("PRAGMA user_version").fetchone()
            assert reopened_ver == 6
        core = reopened.load_report_core("rep-min-prec")
        assert core is not None
        assert core.assumptions is not None
        assert core.assumptions.minute_precision_trade_days == (D1, D2)
    finally:
        reopened.close()


def test_backtest_store_queries_orders_by_flexible_symbol_and_termination(tmp_path: Path) -> None:
    from typing import Literal

    from tradedag.backtest._sql import BacktestStore, StoredBenchmark
    from tradedag.backtest.models import (
        BacktestAssumptionsSummary,
        BacktestMatchingConfig,
        BacktestOrderRecord,
        HistoricalApproximations,
        LockedBacktestConfig,
        LockedBacktestWorkflowMeta,
    )
    from tradedag.trading.models import Order

    store_dir = tmp_path / f"ledger-filter-{uuid4().hex}"
    at_0935 = datetime.combine(D1, time(9, 35), BEIJING)
    locked_cfg = LockedBacktestConfig(
        workflows=(LockedBacktestWorkflowMeta("wf-lf", "筛选测试图", "rev-1", "revision"),),
        formula_snapshots=(),
        units=(),
        manual_schedules={},
        matching=BacktestMatchingConfig(),
        approximations=HistoricalApproximations(),
        benchmark_security=BENCH_HS300,
        retain_all_node_traces=False,
    )

    def _order_rec(
        order_id: str,
        sec: Security,
        side: Literal["buy", "sell"],
        termination: Literal["filled", "rejected"],
    ) -> BacktestOrderRecord:
        return BacktestOrderRecord(
            order_id=order_id,
            plan_id=f"plan-{order_id}",
            batch_id=f"batch-{order_id}",
            run_id="run-1",
            workflow_id="wf-lf",
            workflow_name="筛选测试图",
            node_id="n-trade",
            trading_date=D1,
            unit_id="u-1",
            unit_name="单元一",
            security=sec,
            side=side,
            limit_price=Decimal("10.00"),
            shares=100,
            estimated_fee=Decimal("5.00"),
            submitted_at=at_0935,
            impediments=None,
            order=Order(
                order_id=order_id,
                plan_id=f"plan-{order_id}",
                external_order_id=None,
                send_state="terminal_received",
                acceptance="rejected" if termination == "rejected" else "accepted",
                termination=termination,
                cancel_state="none",
                filled_shares=0 if termination == "rejected" else 100,
                filled_amount=Decimal("0.00") if termination == "rejected" else Decimal("1000.00"),
                calculated_fee=Decimal("0.00") if termination == "rejected" else Decimal("5.00"),
                reconciliation="reconciled",
                waiting_reason="缺分笔数据" if termination == "rejected" else None,
            ),
        )

    rec_maotai = _order_rec("o-1", Security("SH", "600519", "贵州茅台"), "buy", "filled")
    rec_pingan = _order_rec("o-2", Security("SZ", "000001", "平安银行"), "sell", "rejected")

    store = BacktestStore(store_dir, synchronous="OFF")
    try:
        store.create_task(
            report_id="rep-lf",
            name="账本筛选报告",
            notes="",
            origin="formal",
            status="running",
            created_at=at_0935,
            start_date=D1,
            end_date=D1,
            total_days=1,
            initial_capital=Decimal("100000.00"),
            locked_config=locked_cfg,
            locked_workflows=(),
        )
        store.complete_report(
            "rep-lf",
            started_at=at_0935,
            ended_at=at_0935,
            assumptions=BacktestAssumptionsSummary(approximations=HistoricalApproximations(), source_coverage=()),
            benchmark=StoredBenchmark(valuation_at=at_0935, nav_by_day={}, available=False, carried_days=()),
            ending_equity=Decimal("100000.00"),
            ending_nav=Decimal("1.000000"),
            total_return=Decimal(0),
            cagr=None,
            max_drawdown=Decimal(0),
            sharpe_ratio=None,
            excess_return=None,
            daily_snapshots_by_scope={},
            daily_positions=(),
            orders=(rec_maotai, rec_pingan),
            booked_fills_by_order={},
            fills=(),
            cancels=(),
            dividends=(),
            terminal_holdings_by_unit={},
            unsettled_holdings_by_unit={},
        )

        exact = store.query_orders("rep-lf", symbol="SH.600519", refreshed_at=at_0935)
        assert [o.order_id for o in exact.items] == ["o-1"]

        by_code = store.query_orders("rep-lf", symbol="600519", refreshed_at=at_0935)
        assert [o.order_id for o in by_code.items] == ["o-1"]

        by_compact = store.query_orders("rep-lf", symbol="sz000001", refreshed_at=at_0935)
        assert [o.order_id for o in by_compact.items] == ["o-2"]

        by_name = store.query_orders("rep-lf", symbol="茅台", refreshed_at=at_0935)
        assert [o.order_id for o in by_name.items] == ["o-1"]

        by_term = store.query_orders("rep-lf", termination="rejected", refreshed_at=at_0935)
        assert [o.order_id for o in by_term.items] == ["o-2"]
    finally:
        store.close()
