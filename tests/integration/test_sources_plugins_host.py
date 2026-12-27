from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from tradedag_sdk import (
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Security,
)
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourcesCapability,
    SourceStrategy,
    StopSignal,
)

from tradedag.platform.db import DATABASE_NAME, Settings, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources._sql import SourceStore

BASE = "http://127.0.0.1:9001"
BJ = timezone(timedelta(hours=8))


class _Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at
        self._origin = at
        self.scheduler_wake = Event()

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return (self.at - self._origin).total_seconds()


def _make_source_plugin(
    pid: str,
    display_name: str,
    catalog: tuple[SourceStrategy, ...],
    read_handler: Callable[
        [str, date, datetime, tuple[ObservedMember, ...], dict[str, ConfigValue]], SourceObservation
    ],
    *,
    version_str: str = "1.0.0",
    fail_start_message: str | None = None,
    events: list[str] | None = None,
) -> PluginDescriptor:
    log = events if events is not None else []

    class _Cap(SourcesCapability):
        def __init__(self, cfg: dict[str, ConfigValue]) -> None:
            self._cfg = cfg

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
            stop: StopSignal | None = None,
        ) -> SourceObservation:
            del as_of, stop
            return read_handler(strategy_id, trading_date, deadline, observed, self._cfg)

    class _Plugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: _Cap | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("mode", "模式", "text", "运行模式", default="standard"),
                ConfigField("token", "凭据", "secret", "访问凭据", required=False),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            log.append(f"start:{pid}")
            if fail_start_message is not None:
                raise RuntimeError(fail_start_message)
            self._cap = _Cap(dict(self.config))

        def capability(self, capability_id: str) -> object | None:
            if capability_id == SOURCES_CAPABILITY_ID:
                return self._cap
            return None

        def close(self) -> None:
            log.append(f"close:{pid}")

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=pid,
            name=display_name,
            version=version_str,
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
        ),
        plugin_class=_Plugin,
    )


def _http_client(app) -> TestClient:
    return TestClient(
        app,
        base_url=BASE + "/api/workbench/",
        client=("127.0.0.1", 3222),
        headers={"Origin": BASE},
    )


def _call(http: TestClient, method: str, path: str, body: dict | None = None) -> Any:
    headers = {"Idempotency-Key": uuid4().hex}
    response = (
        http.request(method, path, headers=headers, json=body)
        if body is not None
        else http.request(method, path, headers=headers)
    )
    assert response.is_success, (method, path, response.status_code, response.text)
    return response.json()


def _create_ready_workflow(
    http: TestClient, name: str, nodes: dict[str, dict], edges: list[tuple[str, str]]
) -> tuple[str, str]:
    wf = _call(http, "POST", "workflows", {"name": name})
    assert isinstance(wf, dict)
    wid = wf["workflow_id"]
    roots = [nid for nid, cfg in nodes.items() if cfg["kind"] in ("source", "positions")]
    all_nodes = {
        "entry": {"kind": "trigger", "name": "手动入口", "schedule": {"mode": "manual"}},
        **nodes,
    }
    graph = {
        "nodes": [{"node_id": nid, "x": 0, "y": 0, "enabled": True, "config": cfg} for nid, cfg in all_nodes.items()],
        "edges": [
            {
                "edge_id": f"start-{root}",
                "source_node_id": "entry",
                "source_port_id": "start",
                "target_node_id": root,
                "target_port_id": "start",
                "kind": "start",
            }
            for root in roots
        ]
        + [
            {
                "edge_id": f"d-{idx}",
                "source_node_id": a,
                "source_port_id": "out",
                "target_node_id": b,
                "target_port_id": "in",
                "kind": "data",
            }
            for idx, (a, b) in enumerate(edges)
        ],
    }
    saved = _call(
        http, "POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph}
    )
    assert isinstance(saved, dict)
    _call(http, "POST", f"workflows/{wid}/resume")
    _call(http, "POST", f"workflows/{wid}/entries/entry/resume")
    return wid, saved["revision_id"]


def _wait_run(http: TestClient, clock: _Clock, run_id: str, expected_status: str) -> dict:
    previous = monotonic()
    deadline = previous + 10.0
    while monotonic() < deadline:
        run = _call(http, "GET", f"runs/{run_id}")
        assert isinstance(run, dict)
        if run["status"] != "running":
            assert run["status"] == expected_status, (run, _call(http, "GET", f"runs/{run_id}/results"))
            return run
        sleep(0.01)
        current = monotonic()
        clock.at += timedelta(seconds=current - previous)
        clock.scheduler_wake.set()
        previous = current
    raise AssertionError((f"轮次 {run_id} 未在预期时间内结束", _call(http, "GET", f"runs/{run_id}/results")))


def test_multiple_source_plugins_distinguish_same_strategy_and_record_plugin_id(tmp_path: Path) -> None:
    data_dir = tmp_path / "live"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_multiple_selection("sources", ("alpha_src", "beta_src"))
    settings.save_plugin_config("alpha_src", {"mode": "a", "token": "secret-a"})
    settings.save_plugin_config("beta_src", {"mode": "b", "token": "secret-b"})

    clock = _Clock(datetime(2026, 11, 20, 9, 31, tzinfo=BJ))
    same_catalog = (SourceStrategy("top10", "精选十股"),)
    alpha = _make_source_plugin(
        "alpha_src",
        "来源甲",
        same_catalog,
        lambda sid, day, deadline, observed, cfg: SourceObservation(
            "complete",
            members=(Security("SZ", "000001", "平安银行"), Security("SZ", "000002", "万科A")),
            received_at=clock.now(),
        ),
    )
    beta = _make_source_plugin(
        "beta_src",
        "来源乙",
        same_catalog,
        lambda sid, day, deadline, observed, cfg: SourceObservation(
            "complete",
            members=(Security("SZ", "000002", "万科A"), Security("SZ", "000003", "国农科技")),
            received_at=clock.now(),
        ),
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha, beta),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        groups = _call(http, "GET", "strategies")
        assert groups == [
            {
                "plugin_id": "alpha_src",
                "plugin_name": "来源甲",
                "available": True,
                "reason": None,
                "strategies": [
                    {"plugin_id": "alpha_src", "strategy_id": "top10", "name": "精选十股", "point_in_time": True}
                ],
            },
            {
                "plugin_id": "beta_src",
                "plugin_name": "来源乙",
                "available": True,
                "reason": None,
                "strategies": [
                    {"plugin_id": "beta_src", "strategy_id": "top10", "name": "精选十股", "point_in_time": True}
                ],
            },
        ]
        wid, rev = _create_ready_workflow(
            http,
            "多来源并集",
            {
                "src_a": {"kind": "source", "plugin_id": "alpha_src", "strategy_id": "top10"},
                "src_b": {"kind": "source", "plugin_id": "beta_src", "strategy_id": "top10"},
                "join": {"kind": "set", "operation": "union"},
            },
            [("src_a", "join"), ("src_b", "join")],
        )
        run = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})
        assert isinstance(run, dict)
        _wait_run(http, clock, run["run_id"], "succeeded")

        results = {item["node_id"]: item for item in _call(http, "GET", f"runs/{run['run_id']}/results")["items"]}
        assert results["src_a"]["inputs"][0]["source"] == "alpha_src"
        assert results["src_b"]["inputs"][0]["source"] == "beta_src"
        assert results["src_a"]["inputs"][0]["input_id"] != results["src_b"]["inputs"][0]["input_id"]

        join_members = _call(http, "GET", f"runs/{run['run_id']}/nodes/join/ports/out/members")["items"]
        assert {member["subject"]["code"]: member["subject"]["name"] for member in join_members} == {
            "000001": "平安银行",
            "000002": "万科A",
            "000003": "国农科技",
        }
        by_code = {m["subject"]["code"]: m["source_ids"] for m in join_members}
        assert by_code == {
            "000001": ["alpha_src/top10"],
            "000002": ["alpha_src/top10", "beta_src/top10"],
            "000003": ["beta_src/top10"],
        }


def test_two_workflows_share_inflight_read_and_completed_snapshot_across_host(tmp_path: Path) -> None:
    data_dir = tmp_path / "live"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_multiple_selection("sources", ("alpha_src",))
    settings.save_plugin_config("alpha_src", {"mode": "fast", "token": "shared-secret"})

    clock = _Clock(datetime(2026, 11, 20, 9, 31, tzinfo=BJ))
    entered, release = Event(), Event()
    calls: list[str] = []

    def blocking_read(sid, day, deadline, observed, cfg):
        calls.append(sid)
        entered.set()
        assert release.wait(timeout=15.0)
        return SourceObservation(
            "complete",
            members=(Security("SZ", "000001", "平安银行"),),
            received_at=clock.now(),
        )

    alpha = _make_source_plugin("alpha_src", "来源甲", (SourceStrategy("top10", "精选十股"),), blocking_read)

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        w1, rev1 = _create_ready_workflow(
            http, "流程一", {"src": {"kind": "source", "plugin_id": "alpha_src", "strategy_id": "top10"}}, []
        )
        w2, rev2 = _create_ready_workflow(
            http, "流程二", {"src": {"kind": "source", "plugin_id": "alpha_src", "strategy_id": "top10"}}, []
        )
        r1 = _call(http, "POST", f"workflows/{w1}/entries/entry/runs", {"revision_id": rev1})["run_id"]
        try:
            assert entered.wait(timeout=5.0)
            r2 = _call(http, "POST", f"workflows/{w2}/entries/entry/runs", {"revision_id": rev2})["run_id"]
            clock.scheduler_wake.set()
            sources = app.state.sources
            wait_deadline = monotonic() + 4.0
            while sources.waiting_callers != 2 and monotonic() < wait_deadline:
                sleep(0.005)
            assert sources.waiting_callers == 2, "两个轮次都应等待同一个未完成的来源读取"
            assert calls == ["top10"]
        finally:
            release.set()

        _wait_run(http, clock, r1, "succeeded")
        _wait_run(http, clock, r2, "succeeded")
        res1 = _call(http, "GET", f"runs/{r1}/results")["items"][0]
        res2 = _call(http, "GET", f"runs/{r2}/results")["items"][0]
        assert len(calls) == 1
        assert res1["result_id"] != res2["result_id"]
        assert res1["inputs"][0]["input_id"] == res2["inputs"][0]["input_id"]
        assert res1["inputs"][0]["source"] == "alpha_src"


def test_version_bump_isolates_same_day_progress_while_same_version_and_config_reuse_without_storing_secret(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "live"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_multiple_selection("sources", ("alpha_src",))
    settings.save_plugin_config("alpha_src", {"mode": "standard", "token": "TOP_SECRET_ALPHA_V1"})

    clock = _Clock(datetime(2026, 11, 20, 9, 31, tzinfo=BJ))
    v1_calls: list[str] = []
    alpha_v1 = _make_source_plugin(
        "alpha_src",
        "来源甲",
        (SourceStrategy("top10", "精选十股"),),
        lambda sid, day, deadline, observed, cfg: (
            v1_calls.append(sid),
            SourceObservation("complete", members=(Security("SZ", "000001"),), received_at=clock.now()),
        )[1],
        version_str="1.0.0",
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha_v1,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        wid, rev = _create_ready_workflow(
            http,
            "版本与配置摘要测试",
            {"src": {"kind": "source", "plugin_id": "alpha_src", "strategy_id": "top10"}},
            [],
        )
        r1 = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, r1, "succeeded")
        snap1 = _call(http, "GET", f"runs/{r1}/results")["items"][0]["inputs"][0]["input_id"]
        assert len(v1_calls) == 1

    with replace(WorkbenchDatabase.open(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF").read() as tx:
        publications = SourceStore().list_publications(tx)
    assert len(publications) == 1
    assert publications[0][0][0] == "alpha_src"
    assert "TOP_SECRET_ALPHA_V1" not in str(publications)
    assert b"TOP_SECRET_ALPHA_V1" not in (data_dir / DATABASE_NAME).read_bytes()

    v1_same_cfg_calls: list[str] = []
    alpha_v1_again = _make_source_plugin(
        "alpha_src",
        "来源甲",
        (SourceStrategy("top10", "精选十股"),),
        lambda sid, day, deadline, observed, cfg: (
            v1_same_cfg_calls.append(sid),
            SourceObservation("complete", members=(Security("SZ", "000003"),), received_at=clock.now()),
        )[1],
        version_str="1.0.0",
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha_v1_again,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        r1_again = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, r1_again, "succeeded")
        snap1_again = _call(http, "GET", f"runs/{r1_again}/results")["items"][0]["inputs"][0]["input_id"]
        assert v1_same_cfg_calls == []
        assert snap1_again == snap1

    v2_same_cfg_calls: list[str] = []
    alpha_v2 = _make_source_plugin(
        "alpha_src",
        "来源甲",
        (SourceStrategy("top10", "精选十股"),),
        lambda sid, day, deadline, observed, cfg: (
            v2_same_cfg_calls.append(sid),
            SourceObservation("complete", members=(Security("SZ", "000002"),), received_at=clock.now()),
        )[1],
        version_str="2.0.0",
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha_v2,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        r2 = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, r2, "succeeded")
        snap2 = _call(http, "GET", f"runs/{r2}/results")["items"][0]["inputs"][0]["input_id"]
        assert len(v2_same_cfg_calls) == 1
        assert snap2 != snap1
        r1_history = _call(http, "GET", f"runs/{r1}/results")["items"][0]["inputs"][0]["input_id"]
        assert r1_history == snap1

    with replace(WorkbenchDatabase.open(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF").read() as tx:
        pubs_after_v2 = SourceStore().list_publications(tx)
    assert len(pubs_after_v2) == 2

    Settings(
        replace(WorkbenchDatabase.open(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    ).save_plugin_config("alpha_src", {"mode": "standard", "token": "TOP_SECRET_ALPHA_V2"})
    v2_new_cfg_calls: list[str] = []
    alpha_v2_new = _make_source_plugin(
        "alpha_src",
        "来源甲",
        (SourceStrategy("top10", "精选十股"),),
        lambda sid, day, deadline, observed, cfg: (
            v2_new_cfg_calls.append(sid),
            SourceObservation("complete", members=(Security("SZ", "000002"),), received_at=clock.now()),
        )[1],
        version_str="2.0.0",
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha_v2_new,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        r3 = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, r3, "succeeded")
        snap3 = _call(http, "GET", f"runs/{r3}/results")["items"][0]["inputs"][0]["input_id"]
        assert len(v2_new_cfg_calls) == 1
        assert snap3 != snap1
        assert snap3 != snap2


def test_missing_or_failed_source_plugin_fails_node_explicitly_never_empty_list(tmp_path: Path) -> None:
    data_dir = tmp_path / "live"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_multiple_selection("sources", ("alpha_src",))
    settings.save_plugin_config("alpha_src", {"mode": "standard", "token": "ok"})

    clock = _Clock(datetime(2026, 11, 20, 9, 31, tzinfo=BJ))
    alpha_ok = _make_source_plugin(
        "alpha_src",
        "来源甲",
        (SourceStrategy("top10", "精选十股"),),
        lambda sid, day, deadline, observed, cfg: SourceObservation(
            "complete", members=(Security("SZ", "000001"),), received_at=clock.now()
        ),
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha_ok,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        wid, rev = _create_ready_workflow(
            http,
            "缺失来源失败测试",
            {
                "src": {"kind": "source", "plugin_id": "alpha_src", "strategy_id": "top10"},
                "take": {"kind": "take", "count": 5},
            },
            [("src", "take")],
        )
        ok_run = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, ok_run, "succeeded")
        historical_stamp = _call(http, "GET", f"runs/{ok_run}/results")["items"][0]["inputs"][0]
        assert historical_stamp["source"] == "alpha_src"

    alpha_broken = _make_source_plugin(
        "alpha_src",
        "来源甲",
        (SourceStrategy("top10", "精选十股"),),
        lambda *_: SourceObservation("complete", members=(), received_at=clock.now()),
        fail_start_message="RAW_DRIVER_SECRET_XYZ",
    )
    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(alpha_broken,),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        groups = _call(http, "GET", "strategies")
        assert len(groups) == 1
        assert groups[0]["plugin_id"] == "alpha_src" and groups[0]["available"] is False
        assert groups[0]["reason"] and "RAW_DRIVER_SECRET_XYZ" not in groups[0]["reason"]

        failed_run = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, failed_run, "failed")
        by_node = {r["node_id"]: r for r in _call(http, "GET", f"runs/{failed_run}/results")["items"]}
        assert by_node["src"]["status"] == "read_failed"
        assert by_node["src"]["problem"]["code"] == "read_failed"
        assert "RAW_DRIVER_SECRET_XYZ" not in by_node["src"]["problem"]["message"]
        assert by_node["take"]["status"] == "blocked"

        old_results = _call(http, "GET", f"runs/{ok_run}/results")["items"]
        assert old_results[0]["inputs"][0]["source"] == "alpha_src"

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(),
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        missing_run = _call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        _wait_run(http, clock, missing_run, "failed")
        by_node = {r["node_id"]: r for r in _call(http, "GET", f"runs/{missing_run}/results")["items"]}
        assert by_node["src"]["status"] == "read_failed"
        assert by_node["src"]["problem"]["code"] == "read_failed"
        assert by_node["take"]["status"] == "blocked"
