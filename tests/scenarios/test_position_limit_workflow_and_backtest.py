from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigValue,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalIntraday,
    HistoricalMinuteBar,
    Plugin,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Security,
    Stamp,
    StopSignal,
)
from tradedag_sdk.advice import (
    ADVICE_API_VERSION,
    ADVICE_CAPABILITY_ID,
    AdviceCapability,
    AdviceReadMode,
    PositionAdviceObservation,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID

from tests.support.scenes import Clock, OfflineMarketCapability
from tradedag.advice import AdviceService, MemoryAdviceResponseStore
from tradedag.backtest.models import BacktestUnitOverride
from tradedag.backtest.runner import (
    BacktestRunner,
    LockedWorkflowSpec,
    SourcesBackendAdapter,
    prepare_backtest_config,
)
from tradedag.formula.models import ConstantValue, FieldRefValue
from tradedag.market.historical_cache import HistoricalMarketCache, MarketHistoryCacheStore
from tradedag.market.service import MarketService
from tradedag.runtime.workbench import open_workbench
from tradedag.trading.models import Pricing, TradeRule, TradeSizing
from tradedag.workflow.models import (
    DailySchedule,
    Edge,
    Graph,
    Node,
    PositionLimitNode,
    SecuritiesNode,
    TradeNode,
    TriggerNode,
)

SEC_A = Security("SZ", "000001", "平安银行")


class _MemoryAdviceCapability(AdviceCapability):
    def __init__(
        self,
        handler: Callable[[date, datetime, datetime, AdviceReadMode], PositionAdviceObservation],
        *,
        pit: bool = True,
    ) -> None:
        self._handler = handler
        self._pit = pit

    @property
    def point_in_time(self) -> bool:
        return self._pit

    def read(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        mode: AdviceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> PositionAdviceObservation:
        del stop
        return self._handler(trading_date, as_of, deadline, mode)


def _advice_descriptor(plugin_id: str, cap: AdviceCapability) -> PluginDescriptor:
    class _MemoryAdvicePlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return cap if capability_id == ADVICE_CAPABILITY_ID else None

        def close(self) -> None:
            return None

    manifest = PluginManifest(
        plugin_id=plugin_id,
        name="内存仓位建议替身",
        version="1.0.0",
        framework_version=FRAMEWORK_VERSION,
        requires_python=">=3.14",
        capabilities={ADVICE_CAPABILITY_ID: ADVICE_API_VERSION},
    )
    return PluginDescriptor(manifest=manifest, plugin_class=_MemoryAdvicePlugin)


def _market_descriptor(plugin_id: str, cap: OfflineMarketCapability) -> PluginDescriptor:
    class _MemoryMarketPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return cap if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            return None

    manifest = PluginManifest(
        plugin_id=plugin_id,
        name="内存行情替身",
        version="1.0.0",
        framework_version=FRAMEWORK_VERSION,
        requires_python=">=3.14",
        capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
    )
    return PluginDescriptor(manifest=manifest, plugin_class=_MemoryMarketPlugin)


def _wait_for(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.02)
    raise AssertionError("等待异步轮次完成超时")


def test_http_advice_today_unit_limits_dry_run_and_live_workflow(tmp_path: Path) -> None:
    day = date(2026, 11, 20)
    clock = Clock(datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING))
    wake = Event()
    market_cap = OfflineMarketCapability(clock)
    advice_state: dict[str, Any] = {"mode": "complete", "pct": Decimal("0.5")}

    def _handle_advice(td: date, as_of: datetime, dl: datetime, mode: AdviceReadMode) -> PositionAdviceObservation:
        del dl, mode
        if advice_state["mode"] == "pending":
            return PositionAdviceObservation(
                status="pending",
                received_at=as_of,
                next_check_at=as_of + timedelta(seconds=10),
            )
        if advice_state["mode"] == "failed":
            return PositionAdviceObservation(
                status="failed",
                received_at=as_of,
                problem=Problem("read_failed", "模拟上游临时不可达"),
            )
        return PositionAdviceObservation(
            status="complete",
            position_pct=advice_state["pct"],
            received_at=as_of,
            available_at=datetime(td.year, td.month, td.day, 9, 25, tzinfo=BEIJING),
        )

    advice_cap = _MemoryAdviceCapability(_handle_advice, pit=True)
    plugins = (
        _market_descriptor("mem_market", market_cap),
        _advice_descriptor("mem_advice", advice_cap),
    )

    with open_workbench(
        tmp_path / "wb-live",
        port=9001,
        clock=clock,
        plugins=plugins,
        scheduler_wake=wake,
        synchronous="OFF",
    ) as app:
        client = TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 1122),
            headers={"Origin": "http://127.0.0.1:9001"},
        )

        assert (
            client.put("/api/workbench/plugins/capabilities/market", json={"plugin_id": "mem_market"}).status_code
            == 200
        )

        unselected = client.get("/api/workbench/advice/today")
        assert unselected.status_code == 200
        assert unselected.json()["read_status"] == "unselected"
        assert unselected.json()["status"]["selected"] is False

        sel_resp = client.put("/api/workbench/plugins/capabilities/advice", json={"plugin_id": "mem_advice"})
        assert sel_resp.status_code == 200

        today_resp = client.get("/api/workbench/advice/today")
        assert today_resp.status_code == 200
        today_body = today_resp.json()
        assert today_body["read_status"] == "complete"
        assert Decimal(today_body["position_pct"]) == Decimal("0.5")
        assert today_body["status"]["selected"] is True
        assert today_body["status"]["available"] is True

        create_resp = client.post(
            "/api/workbench/units",
            json={
                "name": "仓控单元",
                "environment": "simulated",
                "initial_cash": "100000.00",
                "max_holdings": 5,
                "base_position_limit_pct": "0.80",
                "fee_rule": {
                    "commission_rate": "0",
                    "minimum_commission": "0",
                    "transfer_fee_rate": "0",
                    "stamp_tax_rate": "0",
                    "etf_commission_rate": "0",
                    "etf_minimum_commission": "0",
                },
            },
        )
        assert create_resp.status_code == 200
        unit = create_resp.json()
        uid = unit["unit_id"]
        assert Decimal(unit["config"]["base_position_limit_pct"]) == Decimal("0.80")

        daily_resp = client.put(
            f"/api/workbench/units/{uid}/daily-position-limit",
            json={"position_limit_pct": "0.60"},
        )
        assert daily_resp.status_code == 200
        assert Decimal(daily_resp.json()["daily_position_limit_pct"]) == Decimal("0.60")
        assert daily_resp.json()["daily_limit_date"] == "2026-11-20"

        clear_resp = client.delete(f"/api/workbench/units/{uid}/daily-position-limit")
        assert clear_resp.status_code == 200
        assert clear_resp.json()["daily_position_limit_pct"] is None
        assert clear_resp.json()["daily_limit_date"] is None

        clock.at = datetime(2026, 11, 20, 15, 5, tzinfo=BEIJING)
        after_close_resp = client.put(
            f"/api/workbench/units/{uid}/daily-position-limit",
            json={"position_limit_pct": "0.70"},
        )
        assert after_close_resp.status_code == 200
        assert after_close_resp.json()["daily_limit_date"] == "2026-11-23"
        client.delete(f"/api/workbench/units/{uid}/daily-position-limit")
        clock.at = datetime(2026, 11, 20, 10, 5, tzinfo=BEIJING)

        wf = client.post("/api/workbench/workflows", json={"name": "先控仓后买入"}).json()
        wid = wf["workflow_id"]
        rev0 = wf["revision_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "trig",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "x": 120,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                },
                {
                    "node_id": "buy",
                    "x": 280,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "equal_budget",
                            "value": {"kind": "constant", "value": 1.0, "unit": "percent"},
                        },
                        "rule": {
                            "priority": 0,
                            "confirmation": "manual",
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                        },
                    },
                },
                {
                    "node_id": "pl",
                    "x": 120,
                    "y": 150,
                    "enabled": True,
                    "config": {
                        "kind": "position_limit",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "duration": "today",
                        "operation": "set",
                        "value": {"kind": "field", "namespace": "advice", "field": "position_pct"},
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trig",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "buy",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e3",
                    "kind": "start",
                    "source_node_id": "trig",
                    "source_port_id": "start",
                    "target_node_id": "pl",
                    "target_port_id": "start",
                },
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": rev0, "graph": graph},
        )
        assert saved.status_code == 200
        rev1 = saved.json()["revision_id"]

        dry_resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "revision", "session_id": "sess-1", "entry_id": "trig"},
        )
        assert dry_resp.status_code == 200
        dry_report = dry_resp.json()["reports"][0]
        pl_res = next(r for r in dry_report["node_results"] if r["node_id"] == "pl")
        assert pl_res["position_limit_actions"][0]["outcome"] == "preview"
        assert Decimal(pl_res["position_limit_actions"][0]["applied_effective_pct"]) == Decimal("0.5")
        assert len(dry_report["preview_plans"]) == 1
        assert dry_report["preview_plans"][0]["shares"] == 5000
        unit_after_dry = client.get(f"/api/workbench/units/{uid}").json()
        assert unit_after_dry["daily_position_limit_pct"] is None

        client.post(f"/api/workbench/workflows/{wid}/entries/trig/resume")
        run_unauth = client.post(
            f"/api/workbench/workflows/{wid}/entries/trig/runs",
            json={"revision_id": rev1},
            headers={"Idempotency-Key": "run-unauth"},
        ).json()
        _wait_for(lambda: client.get(f"/api/workbench/runs/{run_unauth['run_id']}").json()["status"] == "succeeded")
        unauth_results = client.get(f"/api/workbench/runs/{run_unauth['run_id']}/results").json()["items"]
        unauth_pl = next(r for r in unauth_results if r["node_id"] == "pl")
        assert unauth_pl["position_limit_actions"][0]["outcome"] == "preview"
        assert "未获模拟交易许可" in unauth_pl["position_limit_actions"][0]["reason"]
        assert client.get(f"/api/workbench/units/{uid}").json()["daily_position_limit_pct"] is None

        client.put(
            f"/api/workbench/workflows/{wid}/entries/trig/authorization",
            json={"environment": "simulated", "authorized": True},
        )
        run_auth = client.post(
            f"/api/workbench/workflows/{wid}/entries/trig/runs",
            json={"revision_id": rev1},
            headers={"Idempotency-Key": "run-auth"},
        ).json()
        _wait_for(lambda: client.get(f"/api/workbench/runs/{run_auth['run_id']}").json()["status"] == "succeeded")
        auth_results = client.get(f"/api/workbench/runs/{run_auth['run_id']}/results").json()["items"]
        auth_pl = next(r for r in auth_results if r["node_id"] == "pl")
        assert auth_pl["position_limit_actions"][0]["outcome"] == "applied"
        unit_after_auth = client.get(f"/api/workbench/units/{uid}").json()
        assert Decimal(unit_after_auth["daily_position_limit_pct"]) == Decimal("0.5")
        assert unit_after_auth["daily_limit_date"] == day.isoformat()

        batches = client.get(f"/api/workbench/batches?run_id={run_auth['run_id']}").json()["items"]
        plans = client.get(f"/api/workbench/plans?batch_id={batches[0]['batch_id']}").json()["items"]
        assert len(plans) == 1
        assert plans[0]["shares"] == 5000


def test_backtest_position_limit_inherits_base_and_wakes_on_pit_advice(tmp_path: Path) -> None:
    day1 = date(2026, 11, 19)
    day2 = date(2026, 11, 20)
    real_clock = Clock(datetime(2026, 11, 25, 10, 0, tzinfo=BEIJING))

    class _HistMarket(OfflineMarketCapability):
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
            for sec in securities:
                bars: list[HistoricalDailyBar] = []
                cur = start_date
                while cur <= end_date:
                    if cur.weekday() < 5:
                        bars.append(
                            HistoricalDailyBar(
                                trading_date=cur,
                                open=Decimal("10.00"),
                                high=Decimal("10.00"),
                                low=Decimal("10.00"),
                                close=Decimal("10.00"),
                                volume_shares=Decimal(1000000),
                                amount=Decimal(10000000),
                            )
                        )
                    cur += timedelta(days=1)
                out[sec] = HistoricalDailyBars(
                    security=sec,
                    start_date=start_date,
                    end_date=end_date,
                    stamp=Stamp(f"d-{sec.code}", real_clock.now(), None, end_date, "hist"),
                    bars=tuple(bars),
                )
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
            out: dict[Security, HistoricalIntraday | Problem] = {}
            for sec in securities:
                minute_bars: list[HistoricalMinuteBar] = []
                for hh in range(9, 15):
                    for mm in range(60):
                        t = time(hh, mm)
                        if (time(9, 31) <= t <= time(11, 30)) or (time(13, 1) <= t <= time(15, 0)):
                            bar_end = datetime.combine(trading_date, t, BEIJING)
                            minute_bars.append(
                                HistoricalMinuteBar(
                                    start=bar_end - timedelta(minutes=1),
                                    end=bar_end,
                                    open=Decimal("10.00"),
                                    high=Decimal("10.00"),
                                    low=Decimal("10.00"),
                                    close=Decimal("10.00"),
                                    volume_shares=Decimal(100000),
                                    amount=Decimal(1000000),
                                )
                            )
                out[sec] = HistoricalIntraday(
                    security=sec,
                    trading_date=trading_date,
                    stamp=Stamp(f"m-{sec.code}-{trading_date}", real_clock.now(), None, trading_date, "hist"),
                    series_kind="ohlc",
                    previous_close=Decimal("10.00"),
                    open_price=Decimal("10.00"),
                    bars=tuple(minute_bars),
                )
            return out

    hist_market_cap = _HistMarket(real_clock)
    with open_workbench(
        tmp_path / "bt-wb",
        port=9002,
        clock=real_clock,
        plugins=(_market_descriptor("hist_market", hist_market_cap),),
        synchronous="OFF",
    ) as app:
        client = TestClient(
            app,
            base_url="http://127.0.0.1:9002",
            client=("127.0.0.1", 1122),
            headers={"Origin": "http://127.0.0.1:9002"},
        )
        assert (
            client.put("/api/workbench/plugins/capabilities/market", json={"plugin_id": "hist_market"}).status_code
            == 200
        )
        sim = client.post(
            "/api/workbench/units",
            json={
                "name": "回测仓控单元",
                "environment": "simulated",
                "initial_cash": "100000.00",
                "max_holdings": 5,
                "base_position_limit_pct": "0.80",
                "fee_rule": {
                    "commission_rate": "0",
                    "minimum_commission": "0",
                    "transfer_fee_rate": "0",
                    "stamp_tax_rate": "0",
                    "etf_commission_rate": "0",
                    "etf_minimum_commission": "0",
                },
            },
        ).json()
        uid = sim["unit_id"]
        assert (
            client.put(
                f"/api/workbench/units/{uid}/daily-position-limit",
                json={"position_limit_pct": "0.10"},
            ).status_code
            == 200
        )

        graph = Graph(
            nodes=(
                Node(
                    "trig",
                    0,
                    0,
                    True,
                    TriggerNode("trigger", "每日", DailySchedule("daily", ("09:30:00",)), run_seconds=600),
                ),
                Node("secs", 100, 0, True, SecuritiesNode("securities", (SEC_A,))),
                Node(
                    "buy",
                    200,
                    0,
                    True,
                    TradeNode(
                        "trade",
                        "buy",
                        "fixed",
                        (uid,),
                        TradeSizing("equal_budget", ConstantValue(1.0, "percent")),
                        TradeRule(0, Pricing("value", value=ConstantValue(10.0, "yuan")), confirmation="auto"),
                    ),
                ),
                Node(
                    "pl",
                    100,
                    150,
                    True,
                    PositionLimitNode(
                        unit_scope="fixed",
                        unit_ids=(uid,),
                        duration="today",
                        operation="set",
                        value=FieldRefValue("advice", "position_pct"),
                    ),
                ),
            ),
            edges=(
                Edge("e1", "trig", "start", "secs", "start", "start"),
                Edge("e2", "secs", "out", "buy", "in", "data"),
                Edge("e3", "trig", "start", "pl", "start", "start"),
            ),
        )

        advice_store = MemoryAdviceResponseStore()

        def _pit_advice(td: date, as_of: datetime, dl: datetime, mode: AdviceReadMode) -> PositionAdviceObservation:
            del dl, mode
            avail = datetime.combine(td, time(9, 35), BEIJING)
            wall_now = real_clock.now()
            if td == day1:
                if as_of < avail:
                    return PositionAdviceObservation(status="pending", received_at=wall_now, next_check_at=avail)
                return PositionAdviceObservation(
                    status="complete",
                    position_pct=Decimal("0.40"),
                    received_at=wall_now,
                    available_at=avail,
                )
            return PositionAdviceObservation(
                status="complete",
                position_pct=Decimal("0.80"),
                received_at=wall_now,
                available_at=datetime.combine(td, time(9, 25), BEIJING),
            )

        advice_svc = AdviceService(
            real_clock,
            _MemoryAdviceCapability(_pit_advice, pit=True),
            plugin_id="pit-adv",
            store=advice_store,
        )

        market_svc = MarketService(real_clock, hist_market_cap, source="hist")
        cache_store = MarketHistoryCacheStore(tmp_path / "bt-cache", synchronous="OFF")
        try:
            hist_cache = HistoricalMarketCache(market_svc, cache_store, real_clock)
            prepared_default = prepare_backtest_config(
                uow=app.state.workflows.uow,
                workflows=(LockedWorkflowSpec("wf-bt", "rev-1", graph, workflow_name="回测仓控"),),
                formulas=app.state.formulas,
                ledger=app.state.ledger,
                watchlists=app.state.watchlists,
                sources=SourcesBackendAdapter(app.state.sources),
                calendar=market_svc,
                real_clock=real_clock,
                start_date=day1,
                end_date=day2,
            )
            assert prepared_default.units[0].base_position_limit_pct == Decimal("0.80")

            prepared_override = prepare_backtest_config(
                uow=app.state.workflows.uow,
                workflows=(LockedWorkflowSpec("wf-bt", "rev-1", graph, workflow_name="回测仓控"),),
                formulas=app.state.formulas,
                ledger=app.state.ledger,
                watchlists=app.state.watchlists,
                sources=SourcesBackendAdapter(app.state.sources),
                calendar=market_svc,
                real_clock=real_clock,
                start_date=day1,
                end_date=day2,
                unit_overrides={uid: BacktestUnitOverride(base_position_limit_pct=Decimal("0.60"))},
            )
            assert prepared_override.units[0].base_position_limit_pct == Decimal("0.60")

            runner = BacktestRunner(
                prepared_default,
                market_cache=hist_cache,
                sources_backend=SourcesBackendAdapter(app.state.sources),
                formulas=app.state.formulas,
                calendar=market_svc,
                advice=advice_svc,
            )
            artifact = runner.run()
            assert len(artifact.rounds) == 2

            r1 = artifact.rounds[0]
            assert r1.summary.trading_date == day1
            assert r1.summary.virtual_time == datetime.combine(day1, time(9, 35), BEIJING)
            pl1 = next(nr for nr in r1.node_results if nr.node_id == "pl")
            assert pl1.position_limit_actions[0].outcome == "applied"
            assert pl1.position_limit_actions[0].applied_effective_pct == Decimal("0.40")
            assert len(r1.plans) == 1
            assert r1.plans[0].shares == 4000

            r2 = artifact.rounds[1]
            assert r2.summary.trading_date == day2
            assert r2.summary.virtual_time == datetime.combine(day2, time(9, 30), BEIJING)
            assert len(r2.plans) == 1
            assert r2.plans[0].shares == 4000
        finally:
            cache_store.close()
