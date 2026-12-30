from datetime import timedelta
from unittest.mock import ANY, Mock

import pytest

from tradedag.formula.models import ConstantValue, FormulaOutputValue
from tradedag.kernel.types import Rejected
from tradedag.workflow.models import (
    DailySchedule,
    Edge,
    Graph,
    ManualSchedule,
    Node,
    PositionsNode,
    SecuritiesNode,
    SourceNode,
    TriggerNode,
)
from tradedag.workflow.service import WorkflowSubmissionGate


def test_revision_conflict(workflow_setup):
    service, *_ = workflow_setup
    w = service.create("新流程")
    assert w.paused and not w.live_authorized and not w.simulated_authorized
    graph = Graph((Node("a", 0, 0, True, SourceNode("source", "niulai", "first")),), ())
    r = service.save(w.workflow_id, w.revision_id, graph)
    with pytest.raises(Rejected) as conflict:
        service.save(w.workflow_id, w.revision_id, graph)
    assert conflict.value.problem.current_revision_id == r.revision_id
    assert service.get_revision(w.workflow_id, w.revision_id).graph.nodes == ()


def _finished(service, rid):
    import time

    stop = time.monotonic() + 4
    while time.monotonic() < stop:
        r = service.get_run(rid)
        if r.status != "running":
            return r
        time.sleep(0.01)
    pytest.fail("轮次未结束")


def _entry_graph(graph):
    entry = Node("entry", 0, 0, True, TriggerNode("trigger", "手动检查", ManualSchedule("manual")))
    edges = tuple(
        Edge(f"start-{n.node_id}", "entry", "start", n.node_id, "start", "start")
        for n in graph.nodes
        if isinstance(n.config, (SourceNode, PositionsNode, SecuritiesNode))
    )
    return Graph((entry, *graph.nodes), (*edges, *graph.edges))


def _ready(service, graph, *, authorized: bool = False):
    w = service.create("图")
    wid = w.workflow_id
    r = service.save(wid, w.revision_id, _entry_graph(graph))
    service.control_entry(wid, "entry", "resume")
    service.control(wid, "resume")
    if authorized:
        service.authorize(wid, "live", True)
        service.authorize(wid, "simulated", True)
    return wid, r.revision_id


def test_graph_submission_actions_only_set_entry_permissions(workflow_setup):
    service, *_ = workflow_setup
    w = service.create("批量提交控制")
    wid = w.workflow_id
    assert not service.authorize(wid, "live", True).live_authorized
    graph = _entry_graph(Graph((Node("source", 0, 0, True, SourceNode("source", "niulai", "a")),), ()))
    second = Node("second", 0, 0, True, TriggerNode("trigger", "第二入口", ManualSchedule("manual")))
    service.save(
        wid,
        w.revision_id,
        Graph(
            (*graph.nodes, second), (*graph.edges, Edge("second-start", "second", "start", "source", "start", "start"))
        ),
    )
    assert service.authorize(wid, "live", True).live_authorized
    assert all(
        entry.paused and entry.live_authorized and not entry.simulated_authorized
        for entry in service.list_entries(wid).items
    )

    service.authorize_entry(wid, "entry", "live", False)
    assert not service.get_workflow(wid).live_authorized
    assert not service.list_workflows().items[0].live_authorized
    assert {entry.entry_id: entry.live_authorized for entry in service.list_entries(wid).items} == {
        "entry": False,
        "second": True,
    }

    assert not service.authorize(wid, "live", False).live_authorized
    assert not any(entry.live_authorized for entry in service.list_entries(wid).items)
    assert service.authorize_entry(wid, "second", "live", True).live_authorized
    assert not service.get_workflow(wid).live_authorized
    assert service.authorize(wid, "live", True).live_authorized
    assert service.rename(wid, "改名").live_authorized
    assert service.control(wid, "resume").live_authorized
    archived_wf = service.control(wid, "archive")
    assert not archived_wf.live_authorized and not archived_wf.simulated_authorized
    assert not any(entry.live_authorized or entry.simulated_authorized for entry in service.list_entries(wid).items)


def test_entry_permission_applies_to_manual_and_scheduled_rounds(workflow_setup, monkeypatch):
    service, db, _, _, _, _, execution, clock = workflow_setup
    w = service.create("入口可独立提交")
    wid = w.workflow_id
    now = clock.now()
    due = now + timedelta(seconds=1)
    manual = Node("manual", 0, 0, True, TriggerNode("trigger", "手动", ManualSchedule("manual")))
    scheduled = Node(
        "scheduled", 0, 0, True, TriggerNode("trigger", "定时", DailySchedule("daily", (due.strftime("%H:%M:%S"),)))
    )
    blocked = Node("blocked", 0, 0, True, TriggerNode("trigger", "禁止", ManualSchedule("manual")))
    source = Node("source", 0, 0, True, SourceNode("source", "niulai", "a"))
    entries = (manual, scheduled, blocked)
    graph = Graph(
        (*entries, source), tuple(Edge(e.node_id, e.node_id, "start", "source", "start", "start") for e in entries)
    )
    revision = service.save(wid, w.revision_id, graph)
    service.control(wid, "resume")
    for entry in entries:
        service.control_entry(wid, entry.node_id, "resume")
    service.authorize(wid, "live", False)
    service.authorize_entry(wid, "manual", "live", True)
    service.authorize_entry(wid, "scheduled", "live", True)
    assert not service.get_workflow(wid).live_authorized

    monkeypatch.setattr(service, "_start", Mock())
    service.trigger(wid, "manual", revision.revision_id, "manual-once")
    service.trigger(wid, "blocked", revision.revision_id, "blocked-once")
    clock.now.return_value = due
    service.tick(due)
    runs = {run.entry_id: run.run_id for run in service.list_runs(wid).items}
    assert runs.keys() == {"manual", "scheduled", "blocked"}
    gate = WorkflowSubmissionGate()
    with db.read() as tx:
        gate.require_submission(tx, wid, runs["manual"], due, environment="live")
        gate.require_submission(tx, wid, runs["scheduled"], due, environment="live")
        with pytest.raises(Rejected) as denied:
            gate.require_submission(tx, wid, runs["blocked"], due, environment="live")
        assert denied.value.problem.code == "unauthorized"

    service.authorize(wid, "live", False)
    execution.invalidate_unsent.assert_called_with(ANY, wid, "整图禁止实盘提交", environment="live")
    assert all(run.status == "running" for run in service.list_runs(wid).items)
    service.authorize(wid, "live", True)
    with db.read() as tx:
        for run_id in runs.values():
            with pytest.raises(Rejected) as old:
                gate.require_submission(tx, wid, run_id, due, environment="live")
            assert old.value.problem.code == "unauthorized"


@pytest.mark.parametrize("second, expected", [(False, []), (True, [2])])
def test_strategy_hits_round_counts_distinct_complete_sources(workflow_setup, second, expected):
    from tradedag.formula.models import FieldRefValue
    from tradedag.kernel.types import Security
    from tradedag.sources.models import SourceResult
    from tradedag.workflow.models import (
        CompareCondition,
        Comparison,
        ConditionGroup,
        ConstantOperand,
        RouteNode,
        RouteRule,
        SetNode,
    )

    service, _, sources, _, _, _, _, clock = workflow_setup
    stock = Security("SZ", "000001")
    sources.candidates.side_effect = lambda plugin, strategy, day, deadline: SourceResult(
        plugin,
        strategy,
        day,
        "ready",
        (stock, stock) if strategy == "a" or second else (),
        clock.now(),
        snapshot_id=strategy,
    )
    nodes = tuple(
        Node(str(index), 0, 0, True, SourceNode("source", "niulai", strategy))
        for index, strategy in enumerate(("a", "a", "b"))
    )
    union = Node("union", 120, 0, True, SetNode("set", "union"))
    route = Node(
        "hits",
        240,
        0,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "two_plus",
                    "至少两家",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FieldRefValue("source", "strategy_hit_count"), Comparison("ge", ConstantOperand(2))
                            ),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
    )
    edges = tuple(Edge(node.node_id, node.node_id, "out", "union", "in", "data") for node in nodes) + (
        Edge("union-hits", "union", "out", "hits", "in", "data"),
    )
    graph = Graph((*nodes, union, route), edges)
    workflow, revision = _ready(service, graph)
    run = service.trigger(workflow, "entry", revision, "count")
    assert _finished(service, run.run_id).status == "succeeded"
    result = service.results(run.run_id).items[-1]
    assert [
        member.strategy_hit_count for member in service.members(result.result_id, port_id="two_plus").items
    ] == expected


def test_observe_trade_and_historical_original_rank(workflow_setup):
    from types import SimpleNamespace

    from tradedag_sdk.data import InputSpec

    from tradedag.formula.models import Definition, Dependencies, FieldRefValue, FormulaSnapshot, FormulaUse, Output
    from tradedag.kernel.types import Security
    from tradedag.sources.models import SourceResult
    from tradedag.workflow.models import (
        CompareCondition,
        Comparison,
        ConditionGroup,
        ConstantOperand,
        Edge,
        Pricing,
        RouteNode,
        RouteRule,
        SetNode,
        SortNode,
        SortTerm,
        TakeNode,
        TradeNode,
        TradeRule,
        TradeSizing,
    )

    service, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    now = clock.now()
    stocks = [Security("SZ", f"{i:06}") for i in (3, 1, 2)]
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", tuple(stocks if s == "a" else stocks[1:]), now, snapshot_id="source-snapshot"
    )
    use = FormulaUse("f", ("n",), {}, InputSpec("day", "none", False, 1))
    const = FormulaUse("c", ("n",), {}, use.inputs)
    formulas.snapshot.side_effect = lambda tx, r, u: FormulaSnapshot(
        "snap" + u.formula_id, r, Definition(u.formula_id, "公式", "n:1;", (), (Output("n", "number"),)), u
    )
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"n": 2 if snap.use == const else int(i.subject.code)}
    ledger.units.return_value = (SimpleNamespace(unit_id="unit", archived=False, environment="live"),)
    cfg = [
        SourceNode("source", "niulai", "a"),
        SourceNode("source", "niulai", "b"),
        SetNode("set", "union"),
        SortNode(
            "sort",
            "weighted",
            (
                SortTerm(FormulaOutputValue(use, "n"), "ascending", 1),
                SortTerm(FormulaOutputValue(const, "n"), "descending", 1),
            ),
        ),
        TakeNode("take", 2),
        RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "满足",
                    ConditionGroup(
                        "all",
                        (CompareCondition(FieldRefValue("sort", "rank"), Comparison("eq", ConstantOperand(2), None)),),
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
        TradeNode(
            "trade",
            "buy",
            "fixed",
            ("unit",),
            TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
            TradeRule(0, Pricing("ask", rank=1)),
        ),
    ]
    graph = Graph(
        tuple(Node(str(i), 0, 0, True, c) for i, c in enumerate(cfg)),
        tuple(
            Edge(str(i), str(a), sp, str(b), "in", "data")
            for i, (a, sp, b) in enumerate(
                [(0, "out", 2), (1, "out", 2), (2, "out", 3), (3, "out", 4), (4, "out", 5), (5, "rule-1", 6)]
            )
        ),
    )
    wid, rev = _ready(service, graph)
    run = service.trigger(wid, "entry", rev, "t")
    assert _finished(service, run.run_id).status == "succeeded"
    result = service.results(run.run_id).items[-1]
    (member,) = service.members(result.result_id).items
    assert (member.subject, member.source_ids, member.score, member.rank, member.sort_node_id) == (
        stocks[2],
        ("niulai/a", "niulai/b"),
        50,
        2,
        "3",
    )
    routed = next(n for n in service.results(run.run_id).items if n.node_id == "5")
    assert routed.total == 2 and [(p.port_id, p.total) for p in routed.ports] == [
        ("rule-1", 1),
        ("other", 1),
        ("incomputable", 0),
    ]
    other_members = service.members(routed.result_id, port_id="other")
    assert (
        other_members.total,
        other_members.items[0].rank,
        other_members.items[0].score,
        other_members.items[0].evaluations[0].status,
    ) == (
        1,
        1,
        75,
        "not_matched",
    )
    assert other_members.items[0].outputs and service.members(routed.result_id, 1, 1, port_id="other").items == ()
    assert service.members(routed.result_id, port_id="rule-1").items == (member,)
    assert result.submission_problem is None
    assert execution.plan_batch.call_count == 1
    assert service.trigger(wid, "entry", rev, "t").run_id == run.run_id
    assert execution.plan_batch.call_count == 1


def test_management_routes_use_contract(workflow_setup):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tradedag.http.routes.workflows import router

    service, *_ = workflow_setup
    app = FastAPI()
    app.state.workflows = service
    app.include_router(router)
    client = TestClient(app)
    url = "/api/workbench/workflows"
    data = client.post(url, json={"name": "测试图"}).json()
    assert data["paused"] and not data["live_authorized"] and not data["simulated_authorized"]
    assert client.get(url).json()["items"] == [data]
    palette = client.get("/api/workbench/node-types").json()
    assert len(palette) == 15
    assert len({item["kind"] for item in palette}) == 15


@pytest.mark.parametrize("command", ["inspect", "save"])
def test_source_requires_known_catalog_entry_without_writer_lock(workflow_setup, command):

    service, db, sources, *_ = workflow_setup
    workflow = service.create("目录")
    graph = Graph((Node("n", 0, 0, True, SourceNode("source", "niulai", "unknown")),), ())

    def empty():
        with db.write():
            return ()

    sources.strategies.side_effect = empty
    if command == "inspect":
        issues, _warnings = service.inspect(workflow.workflow_id, graph)
        assert any((p.code, p.node_id, p.field) == ("invalid", "n", "strategy_id") for p in issues)
    else:
        with pytest.raises(Rejected) as err:
            service.save(workflow.workflow_id, workflow.revision_id, graph)
        assert (err.value.problem.code, err.value.problem.node_id, err.value.problem.field) == (
            "invalid",
            "n",
            "strategy_id",
        )
    assert service.get_workflow(workflow.workflow_id).revision_id == workflow.revision_id


def test_trigger_revalidates_port_wiring_before_starting_run(workflow_setup):
    from dataclasses import replace

    from tradedag.workflow.models import Revision

    service, db, *_ = workflow_setup
    wid, _rev = _ready(service, Graph((Node("src", 0, 0, True, SourceNode("source", "niulai", "a")),), ()))
    bad_graph = Graph(
        (
            Node("entry", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("src", 0, 0, True, SourceNode("source", "niulai", "a")),
        ),
        (Edge("bad", "entry", "missing", "src", "start", "start"),),
    )
    with db.write() as tx:
        service._store.insert_revision(tx, Revision(wid, "bad-rev", bad_graph))
        wf = service._store.get_workflow(tx, wid)
        assert wf is not None
        service._store.update_workflow(tx, replace(wf, revision_id="bad-rev"))
    with pytest.raises(Rejected) as caught:
        service.trigger(wid, "entry", "bad-rev", "check-startup")
    assert (caught.value.problem.code, caught.value.problem.port_id, caught.value.problem.field) == (
        "invalid",
        "missing",
        "source_port_id",
    )


def test_inspect_enforces_signal_comparisons_and_discrete_diagnostics(workflow_setup):
    from tradedag_sdk.data import InputSpec

    from tradedag.formula.models import Definition, FormulaUse, Output
    from tradedag.formula.validation import dependencies, select
    from tradedag.workflow.models import (
        CompareCondition,
        Comparison,
        ConditionGroup,
        ConstantOperand,
        RouteNode,
        RouteRule,
    )

    service, *_ = workflow_setup
    definition = Definition("sig-check", "信号测试", "涨停:C>O;", (), (Output("涨停", "signal"),))
    use = FormulaUse("sig-check", ("涨停",), {}, InputSpec("day", "none", False, 5))
    deps = dependencies(select(definition, use))
    assert deps.signal_outputs == ("涨停",)
    service.formulas.validate_use.return_value = deps
    workflow = service.create("信号校验")

    def build(rules: tuple[RouteRule, ...]) -> Graph:
        return _entry_graph(
            Graph(
                (
                    Node("src", 0, 0, True, SourceNode("source", "niulai", "a")),
                    Node("rt", 100, 0, True, RouteNode("route", rules, match_mode="exclusive")),
                ),
                (Edge("e1", "src", "out", "rt", "in", "data"),),
            )
        )

    bad_graph = build(
        (
            RouteRule(
                "r1",
                "涨停",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "涨停"), Comparison("gt", ConstantOperand(0.0))),)
                ),
            ),
        )
    )
    issues, _ = service.inspect(workflow.workflow_id, bad_graph)
    assert any((p.code, p.node_id, p.field) == ("invalid", "rt", "comparisons") for p in issues)

    yes_cond = CompareCondition(FormulaOutputValue(use, "涨停"), Comparison("eq", ConstantOperand(1.0)))
    no_cond = CompareCondition(FormulaOutputValue(use, "涨停"), Comparison("eq", ConstantOperand(0.0)))
    shadow_graph = build(
        (
            RouteRule("r1", "全部", ConditionGroup("any", (yes_cond, no_cond))),
            RouteRule("r2", "涨停", ConditionGroup("all", (yes_cond,))),
        )
    )
    shadow_issues, warnings = service.inspect(workflow.workflow_id, shadow_graph)
    assert shadow_issues == ()
    assert len(warnings) == 1
    assert (warnings[0].kind, warnings[0].node_id, warnings[0].port_id, warnings[0].related_port_id) == (
        "shadowed",
        "rt",
        "r2",
        "r1",
    )
