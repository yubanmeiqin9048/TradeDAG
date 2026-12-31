from datetime import date, datetime, timedelta
from typing import Any
from unittest.mock import create_autospec

import pytest

from tradedag.kernel.types import BEIJING, Rejected
from tradedag.market.models import MarketData
from tradedag.sources.models import SourceResult
from tradedag.workflow.models import (
    DailySchedule,
    Edge,
    Graph,
    IntervalSchedule,
    ManualSchedule,
    Node,
    OrderEventSchedule,
    ScheduleWindow,
    SourceNode,
    TriggerNode,
    WatchlistEventSchedule,
)
from tradedag.workflow.schedules import in_schedule_windows, next_slot, schedule_error, slot_on_day


def _market_calendar(*, closed: set[date] | None = None, unknown_from: date | None = None) -> MarketData:
    market = create_autospec(MarketData, instance=True)

    def trading_day(day: date) -> str:
        if unknown_from is not None and day >= unknown_from:
            return "unknown"
        if closed is not None and day in closed:
            return "closed"
        return "open"

    market.trading_day.side_effect = trading_day
    return market


def test_daily_schedule_supports_multiple_unsorted_and_deduplicated_beijing_times() -> None:
    schedule = DailySchedule("daily", ("14:50:00", "09:30:00", "09:30:00", "11:30:00"))
    assert schedule_error(schedule) is None

    day = date(2026, 11, 20)
    assert slot_on_day(schedule, datetime(2026, 11, 20, 9, 0, 0, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 9, 30, 0, tzinfo=BEIJING
    )
    assert slot_on_day(schedule, datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 9, 30, 0, tzinfo=BEIJING
    )
    assert slot_on_day(schedule, datetime(2026, 11, 20, 9, 30, 1, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 11, 30, 0, tzinfo=BEIJING
    )
    assert slot_on_day(schedule, datetime(2026, 11, 20, 11, 30, 1, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 14, 50, 0, tzinfo=BEIJING
    )
    assert slot_on_day(schedule, datetime(2026, 11, 20, 14, 50, 1, tzinfo=BEIJING)) is None

    market = _market_calendar(closed={date(2026, 11, 21), date(2026, 11, 22)})
    due, err = next_slot(schedule, datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING), market)
    assert (due, err) == (datetime(2026, 11, 20, 11, 30, 0, tzinfo=BEIJING), None)

    due_after_last, err_after_last = next_slot(schedule, datetime(2026, 11, 20, 14, 50, 0, tzinfo=BEIJING), market)
    assert (due_after_last, err_after_last) == (datetime(2026, 11, 23, 9, 30, 0, tzinfo=BEIJING), None)
    assert day == date(2026, 11, 20)


def test_scheduling_is_independent_of_trading_hours_including_lunch_premarket_and_afterhours() -> None:
    daily = DailySchedule("daily", ("08:00:00", "12:00:00", "16:30:00"))
    assert schedule_error(daily) is None
    assert slot_on_day(daily, datetime(2026, 11, 20, 11, 30, 0, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 12, 0, 0, tzinfo=BEIJING
    )

    interval = IntervalSchedule("interval", 60, (ScheduleWindow("11:30:00", "13:00:00"),))
    assert schedule_error(interval) is None
    assert slot_on_day(interval, datetime(2026, 11, 20, 11, 30, 0, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 11, 30, 0, tzinfo=BEIJING
    )
    assert slot_on_day(interval, datetime(2026, 11, 20, 11, 30, 1, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 11, 31, 0, tzinfo=BEIJING
    )
    assert slot_on_day(interval, datetime(2026, 11, 20, 12, 59, 0, tzinfo=BEIJING)) == datetime(
        2026, 11, 20, 12, 59, 0, tzinfo=BEIJING
    )
    assert slot_on_day(interval, datetime(2026, 11, 20, 12, 59, 1, tzinfo=BEIJING)) is None


def test_interval_schedule_rejects_inverted_and_overlapping_windows() -> None:
    assert schedule_error(ManualSchedule("manual")) is None
    assert schedule_error(IntervalSchedule("interval", 10, (ScheduleWindow("10:00:00", "10:00:00"),))) is not None
    assert (
        schedule_error(
            IntervalSchedule(
                "interval",
                10,
                (ScheduleWindow("09:30:00", "10:05:00"), ScheduleWindow("10:00:00", "11:00:00")),
            )
        )
        is not None
    )


def test_next_slot_reports_calendar_unknown_reason() -> None:
    schedule = DailySchedule("daily", ("09:30:00",))
    market = _market_calendar(unknown_from=date(2026, 11, 21))
    now = datetime(2026, 11, 20, 15, 0, 0, tzinfo=BEIJING)
    due, err = next_slot(schedule, now, market)
    assert due is None and err is not None and "2026-11-21" in err
    assert now + timedelta(days=1) == datetime(2026, 11, 21, 15, 0, 0, tzinfo=BEIJING)


def test_entry_control_has_no_second_layer_workflow_pause_and_aggregates_run_state(workflow_setup) -> None:
    service, uow, sources, _market, _formulas, _ledger, _execution, clock = workflow_setup
    sources.candidates.side_effect = lambda p, s, d, _dl: SourceResult(
        p, s, d, "complete", (), clock.now(), snapshot_id="s1"
    )

    w = service.create("单层入口控制")
    wid = w.workflow_id
    assert w.run_state == "paused" and w.running_entries == 0 and w.paused

    graph = Graph(
        (
            Node("e1", 0, 0, True, TriggerNode("trigger", "入口一", ManualSchedule("manual"))),
            Node("e2", 0, 0, True, TriggerNode("trigger", "入口二", DailySchedule("daily", ("10:30:00",)))),
            Node("src", 0, 0, True, SourceNode("source", "niulai", "a")),
        ),
        (
            Edge("e1-src", "e1", "start", "src", "start", "start"),
            Edge("e2-src", "e2", "start", "src", "start", "start"),
        ),
    )
    rev = service.save(wid, w.revision_id, graph).revision_id
    entries = {e.entry_id: e for e in service.list_entries(wid).items}
    assert all(e.paused and not e.live_authorized and not e.simulated_authorized for e in entries.values())
    assert service.get_workflow(wid).run_state == "paused"

    service.control_entry(wid, "e1", "resume")
    partial_wf = service.get_workflow(wid)
    assert partial_wf.run_state == "partial"
    assert partial_wf.running_entries == 1
    assert partial_wf.entry_count == 2
    assert not partial_wf.paused
    with uow.read() as tx:
        assert service.workflow_activity_counts_in_tx(tx) == (1, 1)

    run = service.trigger(wid, "e1", rev, "t1")
    assert run.entry_id == "e1"
    with pytest.raises(Rejected) as paused_err:
        service.trigger(wid, "e2", rev, "t2")
    assert paused_err.value.problem.code == "paused"

    service.control_entry(wid, "e2", "resume")
    running_wf = service.get_workflow(wid)
    assert running_wf.run_state == "running" and running_wf.running_entries == 2 and not running_wf.paused
    e2_overview = {e.entry_id: e for e in service.list_entries(wid).items}["e2"]
    assert e2_overview.next_scheduled_at is not None

    service.authorize_entry(wid, "e1", "live", True)
    service.authorize_entry(wid, "e2", "simulated", True)
    paused_wf = service.control(wid, "pause")
    assert paused_wf.run_state == "paused" and paused_wf.running_entries == 0 and paused_wf.paused
    entries_after_pause = {e.entry_id: e for e in service.list_entries(wid).items}
    assert entries_after_pause["e1"].paused and entries_after_pause["e2"].paused
    assert entries_after_pause["e1"].live_authorized and not entries_after_pause["e1"].simulated_authorized
    assert not entries_after_pause["e2"].live_authorized and entries_after_pause["e2"].simulated_authorized

    resumed_wf = service.control(wid, "resume")
    assert resumed_wf.run_state == "running" and resumed_wf.running_entries == 2 and not resumed_wf.paused
    entries_after_resume = {e.entry_id: e for e in service.list_entries(wid).items}
    assert not entries_after_resume["e1"].paused and not entries_after_resume["e2"].paused
    assert entries_after_resume["e1"].live_authorized and entries_after_resume["e2"].simulated_authorized

    copied = service.copy(wid, "复制图")
    assert copied.run_state == "paused" and copied.running_entries == 0 and copied.paused
    copied_entries = service.list_entries(copied.workflow_id).items
    assert len(copied_entries) == 2
    assert all(e.paused and not e.live_authorized and not e.simulated_authorized for e in copied_entries)


def test_persistent_permissions_across_four_combinations_edits_day_cross_pause_and_restart(tmp_path) -> None:
    from tests.support.scenes import Scene, source

    scene = Scene(tmp_path / "perm")
    scene.auction_codes = ["000001"]

    def _buy(unit_ids: list[str], *, confirmation: str = "manual", price: str = "10", shares: int = 200) -> dict:
        return {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": unit_ids,
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
            "rule": {
                "priority": 1,
                "pricing": {"mode": "value", "value": {"kind": "constant", "value": float(price), "unit": "yuan"}},
                "confirmation": confirmation,
            },
        }

    with scene.open() as s:
        live_unit = s.setup_unit("实盘甲", 20000)
        sim_unit = s.call(
            "POST",
            "units",
            {
                "environment": "simulated",
                "name": "模拟乙",
                "max_holdings": 2,
                "initial_cash": "20000",
            },
        )["unit_id"]
        s.call(
            "PUT",
            "formulas/f_perm",
            {
                "formula_id": "f_perm",
                "name": "许可公式",
                "text": "信号:C;",
                "parameters": [],
                "outputs": [{"name": "信号", "kind": "number"}],
            },
        )
        formula_use = {
            "formula_id": "f_perm",
            "outputs": ["信号"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": None},
        }
        wf = s.call("POST", "workflows", {"name": "持久许可"})
        wid = wf["workflow_id"]
        path = f"workflows/{wid}"

        def make_graph(price: str = "10", confirmation: str = "manual") -> dict:
            return {
                "nodes": [
                    {
                        "node_id": "entry",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": {"kind": "trigger", "name": "主入口", "schedule": {"mode": "manual"}},
                    },
                    {"node_id": "src", "x": 0, "y": 0, "enabled": True, "config": source("auction_long")},
                    {
                        "node_id": "route",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "r1",
                                    "name": "命中",
                                    "condition": {
                                        "kind": "group",
                                        "combine": "all",
                                        "items": [
                                            {
                                                "kind": "compare",
                                                "left": {
                                                    "kind": "formula",
                                                    "use": formula_use,
                                                    "output": "信号",
                                                },
                                                "comparison": {
                                                    "operator": "gt",
                                                    "threshold": {"kind": "constant", "value": 0},
                                                    "upper": None,
                                                },
                                            }
                                        ],
                                    },
                                    "custom_name": False,
                                }
                            ],
                        },
                    },
                    {
                        "node_id": "buy",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": _buy([live_unit, sim_unit], confirmation=confirmation, price=price),
                    },
                ],
                "edges": [
                    {
                        "edge_id": "e1",
                        "source_node_id": "entry",
                        "source_port_id": "start",
                        "target_node_id": "src",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "e2",
                        "source_node_id": "src",
                        "source_port_id": "out",
                        "target_node_id": "route",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                    {
                        "edge_id": "e3",
                        "source_node_id": "route",
                        "source_port_id": "r1",
                        "target_node_id": "buy",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                ],
            }

        rev = s.call("POST", f"{path}/revisions", {"expected_revision_id": wf["revision_id"], "graph": make_graph()})[
            "revision_id"
        ]
        s.call("POST", f"{path}/entries/entry/resume")

        def run_statuses(live_auth: bool, sim_auth: bool) -> dict[str, str]:
            s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": live_auth})
            s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "simulated", "authorized": sim_auth})
            rid = s.run(wid, rev)
            (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
            plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
            statuses = {p["environment"]: p["status"] for p in plans}
            for p in plans:
                if p["status"] == "pending":
                    s.call("POST", f"plans/{p['plan_id']}/cancel")
            return statuses

        assert run_statuses(False, False) == {"live": "preview", "simulated": "preview"}
        assert run_statuses(True, False) == {"live": "pending", "simulated": "preview"}
        assert run_statuses(False, True) == {"live": "preview", "simulated": "pending"}
        assert run_statuses(True, True) == {"live": "pending", "simulated": "pending"}

        rid_both = s.run(wid, rev)
        (batch_both,) = s.call("GET", f"batches?run_id={rid_both}")["items"]
        plans_both = {p["environment"]: p for p in s.call("GET", f"plans?batch_id={batch_both['batch_id']}")["items"]}
        assert plans_both["live"]["status"] == "pending" and plans_both["simulated"]["status"] == "pending"
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": False})
        assert s.call("GET", f"plans/{plans_both['live']['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"plans/{plans_both['simulated']['plan_id']}")["status"] == "pending"
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": True})
        assert s.call("GET", f"plans/{plans_both['live']['plan_id']}")["status"] == "invalid"
        s.call("POST", f"plans/{plans_both['simulated']['plan_id']}/cancel")

        s.call(
            "PUT",
            "formulas/f_perm",
            {
                "formula_id": "f_perm",
                "name": "许可公式改",
                "text": "信号:C;",
                "parameters": [],
                "outputs": [{"name": "信号", "kind": "number"}],
            },
        )
        s.call("PUT", f"units/{live_unit}", {"name": "实盘甲改", "max_holdings": 3})
        rev = s.call("POST", f"{path}/revisions", {"expected_revision_id": rev, "graph": make_graph(price="10.01")})[
            "revision_id"
        ]
        s.call("POST", f"{path}/pause")
        s.call("POST", f"{path}/resume")
        scene.clock.at = scene.clock.at + timedelta(days=3)
        (entry_before_restart,) = s.call("GET", f"{path}/entries")["items"]
        assert entry_before_restart["live_authorized"] and entry_before_restart["simulated_authorized"]

        rid_pre = s.run(wid, rev)
        (batch_pre,) = s.call("GET", f"batches?run_id={rid_pre}")["items"]
        pre_plans = s.call("GET", f"plans?batch_id={batch_pre['batch_id']}")["items"]
        assert all(p["status"] == "pending" for p in pre_plans)

    with scene.open() as s:
        (entry_after_restart,) = s.call("GET", f"{path}/entries")["items"]
        wf_after_restart = s.call("GET", path)
        assert not entry_after_restart["paused"]
        assert entry_after_restart["live_authorized"] and entry_after_restart["simulated_authorized"]
        assert wf_after_restart["live_authorized"] and wf_after_restart["simulated_authorized"]
        assert wf_after_restart["run_state"] == "running"
        for p in pre_plans:
            assert s.call("GET", f"plans/{p['plan_id']}")["status"] == "invalid"

        rid_post = s.run(wid, rev)
        (batch_post,) = s.call("GET", f"batches?run_id={rid_post}")["items"]
        post_plans = s.call("GET", f"plans?batch_id={batch_post['batch_id']}")["items"]
        assert {p["environment"]: p["status"] for p in post_plans} == {"live": "pending", "simulated": "pending"}

        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": False})
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "simulated", "authorized": False})

    with scene.open() as s:
        (entry_off,) = s.call("GET", f"{path}/entries")["items"]
        assert not entry_off["live_authorized"] and not entry_off["simulated_authorized"]


def test_effective_deadline_reason_and_window_end_does_not_truncate_admitted_run(tmp_path) -> None:
    from time import monotonic, sleep

    from tests.support.scenes import Scene, source

    scene = Scene(tmp_path / "deadlines")
    start = scene.clock.at.replace(hour=9, minute=29, second=40, microsecond=0)
    scene.clock.at = start
    scene.auction_codes = ["000001"]
    cutoff = start + timedelta(seconds=20)
    with scene.open() as s:
        unit = s.setup_unit("期限测试", 20000)
        wf = s.call("POST", "workflows", {"name": "期限与窗口"})
        wid = wf["workflow_id"]
        path = f"workflows/{wid}"
        buy_cfg: dict[str, Any] = {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [unit],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200, "unit": "shares"}},
            "rule": {
                "priority": 0,
                "confirmation": "manual",
                "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
            },
        }
        graph: dict[str, Any] = {
            "nodes": [
                {
                    "node_id": "entry",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trigger",
                        "name": "窗口入口",
                        "schedule": {
                            "mode": "interval",
                            "seconds": 5,
                            "windows": [{"start": "09:29:41", "end": "09:29:45"}],
                        },
                        "run_seconds": 120,
                        "result_seconds": 40,
                        "plan_seconds": 15,
                    },
                },
                {"node_id": "src", "x": 0, "y": 0, "enabled": True, "config": source("auction_long")},
                {"node_id": "buy", "x": 0, "y": 0, "enabled": True, "config": buy_cfg},
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "entry",
                    "source_port_id": "start",
                    "target_node_id": "src",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "src",
                    "source_port_id": "out",
                    "target_node_id": "buy",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        rev = s.call("POST", f"{path}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})[
            "revision_id"
        ]
        s.call("POST", f"{path}/entries/entry/resume")
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": True})

        s.advance(start + timedelta(seconds=1))
        (run,) = s.call("GET", f"{path}/runs")["items"]
        rid = run["run_id"]

        def results() -> dict[str, dict]:
            return {r["node_id"]: r for r in s.call("GET", f"runs/{rid}/results")["items"]}

        until = monotonic() + 8
        while monotonic() < until and results()["src"]["deadline"] != cutoff.isoformat():
            sleep(0.02)
        waiting_src = results()["src"]
        assert waiting_src["status"] == "waiting"
        assert waiting_src["deadline"] == cutoff.isoformat()
        assert waiting_src["deadline_reason"] == "来源发布截止"

        s.auction_codes.append("000002")
        s.clock.at = start + timedelta(seconds=11)
        s.wake_scheduler()
        s.wait_run(rid, advance_clock=False)

        done = results()
        assert done["src"]["status"] == "succeeded"
        assert done["src"]["deadline"] == run["deadline"]
        assert done["src"]["deadline_reason"] == "本轮最长运行期限"

        plans = s.call("GET", "plans?status=pending")["items"]
        assert len(plans) == 2
        assert all(p["deadline_reason"] == "当前交易时段截止" for p in plans)
        assert all(p["deadline"] == start.replace(hour=9, minute=30, second=0).isoformat() for p in plans)

        for p in plans:
            s.call("POST", f"plans/{p['plan_id']}/cancel")
        s.clock.at = start + timedelta(seconds=30)
        manual_rid = s.run(wid, rev, entry="entry", wait=False)
        s.wait_run(manual_rid, advance_clock=False)
        assert s.call("GET", f"runs/{manual_rid}")["status"] == "succeeded"
        manual_plans = s.call("GET", "plans?status=pending")["items"]
        assert len(manual_plans) == 2
        assert all(p["deadline_reason"] == "计划有效期" for p in manual_plans)
        assert all(p["deadline"] == (start + timedelta(seconds=45)).isoformat() for p in manual_plans)

        entry_node: dict[str, Any] = graph["nodes"][0]
        entry_config: dict[str, Any] = entry_node["config"]
        entry_config["schedule"] = {
            "mode": "daily",
            "times": ["12:00:00", "12:00:00", "12:05:00"],
        }
        rev = s.call("POST", f"{path}/revisions", {"expected_revision_id": rev, "graph": graph})["revision_id"]
        (switched,) = s.call("GET", f"{path}/entries")["items"]
        assert switched["entry_id"] == "entry"
        assert not switched["paused"] and switched["live_authorized"] and not switched["simulated_authorized"]
        assert switched["schedule"] == {"mode": "daily", "times": ["12:00:00", "12:00:00", "12:05:00"]}
        assert switched["next_scheduled_at"] == start.replace(hour=12, minute=0, second=0).isoformat()

        s.advance(start.replace(hour=12, minute=0, second=0))
        runs_at_noon = s.call("GET", f"{path}/runs")["items"]
        assert runs_at_noon[0]["scheduled_at"] == start.replace(hour=12, minute=0, second=0).isoformat()
        s.wait_run(runs_at_noon[0]["run_id"], advance_clock=False)

        s.advance(start.replace(hour=12, minute=5, second=0))
        runs_at_1205 = s.call("GET", f"{path}/runs")["items"]
        assert runs_at_1205[0]["scheduled_at"] == start.replace(hour=12, minute=5, second=0).isoformat()
        s.wait_run(runs_at_1205[0]["run_id"], advance_clock=False)
        assert s.call("GET", f"{path}/runs")["total"] == 4


def test_copy_rewrites_event_trigger_direct_data_edges(workflow_setup) -> None:
    from tradedag.formula.models import ConstantValue, FieldRefValue
    from tradedag.workflow.models import (
        CompareCondition,
        Comparison,
        ConditionGroup,
        OrderEventSchedule,
        RouteNode,
        RouteRule,
    )

    service, _uow, _sources, _market, _formulas, _ledger, _execution, _clock = workflow_setup
    wf = service.create("事件入口图")
    rule = RouteRule(
        "r1",
        "现价过滤",
        ConditionGroup(
            "all",
            (CompareCondition(FieldRefValue("market", "last"), Comparison("gt", ConstantValue(1))),),
        ),
    )
    graph = Graph(
        (
            Node(
                "ev_entry",
                0,
                0,
                True,
                TriggerNode("trigger", "成交事件", OrderEventSchedule("order_event", "each_fill")),
            ),
            Node("route", 200, 0, True, RouteNode("route", (rule,))),
        ),
        (Edge("e_data", "ev_entry", "out", "route", "in", "data"),),
    )
    service.save(wf.workflow_id, wf.revision_id, graph)

    copied = service.copy(wf.workflow_id, "事件入口复制图")
    copied_rev = service.get_revision(copied.workflow_id, copied.revision_id)
    trigger_ids = {n.node_id for n in copied_rev.graph.nodes if isinstance(n.config, TriggerNode)}
    assert len(trigger_ids) == 1
    new_entry_id = next(iter(trigger_ids))
    assert new_entry_id != "ev_entry"
    assert len(copied_rev.graph.edges) == 1
    assert copied_rev.graph.edges[0].kind == "data"
    assert copied_rev.graph.edges[0].source_node_id == new_entry_id
    assert copied_rev.graph.edges[0].target_node_id == "route"


def test_idle_tick_and_dispatch_do_not_open_write_transaction(workflow_setup, monkeypatch) -> None:
    service, uow, sources, _market, _formulas, _ledger, _execution, clock = workflow_setup
    sources.candidates.side_effect = lambda p, s, d, _dl: SourceResult(
        p, s, d, "complete", (), clock.now(), snapshot_id="s1"
    )

    wf = service.create("空闲调度不写库")
    graph = Graph(
        (
            Node("e1", 0, 0, True, TriggerNode("trigger", "定时入口", DailySchedule("daily", ("10:30:00",)))),
            Node("src", 0, 0, True, SourceNode("source", "niulai", "a")),
        ),
        (Edge("e1-src", "e1", "start", "src", "start", "start"),),
    )
    service.save(wf.workflow_id, wf.revision_id, graph)
    service.control_entry(wf.workflow_id, "e1", "resume")

    writes = 0
    original_write = uow.write

    def counted_write():
        nonlocal writes
        writes += 1
        return original_write()

    monkeypatch.setattr(uow, "write", counted_write)

    for second in range(3):
        clock.now.return_value = datetime(2026, 11, 20, 9, 30, second, tzinfo=BEIJING)
        service.tick(clock.now())
        service.dispatch_queued_events(clock.now())
    assert writes == 0

    clock.now.return_value = datetime(2026, 11, 20, 10, 30, 0, tzinfo=BEIJING)
    service.tick(clock.now())
    assert writes >= 1
    assert service.list_runs(wf.workflow_id).total == 1


def test_event_schedule_optional_windows_validation_and_matching() -> None:
    windows = (ScheduleWindow("09:30:00", "11:30:00"), ScheduleWindow("13:00:00", "14:57:00"))
    assert schedule_error(WatchlistEventSchedule("watchlist_event", "wl-1", "joined")) is None
    assert schedule_error(WatchlistEventSchedule("watchlist_event", "wl-1", "joined", windows=windows)) is None
    assert schedule_error(OrderEventSchedule("order_event", "each_fill", windows=windows)) is None

    inverted = (ScheduleWindow("14:57:00", "14:57:00"),)
    overlapping = (ScheduleWindow("09:30:00", "10:30:00"), ScheduleWindow("10:00:00", "11:00:00"))
    assert schedule_error(WatchlistEventSchedule("watchlist_event", "wl-1", "joined", windows=inverted)) is not None
    assert schedule_error(WatchlistEventSchedule("watchlist_event", "wl-1", "joined", windows=overlapping)) is not None
    assert schedule_error(OrderEventSchedule("order_event", "each_fill", windows=inverted)) is not None
    assert schedule_error(OrderEventSchedule("order_event", "each_fill", windows=overlapping)) is not None

    assert in_schedule_windows((), datetime(2026, 11, 20, 14, 58, 0, tzinfo=BEIJING)) is True
    assert in_schedule_windows(windows, datetime(2026, 11, 20, 9, 29, 59, tzinfo=BEIJING)) is False
    assert in_schedule_windows(windows, datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING)) is True
    assert in_schedule_windows(windows, datetime(2026, 11, 20, 11, 30, 0, tzinfo=BEIJING)) is False
    assert in_schedule_windows(windows, datetime(2026, 11, 20, 14, 56, 59, tzinfo=BEIJING)) is True
    assert in_schedule_windows(windows, datetime(2026, 11, 20, 14, 57, 0, tzinfo=BEIJING)) is False


def test_phase_end_tracks_physical_exchange_sessions_only() -> None:
    from tradedag.trading.rules import phase_end

    def bj(h: int, m: int, s: int = 0) -> datetime:
        return datetime(2026, 11, 20, h, m, s, tzinfo=BEIJING)

    assert phase_end(bj(9, 15, 0)) == bj(9, 25, 0)
    assert phase_end(bj(9, 25, 0)) == bj(9, 30, 0)
    assert phase_end(bj(9, 30, 0)) == bj(11, 30, 0)
    assert phase_end(bj(13, 0, 0)) == bj(14, 57, 0)
    assert phase_end(bj(14, 57, 0)) == bj(15, 0, 0)
    assert phase_end(bj(11, 30, 0), discrete_backtest=True) == bj(14, 57, 0)

    for closed_at in (bj(9, 14, 59), bj(11, 30, 0), bj(12, 0, 0), bj(15, 0, 0)):
        with pytest.raises(Rejected) as err:
            phase_end(closed_at)
        assert err.value.problem.code == "blocked"
