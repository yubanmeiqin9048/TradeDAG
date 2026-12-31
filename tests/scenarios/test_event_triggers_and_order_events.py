from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from typing import Any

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
from tradedag_sdk.market import (
    MARKET_API_VERSION,
    MARKET_CAPABILITY_ID,
    MarketCapability,
    StopSignal,
)
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)
from tradedag_sdk.terminal import SendEvidence

from tests.support.terminal_fake import Control, OfflinePlugin, offline_descriptor
from tradedag.platform.db import SCHEMA_VERSION, Settings, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.workflow import WORKFLOWS_SCHEMA

NOW = datetime(2026, 11, 20, 9, 35, tzinfo=BEIJING)
SEC_A = Security("SH", "600519", "贵州茅台")
SEC_B = Security("SZ", "000001", "平安银行")
SEC_C = Security("SZ", "000002", "万科A")
SEC_D = Security("SH", "600036", "招商银行")


class FakeClock(Clock):
    def __init__(self, current: datetime = NOW) -> None:
        self._now = current

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return (self._now - NOW).total_seconds()

    def advance(self, seconds: int) -> None:
        self._now += timedelta(seconds=seconds)

    def set(self, current: datetime) -> None:
        self._now = current


class MemoryMarketCapability(MarketCapability):
    def __init__(self, clock: Clock, prices: dict[Security, Decimal | None]) -> None:
        self._clock = clock
        self.prices = dict(prices)
        self.custom_asks: dict[Security, tuple[BookLevel, ...]] = {}
        self.fail_all = False

    def _quote_for(self, security: Security) -> Quote:
        if self.fail_all:
            raise Rejected(Problem("read_failed", "行情公共读取失败"))
        now = self._clock.now()
        trading_day = now.astimezone(BEIJING).date()
        price = self.prices.get(security)
        if price is None:
            raise Rejected(Problem("missing_input", f"{security.code} 缺少有效报价", subject=security))
        stamp = Stamp(f"q-{security.code}-{int(now.timestamp())}", now, now, trading_day, "memory-market")
        prev = price * Decimal("0.98")
        return Quote(
            security=security,
            stamp=stamp,
            last=price,
            open=prev,
            previous_close=prev,
            change_rate=Decimal("0.0204"),
            bids=(BookLevel(1, price, Decimal(10000)),),
            asks=self.custom_asks.get(security, (BookLevel(1, price, Decimal(10000)),)),
            book_stamp=stamp,
            high=price,
            low=prev,
            volume_shares=Decimal(100000),
            amount=price * Decimal(100000),
            problems=(),
        )

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        if self.fail_all:
            raise Rejected(Problem("read_failed", "行情公共读取失败"))
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            try:
                out[sec] = self._quote_for(sec)
            except Rejected as exc:
                out[sec] = exc.problem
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
        now = self._clock.now()
        day = now.astimezone(BEIJING).date()
        out: dict[Security, History | Problem] = {}
        for security in securities:
            price = self.prices.get(security) or Decimal(10)
            bars = tuple(
                Bar(
                    start=NOW - timedelta(days=5 - i),
                    end=NOW - timedelta(days=5 - i) + timedelta(hours=1),
                    open=price,
                    high=price,
                    low=price,
                    close=price,
                    volume_shares=Decimal(10000),
                    amount=price * Decimal(10000),
                    complete=True,
                )
                for i in range(5)
            )
            out[security] = History(security, spec, Stamp(f"h-{security.code}", now, now, day, "memory-market"), bars)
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
        now = self._clock.now()
        day = now.astimezone(BEIJING).date()
        return {
            security: SecurityFacts(
                security=security,
                stamp=Stamp(f"f-{security.code}", now, now, day, "memory-market"),
                st=False,
                suspended=False,
                ordinary_a_share=True,
                listing_date=date(2015, 1, 1),
                total_shares=Decimal(1_000_000_000),
                circulating_shares=Decimal(800_000_000),
                upper_limit=((self.prices.get(security) or Decimal(10)) * Decimal("1.10")).quantize(Decimal("0.01")),
                lower_limit=((self.prices.get(security) or Decimal(10)) * Decimal("0.90")).quantize(Decimal("0.01")),
            )
            for security in securities
        }

    def intraday_bars(self, securities, trading_date, deadline, *, stop=None):
        raise NotImplementedError

    def daily_bars_range(self, securities, start_date, end_date, deadline, *, stop=None):
        raise NotImplementedError

    def capital_changes(self, securities, deadline, *, stop=None):
        raise NotImplementedError


def _make_market_plugin(capability: MemoryMarketCapability) -> PluginDescriptor:
    class MemoryMarketPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: MemoryMarketCapability | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = capability

        def close(self) -> None:
            self._cap = None

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == MARKET_CAPABILITY_ID else None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="memory_market",
            name="内存行情替身",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
        ),
        plugin_class=MemoryMarketPlugin,
    )


class GatedSourcesCapability(SourcesCapability):
    def __init__(self, clock: Clock, members: tuple[Security, ...]) -> None:
        self._clock = clock
        self.members = members
        self.gate = Event()
        self.gate.set()
        self.entered = Event()
        self.pending = False

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return (SourceStrategy("s1", "选股策略一"),)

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
        self.entered.set()
        if self.pending:
            return SourceObservation("pending", next_check_at=self._clock.now() + timedelta(seconds=30))
        assert self.gate.wait(timeout=5.0)
        now = self._clock.now()
        return SourceObservation(
            status="complete",
            members=self.members,
            received_at=now,
            available_at=now,
        )


def _make_sources_plugin(capability: GatedSourcesCapability) -> PluginDescriptor:
    class MemorySourcesPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: GatedSourcesCapability | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = capability

        def close(self) -> None:
            self._cap = None

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == SOURCES_CAPABILITY_ID else None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="memory_sources",
            name="内存选股替身",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
        ),
        plugin_class=MemorySourcesPlugin,
    )


def _setup_workbench(
    tmp_path,
    clock: FakeClock,
    market_cap: MemoryMarketCapability,
    sources_cap: GatedSourcesCapability | None = None,
    terminal_control: Control | None = None,
    *,
    init_dir: bool = True,
    scheduler_wake: Event | None = None,
):
    data_dir = tmp_path / "wb"
    if init_dir:
        settings = Settings(
            replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
        )
        settings.save_plugin_config("memory_market", {})
        settings.set_single_selection("market", "memory_market")
        settings.save_plugin_config("xiadan", {"path": str(data_dir / "xiadan.exe"), "account_id": "test"})
        settings.set_single_selection("terminal", "xiadan")
        if sources_cap is not None:
            settings.save_plugin_config("memory_sources", {})
            settings.set_multiple_selection("sources", ("memory_sources",))
    control = terminal_control if terminal_control is not None else Control(clock)

    class BoundTerminalPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    plugins: list[PluginDescriptor] = [_make_market_plugin(market_cap), offline_descriptor(BoundTerminalPlugin)]
    if sources_cap is not None:
        plugins.append(_make_sources_plugin(sources_cap))
    return open_workbench(
        data_dir,
        port=9001,
        clock=clock,
        plugins=tuple(plugins),
        synchronous="OFF",
        scheduler_wake=scheduler_wake,
    )


def _wait_until(predicate, *, timeout: float = 5.0, desc: str = "condition") -> Any:
    end = monotonic() + timeout
    last: Any = None
    while monotonic() < end:
        last = predicate()
        if last:
            return last
        sleep(0.02)
    raise AssertionError(f"等待超时 ({desc}): last={last!r}")


def _sec_dict(sec: Security) -> dict[str, Any]:
    return {"market": sec.market, "code": sec.code, "name": sec.name}


def test_event_schema_dual_ports_and_event_fields_catalog(tmp_path) -> None:
    assert SCHEMA_VERSION == 26
    assert "wf_event_queue" in WORKFLOWS_SCHEMA.tables
    assert "wf_event_queue_status" in WORKFLOWS_SCHEMA.indexes

    clock = FakeClock()
    market_cap = MemoryMarketCapability(clock, {SEC_A: Decimal("100.00")})
    with (
        _setup_workbench(tmp_path, clock, market_cap) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        wf = client.post("/api/workbench/workflows", json={"name": "事件字段目录"}).json()
        wid = wf["workflow_id"]
        wl = client.post("/api/workbench/watchlists", json={"name": "观察池", "lifetime": "permanent"}).json()
        wl_id = wl["watchlist_id"]

        graph_order = {
            "nodes": [
                {
                    "node_id": "t_ord",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "成交事件入口",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "each_fill",
                            "scope": "current_workflow",
                        },
                    },
                },
                {
                    "node_id": "r1",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "pass",
                                "name": "通过",
                                "condition": {
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "event", "field": "fill_price"},
                                            "comparison": {
                                                "operator": "gt",
                                                "threshold": {"kind": "constant", "value": 10.0, "unit": "yuan"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "data",
                    "source_node_id": "t_ord",
                    "source_port_id": "out",
                    "target_node_id": "r1",
                    "target_port_id": "in",
                }
            ],
        }
        res = client.post(
            f"/api/workbench/workflows/{wid}/fields",
            json={"graph": graph_order, "node_id": "r1"},
        )
        assert res.status_code == 200, res.text
        event_fields = {f["field"] for f in res.json()["fields"] if f["namespace"] == "event"}
        assert event_fields == {
            "fill_price",
            "fill_shares",
            "cumulative_filled_shares",
            "cumulative_filled_amount",
        }

        val_res = client.post(f"/api/workbench/workflows/{wid}/inspect", json=graph_order)
        assert val_res.status_code == 200 and val_res.json()["valid"] is True, val_res.text

        bad_graph = replace_graph = {
            "nodes": [
                {
                    "node_id": "t_wl",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "入池入口",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_id, "change": "joined"},
                    },
                }
            ],
            "edges": [],
        }
        bad_res = client.post(f"/api/workbench/workflows/{wid}/inspect", json=replace_graph)
        assert bad_res.status_code == 200
        assert bad_res.json()["valid"] is False and bad_res.json()["issues"]

        dual_graph = {
            "nodes": [
                bad_graph["nodes"][0],
                {
                    "node_id": "s_extra",
                    "x": 200,
                    "y": 150,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [_sec_dict(SEC_A)]},
                },
                {
                    "node_id": "u1",
                    "x": 400,
                    "y": 50,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "union"},
                },
            ],
            "edges": [
                {
                    "edge_id": "e_start",
                    "kind": "start",
                    "source_node_id": "t_wl",
                    "source_port_id": "start",
                    "target_node_id": "s_extra",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e_data1",
                    "kind": "data",
                    "source_node_id": "t_wl",
                    "source_port_id": "out",
                    "target_node_id": "u1",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e_data2",
                    "kind": "data",
                    "source_node_id": "s_extra",
                    "source_port_id": "out",
                    "target_node_id": "u1",
                    "target_port_id": "in",
                },
            ],
        }
        dual_val = client.post(f"/api/workbench/workflows/{wid}/inspect", json=dual_graph)
        assert dual_val.status_code == 200 and dual_val.json()["valid"] is True, dual_val.text


def test_watchlist_replace_abc_to_bcd_manual_and_snapshot_only_events(tmp_path) -> None:
    clock = FakeClock()
    market_cap = MemoryMarketCapability(
        clock,
        {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("20.00"),
            SEC_C: Decimal("15.00"),
            SEC_D: Decimal("30.00"),
        },
    )
    with (
        _setup_workbench(tmp_path, clock, market_cap) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        wl = client.post("/api/workbench/watchlists", json={"name": "观察池", "lifetime": "permanent"}).json()
        wl_id = wl["watchlist_id"]

        r_seed = client.post(
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec_dict(SEC_A), _sec_dict(SEC_B), _sec_dict(SEC_C)]},
        )
        assert r_seed.status_code == 200

        wf_listen = client.post("/api/workbench/workflows", json={"name": "股票池监听流"}).json()
        wid_listen = wf_listen["workflow_id"]
        listen_graph = {
            "nodes": [
                {
                    "node_id": "t_join",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "入池监听",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_id, "change": "joined"},
                    },
                },
                {
                    "node_id": "extra_sec",
                    "x": 200,
                    "y": 100,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [_sec_dict(SEC_B)]},
                },
                {
                    "node_id": "join_union",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "union"},
                },
                {
                    "node_id": "t_remove",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "移出监听",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_id, "change": "removed"},
                    },
                },
                {
                    "node_id": "remove_take",
                    "x": 200,
                    "y": 240,
                    "enabled": True,
                    "config": {"kind": "take", "count": 10},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "data",
                    "source_node_id": "t_join",
                    "source_port_id": "out",
                    "target_node_id": "join_union",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e2",
                    "kind": "start",
                    "source_node_id": "t_join",
                    "source_port_id": "start",
                    "target_node_id": "extra_sec",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e3",
                    "kind": "data",
                    "source_node_id": "extra_sec",
                    "source_port_id": "out",
                    "target_node_id": "join_union",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e4",
                    "kind": "data",
                    "source_node_id": "t_remove",
                    "source_port_id": "out",
                    "target_node_id": "remove_take",
                    "target_port_id": "in",
                },
            ],
        }
        saved_listen = client.post(
            f"/api/workbench/workflows/{wid_listen}/revisions",
            json={"expected_revision_id": wf_listen["revision_id"], "graph": listen_graph},
        )
        assert saved_listen.status_code == 200, saved_listen.text
        assert client.post(f"/api/workbench/workflows/{wid_listen}/resume").status_code == 200

        market_cap.prices[SEC_B] = Decimal("22.00")
        r_upd = client.post(
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec_dict(SEC_B), _sec_dict(SEC_C)], "update_existing": True},
        )
        assert r_upd.status_code == 200
        assert client.get(f"/api/workbench/workflows/{wid_listen}/runs").json()["items"] == []
        assert client.get(f"/api/workbench/workflows/{wid_listen}/entries/t_join/events").json()["items"] == []

        wf_writer = client.post("/api/workbench/workflows", json={"name": "覆盖写池流"}).json()
        wid_writer = wf_writer["workflow_id"]
        writer_graph = {
            "nodes": [
                {
                    "node_id": "t_man",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动覆盖", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "s_bcd",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [_sec_dict(SEC_B), _sec_dict(SEC_C), _sec_dict(SEC_D)],
                    },
                },
                {
                    "node_id": "w_rep",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "watchlist_write", "watchlist_id": wl_id, "operation": "replace"},
                },
            ],
            "edges": [
                {
                    "edge_id": "ew1",
                    "kind": "start",
                    "source_node_id": "t_man",
                    "source_port_id": "start",
                    "target_node_id": "s_bcd",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "ew2",
                    "kind": "data",
                    "source_node_id": "s_bcd",
                    "source_port_id": "out",
                    "target_node_id": "w_rep",
                    "target_port_id": "in",
                },
            ],
        }
        saved_writer = client.post(
            f"/api/workbench/workflows/{wid_writer}/revisions",
            json={"expected_revision_id": wf_writer["revision_id"], "graph": writer_graph},
        ).json()
        assert client.post(f"/api/workbench/workflows/{wid_writer}/entries/t_man/resume").status_code == 200

        trig = client.post(
            f"/api/workbench/workflows/{wid_writer}/entries/t_man/runs",
            json={"revision_id": saved_writer["revision_id"]},
            headers={"Idempotency-Key": "replace-abc-to-bcd"},
        )
        assert trig.status_code == 200, trig.text

        def both_runs_done():
            items = client.get(f"/api/workbench/workflows/{wid_listen}/runs").json()["items"]
            done = [r for r in items if r["status"] == "succeeded"]
            return done if len(done) == 2 else None

        done_runs = _wait_until(both_runs_done, desc="joined and removed runs")
        by_entry = {r["entry_id"]: r for r in done_runs}
        assert set(by_entry) == {"t_join", "t_remove"}

        join_out = client.get(
            f"/api/workbench/runs/{by_entry['t_join']['run_id']}/nodes/t_join/ports/out/members"
        ).json()["items"]
        assert [m["subject"]["code"] for m in join_out] == [SEC_D.code]
        union_out = client.get(
            f"/api/workbench/runs/{by_entry['t_join']['run_id']}/nodes/join_union/ports/out/members"
        ).json()["items"]
        assert {m["subject"]["code"] for m in union_out} == {SEC_B.code, SEC_D.code}

        rem_out = client.get(
            f"/api/workbench/runs/{by_entry['t_remove']['run_id']}/nodes/remove_take/ports/out/members"
        ).json()["items"]
        assert [m["subject"]["code"] for m in rem_out] == [SEC_A.code]

        join_events = client.get(f"/api/workbench/workflows/{wid_listen}/entries/t_join/events").json()["items"]
        assert len(join_events) == 1
        assert join_events[0]["status"] == "dispatched"
        assert join_events[0]["run_id"] == by_entry["t_join"]["run_id"]
        assert [s["code"] for s in join_events[0]["securities"]] == [SEC_D.code]

        r_m_add = client.post(
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec_dict(SEC_A)]},
        )
        assert r_m_add.status_code == 200
        r_m_rem = client.request(
            "DELETE",
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec_dict(SEC_D)]},
        )
        assert r_m_rem.status_code == 200

        def four_runs_done():
            items = client.get(f"/api/workbench/workflows/{wid_listen}/runs").json()["items"]
            done = [r for r in items if r["status"] == "succeeded"]
            return done if len(done) == 4 else None

        _wait_until(four_runs_done, desc="manual add & remove runs")


def test_busy_event_queueing_live_data_reread_pause_ttl_and_restart_expiration(tmp_path) -> None:
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(
        clock,
        {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("20.00"),
            SEC_C: Decimal("15.00"),
            SEC_D: Decimal("30.00"),
        },
    )
    sources_cap = GatedSourcesCapability(clock, (SEC_A,))
    scheduler_wake = Event()

    with (
        _setup_workbench(tmp_path, clock, market_cap, sources_cap=sources_cap, scheduler_wake=scheduler_wake) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        wl = client.post("/api/workbench/watchlists", json={"name": "排队观察池", "lifetime": "permanent"}).json()
        wl_id = wl["watchlist_id"]
        wf = client.post("/api/workbench/workflows", json={"name": "忙时排队流"}).json()
        wid = wf["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "t_join",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "入池排队入口",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_id, "change": "joined"},
                        "run_seconds": 60,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                },
                {
                    "node_id": "src_gate",
                    "x": 200,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "memory_sources", "strategy_id": "s1"},
                },
                {
                    "node_id": "c_diff",
                    "x": 240,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "live_minus_entry",
                                "value": {"kind": "expression", "text": "DYNAINFO(7) - 入池价格"},
                                "unit": "yuan",
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e_start",
                    "kind": "start",
                    "source_node_id": "t_join",
                    "source_port_id": "start",
                    "target_node_id": "src_gate",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e_data",
                    "kind": "data",
                    "source_node_id": "t_join",
                    "source_port_id": "out",
                    "target_node_id": "c_diff",
                    "target_port_id": "in",
                },
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert saved.status_code == 200, saved.text
        assert client.post(f"/api/workbench/workflows/{wid}/entries/t_join/resume").status_code == 200

        sources_cap.gate.clear()
        sources_cap.entered.clear()
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_A)]},
            ).status_code
            == 200
        )
        assert sources_cap.entered.wait(timeout=5.0)

        clock.advance(5)
        event2_time = clock.now()
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_B)]},
            ).status_code
            == 200
        )

        evts = client.get(f"/api/workbench/workflows/{wid}/entries/t_join/events").json()["items"]
        queued_evts = [e for e in evts if e["status"] == "queued"]
        assert len(queued_evts) == 1
        assert [s["code"] for s in queued_evts[0]["securities"]] == [SEC_B.code]
        overview = client.get(f"/api/workbench/workflows/{wid}/entries").json()["items"][0]
        assert overview["queued_event_count"] == 1

        clock.advance(6)
        market_cap.prices[SEC_B] = Decimal("25.00")

        sources_cap.gate.set()

        def two_runs_succeeded():
            runs = client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]
            done = [r for r in runs if r["status"] == "succeeded"]
            return done if len(done) == 2 else None

        done_runs = _wait_until(two_runs_succeeded, desc="queued event drained")
        run2 = next(r for r in done_runs if r["event_id"] == queued_evts[0]["event_id"])
        assert datetime.fromisoformat(run2["event_time"]) == event2_time
        comp_members = client.get(f"/api/workbench/runs/{run2['run_id']}/nodes/c_diff/ports/out/members").json()[
            "items"
        ]
        assert len(comp_members) == 1
        assert Decimal(str(comp_members[0]["watchlist_snapshot"]["entry_price"])) == Decimal("20.00")
        live_delta = next(f for f in comp_members[0]["computed_fields"] if f["name"] == "live_minus_entry")
        assert abs(live_delta["value"] - 5.0) < 1e-6

        assert client.post(f"/api/workbench/workflows/{wid}/entries/t_join/pause").status_code == 200
        clock.advance(5)
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_C)]},
            ).status_code
            == 200
        )
        expired_pause = client.get(
            f"/api/workbench/workflows/{wid}/entries/t_join/events", params={"status": "expired"}
        ).json()["items"]
        assert len(expired_pause) == 1
        assert "暂停" in (expired_pause[0]["reason"] or "")

        assert client.post(f"/api/workbench/workflows/{wid}/entries/t_join/resume").status_code == 200
        clock.advance(1)
        sync_target = clock.now().isoformat()
        scheduler_wake.set()
        _wait_until(
            lambda: any(
                svc["service"] == "scheduler" and (svc.get("checked_at") or "") >= sync_target
                for svc in client.get("/api/workbench/status").json()
            ),
            desc="scheduler tick synchronized after resume",
        )
        assert len(client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]) == 2

        clock.set(datetime(2026, 11, 23, 9, 35, tzinfo=BEIJING))
        sources_cap.gate.clear()
        sources_cap.entered.clear()
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_D)]},
            ).status_code
            == 200
        )
        assert sources_cap.entered.wait(timeout=5.0)

        clock.advance(5)
        assert (
            client.request(
                "DELETE",
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_A)]},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_A)]},
            ).status_code
            == 200
        )
        queued_before_ttl = client.get(
            f"/api/workbench/workflows/{wid}/entries/t_join/events", params={"status": "queued"}
        ).json()["items"]
        assert len(queued_before_ttl) == 1

        clock.advance(70)
        sources_cap.gate.set()
        scheduler_wake.set()

        def ttl_expired():
            items = client.get(
                f"/api/workbench/workflows/{wid}/entries/t_join/events", params={"status": "expired"}
            ).json()["items"]
            return [e for e in items if e["event_id"] == queued_before_ttl[0]["event_id"]]

        ttl_hits = _wait_until(ttl_expired, desc="queued event expired by TTL")
        assert "过期" in (ttl_hits[0]["reason"] or "")
        assert ttl_hits[0]["run_id"] is None

        _wait_until(
            lambda: all(
                run["status"] != "running" for run in client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]
            ),
            desc="上一个交易日的在途轮次已结束",
        )
        sources_cap.pending = True
        sources_cap.entered.clear()
        clock.set(datetime(2026, 11, 24, 9, 35, tzinfo=BEIJING))
        scheduler_wake.set()
        assert (
            client.request(
                "DELETE",
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_B), _sec_dict(SEC_C)]},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_B)]},
            ).status_code
            == 200
        )
        assert sources_cap.entered.wait(timeout=5.0)

        clock.advance(2)
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec_dict(SEC_C)]},
            ).status_code
            == 200
        )
        queued_before_restart = client.get(
            f"/api/workbench/workflows/{wid}/entries/t_join/events", params={"status": "queued"}
        ).json()["items"]
        assert len(queued_before_restart) == 1
        restart_evt_id = queued_before_restart[0]["event_id"]
        runs_before_restart = len(client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"])

    with (
        _setup_workbench(tmp_path, clock, market_cap, sources_cap=sources_cap, init_dir=False) as app2,
        TestClient(
            app2,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client2,
    ):
        evts_after = client2.get(f"/api/workbench/workflows/{wid}/entries/t_join/events").json()["items"]
        restarted = next(e for e in evts_after if e["event_id"] == restart_evt_id)
        assert restarted["status"] == "expired"
        assert "重启" in (restarted["reason"] or "")
        assert restarted["run_id"] is None
        assert len(client2.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]) == runs_before_restart


def test_mutual_watchlist_write_anti_loop_and_high_frequency_guard(tmp_path) -> None:
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(
        clock,
        {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("20.00"),
            SEC_C: Decimal("15.00"),
            SEC_D: Decimal("30.00"),
        },
    )
    with (
        _setup_workbench(tmp_path, clock, market_cap) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        wl_a = client.post("/api/workbench/watchlists", json={"name": "甲池", "lifetime": "permanent"}).json()[
            "watchlist_id"
        ]
        wl_b = client.post("/api/workbench/watchlists", json={"name": "乙池", "lifetime": "permanent"}).json()[
            "watchlist_id"
        ]
        wf = client.post("/api/workbench/workflows", json={"name": "两池互写防循环流"}).json()
        wid = wf["workflow_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "e_a",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "甲池入池",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_a, "change": "joined"},
                    },
                },
                {
                    "node_id": "sec_b",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [_sec_dict(SEC_B)]},
                },
                {
                    "node_id": "write_b",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "watchlist_write", "watchlist_id": wl_b, "operation": "add"},
                },
                {
                    "node_id": "e_b",
                    "x": 0,
                    "y": 220,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "乙池入池",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_b, "change": "joined"},
                    },
                },
                {
                    "node_id": "sec_c",
                    "x": 200,
                    "y": 220,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [_sec_dict(SEC_C)]},
                },
                {
                    "node_id": "write_a",
                    "x": 400,
                    "y": 220,
                    "enabled": True,
                    "config": {"kind": "watchlist_write", "watchlist_id": wl_a, "operation": "add"},
                },
            ],
            "edges": [
                {
                    "edge_id": "ea1",
                    "kind": "start",
                    "source_node_id": "e_a",
                    "source_port_id": "start",
                    "target_node_id": "sec_b",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "ea2",
                    "kind": "data",
                    "source_node_id": "sec_b",
                    "source_port_id": "out",
                    "target_node_id": "write_b",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "eb1",
                    "kind": "start",
                    "source_node_id": "e_b",
                    "source_port_id": "start",
                    "target_node_id": "sec_c",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "eb2",
                    "kind": "data",
                    "source_node_id": "sec_c",
                    "source_port_id": "out",
                    "target_node_id": "write_a",
                    "target_port_id": "in",
                },
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert saved.status_code == 200, saved.text
        assert client.post(f"/api/workbench/workflows/{wid}/resume").status_code == 200

        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_a}/members",
                json={"securities": [_sec_dict(SEC_A)]},
            ).status_code
            == 200
        )

        def loop_blocked_visible():
            evts = client.get(
                f"/api/workbench/workflows/{wid}/entries/e_a/events", params={"status": "loop_blocked"}
            ).json()["items"]
            return evts if evts else None

        blocked = _wait_until(loop_blocked_visible, desc="mutual watchlist loop blocked")
        assert len(blocked) == 1
        assert blocked[0]["status"] == "loop_blocked"
        assert f"{wid}:e_a" in blocked[0]["chain_path"]
        assert f"{wid}:e_b" in blocked[0]["chain_path"]
        assert blocked[0]["chain_path"][-1] == f"{wid}:e_a"
        assert "防循环" in (blocked[0]["reason"] or "")

        def two_runs_finished():
            runs = client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]
            done = [r for r in runs if r["status"] == "succeeded"]
            return done if len(done) == 2 else None

        done = _wait_until(two_runs_finished, desc="e_a and e_b each ran once")
        assert sorted(r["entry_id"] for r in done) == ["e_a", "e_b"]
        entries_info = {e["entry_id"]: e for e in client.get(f"/api/workbench/workflows/{wid}/entries").json()["items"]}
        assert entries_info["e_a"]["loop_blocked_event_count"] == 1

        wl_c = client.post("/api/workbench/watchlists", json={"name": "高频池", "lifetime": "permanent"}).json()[
            "watchlist_id"
        ]
        wf_hf = client.post("/api/workbench/workflows", json={"name": "高频保护流"}).json()
        wid_hf = wf_hf["workflow_id"]
        hf_graph = {
            "nodes": [
                {
                    "node_id": "t_hf",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "高频入池",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_c, "change": "joined"},
                    },
                },
                {
                    "node_id": "tk",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "take", "count": 5},
                },
            ],
            "edges": [
                {
                    "edge_id": "ehf",
                    "kind": "data",
                    "source_node_id": "t_hf",
                    "source_port_id": "out",
                    "target_node_id": "tk",
                    "target_port_id": "in",
                }
            ],
        }
        assert (
            client.post(
                f"/api/workbench/workflows/{wid_hf}/revisions",
                json={"expected_revision_id": wf_hf["revision_id"], "graph": hf_graph},
            ).status_code
            == 200
        )
        assert client.post(f"/api/workbench/workflows/{wid_hf}/entries/t_hf/resume").status_code == 200

        for _ in range(22):
            assert (
                client.post(
                    f"/api/workbench/watchlists/{wl_c}/members",
                    json={"securities": [_sec_dict(SEC_A)]},
                ).status_code
                == 200
            )
            assert (
                client.request(
                    "DELETE",
                    f"/api/workbench/watchlists/{wl_c}/members",
                    json={"securities": [_sec_dict(SEC_A)]},
                ).status_code
                == 200
            )

        hf_blocked = client.get(
            f"/api/workbench/workflows/{wid_hf}/entries/t_hf/events", params={"status": "loop_blocked"}
        ).json()["items"]
        assert len(hf_blocked) >= 2
        assert "高频" in (hf_blocked[0]["reason"] or "")
        assert len(hf_blocked[0]["chain_path"]) >= 2


def test_live_order_events_all_kinds_dedup_unknown_and_zero_fill_avg_price(tmp_path) -> None:
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(clock, {SEC_A: Decimal("10.00"), SEC_B: Decimal("10.00")})

    class UnknownSendControl(Control):
        def send(self, request, gate) -> SendEvidence:
            gate.dispatch(lambda: self.commands.append(f"{request.side} {request.security.code}"))
            return SendEvidence("unknown", None, "发送后等待回执")

    control = UnknownSendControl(clock)
    control.available_cash = Decimal("100000.00")

    with (
        _setup_workbench(tmp_path, clock, market_cap, terminal_control=control) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        assert (
            client.put(
                "/api/workbench/account/fee-rule",
                json={
                    "commission_rate": "0.00025",
                    "minimum_commission": "5.00",
                    "transfer_fee_rate": "0.00001",
                    "stamp_tax_rate": "0.0005",
                    "etf_commission_rate": "0.00025",
                    "etf_minimum_commission": "5.00",
                },
            ).status_code
            == 200
        )
        assert client.post("/api/workbench/account/refresh").status_code == 200
        snap = client.get("/api/workbench/account").json()
        u1 = client.post(
            "/api/workbench/units",
            json={"name": "实盘一", "environment": "live", "max_holdings": 5},
        ).json()
        u1_id = u1["unit_id"]
        alloc = client.post(
            "/api/workbench/allocations",
            json={
                "unit_id": u1_id,
                "account_snapshot_id": snap["account_snapshot_id"],
                "cash": "50000.00",
                "lots": [],
            },
        )
        assert alloc.status_code == 200, alloc.text
        assert client.post(f"/api/workbench/allocations/{alloc.json()['allocation_id']}/confirm").status_code == 200

        wf = client.post("/api/workbench/workflows", json={"name": "实盘委托事件流"}).json()
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "t_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动下单", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "sec_a",
                    "x": 180,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [_sec_dict(SEC_A)]},
                },
                {
                    "node_id": "buy_a",
                    "x": 360,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [u1_id],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 400.0, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "confirmation": "manual",
                        },
                    },
                },
                {
                    "node_id": "e_each",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "每笔成交",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "each_fill",
                            "scope": "current_workflow",
                            "node_ids": ["buy_a"],
                            "side": "buy",
                        },
                    },
                },
                {
                    "node_id": "c_each",
                    "x": 200,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "fp",
                                "value": {"kind": "field", "namespace": "event", "field": "fill_price"},
                                "unit": "yuan",
                            },
                            {
                                "kind": "field",
                                "name": "fs",
                                "value": {"kind": "field", "namespace": "event", "field": "fill_shares"},
                                "unit": "shares",
                            },
                            {
                                "kind": "field",
                                "name": "fa",
                                "value": {"kind": "expression", "text": "本笔成交价 * 本笔成交股数"},
                                "unit": "yuan",
                            },
                        ],
                    },
                },
                {
                    "node_id": "e_first",
                    "x": 0,
                    "y": 240,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "首次成交",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "first_fill",
                            "scope": "current_workflow",
                            "side": "buy",
                        },
                    },
                },
                {"node_id": "tk_first", "x": 200, "y": 240, "enabled": True, "config": {"kind": "take", "count": 5}},
                {
                    "node_id": "e_all",
                    "x": 0,
                    "y": 340,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "全部成交",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "all_filled",
                            "scope": "current_workflow",
                        },
                    },
                },
                {
                    "node_id": "c_all",
                    "x": 200,
                    "y": 340,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "cum_s",
                                "value": {"kind": "field", "namespace": "event", "field": "cumulative_filled_shares"},
                                "unit": "shares",
                            },
                            {
                                "kind": "field",
                                "name": "cum_a",
                                "value": {"kind": "field", "namespace": "event", "field": "cumulative_filled_amount"},
                                "unit": "yuan",
                            },
                            {
                                "kind": "field",
                                "name": "avg_p",
                                "value": {"kind": "expression", "text": "累计成交金额 / 累计成交股数"},
                                "unit": "yuan",
                            },
                        ],
                    },
                },
                {
                    "node_id": "e_cancel",
                    "x": 0,
                    "y": 440,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "已撤余量",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "cancelled_remainder",
                            "scope": "current_workflow",
                        },
                    },
                },
                {
                    "node_id": "c_cancel",
                    "x": 200,
                    "y": 440,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "avg_p",
                                "value": {"kind": "expression", "text": "累计成交金额 / 累计成交股数"},
                                "unit": "yuan",
                            }
                        ],
                    },
                },
                {
                    "node_id": "e_rej",
                    "x": 0,
                    "y": 540,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "拒单未发",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "rejected_or_unsent",
                            "scope": "current_workflow",
                        },
                    },
                },
                {
                    "node_id": "c_rej",
                    "x": 200,
                    "y": 540,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "avg_p",
                                "value": {"kind": "expression", "text": "累计成交金额 / 累计成交股数"},
                                "unit": "yuan",
                            }
                        ],
                    },
                },
                {
                    "node_id": "e_any",
                    "x": 0,
                    "y": 640,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "任意终结",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "any_terminal",
                            "scope": "current_workflow",
                        },
                    },
                },
                {"node_id": "tk_any", "x": 200, "y": 640, "enabled": True, "config": {"kind": "take", "count": 5}},
            ],
            "edges": [
                {
                    "edge_id": "ed1",
                    "kind": "start",
                    "source_node_id": "t_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_a",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "ed2",
                    "kind": "data",
                    "source_node_id": "sec_a",
                    "source_port_id": "out",
                    "target_node_id": "buy_a",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "ed3",
                    "kind": "data",
                    "source_node_id": "e_each",
                    "source_port_id": "out",
                    "target_node_id": "c_each",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "ed4",
                    "kind": "data",
                    "source_node_id": "e_first",
                    "source_port_id": "out",
                    "target_node_id": "tk_first",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "ed5",
                    "kind": "data",
                    "source_node_id": "e_all",
                    "source_port_id": "out",
                    "target_node_id": "c_all",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "ed6",
                    "kind": "data",
                    "source_node_id": "e_cancel",
                    "source_port_id": "out",
                    "target_node_id": "c_cancel",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "ed7",
                    "kind": "data",
                    "source_node_id": "e_rej",
                    "source_port_id": "out",
                    "target_node_id": "c_rej",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "ed8",
                    "kind": "data",
                    "source_node_id": "e_any",
                    "source_port_id": "out",
                    "target_node_id": "tk_any",
                    "target_port_id": "in",
                },
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert saved.status_code == 200, saved.text
        rev_id = saved.json()["revision_id"]
        assert client.post(f"/api/workbench/workflows/{wid}/resume").status_code == 200
        assert (
            client.put(
                f"/api/workbench/workflows/{wid}/entries/t_buy/authorization",
                json={"environment": "live", "authorized": True},
            ).status_code
            == 200
        )

        wf2 = client.post("/api/workbench/workflows", json={"name": "跨工作流范围检验"}).json()
        wid2 = wf2["workflow_id"]
        g2 = {
            "nodes": [
                {
                    "node_id": "e_cur_other",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "仅本图",
                        "schedule": {"mode": "order_event", "event_kind": "each_fill", "scope": "current_workflow"},
                    },
                },
                {"node_id": "tk1", "x": 200, "y": 0, "enabled": True, "config": {"kind": "take", "count": 5}},
                {
                    "node_id": "e_units",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "按单元监听",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "each_fill",
                            "scope": "units",
                            "unit_ids": [u1_id],
                            "side": "buy",
                        },
                    },
                },
                {"node_id": "tk2", "x": 200, "y": 140, "enabled": True, "config": {"kind": "take", "count": 5}},
            ],
            "edges": [
                {
                    "edge_id": "x1",
                    "kind": "data",
                    "source_node_id": "e_cur_other",
                    "source_port_id": "out",
                    "target_node_id": "tk1",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "x2",
                    "kind": "data",
                    "source_node_id": "e_units",
                    "source_port_id": "out",
                    "target_node_id": "tk2",
                    "target_port_id": "in",
                },
            ],
        }
        assert (
            client.post(
                f"/api/workbench/workflows/{wid2}/revisions",
                json={"expected_revision_id": wf2["revision_id"], "graph": g2},
            ).status_code
            == 200
        )
        assert client.post(f"/api/workbench/workflows/{wid2}/resume").status_code == 200

        def _create_order(key: str) -> str:
            run_resp = client.post(
                f"/api/workbench/workflows/{wid}/entries/t_buy/runs",
                json={"revision_id": rev_id},
                headers={"Idempotency-Key": key},
            )
            assert run_resp.status_code == 200, run_resp.text
            run_id = run_resp.json()["run_id"]
            _wait_until(
                lambda: client.get(f"/api/workbench/runs/{run_id}").json()["status"] == "succeeded",
                desc=f"run {key}",
            )
            plans = client.get("/api/workbench/plans", params={"status": "pending"}).json()["items"]
            assert len(plans) == 1
            conf = client.post(f"/api/workbench/plans/{plans[0]['plan_id']}/confirm")
            assert conf.status_code == 200, conf.text
            return conf.json()["order_id"]

        order1 = _create_order("order-1")
        clock.advance(1)
        assert (
            client.post(
                f"/api/workbench/orders/{order1}/evidence",
                json={
                    "evidence_id": "ev-unknown-1",
                    "order_id": order1,
                    "external_order_id": None,
                    "trading_date": NOW.date().isoformat(),
                    "observed_at": clock.now().isoformat(),
                    "source_reference": "unknown-check",
                    "fact": "unknown",
                    "cumulative_shares": None,
                    "cancelled_shares": None,
                    "fills": [],
                },
                headers={"Idempotency-Key": "ev-unknown-1"},
            ).status_code
            == 200
        )
        assert client.get(f"/api/workbench/workflows/{wid}/entries/e_any/events").json()["items"] == []

        clock.advance(1)
        assert (
            client.post(
                f"/api/workbench/orders/{order1}/evidence",
                json={
                    "evidence_id": "ev-fill-1",
                    "order_id": order1,
                    "external_order_id": "EXT-1",
                    "trading_date": NOW.date().isoformat(),
                    "observed_at": clock.now().isoformat(),
                    "source_reference": "fill-1",
                    "fact": "accepted",
                    "cumulative_shares": 100,
                    "cancelled_shares": None,
                    "cumulative_amount": "980.00",
                    "fills": [
                        {
                            "fill_id": "F1",
                            "order_id": order1,
                            "external_order_id": "EXT-1",
                            "trading_date": NOW.date().isoformat(),
                            "shares": 100,
                            "amount": "980.00",
                        }
                    ],
                },
                headers={"Idempotency-Key": "ev-fill-1"},
            ).status_code
            == 200
        )

        def _entry_runs(target_wid: str, entry_id: str) -> list[dict[str, Any]]:
            return [
                r
                for r in client.get(f"/api/workbench/workflows/{target_wid}/runs").json()["items"]
                if r["entry_id"] == entry_id and r["status"] != "running"
            ]

        r_each_1 = _wait_until(lambda: _entry_runs(wid, "e_each") or None, desc="e_each fill 1")
        _wait_until(lambda: _entry_runs(wid, "e_first") or None, desc="e_first fill 1")
        _wait_until(lambda: _entry_runs(wid2, "e_units") or None, desc="wf2 units fill 1")
        assert _entry_runs(wid2, "e_cur_other") == []

        c_each_m = client.get(f"/api/workbench/runs/{r_each_1[0]['run_id']}/nodes/c_each/ports/out/members").json()[
            "items"
        ]
        vals_1 = {f["name"]: f["value"] for f in c_each_m[0]["computed_fields"]}
        assert abs(vals_1["fp"] - 9.8) < 1e-6
        assert abs(vals_1["fs"] - 100.0) < 1e-6
        assert abs(vals_1["fa"] - 980.0) < 1e-6

        clock.advance(1)
        assert (
            client.post(
                f"/api/workbench/orders/{order1}/evidence",
                json={
                    "evidence_id": "ev-fill-1-dup",
                    "order_id": order1,
                    "external_order_id": "EXT-1",
                    "trading_date": NOW.date().isoformat(),
                    "observed_at": clock.now().isoformat(),
                    "source_reference": "fill-1-dup",
                    "fact": "accepted",
                    "cumulative_shares": 100,
                    "cancelled_shares": None,
                    "cumulative_amount": "980.00",
                    "fills": [
                        {
                            "fill_id": "F1",
                            "order_id": order1,
                            "external_order_id": "EXT-1",
                            "trading_date": NOW.date().isoformat(),
                            "shares": 100,
                            "amount": "980.00",
                        }
                    ],
                },
                headers={"Idempotency-Key": "ev-fill-1-dup"},
            ).status_code
            == 200
        )
        each_evts = client.get(f"/api/workbench/workflows/{wid}/entries/e_each/events").json()["items"]
        assert len(each_evts) == 1
        assert each_evts[0]["dedup_count"] >= 1
        assert len(_entry_runs(wid, "e_each")) == 1

        clock.advance(1)
        assert (
            client.post(
                f"/api/workbench/orders/{order1}/evidence",
                json={
                    "evidence_id": "ev-fill-2",
                    "order_id": order1,
                    "external_order_id": "EXT-1",
                    "trading_date": NOW.date().isoformat(),
                    "observed_at": clock.now().isoformat(),
                    "source_reference": "fill-2",
                    "fact": "filled",
                    "cumulative_shares": 400,
                    "cancelled_shares": None,
                    "cumulative_amount": "3980.00",
                    "fills": [
                        {
                            "fill_id": "F2",
                            "order_id": order1,
                            "external_order_id": "EXT-1",
                            "trading_date": NOW.date().isoformat(),
                            "shares": 300,
                            "amount": "3000.00",
                        }
                    ],
                },
                headers={"Idempotency-Key": "ev-fill-2"},
            ).status_code
            == 200
        )
        r_each_2 = _wait_until(
            lambda: _entry_runs(wid, "e_each") if len(_entry_runs(wid, "e_each")) == 2 else None,
            desc="e_each fill 2 fresh chain",
        )
        assert len({r["chain_id"] for r in r_each_2}) == 2
        assert len(_entry_runs(wid, "e_first")) == 1

        r_all = _wait_until(lambda: _entry_runs(wid, "e_all") or None, desc="e_all terminal")
        _wait_until(lambda: _entry_runs(wid, "e_any") or None, desc="e_any terminal 1")
        c_all_m = client.get(f"/api/workbench/runs/{r_all[0]['run_id']}/nodes/c_all/ports/out/members").json()["items"]
        vals_all = {f["name"]: f["value"] for f in c_all_m[0]["computed_fields"]}
        assert abs(vals_all["cum_s"] - 400.0) < 1e-6
        assert abs(vals_all["cum_a"] - 3980.0) < 1e-6
        assert abs(vals_all["avg_p"] - 9.95) < 1e-6

        order2 = _create_order("order-2")
        clock.advance(1)
        assert (
            client.post(
                f"/api/workbench/orders/{order2}/evidence",
                json={
                    "evidence_id": "ev-rej-2",
                    "order_id": order2,
                    "external_order_id": "EXT-2",
                    "trading_date": NOW.date().isoformat(),
                    "observed_at": clock.now().isoformat(),
                    "source_reference": "rej-2",
                    "fact": "rejected",
                    "cumulative_shares": None,
                    "cancelled_shares": None,
                    "fills": [],
                },
                headers={"Idempotency-Key": "ev-rej-2"},
            ).status_code
            == 200
        )
        r_rej = _wait_until(lambda: _entry_runs(wid, "e_rej") or None, desc="e_rej terminal")
        _wait_until(
            lambda: _entry_runs(wid, "e_any") if len(_entry_runs(wid, "e_any")) == 2 else None,
            desc="e_any terminal 2",
        )
        rej_trig_members = client.get(f"/api/workbench/runs/{r_rej[0]['run_id']}/nodes/e_rej/ports/out/members").json()[
            "items"
        ]
        assert rej_trig_members[0]["order_event"]["average_fill_price"] is None
        rej_comp_members = client.get(f"/api/workbench/runs/{r_rej[0]['run_id']}/nodes/c_rej/ports/out/members").json()[
            "items"
        ]
        assert len(rej_comp_members) == 1
        avg_field = next(f for f in rej_comp_members[0]["computed_fields"] if f["name"] == "avg_p")
        assert avg_field["value"] is None
        assert avg_field["problem"]["code"] == "division_by_zero"

        order3 = _create_order("order-3")
        clock.advance(1)
        assert (
            client.post(
                f"/api/workbench/orders/{order3}/evidence",
                json={
                    "evidence_id": "ev-cancel-3",
                    "order_id": order3,
                    "external_order_id": "EXT-3",
                    "trading_date": NOW.date().isoformat(),
                    "observed_at": clock.now().isoformat(),
                    "source_reference": "cancel-3",
                    "fact": "remainder_cancelled",
                    "cumulative_shares": 100,
                    "cumulative_amount": "1000.00",
                    "cancelled_shares": 300,
                    "fills": [
                        {
                            "fill_id": "F3",
                            "order_id": order3,
                            "external_order_id": "EXT-3",
                            "trading_date": NOW.date().isoformat(),
                            "shares": 100,
                            "amount": "1000.00",
                        }
                    ],
                },
                headers={"Idempotency-Key": "ev-cancel-3"},
            ).status_code
            == 200
        )
        r_cancel = _wait_until(lambda: _entry_runs(wid, "e_cancel") or None, desc="e_cancel terminal")
        _wait_until(
            lambda: _entry_runs(wid, "e_any") if len(_entry_runs(wid, "e_any")) == 3 else None,
            desc="e_any terminal 3",
        )
        c_cancel_m = client.get(f"/api/workbench/runs/{r_cancel[0]['run_id']}/nodes/c_cancel/ports/out/members").json()[
            "items"
        ]
        assert abs(c_cancel_m[0]["computed_fields"][0]["value"] - 10.0) < 1e-6


def test_simulated_order_events_partial_fill_and_cancel(tmp_path) -> None:
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(clock, {SEC_A: Decimal("10.00")})
    scheduler_wake = Event()

    with (
        _setup_workbench(tmp_path, clock, market_cap, scheduler_wake=scheduler_wake) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        sim = client.post(
            "/api/workbench/units",
            json={"name": "模拟一", "environment": "simulated", "initial_cash": "100000.00", "max_holdings": 5},
        ).json()
        sim_id = sim["unit_id"]

        wf = client.post("/api/workbench/workflows", json={"name": "模拟委托事件流"}).json()
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "t_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动模拟买入", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "sec_a",
                    "x": 180,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [_sec_dict(SEC_A)]},
                },
                {
                    "node_id": "buy_sim",
                    "x": 360,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_id],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 400.0, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "confirmation": "manual",
                        },
                    },
                },
                {
                    "node_id": "e_fill",
                    "x": 0,
                    "y": 140,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "模拟逐笔成交",
                        "schedule": {"mode": "order_event", "event_kind": "each_fill", "scope": "current_workflow"},
                    },
                },
                {"node_id": "tk_fill", "x": 200, "y": 140, "enabled": True, "config": {"kind": "take", "count": 5}},
                {
                    "node_id": "e_cancel",
                    "x": 0,
                    "y": 260,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "模拟已撤余量",
                        "schedule": {
                            "mode": "order_event",
                            "event_kind": "cancelled_remainder",
                            "scope": "current_workflow",
                        },
                    },
                },
                {"node_id": "tk_cancel", "x": 200, "y": 260, "enabled": True, "config": {"kind": "take", "count": 5}},
            ],
            "edges": [
                {
                    "edge_id": "s1",
                    "kind": "start",
                    "source_node_id": "t_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_a",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "s2",
                    "kind": "data",
                    "source_node_id": "sec_a",
                    "source_port_id": "out",
                    "target_node_id": "buy_sim",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "s3",
                    "kind": "data",
                    "source_node_id": "e_fill",
                    "source_port_id": "out",
                    "target_node_id": "tk_fill",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "s4",
                    "kind": "data",
                    "source_node_id": "e_cancel",
                    "source_port_id": "out",
                    "target_node_id": "tk_cancel",
                    "target_port_id": "in",
                },
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert saved.status_code == 200, saved.text
        rev_id = saved.json()["revision_id"]
        assert client.post(f"/api/workbench/workflows/{wid}/resume").status_code == 200
        assert (
            client.put(
                f"/api/workbench/workflows/{wid}/entries/t_buy/authorization",
                json={"environment": "simulated", "authorized": True},
            ).status_code
            == 200
        )

        market_cap.custom_asks[SEC_A] = (BookLevel(1, Decimal("10.05"), Decimal(1000)),)

        run_id = client.post(
            f"/api/workbench/workflows/{wid}/entries/t_buy/runs",
            json={"revision_id": rev_id},
            headers={"Idempotency-Key": "sim-buy-1"},
        ).json()["run_id"]
        _wait_until(
            lambda: client.get(f"/api/workbench/runs/{run_id}").json()["status"] == "succeeded",
            desc="sim buy run",
        )
        plans = client.get("/api/workbench/plans", params={"status": "pending"}).json()["items"]
        assert len(plans) == 1
        order = client.post(f"/api/workbench/plans/{plans[0]['plan_id']}/confirm").json()
        order_id = order["order_id"]

        market_cap.custom_asks[SEC_A] = (BookLevel(1, Decimal("10.00"), Decimal(100)),)
        clock.advance(6)
        scheduler_wake.set()

        def _entry_runs(entry_id: str) -> list[dict[str, Any]]:
            return [
                r
                for r in client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]
                if r["entry_id"] == entry_id and r["status"] == "succeeded"
            ]

        r_fill = _wait_until(lambda: _entry_runs("e_fill") or None, desc="sim partial fill event")
        fill_members = client.get(f"/api/workbench/runs/{r_fill[0]['run_id']}/nodes/e_fill/ports/out/members").json()[
            "items"
        ]
        assert fill_members[0]["order_event"]["fill_shares"] == 100
        assert Decimal(str(fill_members[0]["order_event"]["fill_price"])) == Decimal("10.00")

        clock.advance(1)
        cancel_resp = client.post(
            f"/api/workbench/orders/{order_id}/cancel",
            headers={"Idempotency-Key": "sim-cancel-1"},
        )
        assert cancel_resp.status_code == 200, cancel_resp.text

        r_cancel = _wait_until(lambda: _entry_runs("e_cancel") or None, desc="sim cancel remainder event")
        cancel_members = client.get(
            f"/api/workbench/runs/{r_cancel[0]['run_id']}/nodes/e_cancel/ports/out/members"
        ).json()["items"]
        assert cancel_members[0]["order_event"]["cumulative_filled_shares"] == 100
        assert Decimal(str(cancel_members[0]["order_event"]["average_fill_price"])) == Decimal("10.00")


def test_watchlist_event_respects_optional_trigger_windows(tmp_path) -> None:
    clock = FakeClock(datetime(2026, 11, 20, 14, 57, 10, tzinfo=BEIJING))
    market_cap = MemoryMarketCapability(
        clock,
        {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("20.00"),
        },
    )
    with (
        _setup_workbench(tmp_path, clock, market_cap) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        wl = client.post("/api/workbench/watchlists", json={"name": "窗口事件池", "lifetime": "permanent"}).json()
        wl_id = wl["watchlist_id"]

        wf = client.post("/api/workbench/workflows", json={"name": "限窗股票池监听"}).json()
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "t_join",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "仅连续竞价监听",
                        "schedule": {
                            "mode": "watchlist_event",
                            "watchlist_id": wl_id,
                            "change": "joined",
                            "windows": [
                                {"start": "09:30:00", "end": "11:30:00"},
                                {"start": "13:00:00", "end": "14:57:00"},
                            ],
                        },
                    },
                },
                {
                    "node_id": "take_out",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "take", "count": 10},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "data",
                    "source_node_id": "t_join",
                    "source_port_id": "out",
                    "target_node_id": "take_out",
                    "target_port_id": "in",
                },
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert saved.status_code == 200, saved.text
        assert client.post(f"/api/workbench/workflows/{wid}/resume").status_code == 200

        r_out = client.post(
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec_dict(SEC_A)]},
        )
        assert r_out.status_code == 200
        events_out = client.get(f"/api/workbench/workflows/{wid}/entries/t_join/events").json()["items"]
        assert len(events_out) == 1
        assert events_out[0]["status"] == "expired"
        assert "窗口" in (events_out[0]["reason"] or "")
        assert client.get(f"/api/workbench/workflows/{wid}/runs").json()["total"] == 0

        clock.set(datetime(2026, 11, 20, 14, 56, 30, tzinfo=BEIJING))
        r_in = client.post(
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec_dict(SEC_B)]},
        )
        assert r_in.status_code == 200
        runs = _wait_until(
            lambda: (
                [
                    r
                    for r in client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"]
                    if r["entry_id"] == "t_join" and r["status"] == "succeeded"
                ]
                or None
            ),
            desc="watchlist event inside trigger window",
        )
        assert len(runs) == 1
