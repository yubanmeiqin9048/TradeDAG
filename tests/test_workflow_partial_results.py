"""
验证缺数据隔离后的集合语义、持久化查询和公共失败边界。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from contracts.common import Problem, Rejected, Security
from contracts.data import Quote, SourceResult, Stamp
from contracts.formulas import Dependencies
from contracts.workflows import (
    Comparison,
    ConditionGroup,
    Edge,
    FormulaCondition,
    Graph,
    Member,
    RouteNode,
    RouteRule,
    SetNode,
)
from factors.engine import evaluate
from factors.validation import dependencies, select
from scheduler.calculation import Evidence, calculate_route
from scheduler.collections import combine
from scheduler.store import dump
from tests.market_fake import configure_batches
from tests.test_formula_engine import NOW, expression
from tests.test_workflow_calculation import SEC, _filters, _n, _snap
from tests.test_workflow_service import _finished, _ready

BAD = Security("SZ", "000001")


def _member(security, problem=None):
    return Member(security, (), {}, (), None, None, None, None, problem)


@pytest.mark.parametrize(
    ("operation", "left", "right", "expected"),
    [
        ("difference", "valid", "unknown", "unknown"),
        ("difference", "unknown", "valid", "absent"),
        ("difference", "unknown", "absent", "unknown"),
        ("difference", "valid", "absent", "valid"),
        ("intersection", "valid", "unknown", "unknown"),
        ("intersection", "unknown", "absent", "absent"),
        ("union", "valid", "unknown", "valid"),
        ("union", "unknown", "absent", "unknown"),
    ],
)
def test_set_operations_keep_unknown_distinct_from_absent(operation, left, right, expected):
    unknown = _member(BAD, Problem("missing_input", "缺少现价", node_id="filter", subject=BAD))
    unknown = replace(unknown, outputs={"old": {"out": 123}})
    states = {"valid": (_member(BAD),), "unknown": (unknown,), "absent": ()}
    port_a = "minuend" if operation == "difference" else "in"
    port_b = "subtrahend" if operation == "difference" else "in"
    forward = combine(SetNode("set", operation), ((port_a, states[left]), (port_b, states[right])))
    reversed_order = combine(SetNode("set", operation), ((port_b, states[right]), (port_a, states[left])))
    assert forward == reversed_order
    if expected == "absent":
        assert forward == ()
    else:
        assert len(forward) == 1
        assert (forward[0].problem is not None) == (expected == "unknown")
        if expected == "valid":
            assert "old" not in forward[0].outputs


def test_difference_connection_order_does_not_change_result():
    a = _member(SEC)
    b = _member(BAD)
    first = combine(SetNode("set", "difference"), (("minuend", (a, b)), ("subtrahend", (b,))))
    second = combine(SetNode("set", "difference"), (("subtrahend", (b,)), ("minuend", (a, b))))
    assert [m.subject for m in first] == [SEC]
    assert first == second


@pytest.mark.parametrize(
    ("operation", "value", "expected", "status", "skipped"),
    [
        ("difference", -1, [SEC], "partial", 1),
        ("intersection", 1, [SEC], "partial", 1),
        ("union", 1, [SEC, BAD], "succeeded", 0),
    ],
)
def test_partial_branch_merges_only_proven_members(workflow_setup, operation, value, expected, status, skipped):
    svc, formulas = _prepare(workflow_setup)

    def evaluate(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return {"out": value}

    formulas.evaluate.side_effect = evaluate
    filters = _filters()
    graph = Graph(
        (*filters.nodes[:2], _n("join", SetNode("set", operation))),
        (
            filters.edges[0],
            Edge("b-join", "first", "rule-1", "join", "subtrahend" if operation == "difference" else "in", "data"),
            Edge("a-join", "src", "out", "join", "minuend" if operation == "difference" else "in", "data"),
        ),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "merge")
    _finished(svc, run.run_id)
    join = next(n for n in svc.results(run.run_id).items if n.node_id == "join")
    assert join.status == status and join.skipped_total == skipped
    assert [m.subject for m in svc.members(join.result_id).items] == expected


def _prepare(workflow_setup):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "ready", (SEC, BAD), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    return svc, formulas


def test_difference_does_not_reintroduce_skipped_member_and_api_keeps_reason(workflow_setup):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.workflows import router

    svc, formulas = _prepare(workflow_setup)

    def evaluate(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return {"out": -1}

    formulas.evaluate.side_effect = evaluate
    graph = _filters()
    graph = Graph(
        (*graph.nodes, _n("difference", SetNode("set", "difference"))),
        (
            *graph.edges,
            Edge("c", "src", "out", "difference", "minuend", "data"),
            Edge("d", "again", "rule-1", "difference", "subtrahend", "data"),
        ),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "difference")
    _finished(svc, run.run_id)
    states = {n.node_id: n for n in svc.results(run.run_id).items}
    # 首次分流中 SEC 明确不满足进入「其他」，BAD 不可计算留在 skipped；
    # 第二次分流仅收到 BAD（不可计算）仍发布全部出口；差集保留确定存在的 SEC，绝不把未知的 BAD 当不存在。
    assert states["first"].status == "partial" and states["first"].total == 1 and states["first"].skipped_total == 1
    assert [(p.port_id, p.total, p.skipped_total) for p in states["first"].ports] == [
        ("rule-1", 0, 1),
        ("other", 1, 1),
    ]
    assert states["again"].status == "partial" and states["again"].total == 0 and states["again"].skipped_total == 1
    assert states["difference"].status == "partial" and states["difference"].skipped_total == 1
    assert [m.subject for m in svc.members(states["difference"].result_id).items] == [SEC]
    assert [m.subject for m in svc.members(states["difference"].result_id, skipped=True).items] == [BAD]

    app = FastAPI()
    app.state.workflows = svc
    app.include_router(router)
    client = TestClient(app)
    url = f"/api/workbench/results/{states['first'].result_id}"
    assert client.get(url + "/members", params={"port_id": "rule-1"}).json()["items"] == []
    assert client.get(url + "/members", params={"port_id": "other"}).json()["total"] == 1
    assert client.get(url + "/rejected-members").status_code == 404
    skipped = client.get(url + "/skipped-members", params={"port_id": "rule-1"}).json()
    assert skipped["total"] == 1
    assert skipped["items"][0]["problem"]["message"] == "缺少现价"
    assert skipped["items"][0]["problem"]["node_id"] == "first"
    # 重新从持久化存储读取仍保留原因。
    persisted = svc.members(states["first"].result_id, port_id="rule-1", skipped=True)
    assert persisted.total == 1
    problem = persisted.items[0].problem
    assert problem is not None and problem.subject == BAD


@pytest.mark.parametrize("scoped", [True, False])
def test_input_collection_only_skips_member_scoped_missing_data(workflow_setup, scoped):
    svc, formulas = _prepare(workflow_setup)
    market, clock = workflow_setup[3], workflow_setup[-1]
    formulas.dependencies.return_value = Dependencies((), ("last",), (), 0)
    formulas.evaluate.return_value = {"out": 1}

    def quote(security, deadline):
        if security == BAD:
            raise Rejected(Problem("missing_input", "输入缺失", subject=security if scoped else None))
        return Quote(
            security,
            Stamp("q", clock.now(), None, clock.now().date(), "行情"),
            Decimal(7),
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

    market.quote.side_effect = quote
    wid, revision = _ready(svc, _filters())
    run = svc.trigger(wid, "entry", revision, "collection")
    _finished(svc, run.run_id)
    first = svc.results(run.run_id).items[1]
    assert first.status == ("partial" if scoped else "not_computable")
    assert first.total == (1 if scoped else 0)


@pytest.mark.parametrize("read_failed", [True, False])
def test_dynainfo_limit_read_failure_blocks_node_but_missing_limit_only_skips_member(workflow_setup, read_failed):
    svc, formulas = _prepare(workflow_setup)
    market, clock = workflow_setup[3], workflow_setup[-1]

    def snapshot(tx, run_id, use):
        snap = _snap(tx, run_id, use)
        return replace(snap, definition=replace(snap.definition, text="out:DYNAINFO(26);"))

    formulas.snapshot.side_effect = snapshot
    formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))
    formulas.evaluate.side_effect = evaluate

    def quote(security, deadline):
        problems = (
            (Problem("read_failed", "涨停来源读取失败", subject=security, field="upper_limit"),)
            if read_failed and security == BAD
            else ()
        )
        return Quote(
            security,
            Stamp(security.code, clock.now(), None, clock.now().date(), "行情"),
            Decimal(7),
            None,
            None,
            None,
            None if security == BAD else Decimal(8),
            None,
            (),
            (),
            None,
            problems=problems,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
        )

    market.quote.side_effect = quote
    wid, revision = _ready(svc, _filters())
    run = svc.trigger(wid, "entry", revision, "limits")
    _finished(svc, run.run_id)
    states = {n.node_id: n for n in svc.results(run.run_id).items}
    first = states["first"]
    if read_failed:
        assert first.status == "read_failed" and first.total == first.skipped_total == 0
        assert first.problem is not None and first.problem.code == "read_failed"
        assert (first.problem.subject, first.problem.field, first.problem.function) == (
            BAD,
            "upper_limit",
            "DYNAINFO(26)",
        )
        assert states["again"].status == "blocked"
    else:
        assert first.status == "partial" and first.total == first.skipped_total == 1
        assert states["again"].status == "partial"


@pytest.mark.parametrize("missing_first", [True, False])
def test_skipped_quote_deadline_does_not_expire_valid_members(missing_first: bool) -> None:
    snapshot, _ = expression("结果:DYNAINFO(7);")
    evidence = Evidence(NOW + timedelta(seconds=180))
    quotes = {
        security: Quote(
            security,
            Stamp(security.code, NOW + timedelta(seconds=age), None, NOW.date(), "行情"),
            price,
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
        for security, price, age in [(BAD, None, 0), (SEC, Decimal(7), 59)]
    }
    service = Mock()
    service.clock.now.return_value = NOW + timedelta(seconds=59)
    service.market.quote.side_effect = lambda security, deadline: quotes[security]
    configure_batches(service.market)
    service.formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))

    def compute(snap, inputs):
        if inputs.subject == BAD:
            service.clock.now.return_value += timedelta(seconds=2)
        return evaluate(snap, inputs)

    service.formulas.evaluate.side_effect = compute
    config = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup(
                    "all",
                    (
                        FormulaCondition(
                            snapshot.use, {name: Comparison("ge", 0, None) for name in snapshot.use.outputs}, "all"
                        ),
                    ),
                ),
            ),
        ),
    )
    members = tuple(_member(s) for s in ((BAD, SEC) if missing_first else (SEC, BAD)))

    def check() -> None:
        if service.clock.now() >= evidence.deadline:
            raise Rejected(Problem("expired", "原期限已到"))

    routed = calculate_route(service, "route", config, members, {dump(snapshot.use): snapshot}, {}, evidence, 60, check)
    (valid,) = routed.by_port["rule-1"]
    (skipped,) = routed.skipped
    assert routed.by_port["other"] == ()
    assert valid.subject == SEC and valid.outputs[snapshot.snapshot_id] == {"结果": 7}
    assert skipped.subject == BAD and skipped.problem is not None and skipped.problem.code == "missing_input"
    assert evidence.deadline == NOW + timedelta(seconds=119)
    assert tuple(evidence.stamps) == (SEC.code,)
