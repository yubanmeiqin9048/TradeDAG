from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    Bar,
    CapitalChanges,
    ConfigField,
    ConfigValue,
    HistoricalDailyBars,
    HistoricalIntraday,
    History,
    InputSpec,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Quote,
    Security,
    SecurityFacts,
    Stamp,
    is_etf_security,
    is_ordinary_stock,
    market_for,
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
from tradedag_sdk.terminal import OrderRequest, SendEvidence, SendGate

from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.platform.events import ChangeFeed
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench

from .terminal_fake import Control, OfflinePlugin, offline_descriptor

BASE = "http://127.0.0.1:9001"


class Clock:
    def __init__(self, current: datetime | None = None) -> None:
        self.at = current if current is not None else datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


class Window(Control):
    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        self.contract = f"{len(self.commands) + 1:04d}"
        return super().send(request, gate)


class OfflineMarketCapability(MarketCapability):
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.calls: list[tuple[str, object]] = []
        self.iopv: dict[Security, Decimal | None] = {}
        self.t_plus_zero: dict[Security, bool | None] = {}

    def _stamp(self) -> Stamp:
        now = self.clock.now()
        return Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "offline_market")

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, stop
        want_book = "book" in fields
        out: dict[Security, Quote | Problem] = {}
        for security in securities:
            self.calls.append(("quotes", (security, fields)))
            last = Decimal(9 + int(security.code[-1]))
            evidence = self._stamp()
            book = self._stamp() if want_book else None
            out[security] = Quote(
                security=security,
                stamp=evidence,
                last=last,
                open=Decimal(10),
                previous_close=Decimal(10),
                change_rate=last / Decimal(10) - 1,
                bids=(),
                asks=(),
                book_stamp=book,
                high=last,
                volume_shares=Decimal(100000),
                amount=last * Decimal(100000),
                low=last,
                problems=(),
                iopv=self.iopv.get(security),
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
        del deadline, stop
        financial = bool(set(fields) & {"circulating_shares", "total_shares"})
        want_st = "st" in fields
        want_suspended = "suspended" in fields
        want_limits = bool(set(fields) & {"upper_limit", "lower_limit"})
        out: dict[Security, SecurityFacts | Problem] = {}
        for security in securities:
            self.calls.append(("facts", (security, fields)))
            evidence = self._stamp()
            etf = is_etf_security(security)
            stock = is_ordinary_stock(security)
            t_plus_zero = self.t_plus_zero.get(security, False if stock else None)
            out[security] = SecurityFacts(
                security=replace(security, name="场内ETF" if etf else "普通股"),
                stamp=evidence,
                ordinary_a_share=stock,
                st=False if want_st else None,
                suspended=False if want_suspended else None,
                circulating_shares=Decimal(1000000) if financial and stock else None,
                total_shares=Decimal(2000000) if financial and stock else None,
                finance_stamp=self._stamp() if financial and stock else None,
                exchange_traded_etf=etf,
                t_plus_zero=t_plus_zero,
                upper_limit=Decimal(11) if want_limits else None,
                lower_limit=Decimal(9) if want_limits else None,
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
        del deadline, stop
        out: dict[Security, History | Problem] = {}
        for security in securities:
            self.calls.append(("histories", (security, spec)))
            last = Decimal(9 + int(security.code[-1]))
            bars = tuple(
                Bar(
                    start=(as_of - timedelta(days=offset)).replace(hour=9, minute=30),
                    end=(as_of - timedelta(days=offset)).replace(hour=15, minute=0),
                    complete=True,
                    open=last,
                    high=last,
                    low=last,
                    close=last,
                    volume_shares=Decimal(10000),
                    amount=last * Decimal(10000),
                )
                for offset in range(spec.window, 0, -1)
            )
            out[security] = History(security=security, spec=spec, stamp=self._stamp(), bars=bars)
        return out

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        del deadline, stop
        return {
            security: HistoricalIntraday(security, trading_date, self._stamp(), "ohlc", None, None, ())
            for security in securities
        }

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
        return {
            security: HistoricalDailyBars(security, start_date, end_date, self._stamp(), ()) for security in securities
        }

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        del deadline, stop
        return {security: CapitalChanges(security, self._stamp(), ()) for security in securities}


class Scene:
    def _create_market_capability(self) -> OfflineMarketCapability:
        return OfflineMarketCapability(self.clock)

    def __init__(self, path: Path) -> None:
        self.path = path
        self.scheduler_wake = Event()
        self.clock = Clock()
        self.window = Window(self.clock)
        window = self.window

        class ScenePlugin(OfflinePlugin):
            def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
                super().__init__(config, context, control=window)

        self.plugin: type[OfflinePlugin] = ScenePlugin
        self.market_capability = self._create_market_capability()
        market_capability = self.market_capability

        class SceneMarketPlugin(Plugin):
            @classmethod
            def config_fields(cls) -> tuple[ConfigField, ...]:
                return ()

            @classmethod
            def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
                return dict(config)

            def start(self) -> None:
                return None

            def capability(self, capability_id: str) -> object | None:
                return market_capability if capability_id == MARKET_CAPABILITY_ID else None

            def close(self) -> None:
                return None

        self.market_plugin: PluginDescriptor = PluginDescriptor(
            manifest=PluginManifest(
                plugin_id="offline_market",
                name="离线行情替身",
                version="1.0.0",
                framework_version=FRAMEWORK_VERSION,
                requires_python=">=3.14",
                capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
            ),
            plugin_class=SceneMarketPlugin,
        )
        scene_ref = self
        catalog = (
            SourceStrategy("auction_long", "竞价长龙"),
            SourceStrategy("morning_star", "早盘之星"),
            SourceStrategy("auction_alpha", "竞价阿尔法"),
            SourceStrategy("gold_230", "金股230"),
            SourceStrategy("half_past_ten", "十点半"),
        )

        class _SceneSourcesCap(SourcesCapability):
            def strategies(self) -> tuple[SourceStrategy, ...]:
                return catalog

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
                del as_of, mode, stop
                return scene_ref.source(strategy_id, trading_date, deadline, observed)

        class SceneSourcesPlugin(Plugin):
            def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
                super().__init__(config, context)
                self._cap: _SceneSourcesCap | None = None

            @classmethod
            def config_fields(cls) -> tuple[ConfigField, ...]:
                return (
                    ConfigField("endpoint", "地址", "text", "地址", default="https://www.gushi.in/quant_api/v1/"),
                    ConfigField("token", "凭据", "secret", "凭据", required=False),
                )

            @classmethod
            def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
                return dict(config)

            def start(self) -> None:
                self._cap = _SceneSourcesCap()

            def capability(self, capability_id: str) -> object | None:
                return self._cap if capability_id == SOURCES_CAPABILITY_ID else None

            def close(self) -> None:
                self._cap = None

        self.sources_plugin: PluginDescriptor = PluginDescriptor(
            manifest=PluginManifest(
                plugin_id="niulai",
                name="Niulai",
                version="1.0.0",
                framework_version=FRAMEWORK_VERSION,
                requires_python=">=3.14",
                capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
            ),
            plugin_class=SceneSourcesPlugin,
        )
        self.auction_codes: list[str] = ["000001", "000002", "000001"]
        self.pending: set[str] = set()
        self.requests: list[str] = []
        self.http: TestClient
        settings = Settings(
            replace(WorkbenchDatabase.initialize(path, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
        )
        settings.set_multiple_selection("sources", ("niulai",))
        settings.save_plugin_config("niulai", {"endpoint": "https://www.gushi.in/quant_api/v1/", "token": "offline"})
        settings.save_plugin_config("xiadan", {"path": str(path.parent / "xiadan.exe"), "account_id": "test"})
        settings.set_single_selection("terminal", "xiadan")
        settings.save_plugin_config("offline_market", {})
        settings.set_single_selection(MARKET_CAPABILITY_ID, "offline_market")

    def source(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        del deadline
        now = self.clock.now()
        window_start = datetime.combine(trading_date, time(9, 27), BEIJING)
        window_end = datetime.combine(trading_date, time(9, 30), BEIJING)
        publishing = strategy_id in ("auction_alpha", "auction_long") and now < window_end
        cutoff = window_end if publishing else None
        if publishing and now < window_start:
            return SourceObservation("pending", next_check_at=window_start, cutoff=cutoff)
        self.requests.append(strategy_id)
        if strategy_id in self.pending:
            return SourceObservation(
                "pending",
                members=(),
                received_at=now,
                next_check_at=now + timedelta(seconds=10),
                cutoff=cutoff,
                replace=False,
            )
        codes = self.auction_codes if strategy_id == "auction_long" else ["000002"]
        securities = {Security(market, code, "样本") for code in codes if (market := market_for(code)) is not None}
        ordered = tuple(sorted(securities, key=lambda sec: (sec.market, sec.code)))
        if publishing:
            seen = {member.security: member.first_seen_at for member in observed}
            for sec in ordered:
                seen.setdefault(sec, now)
            complete = len(set(seen.values())) >= 2
            return SourceObservation(
                "complete" if complete else "pending",
                members=ordered,
                received_at=now,
                available_at=now if complete else None,
                next_check_at=None if complete else now + timedelta(seconds=10),
                cutoff=cutoff,
                replace=False,
            )
        return SourceObservation(
            "complete",
            members=ordered,
            received_at=now,
            available_at=now,
            cutoff=None,
            replace=True,
        )

    @contextmanager
    def open(
        self,
        path: Path | None = None,
        *,
        change_feed: ChangeFeed | None = None,
        plugin_available: bool = True,
    ) -> Generator[Scene]:
        self.scheduler_wake.clear()
        injected: tuple[PluginDescriptor, ...] = (
            (offline_descriptor(self.plugin), self.sources_plugin, self.market_plugin)
            if plugin_available
            else (self.sources_plugin, self.market_plugin)
        )
        with (
            open_workbench(
                path or self.path,
                port=9001,
                clock=self.clock,
                plugins=injected,
                change_feed=change_feed,
                scheduler_wake=self.scheduler_wake,
                synchronous="OFF",
            ) as app,
            TestClient(
                app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE}
            ) as http,
        ):
            self._app = app
            self.http = http
            yield self

    def clear_market_facts_cache(self) -> None:
        with self._app.state.market_updates.market._current() as service:
            service._cache._facts.clear()

    def wake_scheduler(self) -> None:
        self.scheduler_wake.set()

    def advance(self, at: datetime, *, timeout: float = 8.0) -> None:
        assert at.utcoffset() is not None
        self.clock.at = at
        deadline = monotonic() + timeout
        self.wake_scheduler()
        while True:
            status = next(row for row in self.call("GET", "status") if row["service"] == "scheduler")
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == at:
                assert status["state"] == "available", status
                return
            if monotonic() >= deadline:
                raise AssertionError(f"调度未完成 {at.isoformat()} 的检查，最后状态：{status}")
            self.wake_scheduler()
            sleep(0.005)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        response = self.http.request(
            method, path, headers={"Idempotency-Key": uuid4().hex}, **({"json": body} if body is not None else {})
        )
        assert response.is_success, (method, path, response.text)
        return response.json()

    def setup_unit(self, name: str, cash: str | int | Decimal, lots: Any = ()) -> str:
        fee_rule = {
            "commission_rate": "0.001",
            "minimum_commission": "5",
            "transfer_fee_rate": "0",
            "stamp_tax_rate": "0.001",
            "etf_commission_rate": "0.00025",
            "etf_minimum_commission": "5",
        }
        assert self.call("PUT", "account/fee-rule", fee_rule) == fee_rule
        assert self.call("GET", "account/fee-rule") == fee_rule
        unit = self.call("POST", "units", {"environment": "live", "name": name, "max_holdings": 2})["unit_id"]
        account = self.call("POST", "account/refresh")["snapshot"]
        aid = self.call(
            "POST",
            "allocations",
            {"unit_id": unit, "cash": cash, "account_snapshot_id": account["account_snapshot_id"], "lots": lots},
        )["allocation_id"]
        self.call("POST", f"allocations/{aid}/confirm")
        return str(unit)

    def graph(
        self,
        nodes: dict[str, dict[str, Any]],
        edges: list[tuple[str, ...]],
        *,
        entries: dict[str, list[str]] | None = None,
    ) -> tuple[str, str]:
        w = self.call("POST", "workflows", {"name": "离线图"})
        path = "workflows/" + w["workflow_id"]
        if entries is None:
            entries = {"entry": [key for key, config in nodes.items() if config["kind"] in ("source", "positions")]}
        triggers = {entry: {"kind": "trigger", "name": entry, "schedule": {"mode": "manual"}} for entry in entries}
        all_nodes: dict[str, dict[str, Any]] = {**triggers, **nodes}

        def _default_source_port(node_id: str) -> str:
            cfg = all_nodes[node_id]
            if cfg.get("kind") == "route":
                rules = cfg.get("rules")
                if isinstance(rules, list) and rules and isinstance(rules[0], dict):
                    return str(rules[0]["port_id"])
            return "out"

        graph_payload = {
            "nodes": [{"node_id": k, "x": 0, "y": 0, "enabled": True, "config": v} for k, v in all_nodes.items()],
            "edges": [
                {
                    "edge_id": f"{entry}-{root}",
                    "source_node_id": entry,
                    "source_port_id": "start",
                    "target_node_id": root,
                    "target_port_id": "start",
                    "kind": "start",
                }
                for entry, roots in entries.items()
                for root in roots
            ]
            + [
                {
                    "edge_id": str(i),
                    "source_node_id": item[0],
                    "source_port_id": item[1] if len(item) == 4 else _default_source_port(item[0]),
                    "target_node_id": item[2] if len(item) == 4 else item[1],
                    "target_port_id": item[3] if len(item) == 4 else "in",
                    "kind": "data",
                }
                for i, item in enumerate(edges)
            ],
        }
        rev = self.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph_payload})
        self.call("POST", path + "/resume")
        self.call("PUT", path + "/authorization", {"environment": "live", "authorized": True})
        self.call("PUT", path + "/authorization", {"environment": "simulated", "authorized": True})
        for entry in entries:
            self.call("POST", f"{path}/entries/{entry}/resume")
        return str(w["workflow_id"]), str(rev["revision_id"])

    def run(self, w: str, rev: str, wait: bool = True, *, entry: str = "entry", advance_clock: bool = True) -> str:
        rid = str(self.call("POST", f"workflows/{w}/entries/{entry}/runs", {"revision_id": rev})["run_id"])
        if wait:
            self.wait_run(rid, advance_clock=advance_clock)
        return rid

    def wait_run(self, rid: str, expected_status: str = "succeeded", *, advance_clock: bool = True) -> None:
        previous = monotonic()
        end = previous + 15
        while (r := self.call("GET", f"runs/{rid}"))["status"] == "running" and monotonic() < end:
            sleep(0.005)
            current = monotonic()
            if advance_clock:
                self.clock.at += timedelta(seconds=current - previous)
            previous = current
        assert r["status"] == expected_status, (r, self.call("GET", f"runs/{rid}/results"))

    def formula(self, text: str) -> dict[str, Any]:
        saved = self.call(
            "PUT",
            "formulas/value",
            {
                "formula_id": "value",
                "name": "测试值",
                "text": "值:" + text + ";",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
            },
        )
        req = saved["definition"]["input_requirement"]
        inputs = (
            None
            if req["mode"] == "none"
            else {
                "period": "day",
                "adjustment": "none",
                "include_in_progress": False,
                "window": 120 if req["uses_recursive_window"] else None,
            }
        )
        return {
            "formula_id": "value",
            "outputs": ["值"],
            "parameters": {},
            "inputs": inputs,
        }


def source(key: str, plugin_id: str = "niulai") -> dict[str, Any]:
    return {"kind": "source", "plugin_id": plugin_id, "strategy_id": key}


def trade(
    unit: str | list[str] | tuple[str, ...] | None = None,
    priority: int = 0,
    confirmation: str = "manual",
    *,
    shares: int = 200,
) -> dict[str, Any]:
    rule = {
        "priority": priority,
        "confirmation": confirmation,
        "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10, "unit": "yuan"}},
    }
    if not unit:
        return {
            "kind": "trade",
            "action": "sell",
            "unit_scope": "inherit",
            "unit_ids": [],
            "sizing": {"mode": "all", "value": None},
            "rule": rule,
        }
    unit_ids = [unit] if isinstance(unit, str) else list(unit)
    return {
        "kind": "trade",
        "action": "buy",
        "unit_scope": "fixed",
        "unit_ids": unit_ids,
        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
        "rule": rule,
    }
