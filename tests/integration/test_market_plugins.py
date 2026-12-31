from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    Bar,
    BookLevel,
    Clock,
    ConfigField,
    ConfigValue,
    History,
    InputSpec,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Quote,
    Rejected,
    Security,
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
from tradedag_sdk.terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

from tests.support.scenes import Clock as FakeClock
from tests.support.terminal_fake import Control, OfflinePlugin, OfflineTerminal, offline_descriptor, position_fact
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

BASE = "http://127.0.0.1:9001"


def _make_market_capability(
    clock: Clock,
    *,
    price: Decimal,
    raw_source: str = "raw",
    on_quote: Any = None,
) -> MarketCapability:
    class _Capability(MarketCapability):
        def quotes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, Quote | Problem]:
            want_book = "book" in fields
            out: dict[Security, Quote | Problem] = {}
            for security in securities:
                if on_quote is not None:
                    on_quote(security, deadline, stop)
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), raw_source)
                out[security] = Quote(
                    security=security,
                    stamp=evidence,
                    last=price,
                    open=price,
                    previous_close=Decimal("10.00"),
                    change_rate=price / Decimal("10.00") - 1,
                    bids=(BookLevel(1, price, Decimal(1000)),) if want_book else (),
                    asks=(BookLevel(1, price, Decimal(1000)),) if want_book else (),
                    book_stamp=evidence if want_book else None,
                    high=price,
                    volume_shares=Decimal(100000),
                    amount=price * Decimal(100000),
                    low=price,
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
            del deadline, stop
            financial = bool(set(fields) & {"circulating_shares", "total_shares"})
            out: dict[Security, SecurityFacts | Problem] = {}
            for security in securities:
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), raw_source)
                out[security] = SecurityFacts(
                    security=replace(security, name="平安银行"),
                    stamp=evidence,
                    ordinary_a_share=True,
                    st=False if "st" in fields else None,
                    suspended=False if "suspended" in fields else None,
                    upper_limit=(price * Decimal("1.10")).quantize(Decimal("0.01"))
                    if "upper_limit" in fields
                    else None,
                    lower_limit=(price * Decimal("0.90")).quantize(Decimal("0.01"))
                    if "lower_limit" in fields
                    else None,
                    circulating_shares=Decimal(1000000) if financial else None,
                    total_shares=Decimal(2000000) if financial else None,
                    finance_stamp=evidence if financial else None,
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
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), raw_source)
                bars = tuple(
                    Bar(
                        start=(as_of - timedelta(days=offset)).replace(hour=9, minute=30),
                        end=(as_of - timedelta(days=offset)).replace(hour=15, minute=0),
                        complete=True,
                        open=price,
                        high=price,
                        low=price,
                        close=price,
                        volume_shares=Decimal(10000),
                        amount=price * Decimal(10000),
                    )
                    for offset in range(spec.window, 0, -1)
                )
                out[security] = History(security=security, spec=spec, stamp=evidence, bars=bars)
            return out

        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def capital_changes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

    return _Capability()


def _make_market_plugin(
    pid: str,
    *,
    price: Decimal,
    fail_start_secret: str | None = None,
    reader: MarketCapability | None = None,
) -> PluginDescriptor:
    class _MarketPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: MarketCapability | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            if fail_start_secret is not None:
                raise RuntimeError(f"failed with {fail_start_secret}")
            self._cap = reader or _make_market_capability(self.context.clock, price=price, raw_source=f"raw_{pid}")

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=pid,
            name=f"行情替身 {pid}",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
        ),
        plugin_class=_MarketPlugin,
    )


def _make_source_plugin(codes: list[str]) -> PluginDescriptor:
    members = tuple(Security("SH" if code.startswith(("6", "9")) else "SZ", code, name="样本") for code in codes)

    class _SourceCap(SourcesCapability):
        def __init__(self, clock: Clock) -> None:
            self._clock = clock

        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("morning_star", "早盘之星"),)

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
            del strategy_id, trading_date, as_of, deadline, observed, mode, stop
            now = self._clock.now()
            return SourceObservation(
                "complete",
                members=members,
                received_at=now,
                available_at=now,
            )

    class _SourcePlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: _SourceCap | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = _SourceCap(self.context.clock)

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == SOURCES_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="niulai",
            name="Niulai",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
        ),
        plugin_class=_SourcePlugin,
    )


def _http_client(app: Any) -> TestClient:
    return TestClient(app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE})


def _call(http: TestClient, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    headers = {"Idempotency-Key": uuid4().hex}
    response = (
        http.request(method, path, headers=headers, json=body)
        if body is not None
        else http.request(method, path, headers=headers)
    )
    assert response.is_success, (method, path, response.text)
    return response.json()


def _trial_payload(expression: str, subject: dict[str, Any], *, output_name: str = "结果") -> dict[str, Any]:
    from tradedag.formula.validation import inspect_expression

    req = inspect_expression(expression)
    inputs = (
        None
        if req.mode == "none"
        else {
            "period": "day",
            "adjustment": "none",
            "include_in_progress": False,
            "window": 120 if req.uses_recursive_window else None,
        }
    )
    target: dict[str, Any] = (
        {"mode": "holding", "positions": [subject]}
        if "unit_id" in subject
        else {"mode": "security", "securities": [subject]}
    )
    return {
        **target,
        "definition": {
            "formula_id": "trial_tmp",
            "name": "试算",
            "text": f"{output_name}:{expression};",
            "parameters": [],
            "outputs": [{"name": output_name, "kind": "number"}],
        },
        "use": {
            "formula_id": "trial_tmp",
            "outputs": [output_name],
            "parameters": {},
            "inputs": inputs,
        },
    }


def _wait_run(http: TestClient, clock: FakeClock, scheduler_wake: Event, run_id: str) -> dict[str, Any]:
    previous = monotonic()
    end = previous + 15
    while (run := _call(http, "GET", f"runs/{run_id}"))["status"] == "running" and monotonic() < end:
        sleep(0.005)
        current = monotonic()
        clock.at += timedelta(seconds=current - previous)
        scheduler_wake.set()
        previous = current
    assert run["status"] == "succeeded", (run, _call(http, "GET", f"runs/{run_id}/results"))
    return run


def _setup_unit_and_position(http: TestClient, *, cash: str, with_holding: bool = True) -> str:
    fee_rule = {
        "commission_rate": "0.001",
        "minimum_commission": "5",
        "transfer_fee_rate": "0",
        "stamp_tax_rate": "0.001",
        "etf_commission_rate": "0.00025",
        "etf_minimum_commission": "5",
    }
    _call(http, "PUT", "account/fee-rule", fee_rule)
    unit_id = _call(http, "POST", "units", {"environment": "live", "name": "单元甲", "max_holdings": 2})["unit_id"]
    account = _call(http, "POST", "account/refresh")["snapshot"]
    lots = (
        [
            {
                "security": {"market": "SZ", "code": "000001"},
                "shares": 200,
                "amount": 2000,
                "fee": 0,
                "bought": "2026-11-18",
            }
        ]
        if with_holding
        else []
    )
    aid = _call(
        http,
        "POST",
        "allocations",
        {"unit_id": unit_id, "cash": cash, "account_snapshot_id": account["account_snapshot_id"], "lots": lots},
    )["allocation_id"]
    _call(http, "POST", f"allocations/{aid}/confirm")
    return unit_id


def _create_workflow(http: TestClient, unit_id: str, *, with_sort: bool = True) -> tuple[str, str]:
    _call(
        http,
        "PUT",
        "formulas/last_px",
        {
            "formula_id": "last_px",
            "name": "现价",
            "text": "值:DYNAINFO(7);",
            "parameters": [],
            "outputs": [{"name": "值", "kind": "number"}],
        },
    )
    use = {
        "formula_id": "last_px",
        "outputs": ["值"],
        "parameters": {},
        "inputs": None,
    }
    wf = _call(http, "POST", "workflows", {"name": "行情验证图"})
    wid = wf["workflow_id"]
    nodes: list[dict[str, Any]] = [
        {
            "node_id": "entry",
            "x": 0,
            "y": 0,
            "enabled": True,
            "config": {"kind": "trigger", "name": "entry", "schedule": {"mode": "manual"}},
        },
        {
            "node_id": "src",
            "x": 1,
            "y": 0,
            "enabled": True,
            "config": {"kind": "source", "plugin_id": "niulai", "strategy_id": "morning_star"},
        },
        {
            "node_id": "buy",
            "x": 3,
            "y": 0,
            "enabled": True,
            "config": {
                "kind": "trade",
                "action": "buy",
                "unit_scope": "fixed",
                "unit_ids": [unit_id],
                "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000, "unit": "shares"}},
                "rule": {"priority": 0, "confirmation": "manual", "pricing": {"mode": "counterparty", "rank": 1}},
            },
        },
    ]
    edges: list[dict[str, Any]] = [
        {
            "edge_id": "e0",
            "source_node_id": "entry",
            "source_port_id": "start",
            "target_node_id": "src",
            "target_port_id": "start",
            "kind": "start",
        },
    ]
    if with_sort:
        nodes.append(
            {
                "node_id": "sort",
                "x": 2,
                "y": 0,
                "enabled": True,
                "config": {
                    "kind": "sort",
                    "method": "lexicographic",
                    "terms": [
                        {
                            "value": {"kind": "formula", "use": use, "output": "值"},
                            "direction": "descending",
                            "weight": 1,
                        }
                    ],
                },
            }
        )
        edges.extend(
            [
                {
                    "edge_id": "e1",
                    "source_node_id": "src",
                    "source_port_id": "out",
                    "target_node_id": "sort",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sort",
                    "source_port_id": "out",
                    "target_node_id": "buy",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ]
        )
    else:
        edges.append(
            {
                "edge_id": "e1",
                "source_node_id": "src",
                "source_port_id": "out",
                "target_node_id": "buy",
                "target_port_id": "in",
                "kind": "data",
            }
        )
    rev = _call(
        http,
        "POST",
        f"workflows/{wid}/revisions",
        {"expected_revision_id": wf["revision_id"], "graph": {"nodes": nodes, "edges": edges}},
    )["revision_id"]
    _call(http, "POST", f"workflows/{wid}/resume")
    _call(http, "PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
    _call(http, "POST", f"workflows/{wid}/entries/entry/resume")
    return wid, rev


def test_missing_or_failed_market_plugin_starts_workbench_and_rejects_reads_without_zero_fill(tmp_path: Path) -> None:
    live = tmp_path / "live"
    clock = FakeClock()
    scheduler_wake = Event()
    control = Control(clock)
    control.holdings = (position_fact("000001", "SZ", "200", "200"),)

    class TermPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    settings = Settings(
        replace(WorkbenchDatabase.initialize(live, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.set_multiple_selection(SOURCES_CAPABILITY_ID, ("niulai",))
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection(TERMINAL_CAPABILITY_ID, "xiadan")

    with (
        open_workbench(
            live,
            port=9001,
            clock=clock,
            plugins=(offline_descriptor(TermPlugin), _make_source_plugin(["000002"])),
            synchronous="OFF",
            scheduler_wake=scheduler_wake,
        ) as app,
        _http_client(app) as http,
    ):
        statuses = {row["service"]: row for row in _call(http, "GET", "status")}
        assert statuses["market"]["state"] == "limited"
        assert statuses["market"]["reason"]
        assert statuses["calendar"]["state"] == "open"

        stock_subject = {"market": "SZ", "code": "000001"}
        for expr in ("DYNAINFO(7)", "CLOSE"):
            reply = http.post("formulas/trial-batch", json=_trial_payload(expr, stock_subject))
            assert reply.status_code == 503
            assert reply.json()["code"] == "read_failed"

        unit_id = _setup_unit_and_position(http, cash="5000", with_holding=True)
        pos_subject = {"unit_id": unit_id, "security": stock_subject}
        held_trial = _call(http, "POST", "formulas/trial-batch", _trial_payload("持有交易日数", pos_subject))
        assert held_trial["items"][0]["outputs"]["结果"] == 2.0

        wid, rev = _create_workflow(http, unit_id, with_sort=False)
        rid = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, scheduler_wake, rid)
        plans = _call(http, "GET", "plans")["items"]
        assert plans == []
        batches = _call(http, "GET", f"batches?run_id={rid}")["items"]
        assert len(batches) == 1
        skips = _call(http, "GET", f"batches/{batches[0]['batch_id']}/skips")["items"]
        assert len(skips) == 1 and "行情" in skips[0]["reason"]

    broken_market = _make_market_plugin("broken_mkt", price=Decimal(10), fail_start_secret="SECRET_MARKET_KEY")
    reopened_settings = Settings(
        replace(WorkbenchDatabase.open(live, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    reopened_settings.set_single_selection(MARKET_CAPABILITY_ID, "broken_mkt")

    with (
        open_workbench(
            live,
            port=9001,
            clock=clock,
            plugins=(offline_descriptor(TermPlugin), _make_source_plugin(["000001"]), broken_market),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        statuses = {row["service"]: row for row in _call(http, "GET", "status")}
        assert statuses["market"]["state"] == "limited"
        assert "SECRET_MARKET_KEY" not in (statuses["market"]["reason"] or "")
        reply = http.post(
            "formulas/trial-batch", json=_trial_payload("DYNAINFO(7)", {"market": "SZ", "code": "000001"})
        )
        assert reply.status_code == 503 and reply.json()["code"] == "read_failed"


def test_switching_market_plugin_updates_stamp_source_preserves_history_and_keeps_xshg_calendar(
    tmp_path: Path,
) -> None:
    live = tmp_path / "live"
    clock = FakeClock()
    scheduler_wake = Event()
    control = Control(clock)
    control.holdings = (position_fact("000001", "SZ", "200", "200"),)

    class TermPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    alpha_cls = _make_market_plugin("market_alpha", price=Decimal("10.50"))
    beta_cls = _make_market_plugin("market_beta", price=Decimal("12.25"))

    settings = Settings(
        replace(WorkbenchDatabase.initialize(live, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.set_multiple_selection(SOURCES_CAPABILITY_ID, ("niulai",))
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection(TERMINAL_CAPABILITY_ID, "xiadan")
    settings.set_single_selection(MARKET_CAPABILITY_ID, "market_alpha")

    stock_subject = {"market": "SZ", "code": "000001"}
    with (
        open_workbench(
            live,
            port=9001,
            clock=clock,
            plugins=(offline_descriptor(TermPlugin), _make_source_plugin(["000002"]), alpha_cls, beta_cls),
            synchronous="OFF",
            scheduler_wake=scheduler_wake,
        ) as app,
        _http_client(app) as http,
    ):
        trial_alpha = _call(http, "POST", "formulas/trial-batch", _trial_payload("DYNAINFO(7)", stock_subject))
        assert trial_alpha["items"][0]["outputs"]["结果"] == 10.5
        assert [stamp["source"] for stamp in trial_alpha["stamps"]] == ["market_alpha"]

        statuses = {row["service"]: row for row in _call(http, "GET", "status")}
        assert statuses["market"]["state"] == "available" and statuses["market"]["checked_at"] is not None
        assert statuses["calendar"]["state"] == "open"

        unit_id = _setup_unit_and_position(http, cash="5000", with_holding=True)
        pos_subject = {"unit_id": unit_id, "security": stock_subject}
        held_alpha = _call(http, "POST", "formulas/trial-batch", _trial_payload("持有交易日数", pos_subject))["items"][
            0
        ]["outputs"]["结果"]

        wid, rev = _create_workflow(http, unit_id, with_sort=True)
        run_alpha = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, scheduler_wake, run_alpha)

        alpha_results = {row["node_id"]: row for row in _call(http, "GET", f"runs/{run_alpha}/results")["items"]}
        alpha_sort_sources = [stamp["source"] for stamp in alpha_results["sort"]["inputs"]]
        assert "market_alpha" in alpha_sort_sources
        assert "raw_market_alpha" not in alpha_sort_sources

        alpha_plans = _call(http, "GET", "plans")["items"]
        assert len(alpha_plans) == 1
        alpha_plan_id = alpha_plans[0]["plan_id"]
        assert Decimal(alpha_plans[0]["limit_price"]) == Decimal("10.50")
        alpha_plan_input_ids = alpha_plans[0]["input_ids"]
        assert alpha_plan_input_ids

        _call(http, "PUT", f"plugins/capabilities/{MARKET_CAPABILITY_ID}", {"plugin_id": "market_beta"})
        switched = {row["service"]: row for row in _call(http, "GET", "status")}
        assert switched["market"]["state"] == "unknown"
        assert switched["calendar"]["state"] == "open"
        trial_beta_live = _call(http, "POST", "formulas/trial-batch", _trial_payload("DYNAINFO(7)", stock_subject))
        assert trial_beta_live["items"][0]["outputs"]["结果"] == 12.25
        assert [stamp["source"] for stamp in trial_beta_live["stamps"]] == ["market_beta"]
        switched_ok = {row["service"]: row for row in _call(http, "GET", "status")}
        assert switched_ok["market"]["state"] == "available"

    with (
        open_workbench(
            live,
            port=9001,
            clock=clock,
            plugins=(offline_descriptor(TermPlugin), _make_source_plugin(["000002"]), alpha_cls, beta_cls),
            synchronous="OFF",
            scheduler_wake=scheduler_wake,
        ) as app,
        _http_client(app) as http,
    ):
        historical_results = {row["node_id"]: row for row in _call(http, "GET", f"runs/{run_alpha}/results")["items"]}
        assert [stamp["source"] for stamp in historical_results["sort"]["inputs"]] == alpha_sort_sources

        historical_plan = next(p for p in _call(http, "GET", "plans")["items"] if p["plan_id"] == alpha_plan_id)
        assert Decimal(historical_plan["limit_price"]) == Decimal("10.50")
        assert historical_plan["input_ids"] == alpha_plan_input_ids

        trial_beta = _call(http, "POST", "formulas/trial-batch", _trial_payload("DYNAINFO(7)", stock_subject))
        assert trial_beta["items"][0]["outputs"]["结果"] == 12.25
        assert [stamp["source"] for stamp in trial_beta["stamps"]] == ["market_beta"]

        run_beta = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, scheduler_wake, run_beta)
        beta_results = {row["node_id"]: row for row in _call(http, "GET", f"runs/{run_beta}/results")["items"]}
        assert "market_beta" in [stamp["source"] for stamp in beta_results["sort"]["inputs"]]
        after_beta_old = {row["node_id"]: row for row in _call(http, "GET", f"runs/{run_alpha}/results")["items"]}
        assert [stamp["source"] for stamp in after_beta_old["sort"]["inputs"]] == alpha_sort_sources

        held_beta = _call(http, "POST", "formulas/trial-batch", _trial_payload("持有交易日数", pos_subject))["items"][
            0
        ]["outputs"]["结果"]
        assert held_beta == held_alpha
        statuses_beta = {row["service"]: row for row in _call(http, "GET", "status")}
        assert statuses_beta["calendar"]["state"] == "open"
        assert statuses_beta["market"]["state"] == "available"


def test_multi_capability_plugin_constructs_once_and_drains_in_flight_market_before_close(tmp_path: Path) -> None:
    live = tmp_path / "live"
    clock = FakeClock()
    events: list[str] = []
    entered, release, stop_seen = Event(), Event(), Event()

    def on_quote(security: Security, _deadline: datetime, stop: StopSignal | None) -> None:
        if security == Security("SZ", "000002"):
            entered.set()
            release.wait(5)
            if stop is not None and stop.is_set():
                stop_seen.set()
            events.append("in_flight_finished")

    class ComboPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            events.append("init")
            self._terminal: OfflineTerminal | None = None
            self._market: MarketCapability | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start")
            self._terminal = OfflineTerminal({"account_id": "test"}, self.context.clock)
            self._market = _make_market_capability(self.context.clock, price=Decimal("11.00"), on_quote=on_quote)

        def capability(self, capability_id: str) -> object | None:
            if capability_id == TERMINAL_CAPABILITY_ID:
                return self._terminal
            if capability_id == MARKET_CAPABILITY_ID:
                return self._market
            return None

        def close(self) -> None:
            events.append("close")

    combo_descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="combo_tm",
            name="终端行情合一插件",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={
                TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION,
                MARKET_CAPABILITY_ID: MARKET_API_VERSION,
            },
        ),
        plugin_class=ComboPlugin,
    )

    settings = Settings(
        replace(WorkbenchDatabase.initialize(live, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.set_single_selection(TERMINAL_CAPABILITY_ID, "combo_tm")
    settings.set_single_selection(MARKET_CAPABILITY_ID, "combo_tm")

    cm = open_workbench(live, port=9001, clock=clock, plugins=(combo_descriptor,), synchronous="OFF")
    app = cm.__enter__()
    try:
        assert events == ["init", "start"]
        with _http_client(app) as http:
            connected = _call(http, "POST", "terminal/connect")
            assert connected["service_state"] == "available"
            trial = _call(
                http, "POST", "formulas/trial-batch", _trial_payload("DYNAINFO(7)", {"market": "SZ", "code": "000001"})
            )
            assert trial["items"][0]["outputs"]["结果"] == 11.0
            assert [stamp["source"] for stamp in trial["stamps"]] == ["combo_tm"]

        with pytest.raises(Rejected) as timed_out:
            app.state.market.quote(Security("SZ", "000002"), clock.now() + timedelta(milliseconds=80))
        assert timed_out.value.problem.code == "timeout"
        assert entered.wait(2)
    finally:
        exit_done = Event()
        exiter = Thread(target=lambda: (cm.__exit__(None, None, None), exit_done.set()))
        exiter.start()
        try:
            assert not exit_done.wait(0.1)
            assert "close" not in events
        finally:
            release.set()
            exiter.join(timeout=5)
        assert exit_done.is_set()

    assert stop_seen.is_set()
    assert events == ["init", "start", "in_flight_finished", "close"]
