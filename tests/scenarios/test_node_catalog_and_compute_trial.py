from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

import pytest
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
    LimitEvents,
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
    AuctionResult,
    AuctionSession,
    DragonBoard,
    MarketCapability,
    StopSignal,
)

from tests.support.terminal_fake import Control, OfflinePlugin, offline_descriptor
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench

NOW = datetime(2026, 11, 20, 10, 30, tzinfo=BEIJING)
SEC_A = Security("SH", "600519", "贵州茅台")
SEC_B = Security("SZ", "000001", "平安银行")
SEC_C = Security("SZ", "000002", "万科A")
SEC_D = Security("SH", "600036", "招商银行")
HS300 = Security("SH", "000300", "沪深300")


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
    def __init__(
        self,
        clock: Clock,
        quotes: dict[Security, Quote | Problem],
        histories: dict[Security, History | Problem],
        *,
        public_error: Callable[[], Problem | None] = lambda: None,
    ) -> None:
        self._clock = clock
        self._quotes = quotes
        self._histories = histories
        self._public_error = public_error

    def _check_public(self) -> None:
        if (err := self._public_error()) is not None:
            raise Rejected(err)

    def _fresh_stamp(self, stamp: Stamp) -> Stamp:
        now = self._clock.now()
        return replace(stamp, received_at=now, trading_date=now.astimezone(BEIJING).date())

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        self._check_public()
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            entry = self._quotes.get(sec)
            if entry is None:
                out[sec] = Problem("missing_input", "无报价", subject=sec)
            elif isinstance(entry, Problem):
                out[sec] = entry
            else:
                st = self._fresh_stamp(entry.stamp)
                out[sec] = replace(entry, stamp=st, book_stamp=st if entry.book_stamp else None)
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
        self._check_public()
        now = self._clock.now()
        out: dict[Security, SecurityFacts | Problem] = {}
        for sec in securities:
            st = Stamp(f"facts-{sec.code}", now, now, now.astimezone(BEIJING).date(), "memory-market")
            out[sec] = SecurityFacts(sec, st, True, False, False, Decimal(1000000), Decimal(2000000), st)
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
        self._check_public()
        out: dict[Security, History | Problem] = {}
        for security in securities:
            entry = self._histories.get(security)
            if entry is None:
                out[security] = Problem("history_short", "历史不足", subject=security)
            elif isinstance(entry, Problem):
                out[security] = entry
            else:
                st = self._fresh_stamp(entry.stamp)
                out[security] = replace(entry, spec=spec, stamp=st)
        return out

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        del securities, trading_date, deadline, stop
        raise NotImplementedError

    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        del securities, start_date, end_date, deadline, stop
        raise NotImplementedError

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        del securities, deadline, stop
        raise NotImplementedError

    def limit_events(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> LimitEvents:
        del as_of, deadline, stop
        now = self._clock.now()
        st = Stamp("limits", now, now, now.astimezone(BEIJING).date(), "memory-market")
        return LimitEvents(st, frozenset(days), (), days)

    def dragon_board(
        self, day: date, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> DragonBoard:
        del as_of, deadline, stop
        now = self._clock.now()
        st = Stamp("board", now, now, now.astimezone(BEIJING).date(), "memory-market")
        return DragonBoard(st, day, frozenset())

    def auction(
        self,
        security: Security,
        day: date,
        session: AuctionSession,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> AuctionResult:
        del day, session, deadline, stop
        raise Rejected(Problem("unsupported", "测试替身不支持竞价", subject=security))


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


def _make_quote(sec: Security, last: float | None, prev: float = 10.0) -> Quote:
    rate = Decimal(str(last)) / Decimal(str(prev)) - 1 if last is not None else None
    st = Stamp(f"q-{sec.code}", NOW, NOW, NOW.date(), "memory-market")
    return Quote(
        security=sec,
        stamp=st,
        last=Decimal(str(last)) if last is not None else None,
        open=Decimal(str(prev)),
        previous_close=Decimal(str(prev)),
        change_rate=rate,
        bids=(BookLevel(1, Decimal(str(last or prev)), Decimal(1000)),),
        asks=(BookLevel(1, Decimal(str(last or prev)), Decimal(1000)),),
        book_stamp=st,
        high=Decimal(str(last)) if last is not None else None,
        low=Decimal(str(prev)),
        volume_shares=Decimal(100000),
        amount=Decimal(2000000),
        problems=(),
    )


def _make_history(sec: Security, closes: list[float | None]) -> History:
    st = Stamp(f"h-{sec.code}", NOW, NOW, NOW.date(), "memory-market")
    bars = tuple(
        Bar(
            start=NOW - timedelta(days=len(closes) - i),
            end=NOW - timedelta(days=len(closes) - i) + timedelta(hours=1),
            open=Decimal(str(c)) if c is not None else None,
            high=Decimal(str(c)) if c is not None else None,
            low=Decimal(str(c)) if c is not None else None,
            close=Decimal(str(c)) if c is not None else None,
            volume_shares=Decimal(10000),
            amount=Decimal(100000),
            complete=True,
        )
        for i, c in enumerate(closes)
    )
    return History(sec, InputSpec("day", "none", False, len(closes)), st, bars)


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


def test_http_node_types_fields_search_compute_run_and_batch_trial(tmp_path: Path) -> None:
    clock = FakeClock(NOW)
    fail_flag = {"fail": False}
    quotes: dict[Security, Quote | Problem] = {
        SEC_A: _make_quote(SEC_A, 11.0, 10.0),
        SEC_B: _make_quote(SEC_B, 9.8, 10.0),
        SEC_C: _make_quote(SEC_C, 10.6, 10.0),
        SEC_D: _make_quote(SEC_D, None, 10.0),
        HS300: _make_quote(HS300, 10.2, 10.0),
    }
    histories: dict[Security, History | Problem] = {
        SEC_A: _make_history(SEC_A, [10.0] * 10),
        SEC_B: _make_history(SEC_B, [10.0] * 10),
        SEC_C: _make_history(SEC_C, [10.0, 10.0, 10.0]),
        SEC_D: _make_history(SEC_D, [10.0] * 10),
        HS300: _make_history(HS300, [10.0] * 10),
    }
    market_cap = MemoryMarketCapability(
        clock,
        quotes,
        histories,
        public_error=lambda: Problem("read_failed", "上游行情源故障") if fail_flag["fail"] else None,
    )
    market_plugin = _make_market_plugin(market_cap)
    control = Control(clock)

    class BoundTerminalPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

    settings = Settings(
        replace(WorkbenchDatabase.initialize(tmp_path, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("memory_market", {})
    settings.set_single_selection("market", "memory_market")
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection("terminal", "xiadan")

    wake = Event()
    with (
        open_workbench(
            tmp_path,
            port=9001,
            clock=clock,
            plugins=(market_plugin, offline_descriptor(BoundTerminalPlugin)),
            scheduler_wake=wake,
            synchronous="OFF",
        ) as wb,
        TestClient(
            wb,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 1122),
            headers={"Origin": "http://127.0.0.1:9001"},
        ) as client,
    ):
        nt_resp = client.get("/api/workbench/field-catalog")
        assert nt_resp.status_code == 200
        kinds = {item["kind"]: item["category"] for item in nt_resp.json()["node_types"]}
        assert kinds["compute"] == "process"

        wf = client.post("/api/workbench/workflows", json={"name": "计算与指数验收"}).json()
        wf_id = wf["workflow_id"]
        rev_id = wf["revision_id"]

        collision_graph = {
            "nodes": [
                {
                    "node_id": "t1",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "s1",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600519"}]},
                },
                {
                    "node_id": "ca",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "name": "早盘打分",
                    "config": {
                        "kind": "compute",
                        "fields": [{"kind": "field", "name": "得分", "value": {"kind": "constant", "value": 80}}],
                    },
                },
                {
                    "node_id": "cb",
                    "x": 200,
                    "y": 100,
                    "enabled": True,
                    "name": "盘中打分",
                    "config": {
                        "kind": "compute",
                        "fields": [{"kind": "field", "name": "得分", "value": {"kind": "constant", "value": 90}}],
                    },
                },
                {"node_id": "u1", "x": 300, "y": 0, "enabled": True, "config": {"kind": "set", "operation": "union"}},
                {
                    "node_id": "r1",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "route", "rules": [], "match_mode": "exclusive"},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t1",
                    "source_port_id": "start",
                    "target_node_id": "s1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "s1",
                    "source_port_id": "out",
                    "target_node_id": "ca",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "s1",
                    "source_port_id": "out",
                    "target_node_id": "cb",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "ca",
                    "source_port_id": "out",
                    "target_node_id": "u1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "cb",
                    "source_port_id": "out",
                    "target_node_id": "u1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "u1",
                    "source_port_id": "out",
                    "target_node_id": "r1",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        fields_resp = client.post(
            f"/api/workbench/workflows/{wf_id}/fields",
            json={"graph": collision_graph, "node_id": "r1", "query": "得分"},
        )
        assert fields_resp.status_code == 200
        found_scores = fields_resp.json()["fields"]
        assert len(found_scores) == 2
        assert all(item["disambiguate_source"] is True for item in found_scores)
        assert {item["source_label"] for item in found_scores} == {"早盘打分", "盘中打分"}

        fields_ca = client.post(
            f"/api/workbench/workflows/{wf_id}/fields",
            json={"graph": collision_graph, "node_id": "r1", "query": "涨跌幅"},
        ).json()["fields"]
        assert len(fields_ca) == 1
        assert fields_ca[0]["unit"] == "percent"
        assert fields_ca[0]["disambiguate_source"] is False
        assert fields_ca[0]["source_label"] is None

        run_graph = {
            "nodes": [
                {
                    "node_id": "t1",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "主入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "s1",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SZ", "code": "000001"},
                            {"market": "SH", "code": "600036"},
                        ],
                    },
                },
                {
                    "node_id": "c1",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "name": "行情计算",
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "五日均线",
                                "value": {
                                    "kind": "expression",
                                    "text": "MA(CLOSE, 5)",
                                    "input_spec": {
                                        "period": "day",
                                        "adjustment": "none",
                                        "include_in_progress": False,
                                        "window": None,
                                    },
                                },
                            },
                            {
                                "kind": "field",
                                "name": "均线偏离",
                                "value": {
                                    "kind": "formula",
                                    "use": {
                                        "formula_id": "builtin-price-deviation",
                                        "outputs": ["偏离率"],
                                        "parameters": {
                                            "BASE": {"kind": "field", "namespace": "computed", "field": "五日均线"}
                                        },
                                        "inputs": None,
                                    },
                                    "output": "偏离率",
                                    "fallback": {"kind": "constant", "value": 0.0},
                                },
                            },
                            {
                                "kind": "field",
                                "name": "大盘涨幅",
                                "unit": "percent",
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "change_rate",
                                    "security": {"market": "SH", "code": "000300"},
                                },
                            },
                            {
                                "kind": "field",
                                "name": "安全现价",
                                "unit": "yuan",
                                "value": {
                                    "kind": "field",
                                    "namespace": "market",
                                    "field": "last",
                                    "fallback": {"kind": "field", "namespace": "market", "field": "previous_close"},
                                },
                            },
                        ],
                    },
                },
                {
                    "node_id": "r1",
                    "x": 300,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "pass",
                                "name": "跑赢基准",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "computed", "field": "均线偏离"},
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {
                                                    "kind": "field",
                                                    "namespace": "computed",
                                                    "field": "大盘涨幅",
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
                    "node_id": "sort1",
                    "x": 400,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "computed", "field": "安全现价"},
                                "direction": "descending",
                                "weight": 1.0,
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t1",
                    "source_port_id": "start",
                    "target_node_id": "s1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "s1",
                    "source_port_id": "out",
                    "target_node_id": "c1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "c1",
                    "source_port_id": "out",
                    "target_node_id": "r1",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "r1",
                    "source_port_id": "pass",
                    "target_node_id": "sort1",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        save_resp = client.post(
            f"/api/workbench/workflows/{wf_id}/revisions",
            json={"expected_revision_id": rev_id, "graph": run_graph},
        )
        assert save_resp.status_code == 200, save_resp.text
        saved_rev = save_resp.json()["revision_id"]
        assert client.post(f"/api/workbench/workflows/{wf_id}/entries/t1/resume").status_code == 200

        run_resp = client.post(
            f"/api/workbench/workflows/{wf_id}/entries/t1/runs",
            json={"revision_id": saved_rev},
            headers={"Idempotency-Key": "run-270-1"},
        )
        assert run_resp.status_code == 200, run_resp.text
        run_id = run_resp.json()["run_id"]
        finished = _wait_run_done(client, run_id)
        assert finished["status"] == "succeeded"

        results = client.get(f"/api/workbench/runs/{run_id}/results").json()["items"]
        by_node = {r["node_id"]: r for r in results}
        assert by_node["c1"]["status"] == "succeeded"
        c1_members = client.get(
            f"/api/workbench/runs/{run_id}/nodes/c1/ports/out/members",
        ).json()["items"]
        assert len(c1_members) == 3
        d_member = next(m for m in c1_members if m["subject"]["code"] == "600036")
        d_fields = {f["name"]: f["value"] for f in d_member["computed_fields"]}
        assert d_fields["安全现价"] == pytest.approx(10.0)
        assert d_fields["均线偏离"] == pytest.approx(0.0)
        assert d_fields["大盘涨幅"] == pytest.approx(0.02)

        trial_sec = client.post(
            "/api/workbench/formulas/trial-batch",
            json={
                "mode": "security",
                "securities": [{"market": "SH", "code": "000300"}],
                "expression": {"kind": "expression", "text": "DYNAINFO(14) * 100%"},
            },
        )
        assert trial_sec.status_code == 200, trial_sec.text
        t_data = trial_sec.json()
        assert t_data["total"] == 1 and t_data["succeeded"] == 1
        assert t_data["items"][0]["outputs"]["结果"] == pytest.approx(0.02)

        trial_col = client.post(
            "/api/workbench/formulas/trial-batch",
            json={
                "mode": "collection",
                "securities": [
                    {"market": "SH", "code": "600519"},
                    {"market": "SZ", "code": "000001"},
                    {"market": "SZ", "code": "000002"},
                    {"market": "SH", "code": "600036"},
                ],
                "definition": {
                    "formula_id": "draft-sig",
                    "name": "均线信号",
                    "text": "均线:MA(C,5);\nDYNAINFO(7)>均线;",
                    "parameters": [],
                    "outputs": [{"name": "均线", "kind": "number"}],
                },
                "use": {
                    "formula_id": "draft-sig",
                    "outputs": [],
                    "parameters": {},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": None},
                },
            },
        )
        assert trial_col.status_code == 200, trial_col.text
        col_items = {item["subject"]["code"]: item for item in trial_col.json()["items"]}
        assert col_items["600519"]["status"] == "matched"
        assert col_items["600519"]["matched"] is True
        assert col_items["000001"]["status"] == "not_matched"
        assert col_items["000001"]["matched"] is False
        assert col_items["000002"]["status"] == "not_computable"
        assert col_items["000002"]["problem"]["code"] in ("history_short", "warmup_short")
        assert col_items["600036"]["status"] == "not_computable"
        assert col_items["600036"]["problem"]["code"] == "missing_input"

        trial_draft = client.post(
            "/api/workbench/formulas/trial-batch",
            json={
                "mode": "collection",
                "workflow_id": wf_id,
                "graph": run_graph,
                "node_id": "r1",
                "expression": {"kind": "expression", "text": "均线偏离 - 大盘涨幅"},
            },
        )
        assert trial_draft.status_code == 200, trial_draft.text
        draft_items = {item["subject"]["code"]: item for item in trial_draft.json()["items"]}
        assert draft_items["600519"]["outputs"]["结果"] == pytest.approx(0.08)
        assert draft_items["000001"]["outputs"]["结果"] == pytest.approx(-0.04)

        inspect_none = client.post(
            "/api/workbench/formulas/inspect-expression",
            json={"text": "均线偏离 - 大盘涨幅", "external_variables": ["均线偏离", "大盘涨幅"]},
        )
        assert inspect_none.status_code == 200, inspect_none.text
        assert inspect_none.json()["input_requirement"]["mode"] == "none"

        inspect_fixed = client.post(
            "/api/workbench/formulas/inspect-expression",
            json={"text": "C / REF(C, 6) - 1"},
        )
        assert inspect_fixed.status_code == 200, inspect_fixed.text
        fixed_req = inspect_fixed.json()["input_requirement"]
        assert fixed_req["mode"] == "kline"
        assert fixed_req["uses_recursive_window"] is False
        assert fixed_req["minimum_bars"] == 7

        inspect_rec = client.post(
            "/api/workbench/formulas/inspect-expression",
            json={"text": "EMA(C, 12)"},
        )
        assert inspect_rec.status_code == 200, inspect_rec.text
        assert inspect_rec.json()["input_requirement"]["uses_recursive_window"] is True

        n_change_def = client.get("/api/workbench/formulas/builtin-n-day-change").json()
        assert n_change_def["input_requirement"]["uses_recursive_window"] is False
        trial_n6 = client.post(
            "/api/workbench/formulas/trial-batch",
            json={
                "mode": "security",
                "securities": [{"market": "SH", "code": "600519"}],
                "definition": n_change_def,
                "use": {
                    "formula_id": "builtin-n-day-change",
                    "outputs": ["涨幅"],
                    "parameters": {"N": {"kind": "constant", "value": 6}},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": None},
                },
            },
        )
        assert trial_n6.status_code == 200, trial_n6.text
        assert trial_n6.json()["items"][0]["status"] == "ok"

        bad_n6 = client.post(
            "/api/workbench/formulas/trial-batch",
            json={
                "mode": "security",
                "securities": [{"market": "SH", "code": "600519"}],
                "definition": n_change_def,
                "use": {
                    "formula_id": "builtin-n-day-change",
                    "outputs": ["涨幅"],
                    "parameters": {"N": {"kind": "constant", "value": 6}},
                    "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 120},
                },
            },
        )
        assert bad_n6.status_code == 422 or bad_n6.status_code == 400
        assert bad_n6.json()["parameter"] == "window"

        clock.advance(10)
        fail_flag["fail"] = True
        fail_trial = client.post(
            "/api/workbench/formulas/trial-batch",
            json={
                "mode": "security",
                "securities": [{"market": "SH", "code": "600519"}],
                "expression": {"kind": "expression", "text": "COALESCE(DYNAINFO(7), 10)"},
            },
        )
        assert fail_trial.status_code >= 500
        assert fail_trial.json()["code"] == "read_failed"
