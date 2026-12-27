from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from sqlite3 import SQLITE_BUSY, OperationalError
from threading import Event
from typing import Literal
from unittest.mock import patch

import pytest
from tradedag_sdk._logger import capture_logs
from tradedag_sdk.data import Quote, Stamp

from tests.unit.test_workflow_calculation import SEC, USE, _n, _snap
from tests.unit.test_workflow_service import _finished, _ready
from tradedag.formula.models import CompareCondition, Dependencies, FormulaOutputValue
from tradedag.kernel.types import Problem, Rejected, Security
from tradedag.sources.models import SourceResult
from tradedag.workflow.engine import WorkflowEngine
from tradedag.workflow.environments.live import LiveRound, LiveRoundEnv
from tradedag.workflow.graph import InputBinding, PortState, Step
from tradedag.workflow.models import (
    Comparison,
    ConditionGroup,
    ConstantOperand,
    Edge,
    Graph,
    ManualSchedule,
    Member,
    Node,
    NodeResult,
    PortDescriptor,
    PortResult,
    Revision,
    RouteNode,
    RouteRule,
    Run,
    SetNode,
    SourceNode,
    TakeNode,
    TriggerNode,
    Workflow,
)
from tradedag.workflow.nodes.common import Evidence, NodeExecution, PortDelivery, identity

SEC_B = Security("SZ", "000001")
SEC_C = Security("SZ", "000002")


def _port_descriptor(port_id: str, label: str) -> PortDescriptor:
    return PortDescriptor(port_id, "out", "data", label, ("stocks",), min_edges=0, max_edges=None)


def _make_quote(security: Security, price: int, at) -> Quote:
    return Quote(
        security,
        Stamp(f"q-{security.code}", at, None, at.date(), "行情"),
        Decimal(price),
        None,
        None,
        None,
        None,
        None,
        (),
        (),
        None,
        None,
        None,
        None,
        None,
        (),
    )


class _MultiPortEngine(WorkflowEngine):
    def __init__(self, *args, router_id: str, router_fn, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._router_id = router_id
        self._router_fn = router_fn

    def _execute_node(self, step: Step, rows, evidence: Evidence) -> NodeExecution | SourceResult:
        if step.node.node_id == self._router_id:
            inp = step.inputs[0]
            return self._router_fn(rows[inp.source_node_id, inp.source_port_id], evidence)
        return super()._execute_node(step, rows, evidence)


class _MultiPortRound(LiveRound):
    def __init__(
        self,
        *args,
        router_id: str,
        router_fn,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._router_id = router_id
        self._router_fn = router_fn

    def drive(self) -> None:
        _MultiPortEngine(
            self.env,
            self.steps,
            self.snapshots,
            self.states,
            router_id=self._router_id,
            router_fn=self._router_fn,
        ).run()


def _setup_multi_port_round(workflow_setup, *, members: tuple[Security, ...], router_fn):
    svc, uow, sources, market, formulas, _, _, clock = workflow_setup
    now = clock.now()
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "ready", members, now, snapshot_id="src-snap"
    )
    wf_id = identity()
    rev_id = identity()
    run_id = identity()
    wf = Workflow(
        wf_id, "多出口替身测试", rev_id, paused=False, live_authorized=False, simulated_authorized=False, archived=False
    )
    entry_node = Node("entry", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))
    src_node = Node("src", 10, 0, True, SourceNode("source", "niulai", "s"))
    router_node = Node("router", 20, 0, True, TakeNode("take", 10))
    high_a = Node("high_a", 30, 0, True, TakeNode("take", 5))
    high_b = Node("high_b", 30, 10, True, TakeNode("take", 1))
    low_consumer = Node("low_consumer", 30, 20, True, TakeNode("take", 5))
    merged = Node("merged", 40, 10, True, SetNode("set", "union"))

    src_out = PortState(_port_descriptor("out", "候选输出"), "candidate", False, False)
    high_port = PortState(_port_descriptor("high", "高档出口"), "candidate", False, False)
    low_port = PortState(_port_descriptor("low", "低档出口"), "candidate", False, False)
    unconn_port = PortState(_port_descriptor("unconnected", "未连接出口"), "candidate", False, False)
    take_out = PortState(_port_descriptor("out", "输出"), "candidate", False, False)
    set_out = PortState(_port_descriptor("out", "输出"), "candidate", False, False)

    steps = (
        Step(src_node, (), "candidate", False, False, (), (src_out,)),
        Step(
            router_node,
            ("src",),
            "candidate",
            False,
            False,
            (InputBinding("e-src-router", "src", "out", "in"),),
            (high_port, low_port, unconn_port),
        ),
        Step(
            high_a,
            ("router",),
            "candidate",
            False,
            False,
            (InputBinding("e-high-a", "router", "high", "in"),),
            (take_out,),
        ),
        Step(
            high_b,
            ("router",),
            "candidate",
            False,
            False,
            (InputBinding("e-high-b", "router", "high", "in"),),
            (take_out,),
        ),
        Step(
            low_consumer,
            ("router",),
            "candidate",
            False,
            False,
            (InputBinding("e-low", "router", "low", "in"),),
            (take_out,),
        ),
        Step(
            merged,
            ("router",),
            "candidate",
            False,
            False,
            (
                InputBinding("e-merge-high", "router", "high", "in"),
                InputBinding("e-merge-low", "router", "low", "in"),
            ),
            (set_out,),
        ),
    )

    run = Run(
        run_id=run_id,
        workflow_id=wf_id,
        revision_id=rev_id,
        entry_id="entry",
        node_ids=tuple(step.node.node_id for step in steps),
        run_seconds=300,
        result_seconds=60,
        plan_seconds=60,
        trigger_id="trig-multi",
        started_at=now,
        deadline=now + timedelta(seconds=300),
        ended_at=None,
        status="running",
        scheduled_at=None,
    )
    states: dict[str, NodeResult] = {}
    with uow.write() as tx:
        svc._store.insert_workflow(tx, wf)
        svc._store.insert_revision(
            tx,
            Revision(
                wf_id,
                rev_id,
                Graph((entry_node, src_node), (Edge("e-start", "entry", "start", "src", "start", "start"),)),
            ),
        )
        svc._store.insert_run(tx, run, live_permitted=False, simulated_permitted=False)
        for step in steps:
            res_id = identity()
            ports = tuple(
                PortResult(res_id, run_id, step.node.node_id, ps.port.port_id, "waiting", 0, 0)
                for ps in step.output_ports
            )
            state = NodeResult(res_id, run_id, step.node.node_id, "waiting", 0, run.deadline, (), (), None, ports=ports)
            states[step.node.node_id] = state
            svc._store.insert_result(tx, state)

    stop_event = Event()
    wake_event = Event()
    env = LiveRoundEnv(
        uow=svc.uow,
        store=svc._store,
        sources=svc.sources,
        market=svc.market,
        formulas=svc.formulas,
        ledger=svc.ledger,
        execution=svc.execution,
        clock=svc.clock,
        watchlists=svc.watchlists,
        run=run,
        stop=stop_event,
        wake=wake_event,
        event=None,
        require_planning=svc._gate.require_planning,
        on_end=svc._end,
        cancel_order_fn=svc._cancel_order,
    )
    runner = _MultiPortRound(
        env=env,
        run=run,
        steps=steps,
        snapshots={},
        states=states,
        stop=stop_event,
        wake=wake_event,
        router_id="router",
        router_fn=router_fn,
    )
    return svc, uow, market, formulas, run, runner


def test_multi_port_node_computes_once_publishes_all_ports_and_handles_zero_hit_without_waiting(workflow_setup) -> None:
    compute_calls = 0

    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        nonlocal compute_calls
        compute_calls += 1
        high = tuple(m for m in members if m.subject in (SEC, SEC_B))
        unconn = tuple(m for m in members if m.subject == SEC_C)
        return NodeExecution(
            status="succeeded",
            deliveries=(
                PortDelivery("high", delivered=high),
                PortDelivery("low", delivered=()),
                PortDelivery("unconnected", delivered=unconn),
            ),
        )

    svc, _, _, _, run, runner = _setup_multi_port_round(
        workflow_setup,
        members=(SEC, SEC_B, SEC_C),
        router_fn=route,
    )
    runner.drive()

    assert compute_calls == 1
    assert svc.get_run(run.run_id).status == "succeeded"

    results = {item.node_id: item for item in svc.results(run.run_id).items}
    router_res = results["router"]
    assert router_res.status == "succeeded"
    assert [(p.port_id, p.status, p.total) for p in router_res.ports] == [
        ("high", "succeeded", 2),
        ("low", "succeeded", 0),
        ("unconnected", "succeeded", 1),
    ]

    assert svc.port_result(run.run_id, "router", "high").total == 2
    assert svc.port_result(run.run_id, "router", "low").status == "succeeded"
    assert svc.port_result(run.run_id, "router", "low").total == 0
    assert svc.port_result(run.run_id, "router", "unconnected").total == 1
    assert [m.subject for m in svc.port_members(run.run_id, "router", "high").items] == [SEC, SEC_B]
    assert svc.port_members(run.run_id, "router", "low").items == ()
    assert [m.subject for m in svc.port_members(run.run_id, "router", "unconnected").items] == [SEC_C]

    with pytest.raises(Rejected) as missing_port:
        svc.members(router_res.result_id)
    assert missing_port.value.problem.code == "invalid"
    assert [m.subject for m in svc.members(router_res.result_id, port_id="unconnected").items] == [SEC_C]

    assert [m.subject for m in svc.port_members(run.run_id, "high_a", "out").items] == [SEC, SEC_B]
    assert [m.subject for m in svc.port_members(run.run_id, "high_b", "out").items] == [SEC]
    assert results["low_consumer"].status == "succeeded" and results["low_consumer"].total == 0
    assert svc.port_members(run.run_id, "low_consumer", "out").items == ()
    assert results["merged"].status == "succeeded"
    assert [m.subject for m in svc.port_members(run.run_id, "merged", "out").items] == [SEC, SEC_B]


def test_multi_port_node_normal_empty_input_publishes_succeeded_empty_sets(workflow_setup) -> None:

    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        assert members == ()
        return NodeExecution(
            status="succeeded",
            deliveries=(
                PortDelivery("high", delivered=()),
                PortDelivery("low", delivered=()),
                PortDelivery("unconnected", delivered=()),
            ),
        )

    svc, _, _, _, run, runner = _setup_multi_port_round(workflow_setup, members=(), router_fn=route)
    runner.drive()

    assert svc.get_run(run.run_id).status == "succeeded"
    results = {item.node_id: item for item in svc.results(run.run_id).items}
    assert all(res.status == "succeeded" and res.total == 0 for res in results.values())
    assert [(p.port_id, p.status, p.total) for p in results["router"].ports] == [
        ("high", "succeeded", 0),
        ("low", "succeeded", 0),
        ("unconnected", "succeeded", 0),
    ]


@pytest.mark.parametrize(
    ("error_code", "expected_status"),
    [
        ("read_failed", "read_failed"),
        ("timeout", "timed_out"),
        ("expired", "expired"),
    ],
)
def test_multi_port_public_failure_after_partial_calculation_publishes_zero_consumable_ports(
    workflow_setup,
    error_code: Literal["read_failed", "timeout", "expired"],
    expected_status: str,
) -> None:
    computed_high: list[Member] = []
    computed_low: list[Member] = []

    def failing_route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        for member in members:
            if member.subject == SEC:
                computed_high.append(member)
            elif member.subject == SEC_B:
                computed_low.append(member)
            else:
                raise Rejected(Problem(error_code, "公共行情故障"))
        raise AssertionError("应在第 3 个成员处触发公共故障")

    svc, _, _, _, run, runner = _setup_multi_port_round(
        workflow_setup,
        members=(SEC, SEC_B, SEC_C),
        router_fn=failing_route,
    )
    runner.drive()

    assert len(computed_high) == 1 and len(computed_low) == 1
    results = {item.node_id: item for item in svc.results(run.run_id).items}
    router_res = results["router"]
    assert router_res.status == expected_status
    assert router_res.input_total == 3
    assert router_res.total == 0 and router_res.skipped_total == 0
    assert router_res.problem is not None and router_res.problem.code == error_code
    assert [(p.port_id, p.status, p.total, p.skipped_total) for p in router_res.ports] == [
        ("high", expected_status, 0, 0),
        ("low", expected_status, 0, 0),
        ("unconnected", expected_status, 0, 0),
    ]
    for port_id in ("high", "low", "unconnected"):
        port_res = svc.port_result(run.run_id, "router", port_id)
        assert port_res.status == expected_status and port_res.total == 0
        assert svc.port_members(run.run_id, "router", port_id).items == ()

    for downstream_id in ("high_a", "high_b", "low_consumer", "merged"):
        assert results[downstream_id].status == "blocked"
        assert svc.port_members(run.run_id, downstream_id, "out").items == ()


def test_failed_route_diagnostics_identify_run_phase_and_input(workflow_setup) -> None:
    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        raise ValueError("模拟外部异常详情")

    svc, _, _, _, run, runner = _setup_multi_port_round(workflow_setup, members=(SEC, SEC_B), router_fn=route)
    records: list[dict[str, object]] = []
    with capture_logs(records.append, debug=False):
        svc._drive(runner)
    error = next(r for r in records if r["event"] == "node.failed")
    assert (error["run_id"], error["workflow_id"], error["revision_id"]) == (
        run.run_id,
        run.workflow_id,
        run.revision_id,
    )
    assert (error["node_id"], error["input_total"], error["phase"]) == ("router", 2, "节点计算")
    assert error["error_type"] == "ValueError" and "route" in str(error["stack"])
    assert "模拟外部异常详情" not in str(records)


def test_unexpected_calculation_failure_keeps_input_and_hides_exception_text(workflow_setup, caplog) -> None:
    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        raise ValueError("模拟外部异常详情")

    svc, _, _, _, run, runner = _setup_multi_port_round(workflow_setup, members=(SEC,), router_fn=route)
    svc._drive(runner)
    results = {item.node_id: item for item in svc.results(run.run_id).items}
    assert results["src"].status == "succeeded"
    result = results["router"]
    assert result.status == "failed" and result.input_total == 1
    assert result.problem is not None and "节点计算失败" in result.problem.message
    assert "ValueError" in caplog.text and run.run_id in caplog.text
    assert "模拟外部异常详情" not in caplog.text + result.problem.message


def test_multi_port_mid_publish_write_failure_rolls_back_all_ports_atomically(workflow_setup) -> None:

    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        return NodeExecution(
            status="succeeded",
            deliveries=(
                PortDelivery("high", delivered=members[:1]),
                PortDelivery("low", delivered=members[1:2]),
                PortDelivery("unconnected", delivered=members[2:]),
            ),
        )

    svc, _, _, _, run, runner = _setup_multi_port_round(
        workflow_setup,
        members=(SEC, SEC_B, SEC_C),
        router_fn=route,
    )
    real_insert = svc._store.insert_members

    def fail_on_low(tx, result_id, members, *, port_id="", kind="delivered"):
        if port_id == "low":
            raise RuntimeError("模拟写入第二出口失败")
        return real_insert(tx, result_id, members, port_id=port_id, kind=kind)

    with (
        patch.object(svc._store, "insert_members", side_effect=fail_on_low),
        pytest.raises(RuntimeError, match="模拟写入第二出口失败"),
    ):
        runner.drive()

    assert svc.get_run(run.run_id).status == "failed"
    results = {item.node_id: item for item in svc.results(run.run_id).items}
    assert results["router"].status == "failed"
    assert results["router"].input_total == 3
    problem = results["router"].problem
    assert problem is not None and problem.node_id == "router"
    assert "写入" in problem.message and "3" in problem.message
    assert "模拟写入第二出口失败" not in problem.message
    assert results["merged"].problem is not None and results["merged"].problem.code == "blocked"
    for port_id in ("high", "low", "unconnected"):
        port_res = svc.port_result(run.run_id, "router", port_id)
        assert port_res.status == "failed" and port_res.total == 0
        assert svc.port_members(run.run_id, "router", port_id).items == ()


@pytest.mark.parametrize("conflict", ["transient", "persistent", "after_commit"])
def test_busy_publish_reuses_calculation_and_records_persistent_lock(workflow_setup, conflict: str) -> None:
    calls = 0

    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        nonlocal calls
        calls += 1
        return NodeExecution("succeeded", (PortDelivery("high", delivered=members),))

    svc, db, _, _, run, runner = _setup_multi_port_round(workflow_setup, members=(SEC, SEC_B), router_fn=route)
    publish = svc._store.publish_node_result
    attempts = 0

    def locked():
        error = OperationalError("模拟锁冲突")
        error.sqlite_errorcode = SQLITE_BUSY
        raise error

    def busy(tx, state, batches, condition_history=()):
        nonlocal attempts
        publish(tx, state, batches, condition_history=condition_history)
        if state.node_id == "router" and state.status == "succeeded":
            attempts += 1
            if conflict == "persistent" or (conflict == "transient" and attempts == 1):
                locked()

    def fail_notification(topics):
        if attempts:
            db.on_change = None
            locked()

    if conflict == "after_commit":
        db.on_change = fail_notification
    records: list[dict[str, object]] = []
    with capture_logs(records.append, debug=False), patch.object(svc._store, "publish_node_result", side_effect=busy):
        if conflict == "persistent":
            with pytest.raises(OperationalError):
                runner.drive()
        else:
            runner.drive()

    assert calls == 1
    assert attempts == (1 if conflict == "after_commit" else 2)
    assert [r["node_id"] for r in records if r["event"] == "node.publish_retry"] == ["router"]
    assert "模拟锁冲突" not in str(records)
    result = next(item for item in svc.results(run.run_id).items if item.node_id == "router")
    assert result.input_total == 2
    delivered = svc.port_members(run.run_id, "router", "high").items
    if conflict == "persistent":
        failure = next(r for r in records if r["event"] == "node.failed")
        assert (failure["phase"], failure["sqlite_code"], failure["input_total"]) == ("节点结果写入", SQLITE_BUSY, 2)
        assert result.status == "failed" and not delivered
        assert result.problem is not None and result.problem.code == "busy"
        assert "数据库" in result.problem.message and "模拟锁冲突" not in result.problem.message
    else:
        assert svc.get_run(run.run_id).status == "succeeded"
        assert [m.subject for m in delivered] == [SEC, SEC_B]


def test_multiple_downstream_consumers_of_same_port_do_not_increase_external_requests(workflow_setup) -> None:
    svc, _, sources, market, formulas, _, _, clock = workflow_setup
    now = clock.now()
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "ready", (SEC, SEC_B), now, snapshot_id="src-snap"
    )
    market.quote.side_effect = lambda sec, deadline: _make_quote(sec, 10 if sec == SEC else 5, now)
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), ("last",), (), 0)
    formulas.evaluate.side_effect = lambda snap, inp: {"out": float(inp.current.last)}

    def run_fanout(consumer_count: int) -> tuple[int, int, int, int]:
        sources.candidates.reset_mock()
        market.quote.reset_mock()
        market.quote_many.reset_mock()
        formulas.evaluate.reset_mock()

        nodes = [
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "flt",
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "rule-1",
                            "满足",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FormulaOutputValue(USE, "out"), Comparison("ge", ConstantOperand(8))
                                    ),
                                ),
                            ),
                        ),
                    ),
                    match_mode="exclusive",
                ),
            ),
        ]
        edges = [Edge("e-src-flt", "src", "out", "flt", "in", "data")]
        for idx in range(consumer_count):
            cid = f"take_{idx}"
            nodes.append(_n(cid, TakeNode("take", idx + 1)))
            edges.append(Edge(f"e-flt-{cid}", "flt", "rule-1", cid, "in", "data"))
        wid, rev = _ready(svc, Graph(tuple(nodes), tuple(edges)))
        run = svc.trigger(wid, "entry", rev, f"fanout-{consumer_count}")
        finished = _finished(svc, run.run_id)
        assert finished.status == "succeeded"
        for idx in range(consumer_count):
            assert [m.subject for m in svc.port_members(run.run_id, f"take_{idx}", "out").items] == [SEC]
        return (
            sources.candidates.call_count,
            market.quote.call_count,
            market.quote_many.call_count,
            formulas.evaluate.call_count,
        )

    single_counts = run_fanout(1)
    triple_counts = run_fanout(3)
    assert single_counts == triple_counts == (1, 2, 1, 2)


def test_http_port_endpoints_address_multi_port_results_and_unconnected_ports(workflow_setup) -> None:
    from fastapi.testclient import TestClient

    from tradedag.http.core import create_http_shell
    from tradedag.http.routes.workflows import router

    def route(members: tuple[Member, ...], evidence: Evidence) -> NodeExecution:
        return NodeExecution(
            status="succeeded",
            deliveries=(
                PortDelivery("high", delivered=members[:1]),
                PortDelivery("low", delivered=()),
                PortDelivery("unconnected", delivered=members[1:]),
            ),
        )

    svc, _, _, _, run, runner = _setup_multi_port_round(
        workflow_setup,
        members=(SEC, SEC_B),
        router_fn=route,
    )
    runner.drive()

    app = create_http_shell(8000)
    app.state.workflows = svc
    app.include_router(router)
    client = TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))

    run_results = {
        item["node_id"]: item for item in client.get(f"/api/workbench/runs/{run.run_id}/results").json()["items"]
    }
    router_res = run_results["router"]
    assert [(p["port_id"], p["status"], p["total"]) for p in router_res["ports"]] == [
        ("high", "succeeded", 1),
        ("low", "succeeded", 0),
        ("unconnected", "succeeded", 1),
    ]

    high_port = client.get(f"/api/workbench/runs/{run.run_id}/nodes/router/ports/high")
    assert high_port.status_code == 200 and high_port.json()["total"] == 1

    low_members = client.get(f"/api/workbench/runs/{run.run_id}/nodes/router/ports/low/members")
    assert low_members.status_code == 200 and low_members.json()["items"] == []

    unconn_members = client.get(f"/api/workbench/runs/{run.run_id}/nodes/router/ports/unconnected/members")
    assert unconn_members.status_code == 200
    assert [item["subject"]["code"] for item in unconn_members.json()["items"]] == [SEC_B.code]

    high_members = client.get(f"/api/workbench/runs/{run.run_id}/nodes/router/ports/high/members")
    assert high_members.status_code == 200
    assert [item["subject"]["code"] for item in high_members.json()["items"]] == [SEC.code]

    high_skipped = client.get(f"/api/workbench/runs/{run.run_id}/nodes/router/ports/high/skipped-members")
    assert high_skipped.status_code == 200 and high_skipped.json()["items"] == []

    legacy_removed = client.get(f"/api/workbench/results/{router_res['result_id']}/members")
    assert legacy_removed.status_code == 404

    unknown_port = client.get(f"/api/workbench/runs/{run.run_id}/nodes/router/ports/nope/members")
    assert unknown_port.status_code == 404 and unknown_port.json()["code"] == "not_found"
