"""
验证缺数据隔离后的集合语义、持久化查询和公共失败边界。
"""

from dataclasses import replace
from decimal import Decimal

import pytest

from contracts.common import Problem, Rejected, Security
from contracts.data import Quote, SourceResult, Stamp
from contracts.formulas import Dependencies
from contracts.workflows import Edge, Graph, Member, SetNode
from scheduler.collections import combine
from scheduler.store import load
from tests.test_workbench_workflows_calculation import SEC, _filters, _n, _snap
from tests.test_workbench_workflows_service import _finished, _ready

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
    unknown = replace(unknown, outputs={"old": 123})
    states = {"valid": (_member(BAD),), "unknown": (unknown,), "absent": ()}
    result = combine(
        SetNode("set", operation, "a" if operation == "difference" else None), {"a": states[left], "b": states[right]}
    )
    if expected == "absent":
        assert result == ()
    else:
        assert len(result) == 1
        assert (result[0].problem is not None) == (expected == "unknown")
        if expected == "valid":
            assert "old" not in result[0].outputs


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
        return value

    formulas.evaluate.side_effect = evaluate
    filters = _filters()
    graph = Graph(
        (*filters.nodes[:2], _n("join", SetNode("set", operation, "src" if operation == "difference" else None))),
        (filters.edges[0], Edge("a-join", "src", "join"), Edge("b-join", "first", "join")),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, revision, "merge", "manual")
    _finished(svc, run.run_id)
    join = next(n for n in svc.results(run.run_id).items if n.node_id == "join")
    assert join.status == status and join.skipped_total == skipped
    assert [m.subject for m in svc.members(join.result_id).items] == expected


def _prepare(workflow_setup):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "s", clock.now().date(), "ready", (SEC, BAD), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    return svc, formulas


def test_difference_does_not_reintroduce_skipped_member_and_api_keeps_reason(workflow_setup):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from scheduler.api import router

    svc, formulas = _prepare(workflow_setup)

    def evaluate(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return -1

    formulas.evaluate.side_effect = evaluate
    graph = _filters()
    graph = Graph(
        (*graph.nodes, _n("difference", SetNode("set", "difference", "src"))),
        (*graph.edges, Edge("c", "src", "difference"), Edge("d", "again", "difference")),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, revision, "difference", "manual")
    _finished(svc, run.run_id)
    states = {n.node_id: n for n in svc.results(run.run_id).items}
    # 首次筛选有确定未通过者，第二次只有未知成员，因此阻断差集而不推导不存在。
    assert states["first"].status == "partial" and states["first"].rejected_total == 1
    assert states["again"].status == "not_computable" and states["difference"].status == "blocked"
    assert svc.members(states["difference"].result_id).items == ()

    app = FastAPI()
    app.include_router(router(svc))
    client = TestClient(app)
    url = f"/api/workbench/results/{states['first'].result_id}"
    assert client.get(url + "/members").json()["items"] == []
    assert client.get(url + "/rejected-members").json()["total"] == 1
    skipped = client.get(url + "/skipped-members").json()
    assert skipped["total"] == 1
    assert skipped["items"][0]["problem"]["message"] == "缺少现价"
    assert skipped["items"][0]["problem"]["node_id"] == "first"
    # 重新从数据库反序列化仍保留原因。
    db = workflow_setup[1]
    with db.read() as tx:
        raw = tx.execute(
            "SELECT data FROM wf_members WHERE result=? ORDER BY ordinal DESC", (states["first"].result_id,)
        ).fetchone()[0]
    problem = load(Member, raw).problem
    assert problem is not None and problem.subject == BAD


@pytest.mark.parametrize("scoped", [True, False])
def test_input_collection_only_skips_member_scoped_missing_data(workflow_setup, scoped):
    svc, formulas = _prepare(workflow_setup)
    market, clock = workflow_setup[3], workflow_setup[-1]
    formulas.dependencies.return_value = Dependencies((), ("last",), (), 0)
    formulas.evaluate.return_value = 1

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
        )

    market.quote.side_effect = quote
    wid, revision = _ready(svc, _filters())
    run = svc.trigger(wid, revision, "collection", "manual")
    _finished(svc, run.run_id)
    first = svc.results(run.run_id).items[1]
    assert first.status == ("partial" if scoped else "not_computable")
    assert first.total == (1 if scoped else 0)
