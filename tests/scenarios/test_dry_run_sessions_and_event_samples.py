from contextlib import contextmanager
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

from tests.support.terminal_fake import Control, OfflinePlugin, offline_descriptor
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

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


class MemoryMarketCapability(MarketCapability):
    def __init__(self, clock: Clock, prices: dict[Security, Decimal | None]) -> None:
        self._clock = clock
        self.prices = dict(prices)
        self.change_rates: dict[Security, Decimal] = {}

    def _quote_for(self, security: Security) -> Quote:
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
            change_rate=self.change_rates.get(security, Decimal("0.0204")),
            bids=(BookLevel(1, price, Decimal(10000)),),
            asks=(BookLevel(1, price, Decimal(10000)),),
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


class BatchSourcesCapability(SourcesCapability):
    def __init__(self, clock: Clock, batches: dict[str, list[SourceObservation]]) -> None:
        self._clock = clock
        self.batches = {k: list(v) for k, v in batches.items()}
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return tuple(SourceStrategy(sid, f"策略 {sid}") for sid in self.batches)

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
        del trading_date, as_of, deadline, mode, stop
        self.calls.append((strategy_id, tuple(m.security.code for m in observed)))
        queue = self.batches[strategy_id]
        obs = queue.pop(0) if len(queue) > 1 else queue[0]
        now = self._clock.now()
        return replace(obs, received_at=now, available_at=now if obs.status == "complete" else None)


def _make_sources_plugin(capability: BatchSourcesCapability) -> PluginDescriptor:
    class MemorySourcesPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: BatchSourcesCapability | None = None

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


@contextmanager
def _open_env(
    tmp_path,
    *,
    prices: dict[Security, Decimal | None] | None = None,
    source_batches: dict[str, list[SourceObservation]] | None = None,
    scheduler_wake: Event | None = None,
):
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(
        clock,
        prices
        if prices is not None
        else {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("10.00"),
            SEC_C: Decimal("20.00"),
            SEC_D: Decimal("30.00"),
        },
    )
    sources_cap = BatchSourcesCapability(
        clock,
        source_batches
        if source_batches is not None
        else {
            "s1": [SourceObservation(status="complete", members=(SEC_A, SEC_B), received_at=NOW)],
            "s2": [SourceObservation(status="complete", members=(SEC_B, SEC_C), received_at=NOW)],
        },
    )
    control = Control(clock)
    data_dir = tmp_path / "wb"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("memory_market", {})
    settings.set_single_selection("market", "memory_market")
    settings.save_plugin_config("xiadan", {"path": str(data_dir / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection("terminal", "xiadan")
    settings.save_plugin_config("memory_sources", {})
    settings.set_multiple_selection("sources", ("memory_sources",))

    class BoundTerminalPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(
                _make_market_plugin(market_cap),
                _make_sources_plugin(sources_cap),
                offline_descriptor(BoundTerminalPlugin),
            ),
            synchronous="OFF",
            scheduler_wake=scheduler_wake,
        ) as app,
        TestClient(
            app,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 5000),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        yield client, clock, market_cap, sources_cap, control


def _sec(s: Security) -> dict[str, Any]:
    return {"market": s.market, "code": s.code, "name": s.name}


def _manual_trigger(node_id: str, name: str = "手动入口") -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": name,
        "x": 0.0,
        "y": 0.0,
        "enabled": True,
        "config": {
            "kind": "trigger",
            "name": name,
            "schedule": {"mode": "manual"},
            "run_seconds": 300,
            "result_seconds": 120,
            "plan_seconds": 300,
        },
    }


def _securities_node(node_id: str, secs: tuple[Security, ...], name: str = "指定股票") -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": name,
        "x": 160.0,
        "y": 0.0,
        "enabled": True,
        "config": {
            "kind": "securities",
            "securities": [_sec(s) for s in secs],
        },
    }


def _edge(eid: str, src: str, sp: str, dst: str, dp: str, kind: str = "data") -> dict[str, Any]:
    return {
        "edge_id": eid,
        "source_node_id": src,
        "source_port_id": sp,
        "target_node_id": dst,
        "target_port_id": dp,
        "kind": kind,
    }


def _route_price_gt(
    node_id: str,
    threshold: float,
    *,
    port_id: str = "r1",
    confirmation: dict[str, Any] | None = None,
    pass_mode: str = "every_match",
) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": "价格筛选",
        "x": 320.0,
        "y": 0.0,
        "enabled": True,
        "config": {
            "kind": "route",
            "match_mode": "exclusive",
            "show_other": True,
            "show_incomputable": False,
            "unit_ids": [],
            "rules": [
                {
                    "port_id": port_id,
                    "name": "达标",
                    "condition": {
                        "combine": "all",
                        "items": [
                            {
                                "kind": "compare",
                                "left": {"kind": "field", "namespace": "market", "field": "last"},
                                "comparison": {
                                    "operator": "gt",
                                    "threshold": {"kind": "constant", "value": threshold, "unit": "yuan"},
                                },
                            }
                        ],
                    },
                    "confirmation": confirmation or {"mode": "immediate", "count": 1, "seconds": 0},
                    "pass_mode": pass_mode,
                }
            ],
        },
    }


def test_partial_dry_run_validates_only_target_and_dependencies_and_selects_entry(tmp_path) -> None:
    with _open_env(tmp_path) as (client, _clock, _market, _sources, _control):
        wf = client.post("/api/workbench/workflows", json={"name": "试运行局部调试"}).json()
        wid = wf["workflow_id"]

        broken_downstream_graph = {
            "nodes": [
                _manual_trigger("t1", "主入口"),
                _securities_node("sec1", (SEC_A, SEC_B)),
                _route_price_gt("flt1", 50.0),
                {
                    "node_id": "tr_broken",
                    "name": "未配置买入",
                    "x": 480.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "counterparty", "rank": 1, "offset_mode": "none", "offset_value": "0"},
                            "confirmation": "manual",
                            "shortage_policy": "best_effort",
                        },
                    },
                },
            ],
            "edges": [
                _edge("e1", "t1", "start", "sec1", "start", "start"),
                _edge("e2", "sec1", "out", "flt1", "in", "data"),
                _edge("e3", "flt1", "r1", "tr_broken", "in", "data"),
            ],
        }

        resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={
                "graph": broken_downstream_graph,
                "source_kind": "draft",
                "session_id": "sess-1",
                "target_node_id": "flt1",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["source_kind"] == "draft"
        assert body["mode"] == "single"
        assert len(body["reports"]) == 1
        rep = body["reports"][0]
        assert rep["entry_id"] == "t1"
        assert rep["target_node_id"] == "flt1"
        assert rep["status"] == "succeeded"
        assert rep["fetched_at"] == NOW.isoformat()
        assert "tr_broken" not in rep["covered_node_ids"]
        flt_res = next(nr for nr in rep["node_results"] if nr["node_id"] == "flt1")
        r1_port = next(p for p in flt_res["ports"] if p["port_id"] == "r1")
        other_port = next(p for p in flt_res["ports"] if p["port_id"] == "other")
        assert r1_port["total"] == 1
        assert other_port["total"] == 1
        flt_ports = {pm["port_id"]: pm for pm in rep["port_members"]["flt1"]}
        assert [m["subject"]["code"] for m in flt_ports["r1"]["members"]] == ["600519"]
        assert [m["subject"]["code"] for m in flt_ports["other"]["members"]] == ["000001"]

        broken_join_graph = {
            "nodes": [
                _manual_trigger("t1"),
                _securities_node("sec1", (SEC_A,)),
                {
                    "node_id": "join1",
                    "name": "未接全汇合",
                    "x": 320.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {"kind": "set", "operation": "union"},
                },
            ],
            "edges": [
                _edge("e1", "t1", "start", "sec1", "start", "start"),
                _edge("e2", "sec1", "out", "join1", "in", "data"),
            ],
        }
        resp_bad_join = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={
                "graph": broken_join_graph,
                "source_kind": "draft",
                "session_id": "sess-1",
                "target_node_id": "join1",
            },
        )
        assert resp_bad_join.status_code == 422
        assert resp_bad_join.json()["code"] == "invalid"

        shared_graph = {
            "nodes": [
                _manual_trigger("t1", "入口一"),
                _manual_trigger("t2", "入口二"),
                _securities_node("sec1", (SEC_A, SEC_B)),
                _route_price_gt("flt1", 50.0),
            ],
            "edges": [
                _edge("e1", "t1", "start", "sec1", "start", "start"),
                _edge("e2", "t2", "start", "sec1", "start", "start"),
                _edge("e3", "sec1", "out", "flt1", "in", "data"),
            ],
        }
        resp_ambig = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={
                "graph": shared_graph,
                "source_kind": "draft",
                "session_id": "sess-1",
                "target_node_id": "flt1",
            },
        )
        assert resp_ambig.status_code == 422
        assert resp_ambig.json()["code"] == "invalid"
        resp_chosen = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={
                "graph": shared_graph,
                "source_kind": "draft",
                "session_id": "sess-1",
                "entry_id": "t2",
                "target_node_id": "flt1",
            },
        )
        assert resp_chosen.status_code == 200, resp_chosen.text
        assert resp_chosen.json()["reports"][0]["entry_id"] == "t2"

        runs = client.get(f"/api/workbench/workflows/{wid}/runs").json()
        assert runs["total"] == 0


def test_continuous_session_ephemeral_watchlist_condition_history_source_progress_and_reset(tmp_path) -> None:
    wake = Event()
    batches = {
        "s1": [
            SourceObservation(status="pending", members=(SEC_A,), received_at=NOW),
            SourceObservation(status="complete", members=(SEC_A, SEC_B), received_at=NOW),
            SourceObservation(status="complete", members=(SEC_A, SEC_B), received_at=NOW),
        ]
    }
    with _open_env(tmp_path, source_batches=batches, scheduler_wake=wake) as (
        client,
        clock,
        _market,
        sources_cap,
        _control,
    ):
        wl = client.post("/api/workbench/watchlists", json={"name": "试运行观察池", "lifetime": "trading_day"}).json()
        wl_id = wl["watchlist_id"]

        listener_wf = client.post("/api/workbench/workflows", json={"name": "正式监听工作流"}).json()
        listener_wid = listener_wf["workflow_id"]
        listener_graph = {
            "nodes": [
                {
                    "node_id": "t_ev",
                    "name": "入池监听",
                    "x": 0.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "入池监听",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_id, "change": "joined"},
                        "run_seconds": 300,
                        "result_seconds": 120,
                        "plan_seconds": 300,
                    },
                },
                _route_price_gt("flt_ev", 10.0),
            ],
            "edges": [_edge("e_ev", "t_ev", "out", "flt_ev", "in", "data")],
        }
        save_listener = client.post(
            f"/api/workbench/workflows/{listener_wid}/revisions",
            json={"expected_revision_id": listener_wf["revision_id"], "graph": listener_graph},
        )
        assert save_listener.status_code == 200, save_listener.text
        client.post(f"/api/workbench/workflows/{listener_wid}/entries/t_ev/resume")

        wf = client.post("/api/workbench/workflows", json={"name": "连续调试工作流"}).json()
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                _manual_trigger("t_write", "选股入池"),
                {
                    "node_id": "src1",
                    "name": "选股来源",
                    "x": 160.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "memory_sources", "strategy_id": "s1"},
                },
                {
                    "node_id": "wl_w",
                    "name": "覆盖观察池",
                    "x": 320.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_id,
                        "operation": "replace",
                        "update_existing": False,
                        "capture_fields": [],
                    },
                },
                _manual_trigger("t_read", "盘中跟踪"),
                {
                    "node_id": "wl_r",
                    "name": "读取观察池",
                    "x": 160.0,
                    "y": 160.0,
                    "enabled": True,
                    "config": {"kind": "watchlist", "watchlist_id": wl_id},
                },
                _route_price_gt(
                    "flt_3x",
                    50.0,
                    port_id="pass3",
                    confirmation={"mode": "consecutive_count", "count": 3, "seconds": 0},
                    pass_mode="first_match",
                ),
            ],
            "edges": [
                _edge("e1", "t_write", "start", "src1", "start", "start"),
                _edge("e2", "src1", "out", "wl_w", "in", "data"),
                _edge("e3", "t_read", "start", "wl_r", "start", "start"),
                _edge("e4", "wl_r", "out", "flt_3x", "in", "data"),
            ],
        }

        r_pending = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "draft", "session_id": "sess-cont", "entry_id": "t_write"},
        )
        assert r_pending.status_code == 200, r_pending.text
        rep_p = r_pending.json()["reports"][0]
        src_res_p = next(nr for nr in rep_p["node_results"] if nr["node_id"] == "src1")
        assert src_res_p["status"] == "waiting"
        assert sources_cap.calls[-1] == ("s1", ())

        clock.advance(5)
        r_done = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "draft", "session_id": "sess-cont", "entry_id": "t_write"},
        )
        assert r_done.status_code == 200, r_done.text
        rep_d = r_done.json()["reports"][0]
        assert rep_d["status"] == "succeeded"
        assert rep_d["ephemeral_state_updated"] is True
        assert sources_cap.calls[-1] == ("s1", ("600519",))
        assert len(rep_d["watchlist_diffs"]) == 1
        assert [m["security"]["code"] for m in rep_d["watchlist_diffs"][0]["joined"]] == ["600519", "000001"]

        wake.set()
        formal_wl = client.get(f"/api/workbench/watchlists/{wl_id}").json()
        assert formal_wl["members"] == []
        listener_events = client.get(f"/api/workbench/workflows/{listener_wid}/entries/t_ev/events").json()
        assert listener_events["total"] == 0

        passed_counts: list[int] = []
        for _ in range(4):
            clock.advance(10)
            r_read = client.post(
                f"/api/workbench/workflows/{wid}/dry-run",
                json={"graph": graph, "source_kind": "draft", "session_id": "sess-cont", "entry_id": "t_read"},
            )
            assert r_read.status_code == 200, r_read.text
            rep_r = r_read.json()["reports"][0]
            flt_r = next(nr for nr in rep_r["node_results"] if nr["node_id"] == "flt_3x")
            pass_port = next(p for p in flt_r["ports"] if p["port_id"] == "pass3")
            passed_counts.append(pass_port["total"])
        assert passed_counts == [0, 0, 1, 0]

        reset_resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run/reset",
            json={"session_id": "sess-cont"},
        )
        assert reset_resp.status_code == 200, reset_resp.text
        assert reset_resp.json()["cleared"] is True

        r_after_reset = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "draft", "session_id": "sess-cont", "entry_id": "t_read"},
        )
        assert r_after_reset.status_code == 200, r_after_reset.text
        wl_r_res = next(nr for nr in r_after_reset.json()["reports"][0]["node_results"] if nr["node_id"] == "wl_r")
        assert wl_r_res["total"] == 0

        calls_before = len(sources_cap.calls)
        r_fresh = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "draft", "session_id": "sess-fresh", "entry_id": "t_write"},
        )
        assert r_fresh.status_code == 200, r_fresh.text
        assert r_fresh.json()["reports"][0]["status"] == "succeeded"
        assert len(sources_cap.calls) == calls_before


def test_all_entries_preview_runs_from_same_formal_snapshot_and_does_not_pollute_session(tmp_path) -> None:
    with _open_env(tmp_path) as (client, _clock, _market, _sources, _control):
        wl = client.post("/api/workbench/watchlists", json={"name": "全入口隔离池", "lifetime": "permanent"}).json()
        wl_id = wl["watchlist_id"]
        add_formal = client.post(
            f"/api/workbench/watchlists/{wl_id}/members",
            json={"securities": [_sec(SEC_C)], "update_existing": False},
        )
        assert add_formal.status_code == 200, add_formal.text

        wf = client.post("/api/workbench/workflows", json={"name": "全部入口预览隔离"}).json()
        wid = wf["workflow_id"]

        graph_seed_d = {
            "nodes": [
                _manual_trigger("t_write", "写池入口"),
                _securities_node("sec_in", (SEC_D,)),
                {
                    "node_id": "wl_w",
                    "name": "覆盖池",
                    "x": 320.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_id,
                        "operation": "replace",
                        "update_existing": False,
                        "capture_fields": [],
                    },
                },
                _manual_trigger("t_read", "读池入口"),
                {
                    "node_id": "wl_r",
                    "name": "读取池",
                    "x": 160.0,
                    "y": 160.0,
                    "enabled": True,
                    "config": {"kind": "watchlist", "watchlist_id": wl_id},
                },
            ],
            "edges": [
                _edge("e1", "t_write", "start", "sec_in", "start", "start"),
                _edge("e2", "sec_in", "out", "wl_w", "in", "data"),
                _edge("e3", "t_read", "start", "wl_r", "start", "start"),
            ],
        }

        r_seed = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph_seed_d, "source_kind": "draft", "session_id": "sess-mix", "entry_id": "t_write"},
        )
        assert r_seed.status_code == 200, r_seed.text

        graph_ab = dict(graph_seed_d)
        graph_ab["nodes"] = [
            _securities_node("sec_in", (SEC_A, SEC_B)) if n["node_id"] == "sec_in" else n for n in graph_seed_d["nodes"]
        ]
        r_all = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph_ab, "source_kind": "draft", "session_id": "sess-mix", "entry_id": "all"},
        )
        assert r_all.status_code == 200, r_all.text
        all_body = r_all.json()
        assert all_body["mode"] == "all"
        assert len(all_body["reports"]) == 2

        by_entry = {rep["entry_id"]: rep for rep in all_body["reports"]}
        assert by_entry["t_write"]["ephemeral_state_updated"] is False
        assert by_entry["t_read"]["ephemeral_state_updated"] is False

        diff_w = by_entry["t_write"]["watchlist_diffs"][0]
        assert sorted(m["security"]["code"] for m in diff_w["joined"]) == ["000001", "600519"]
        assert [m["security"]["code"] for m in diff_w["removed"]] == ["000002"]

        read_members = by_entry["t_read"]["port_members"]["wl_r"][0]["members"]
        assert [m["subject"]["code"] for m in read_members] == ["000002"]

        r_cont = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph_ab, "source_kind": "draft", "session_id": "sess-mix", "entry_id": "t_read"},
        )
        assert r_cont.status_code == 200, r_cont.text
        cont_members = r_cont.json()["reports"][0]["port_members"]["wl_r"][0]["members"]
        assert [m["subject"]["code"] for m in cont_members] == ["600036"]

        formal_wl = client.get(f"/api/workbench/watchlists/{wl_id}").json()
        assert [m["security"]["code"] for m in formal_wl["members"]] == ["000002"]


def _wait_until(predicate, *, timeout: float = 5.0, desc: str = "condition") -> Any:
    end = monotonic() + timeout
    last: Any = None
    while monotonic() < end:
        last = predicate()
        if last:
            return last
        sleep(0.02)
    raise AssertionError(f"等待超时 ({desc}): last={last!r}")


def test_event_samples_real_default_switch_manual_fallback_and_both_timestamps(tmp_path) -> None:
    wake = Event()
    with _open_env(tmp_path, scheduler_wake=wake) as (client, clock, market_cap, _sources, _control):
        wl = client.post("/api/workbench/watchlists", json={"name": "事件样本池", "lifetime": "trading_day"}).json()
        wl_id = wl["watchlist_id"]

        wf = client.post("/api/workbench/workflows", json={"name": "股票池事件试运行"}).json()
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "t_wl",
                    "name": "入池事件",
                    "x": 0.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "入池事件",
                        "schedule": {"mode": "watchlist_event", "watchlist_id": wl_id, "change": "joined"},
                        "run_seconds": 300,
                        "result_seconds": 120,
                        "plan_seconds": 300,
                    },
                },
                _route_price_gt("flt1", 50.0),
            ],
            "edges": [_edge("e1", "t_wl", "out", "flt1", "in", "data")],
        }
        save_res = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": graph},
        )
        assert save_res.status_code == 200, save_res.text

        empty_samples = client.get(f"/api/workbench/workflows/{wid}/entries/t_wl/event-samples").json()
        assert empty_samples["event_type"] == "watchlist_event"
        assert empty_samples["samples"] == []

        no_sample_resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "draft", "session_id": "s-ev", "entry_id": "t_wl"},
        )
        assert no_sample_resp.status_code == 422
        assert no_sample_resp.json()["code"] == "missing_input"

        manual_event_time = NOW - timedelta(minutes=10)
        clock.advance(30)
        fetched_time_manual = clock.now()
        manual_resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={
                "graph": graph,
                "source_kind": "draft",
                "session_id": "s-ev",
                "entry_id": "t_wl",
                "event_sample": {
                    "manual": True,
                    "event_time": manual_event_time.isoformat(),
                    "watchlist_event": {
                        "watchlist_id": wl_id,
                        "watchlist_name": "事件样本池",
                        "change": "joined",
                        "operation": "add",
                        "event_time": manual_event_time.isoformat(),
                        "members": [
                            {
                                "security": _sec(SEC_A),
                                "entered_at": manual_event_time.isoformat(),
                                "entry_price": "95.00",
                            }
                        ],
                    },
                },
            },
        )
        assert manual_resp.status_code == 200, manual_resp.text
        m_rep = manual_resp.json()["reports"][0]
        assert m_rep["event_sample_manual"] is True
        assert m_rep["event_time"] == manual_event_time.isoformat()
        assert m_rep["fetched_at"] == fetched_time_manual.isoformat()
        assert m_rep["event_time"] != m_rep["fetched_at"]
        flt_ports = {pm["port_id"]: pm for pm in m_rep["port_members"]["flt1"]}
        assert [m["subject"]["code"] for m in flt_ports["r1"]["members"]] == ["600519"]

        clock.advance(60)
        t1 = clock.now()
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec(SEC_A)], "update_existing": False},
            ).status_code
            == 200
        )
        clock.advance(60)
        t2 = clock.now()
        assert (
            client.post(
                f"/api/workbench/watchlists/{wl_id}/members",
                json={"securities": [_sec(SEC_B)], "update_existing": False},
            ).status_code
            == 200
        )

        clock.advance(120)
        t3 = clock.now()
        market_cap.prices[SEC_B] = Decimal("80.00")

        samples_resp = client.get(f"/api/workbench/workflows/{wid}/entries/t_wl/event-samples").json()
        assert len(samples_resp["samples"]) == 2
        assert samples_resp["samples"][0]["manual"] is False
        assert samples_resp["samples"][0]["event_time"] == t2.isoformat()
        assert samples_resp["samples"][1]["event_time"] == t1.isoformat()

        default_resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": graph, "source_kind": "revision", "session_id": "s-ev", "entry_id": "t_wl"},
        )
        assert default_resp.status_code == 200, default_resp.text
        d_rep = default_resp.json()["reports"][0]
        assert d_rep["source_kind"] == "revision"
        assert d_rep["event_sample_manual"] is False
        assert d_rep["event_time"] == t2.isoformat()
        assert d_rep["fetched_at"] == t3.isoformat()
        d_ports = {pm["port_id"]: pm for pm in d_rep["port_members"]["flt1"]}
        assert [m["subject"]["code"] for m in d_ports["r1"]["members"]] == ["000001"]

        older_id = samples_resp["samples"][1]["sample_id"]
        older_resp = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={
                "graph": graph,
                "source_kind": "draft",
                "session_id": "s-ev",
                "entry_id": "t_wl",
                "event_sample": {"manual": False, "sample_id": older_id},
            },
        )
        assert older_resp.status_code == 200, older_resp.text
        o_rep = older_resp.json()["reports"][0]
        assert o_rep["event_sample_manual"] is False
        assert o_rep["event_time"] == t1.isoformat()
        assert o_rep["fetched_at"] == t3.isoformat()
        o_ports = {pm["port_id"]: pm for pm in o_rep["port_members"]["flt1"]}
        assert [m["subject"]["code"] for m in o_ports["r1"]["members"]] == ["600519"]


def test_order_event_samples_trade_and_cancel_preview_strictly_isolated(tmp_path) -> None:
    wake = Event()
    with _open_env(tmp_path, scheduler_wake=wake) as (client, clock, _market_cap, _sources, _control):
        sim = client.post(
            "/api/workbench/units",
            json={"name": "试运行模拟单元", "environment": "simulated", "initial_cash": "100000.00", "max_holdings": 5},
        ).json()
        sim_id = sim["unit_id"]

        wf = client.post("/api/workbench/workflows", json={"name": "委托预览隔离工作流"}).json()
        wid = wf["workflow_id"]
        formal_graph = {
            "nodes": [
                _manual_trigger("t_fill", "成交买入"),
                _securities_node("sec_a", (SEC_A,)),
                {
                    "node_id": "buy_a",
                    "name": "买入茅台",
                    "x": 320.0,
                    "y": 0.0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_id],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100.0, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 100.0, "unit": "yuan"}},
                            "confirmation": "manual",
                        },
                    },
                },
                _manual_trigger("t_open", "挂单买入"),
                _securities_node("sec_b", (SEC_B,)),
                {
                    "node_id": "buy_b",
                    "name": "低价挂单平安",
                    "x": 320.0,
                    "y": 140.0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_id],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100.0, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 9.5, "unit": "yuan"}},
                            "confirmation": "manual",
                        },
                    },
                },
            ],
            "edges": [
                _edge("e1", "t_fill", "start", "sec_a", "start", "start"),
                _edge("e2", "sec_a", "out", "buy_a", "in", "data"),
                _edge("e3", "t_open", "start", "sec_b", "start", "start"),
                _edge("e4", "sec_b", "out", "buy_b", "in", "data"),
            ],
        }
        saved = client.post(
            f"/api/workbench/workflows/{wid}/revisions",
            json={"expected_revision_id": wf["revision_id"], "graph": formal_graph},
        )
        assert saved.status_code == 200, saved.text
        rev_id = saved.json()["revision_id"]

        for eid in ("t_fill", "t_open"):
            client.post(f"/api/workbench/workflows/{wid}/entries/{eid}/resume")
            client.put(
                f"/api/workbench/workflows/{wid}/entries/{eid}/authorization",
                json={"environment": "simulated", "authorized": True},
            )

        assert (
            client.post(
                f"/api/workbench/workflows/{wid}/entries/t_fill/runs",
                json={"revision_id": rev_id},
                headers={"Idempotency-Key": "run-fill-a"},
            ).status_code
            == 200
        )
        plan_a = _wait_until(
            lambda: next(
                (
                    p
                    for p in client.get("/api/workbench/plans").json()["items"]
                    if p["position"]["security"]["code"] == "600519"
                ),
                None,
            ),
            desc="plan for SEC_A",
        )
        ord_a = client.post(
            f"/api/workbench/plans/{plan_a['plan_id']}/confirm",
            headers={"Idempotency-Key": "confirm-a"},
        ).json()
        clock.advance(5)
        wake.set()
        _wait_until(
            lambda: client.get(f"/api/workbench/orders/{ord_a['order_id']}").json()["termination"] == "filled",
            desc="SEC_A filled",
        )

        client.post(
            f"/api/workbench/workflows/{wid}/entries/t_open/runs",
            json={"revision_id": rev_id},
            headers={"Idempotency-Key": "run-open-b"},
        )
        plan_b = _wait_until(
            lambda: next(
                (
                    p
                    for p in client.get("/api/workbench/plans").json()["items"]
                    if p["position"]["security"]["code"] == "000001"
                ),
                None,
            ),
            desc="plan for SEC_B",
        )
        ord_b = client.post(
            f"/api/workbench/plans/{plan_b['plan_id']}/confirm",
            headers={"Idempotency-Key": "confirm-b"},
        ).json()
        clock.advance(5)
        wake.set()
        _wait_until(
            lambda: (
                (o := client.get(f"/api/workbench/orders/{ord_b['order_id']}").json())["termination"] == "open"
                and o["waiting_reason"] != "等待生效后的新有效行情"
            ),
            desc="SEC_B open settled",
        )

        def formal_snapshot() -> dict[str, Any]:
            return {
                "plans": client.get("/api/workbench/plans").json()["items"],
                "orders": client.get("/api/workbench/orders").json()["items"],
                "unit": client.get(f"/api/workbench/units/{sim_id}").json(),
                "positions": client.get("/api/workbench/positions", params={"unit_id": sim_id}).json()["items"],
                "lots": client.get("/api/workbench/lots", params={"unit_id": sim_id}).json()["items"],
                "reservations": client.get("/api/workbench/reservations", params={"unit_id": sim_id}).json()["items"],
                "runs": client.get(f"/api/workbench/workflows/{wid}/runs").json()["items"],
            }

        before = formal_snapshot()

        draft_graph = {
            "nodes": [
                *formal_graph["nodes"],
                {
                    "node_id": "t_ord_ev",
                    "name": "全成后续买入",
                    "x": 0.0,
                    "y": 280.0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "全成后续买入",
                        "schedule": {"mode": "order_event", "event_kind": "all_filled", "scope": "current_workflow"},
                        "run_seconds": 300,
                        "result_seconds": 120,
                        "plan_seconds": 300,
                    },
                },
                {
                    "node_id": "buy_after_fill",
                    "name": "加仓预览",
                    "x": 200.0,
                    "y": 280.0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_id],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 200.0, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "counterparty", "rank": 1},
                            "confirmation": "auto",
                        },
                    },
                },
                _manual_trigger("t_cancel", "撤单预览"),
                {
                    "node_id": "oo1",
                    "name": "在途委托",
                    "x": 160.0,
                    "y": 420.0,
                    "enabled": True,
                    "config": {
                        "kind": "open_orders",
                        "unit_ids": [sim_id],
                        "scope": "current_workflow",
                        "side": "buy",
                    },
                },
                {
                    "node_id": "cxl1",
                    "name": "撤销买单",
                    "x": 340.0,
                    "y": 420.0,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_id],
                        "scope": "current_workflow",
                        "side": "buy",
                    },
                },
            ],
            "edges": [
                *formal_graph["edges"],
                _edge("e_ord", "t_ord_ev", "out", "buy_after_fill", "in", "data"),
                _edge("e_c1", "t_cancel", "start", "oo1", "start", "start"),
                _edge("e_c2", "oo1", "out", "cxl1", "in", "data"),
            ],
        }
        assert (
            client.put(
                f"/api/workbench/workflows/{wid}/draft",
                json={"base_revision_id": rev_id, "draft_version": 1, "graph": draft_graph},
            ).status_code
            == 200
        )

        clock.advance(60)
        fetched_at = clock.now()

        ord_samples = client.get(f"/api/workbench/workflows/{wid}/entries/t_ord_ev/event-samples").json()
        assert ord_samples["event_type"] == "order_event"
        assert len(ord_samples["samples"]) >= 1
        latest_sample = ord_samples["samples"][0]
        assert latest_sample["manual"] is False
        assert latest_sample["order_event"]["order_id"] == ord_a["order_id"]
        assert latest_sample["order_event"]["security"]["code"] == "600519"

        dr_ord = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": draft_graph, "source_kind": "draft", "session_id": "s-tr", "entry_id": "t_ord_ev"},
        )
        assert dr_ord.status_code == 200, dr_ord.text
        rep_ord = dr_ord.json()["reports"][0]
        assert rep_ord["event_sample_manual"] is False
        assert rep_ord["event_time"] == latest_sample["event_time"]
        assert rep_ord["fetched_at"] == fetched_at.isoformat()
        assert rep_ord["event_time"] != rep_ord["fetched_at"]
        assert len(rep_ord["preview_plans"]) == 1
        assert rep_ord["preview_plans"][0]["status"] == "preview"
        assert rep_ord["preview_plans"][0]["shares"] == 200
        assert rep_ord["preview_plans"][0]["position"]["security"]["code"] == "600519"

        dr_cxl = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": draft_graph, "source_kind": "draft", "session_id": "s-tr", "entry_id": "t_cancel"},
        )
        assert dr_cxl.status_code == 200, dr_cxl.text
        rep_cxl = dr_cxl.json()["reports"][0]
        assert len(rep_cxl["preview_cancels"]) == 1
        pc = rep_cxl["preview_cancels"][0]
        assert pc["order_id"] == ord_b["order_id"]
        assert pc["scope"] == "current_workflow"
        assert pc["remaining_shares"] == 100
        assert pc["security"]["code"] == "000001"

        dr_skip = client.post(
            f"/api/workbench/workflows/{wid}/dry-run",
            json={"graph": draft_graph, "source_kind": "draft", "session_id": "s-tr", "entry_id": "t_open"},
        )
        assert dr_skip.status_code == 200, dr_skip.text
        rep_skip = dr_skip.json()["reports"][0]
        assert rep_skip["preview_plans"] == []
        assert len(rep_skip["preview_skips"]) == 1
        assert rep_skip["preview_skips"][0]["blocking_order_id"] == ord_b["order_id"]

        clock.advance(5)
        sync_target = clock.now().isoformat()
        wake.set()
        _wait_until(
            lambda: any(
                svc["service"] == "scheduler" and (svc.get("checked_at") or "") >= sync_target
                for svc in client.get("/api/workbench/status").json()
            ),
            desc="scheduler tick synchronized before snapshot check",
        )
        after = formal_snapshot()
        assert after == before
        ord_b_after = client.get(f"/api/workbench/orders/{ord_b['order_id']}").json()
        assert ord_b_after["termination"] == "open"
        assert ord_b_after["cancel_state"] == "none"
        ev_draft = client.get(f"/api/workbench/workflows/{wid}/entries/t_ord_ev/events")
        assert ev_draft.status_code == 404
        ev_formal = client.get(f"/api/workbench/workflows/{wid}/entries/t_fill/events").json()
        assert ev_formal["total"] == 0
