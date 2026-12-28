from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from typing import Any

from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    Bar,
    BookLevel,
    CapitalChanges,
    Clock,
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
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench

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
            change_pct=Decimal("2.04"),
            upper_limit=price * Decimal("1.10"),
            lower_limit=price * Decimal("0.90"),
            bids=(BookLevel(1, price, Decimal(1000)),),
            asks=(BookLevel(1, price + Decimal("0.01"), Decimal(1000)),),
            book_stamp=stamp,
            high=price,
            low=prev,
            volume_shares=Decimal(100000),
            amount=price * Decimal(100000),
            problems=(),
        )

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        del deadline, stop
        return self._quote_for(security)

    def quote_many(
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

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        del as_of, deadline, stop
        now = self._clock.now()
        day = now.astimezone(BEIJING).date()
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
        return History(security, spec, Stamp(f"h-{security.code}", now, now, day, "memory-market"), bars)

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        del deadline, financial, stop
        now = self._clock.now()
        day = now.astimezone(BEIJING).date()
        return SecurityFacts(
            security=security,
            stamp=Stamp(f"f-{security.code}", now, now, day, "memory-market"),
            st=False,
            suspended=False,
            ordinary_a_share=True,
            listing_date=date(2015, 1, 1),
            total_shares=Decimal(1000000),
            circulating_shares=Decimal(1000000),
        )

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        del fields
        return {sec: self.facts(sec, deadline, stop=stop) for sec in securities}

    def intraday_bars(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalIntraday:
        del security, trading_date, deadline, stop
        raise NotImplementedError

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalDailyBars:
        del security, start_date, end_date, deadline, stop
        raise NotImplementedError

    def capital_changes(
        self,
        security: Security,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> CapitalChanges:
        del security, deadline, stop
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


class MemorySourcesCapability(SourcesCapability):
    def __init__(self, clock: Clock, members: dict[str, tuple[Security, ...]]) -> None:
        self._clock = clock
        self.members = dict(members)
        self.fail_strategies: set[str] = set()

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return tuple(SourceStrategy(sid, f"策略 {sid}") for sid in sorted(self.members))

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
        del trading_date, as_of, deadline, observed, mode, stop
        if strategy_id in self.fail_strategies:
            return SourceObservation(
                status="failed",
                received_at=self._clock.now(),
                problem=Problem("read_failed", f"策略 {strategy_id} 读取失败"),
            )
        now = self._clock.now()
        return SourceObservation(
            status="complete",
            members=self.members.get(strategy_id, ()),
            received_at=now,
            available_at=now,
        )


def _make_sources_plugin(capability: MemorySourcesCapability) -> PluginDescriptor:
    class MemorySourcesPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: MemorySourcesCapability | None = None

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


def _init_workbench_dir(tmp_path: Path, *, with_sources: bool = False) -> None:
    settings = Settings(
        replace(WorkbenchDatabase.initialize(tmp_path, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("memory_market", {})
    settings.set_single_selection("market", "memory_market")
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection("terminal", "xiadan")
    if with_sources:
        settings.save_plugin_config("memory_sources", {})
        settings.set_multiple_selection("sources", ("memory_sources",))


def _make_plugins(
    clock: Clock,
    market_cap: MemoryMarketCapability,
    sources_cap: MemorySourcesCapability | None = None,
) -> tuple[PluginDescriptor, ...]:
    control = Control(clock)

    class BoundTerminalPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    items: list[PluginDescriptor] = [_make_market_plugin(market_cap), offline_descriptor(BoundTerminalPlugin)]
    if sources_cap is not None:
        items.append(_make_sources_plugin(sources_cap))
    return tuple(items)


def _request(
    client: TestClient,
    method: str,
    path: str,
    payload: Any = None,
    expected: int = 200,
    *,
    idempotency_key: str | None = None,
) -> Any:
    headers: dict[str, str] = {}
    if method != "GET":
        headers["Origin"] = "http://127.0.0.1:9001"
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    resp = client.request(method, f"/api/workbench{path}", json=payload, headers=headers or None)
    assert resp.status_code == expected, f"{method} {path} -> {resp.status_code}: {resp.text}"
    return resp.json() if resp.content else None


def _wait_run_done(client: TestClient, run_id: str, timeout: float = 10.0) -> dict[str, Any]:
    end = monotonic() + timeout
    last: dict[str, Any] = {}
    while monotonic() < end:
        resp = client.get(f"/api/workbench/runs/{run_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["status"] != "running":
            return last
        sleep(0.05)
    raise AssertionError(f"轮次未在限定时间内完成：{last}")


def test_http_watchlist_crud_manual_maintenance_day_rollover_and_reopen(tmp_path: Path) -> None:
    _init_workbench_dir(tmp_path)
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(clock, {SEC_A: Decimal("100.50"), SEC_B: None, SEC_C: Decimal("12.30")})
    plugins = _make_plugins(clock, market_cap)

    with (
        open_workbench(tmp_path, port=9001, clock=clock, plugins=plugins, synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 5000)) as client,
    ):
        perm = _request(client, "POST", "/watchlists", {"name": "核心观察池", "lifetime": "permanent"})
        daily = _request(client, "POST", "/watchlists", {"name": "当日早盘池", "lifetime": "trading_day"})
        temp = _request(client, "POST", "/watchlists", {"name": "临时池", "lifetime": "permanent"})

        assert perm["lifetime"] == "permanent"
        assert daily["lifetime"] == "trading_day"
        assert daily["trading_date"] == "2026-11-20"

        _request(client, "POST", "/watchlists", {"name": "核心观察池", "lifetime": "permanent"}, expected=409)

        renamed = _request(client, "PATCH", f"/watchlists/{temp['watchlist_id']}", {"name": "可删池"})
        assert renamed["name"] == "可删池"
        _request(client, "DELETE", f"/watchlists/{temp['watchlist_id']}", expected=204)

        listed = _request(client, "GET", "/watchlists")
        assert {item["watchlist_id"] for item in listed} == {perm["watchlist_id"], daily["watchlist_id"]}

        added = _request(
            client,
            "POST",
            f"/watchlists/{perm['watchlist_id']}/members",
            {
                "securities": [
                    {"market": "SH", "code": "600519", "name": "贵州茅台"},
                    {"market": "SZ", "code": "000001", "name": "平安银行"},
                ],
                "update_existing": False,
            },
        )
        assert [m["security"]["code"] for m in added["diff"]["joined"]] == ["600519", "000001"]
        by_code = {m["security"]["code"]: m for m in added["watchlist"]["members"]}
        assert Decimal(str(by_code["600519"]["entry_price"])) == Decimal("100.50")
        assert by_code["600519"]["entry_quote_at"] is not None
        assert by_code["600519"]["entry_price_problem"] is None
        assert by_code["000001"]["entry_price"] is None
        assert by_code["000001"]["entry_price_problem"] is not None
        first_entered_at = by_code["600519"]["entered_at"]

        clock.advance(60)
        market_cap.prices[SEC_A] = Decimal("102.00")
        keep = _request(
            client,
            "POST",
            f"/watchlists/{perm['watchlist_id']}/members",
            {"securities": [{"market": "SH", "code": "600519"}], "update_existing": False},
        )
        assert [m["security"]["code"] for m in keep["diff"]["unchanged"]] == ["600519"]
        assert keep["diff"]["joined"] == []
        assert keep["diff"]["updated"] == []
        kept_a = next(m for m in keep["watchlist"]["members"] if m["security"]["code"] == "600519")
        assert kept_a["entered_at"] == first_entered_at
        assert Decimal(str(kept_a["entry_price"])) == Decimal("100.50")

        clock.advance(60)
        market_cap.prices[SEC_A] = Decimal("103.25")
        updated = _request(
            client,
            "POST",
            f"/watchlists/{perm['watchlist_id']}/members",
            {"securities": [{"market": "SH", "code": "600519"}], "update_existing": True},
        )
        assert [m["security"]["code"] for m in updated["diff"]["updated"]] == ["600519"]
        upd_a = next(m for m in updated["watchlist"]["members"] if m["security"]["code"] == "600519")
        assert Decimal(str(upd_a["entry_price"])) == Decimal("103.25")

        removed = _request(
            client,
            "DELETE",
            f"/watchlists/{perm['watchlist_id']}/members",
            {"securities": [{"market": "SH", "code": "600519"}]},
        )
        assert [m["security"]["code"] for m in removed["diff"]["removed"]] == ["600519"]
        assert [m["security"]["code"] for m in removed["watchlist"]["members"]] == ["000001"]

        clock.advance(120)
        market_cap.prices[SEC_A] = Decimal("105.00")
        readded = _request(
            client,
            "POST",
            f"/watchlists/{perm['watchlist_id']}/members",
            {"securities": [{"market": "SH", "code": "600519"}]},
        )
        assert [m["security"]["code"] for m in readded["diff"]["joined"]] == ["600519"]
        readded_a = next(m for m in readded["watchlist"]["members"] if m["security"]["code"] == "600519")
        assert readded_a["entered_at"] != first_entered_at
        assert Decimal(str(readded_a["entry_price"])) == Decimal("105.00")

        _request(
            client,
            "POST",
            f"/watchlists/{daily['watchlist_id']}/members",
            {"securities": [{"market": "SZ", "code": "000002"}]},
        )
        daily_detail = _request(client, "GET", f"/watchlists/{daily['watchlist_id']}")
        assert [m["security"]["code"] for m in daily_detail["members"]] == ["000002"]

    clock.set(datetime(2026, 11, 21, 9, 30, tzinfo=BEIJING))
    with (
        open_workbench(tmp_path, port=9001, clock=clock, plugins=plugins, synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 5000)) as client,
    ):
        perm_reopened = _request(client, "GET", f"/watchlists/{perm['watchlist_id']}")
        by_code = {m["security"]["code"]: m for m in perm_reopened["members"]}
        assert set(by_code) == {"600519", "000001"}
        assert Decimal(str(by_code["600519"]["entry_price"])) == Decimal("105.00")
        assert by_code["000001"]["entry_price"] is None
        assert by_code["000001"]["entry_price_problem"] is not None

        daily_reopened = _request(client, "GET", f"/watchlists/{daily['watchlist_id']}")
        assert daily_reopened["trading_date"] == "2026-11-21"
        assert daily_reopened["member_count"] == 0
        assert daily_reopened["members"] == []


def test_http_morning_write_permission_off_intraday_read_fields_and_delete_guard(tmp_path: Path) -> None:
    _init_workbench_dir(tmp_path, with_sources=True)
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(
        clock,
        {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("20.00"),
            SEC_C: None,
        },
    )
    sources_cap = MemorySourcesCapability(clock, {"s1": (SEC_A, SEC_B, SEC_C)})
    plugins = _make_plugins(clock, market_cap, sources_cap)

    with (
        open_workbench(tmp_path, port=9001, clock=clock, plugins=plugins, synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 5000)) as client,
    ):
        node_types = {item["kind"]: item for item in _request(client, "GET", "/node-types")}
        assert "watchlist" in node_types
        assert node_types["watchlist"]["category"] == "fetch"
        assert [p["port_id"] for p in node_types["watchlist"]["ports"]] == ["start", "out"]
        assert "watchlist_write" in node_types
        assert node_types["watchlist_write"]["category"] == "action"
        assert [p["port_id"] for p in node_types["watchlist_write"]["ports"]] == ["in"]

        pool = _request(client, "POST", "/watchlists", {"name": "早盘池", "lifetime": "trading_day"})
        wid_pool = pool["watchlist_id"]

        morning_wf = _request(client, "POST", "/workflows", {"name": "早盘入池"})
        morning_graph = {
            "nodes": [
                {
                    "node_id": "t_m",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "早盘手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "src",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "memory_sources", "strategy_id": "s1"},
                },
                {
                    "node_id": "cmp",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "early_strength",
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "last",
                                    "fallback": {"kind": "constant", "value": 5.0},
                                },
                                "unit": "number",
                            }
                        ],
                    },
                },
                {
                    "node_id": "srt",
                    "x": 600,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {
                                    "kind": "field",
                                    "namespace": "computed",
                                    "field": "early_strength",
                                },
                                "direction": "descending",
                                "weight": 1.0,
                            }
                        ],
                    },
                },
                {
                    "node_id": "wr",
                    "x": 800,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wid_pool,
                        "operation": "replace",
                        "update_existing": False,
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t_m",
                    "source_port_id": "start",
                    "target_node_id": "src",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "src",
                    "source_port_id": "out",
                    "target_node_id": "cmp",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "cmp",
                    "source_port_id": "out",
                    "target_node_id": "srt",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "srt",
                    "source_port_id": "out",
                    "target_node_id": "wr",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        saved_morning = _request(
            client,
            "POST",
            f"/workflows/{morning_wf['workflow_id']}/revisions",
            {"expected_revision_id": morning_wf["revision_id"], "graph": morning_graph},
        )
        morning_rev = saved_morning["revision_id"]

        _request(client, "DELETE", f"/watchlists/{wid_pool}", expected=409)

        _request(client, "POST", f"/workflows/{morning_wf['workflow_id']}/entries/t_m/resume")
        entries = _request(client, "GET", f"/workflows/{morning_wf['workflow_id']}/entries")["items"]
        assert entries[0]["live_authorized"] is False
        assert entries[0]["simulated_authorized"] is False

        run_resp = _request(
            client,
            "POST",
            f"/workflows/{morning_wf['workflow_id']}/entries/t_m/runs",
            {"revision_id": morning_rev},
            idempotency_key="morning-1",
        )
        run_done = _wait_run_done(client, run_resp["run_id"])
        assert run_done["status"] == "succeeded"

        pool_after = _request(client, "GET", f"/watchlists/{wid_pool}")
        by_code = {m["security"]["code"]: m for m in pool_after["members"]}
        assert set(by_code) == {"600519", "000001", "000002"}
        assert by_code["600519"]["entry_rank"] == 1
        assert by_code["600519"]["entry_score"] == 100.0
        assert Decimal(str(by_code["600519"]["entry_price"])) == Decimal("100.00")
        assert by_code["600519"]["source_ids"] == ["memory_sources/s1"]
        assert by_code["600519"]["snapshot_fields"][0]["name"] == "early_strength"
        assert by_code["600519"]["snapshot_fields"][0]["value"] == 100.0
        assert by_code["000002"]["entry_rank"] == 3
        assert by_code["000002"]["entry_price"] is None
        assert by_code["000002"]["entry_price_problem"] is not None

        clock.advance(600)
        market_cap.prices[SEC_A] = Decimal("105.00")
        market_cap.prices[SEC_B] = Decimal("19.00")
        market_cap.prices[SEC_C] = Decimal("10.00")

        intraday_wf = _request(client, "POST", "/workflows", {"name": "盘中跟踪"})
        intraday_graph = {
            "nodes": [
                {
                    "node_id": "t_i",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "盘中手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "wl",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "watchlist", "watchlist_id": wid_pool},
                },
                {
                    "node_id": "calc",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "gain_since_entry",
                                "value": {
                                    "kind": "expression",
                                    "text": "(DYNAINFO(7) - COALESCE(入池价格, 10)) / COALESCE(入池价格, 10)",
                                },
                                "unit": "percent",
                            },
                            {
                                "kind": "field",
                                "name": "snap_strength",
                                "value": {
                                    "kind": "field",
                                    "namespace": "watchlist_field",
                                    "field": "early_strength",
                                },
                                "unit": "number",
                            },
                            {
                                "kind": "field",
                                "name": "held_sec",
                                "value": {
                                    "kind": "field",
                                    "namespace": "watchlist",
                                    "field": "elapsed_seconds_in_watchlist",
                                },
                                "unit": "seconds",
                            },
                        ],
                    },
                },
                {
                    "node_id": "flt",
                    "x": 600,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "up",
                                "name": "入池后上涨且名次靠前",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "gt",
                                                "threshold": {
                                                    "kind": "field",
                                                    "namespace": "watchlist",
                                                    "field": "entry_price",
                                                },
                                            },
                                        },
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "watchlist", "field": "entry_rank"},
                                            "comparison": {
                                                "operator": "le",
                                                "threshold": {"kind": "constant", "value": 3},
                                            },
                                        },
                                    ],
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "i1",
                    "source_node_id": "t_i",
                    "source_port_id": "start",
                    "target_node_id": "wl",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "i2",
                    "source_node_id": "wl",
                    "source_port_id": "out",
                    "target_node_id": "calc",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "i3",
                    "source_node_id": "calc",
                    "source_port_id": "out",
                    "target_node_id": "flt",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        fields_resp = _request(
            client,
            "POST",
            f"/workflows/{intraday_wf['workflow_id']}/fields",
            {"graph": intraday_graph, "node_id": "flt"},
        )
        field_keys = {(f["namespace"], f["field"]) for f in fields_resp["fields"]}
        assert ("watchlist", "entry_price") in field_keys
        assert ("watchlist", "entry_rank") in field_keys
        assert ("watchlist", "entry_score") in field_keys
        assert ("watchlist", "days_in_watchlist") in field_keys
        assert ("watchlist", "elapsed_seconds_in_watchlist") in field_keys
        assert ("watchlist_field", "early_strength") in field_keys

        saved_intraday = _request(
            client,
            "POST",
            f"/workflows/{intraday_wf['workflow_id']}/revisions",
            {"expected_revision_id": intraday_wf["revision_id"], "graph": intraday_graph},
        )
        _request(client, "POST", f"/workflows/{intraday_wf['workflow_id']}/entries/t_i/resume")
        intraday_run = _request(
            client,
            "POST",
            f"/workflows/{intraday_wf['workflow_id']}/entries/t_i/runs",
            {"revision_id": saved_intraday["revision_id"]},
            idempotency_key="intraday-1",
        )
        intraday_done = _wait_run_done(client, intraday_run["run_id"])
        assert intraday_done["status"] in ("succeeded", "partial")

        calc_members = _request(
            client,
            "GET",
            f"/runs/{intraday_run['run_id']}/nodes/calc/ports/out/members",
        )["items"]
        calc_by_code = {m["subject"]["code"]: m for m in calc_members}
        a_fields = {f["name"]: f["value"] for f in calc_by_code["600519"]["computed_fields"]}
        assert abs(a_fields["gain_since_entry"] - 0.05) < 1e-6
        assert a_fields["snap_strength"] == 100.0
        assert a_fields["held_sec"] == 600.0
        c_fields = {f["name"]: f["value"] for f in calc_by_code["000002"]["computed_fields"]}
        assert abs(c_fields["gain_since_entry"] - 0.0) < 1e-6

        up_members = _request(
            client,
            "GET",
            f"/runs/{intraday_run['run_id']}/nodes/flt/ports/up/members",
        )["items"]
        assert [m["subject"]["code"] for m in up_members] == ["600519"]
        other_members = _request(
            client,
            "GET",
            f"/runs/{intraday_run['run_id']}/nodes/flt/ports/other/members",
        )["items"]
        assert [m["subject"]["code"] for m in other_members] == ["000001"]
        incomp_members = _request(
            client,
            "GET",
            f"/runs/{intraday_run['run_id']}/nodes/flt/ports/incomputable/members",
        )["items"]
        assert [m["subject"]["code"] for m in incomp_members] == ["000002"]


def test_http_watchlist_write_semantics_add_remove_replace_integrity(tmp_path: Path) -> None:
    _init_workbench_dir(tmp_path, with_sources=True)
    clock = FakeClock(NOW)
    market_cap = MemoryMarketCapability(
        clock,
        {
            SEC_A: Decimal("100.00"),
            SEC_B: Decimal("60.00"),
            SEC_C: None,
        },
    )
    sources_cap = MemorySourcesCapability(clock, {"s1": (SEC_A, SEC_B, SEC_C), "empty": ()})
    plugins = _make_plugins(clock, market_cap, sources_cap)

    with (
        open_workbench(tmp_path, port=9001, clock=clock, plugins=plugins, synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 5000)) as client,
    ):
        pool = _request(client, "POST", "/watchlists", {"name": "写入语义验证池", "lifetime": "permanent"})
        wid_pool = pool["watchlist_id"]

        _request(
            client,
            "POST",
            f"/watchlists/{wid_pool}/members",
            {
                "securities": [
                    {"market": "SH", "code": "600519"},
                    {"market": "SZ", "code": "000002"},
                ]
            },
        )
        initial = _request(client, "GET", f"/watchlists/{wid_pool}")
        initial_a_entered = next(m["entered_at"] for m in initial["members"] if m["security"]["code"] == "600519")

        wf = _request(client, "POST", "/workflows", {"name": "写入测试图"})

        def _save_and_run(graph: dict[str, Any], trigger_key: str) -> tuple[dict[str, Any], dict[str, Any]]:
            cur_wf = _request(client, "GET", f"/workflows/{wf['workflow_id']}")
            saved = _request(
                client,
                "POST",
                f"/workflows/{wf['workflow_id']}/revisions",
                {"expected_revision_id": cur_wf["revision_id"], "graph": graph},
            )
            entry_id = next(n["node_id"] for n in graph["nodes"] if n["config"]["kind"] == "trigger")
            _request(client, "POST", f"/workflows/{wf['workflow_id']}/entries/{entry_id}/resume")
            run = _request(
                client,
                "POST",
                f"/workflows/{wf['workflow_id']}/entries/{entry_id}/runs",
                {"revision_id": saved["revision_id"]},
                idempotency_key=trigger_key,
            )
            done = _wait_run_done(client, run["run_id"])
            res_list = _request(client, "GET", f"/runs/{run['run_id']}/results")["items"]
            return done, {r["node_id"]: r for r in res_list}

        def _filtered_write_graph(
            operation: str,
            *,
            update_existing: bool = False,
            capture_fields: list[str] | None = None,
            strategy_id: str = "s1",
        ) -> dict[str, Any]:
            wr_cfg: dict[str, Any] = {
                "kind": "watchlist_write",
                "watchlist_id": wid_pool,
                "operation": operation,
                "update_existing": update_existing,
            }
            if capture_fields is not None:
                wr_cfg["capture_fields"] = capture_fields
            return {
                "nodes": [
                    {
                        "node_id": "t1",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                    },
                    {
                        "node_id": "src",
                        "x": 200,
                        "y": 0,
                        "enabled": True,
                        "config": {"kind": "source", "plugin_id": "memory_sources", "strategy_id": strategy_id},
                    },
                    {
                        "node_id": "cmp",
                        "x": 350,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "compute",
                            "fields": [
                                {
                                    "kind": "field",
                                    "name": "f1",
                                    "value": {
                                        "kind": "field",
                                        "namespace": "market",
                                        "field": "last",
                                        "fallback": {"kind": "constant", "value": 1.0},
                                    },
                                },
                                {
                                    "kind": "field",
                                    "name": "f2",
                                    "value": {"kind": "constant", "value": 99.0},
                                },
                            ],
                        },
                    },
                    {
                        "node_id": "flt",
                        "x": 500,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "pass",
                                    "name": "高价",
                                    "condition": {
                                        "kind": "group",
                                        "combine": "all",
                                        "items": [
                                            {
                                                "kind": "compare",
                                                "left": {"kind": "field", "namespace": "market", "field": "last"},
                                                "comparison": {
                                                    "operator": "gt",
                                                    "threshold": {"kind": "constant", "value": 50.0},
                                                },
                                            }
                                        ],
                                    },
                                }
                            ],
                        },
                    },
                    {"node_id": "wr", "x": 700, "y": 0, "enabled": True, "config": wr_cfg},
                ],
                "edges": [
                    {
                        "edge_id": "e1",
                        "source_node_id": "t1",
                        "source_port_id": "start",
                        "target_node_id": "src",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "e2",
                        "source_node_id": "src",
                        "source_port_id": "out",
                        "target_node_id": "cmp",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                    {
                        "edge_id": "e3",
                        "source_node_id": "cmp",
                        "source_port_id": "out",
                        "target_node_id": "flt",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                    {
                        "edge_id": "e4",
                        "source_node_id": "flt",
                        "source_port_id": "pass",
                        "target_node_id": "wr",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                ],
            }

        _, by_node = _save_and_run(_filtered_write_graph("replace"), "rep-unknown")
        assert by_node["wr"]["status"] == "failed"
        assert by_node["wr"]["problem"]["code"] == "insufficient_evidence"
        assert "保留原股票池" in by_node["wr"]["problem"]["message"]
        pool_now = _request(client, "GET", f"/watchlists/{wid_pool}")
        assert {m["security"]["code"] for m in pool_now["members"]} == {"600519", "000002"}

        clock.advance(60)
        market_cap.prices[SEC_A] = Decimal("108.00")
        _, by_node = _save_and_run(_filtered_write_graph("add", update_existing=False), "add-keep")
        assert by_node["wr"]["status"] == "partial"
        diff = by_node["wr"]["watchlist_diff"]
        assert [m["security"]["code"] for m in diff["joined"]] == ["000001"]
        assert [m["security"]["code"] for m in diff["unchanged"]] == ["600519"]
        assert [m["security"]["code"] for m in diff["skipped"]] == ["000002"]
        pool_now = _request(client, "GET", f"/watchlists/{wid_pool}")
        a_snap = next(m for m in pool_now["members"] if m["security"]["code"] == "600519")
        assert a_snap["entered_at"] == initial_a_entered
        assert Decimal(str(a_snap["entry_price"])) == Decimal("100.00")

        clock.advance(60)
        market_cap.prices[SEC_A] = Decimal("112.00")
        _, by_node = _save_and_run(
            _filtered_write_graph("add", update_existing=True, capture_fields=["f1"]),
            "add-update",
        )
        diff = by_node["wr"]["watchlist_diff"]
        assert {m["security"]["code"] for m in diff["updated"]} == {"600519", "000001"}
        pool_now = _request(client, "GET", f"/watchlists/{wid_pool}")
        a_snap = next(m for m in pool_now["members"] if m["security"]["code"] == "600519")
        assert Decimal(str(a_snap["entry_price"])) == Decimal("112.00")
        assert [f["name"] for f in a_snap["snapshot_fields"]] == ["f1"]

        _, by_node = _save_and_run(_filtered_write_graph("remove"), "remove-partial")
        assert by_node["wr"]["status"] == "partial"
        diff = by_node["wr"]["watchlist_diff"]
        assert {m["security"]["code"] for m in diff["removed"]} == {"600519", "000001"}
        assert [m["security"]["code"] for m in diff["skipped"]] == ["000002"]
        pool_now = _request(client, "GET", f"/watchlists/{wid_pool}")
        assert [m["security"]["code"] for m in pool_now["members"]] == ["000002"]

        market_cap.fail_all = True
        try:
            _, by_node = _save_and_run(_filtered_write_graph("replace"), "rep-market-fail")
        finally:
            market_cap.fail_all = False
        assert by_node["wr"]["status"] == "blocked"
        assert "保留原股票池" in by_node["wr"]["problem"]["message"]
        pool_now = _request(client, "GET", f"/watchlists/{wid_pool}")
        assert [m["security"]["code"] for m in pool_now["members"]] == ["000002"]

        direct_replace = {
            "nodes": [
                {
                    "node_id": "t1",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "src",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "memory_sources", "strategy_id": "empty"},
                },
                {
                    "node_id": "wr",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wid_pool,
                        "operation": "replace",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t1",
                    "source_port_id": "start",
                    "target_node_id": "src",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "src",
                    "source_port_id": "out",
                    "target_node_id": "wr",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        _, by_node = _save_and_run(direct_replace, "rep-empty-ok")
        assert by_node["wr"]["status"] == "succeeded"
        assert [m["security"]["code"] for m in by_node["wr"]["watchlist_diff"]["removed"]] == ["000002"]
        pool_now = _request(client, "GET", f"/watchlists/{wid_pool}")
        assert pool_now["members"] == []
