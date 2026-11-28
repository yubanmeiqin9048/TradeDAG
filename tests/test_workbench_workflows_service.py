import pytest

from contracts.common import Rejected
from contracts.workflows import Graph, Node, SourceNode


def test_revision_retry_and_conflict(workflow_setup):
    service, *_ = workflow_setup
    w = service.create("新流程", "k")
    assert w.paused and not w.authorized
    assert service.create("新流程", "k") == w
    graph = Graph((Node("a", 0, 0, True, SourceNode("source", "first")),), ())
    r = service.save(w.workflow_id, w.revision_id, graph, "save")
    assert service.save(w.workflow_id, w.revision_id, graph, "save") == r
    with pytest.raises(Rejected) as conflict:
        service.save(w.workflow_id, w.revision_id, graph, "another")
    assert conflict.value.problem.current_revision_id == r.revision_id
    assert service.get_revision(w.workflow_id, w.revision_id).graph.nodes == ()


def test_stored_source_revision_ignores_old_polling_fields_without_rewriting_history(workflow_setup):
    import json

    service, db, *_ = workflow_setup
    wid, rid = _ready(service, Graph((Node("a", 0, 0, True, SourceNode("source", "first")),), ()))
    with db.write() as tx:
        old = json.loads(tx.execute("SELECT data FROM wf_revisions WHERE id=?", (rid,)).fetchone()[0])
        old["graph"]["nodes"][0]["config"].update(wait_until="09:28:00", poll_seconds=1)
        stored = json.dumps(old)
        tx.execute("UPDATE wf_revisions SET data=? WHERE id=?", (stored, rid))

    revision = service.get_revision(wid, rid)
    assert revision.graph.nodes[0].config == SourceNode("source", "first")
    run = service.trigger(wid, rid, "old-revision", "manual")
    assert _finished(service, run.run_id).status == "succeeded"
    with db.read() as tx:
        assert tx.execute("SELECT data FROM wf_revisions WHERE id=?", (rid,)).fetchone()[0] == stored


def _finished(service, rid):
    import time

    stop = time.monotonic() + 4
    while time.monotonic() < stop:
        r = service.get_run(rid)
        if r.status != "running":
            return r
        time.sleep(0.01)
    pytest.fail("轮次未结束")


def _ready(service, graph):
    w = service.create("图", "create")
    wid = w.workflow_id
    r = service.save(wid, w.revision_id, graph, "save")
    service.control(wid, "resume", "resume")
    service.control(wid, "authorization", "on", True)
    return wid, r.revision_id


def test_complete_batch_and_historical_original_rank(workflow_setup):
    from types import SimpleNamespace

    from contracts.common import Security
    from contracts.data import InputSpec, SourceResult
    from contracts.formulas import Definition, Dependencies, FormulaSnapshot, FormulaUse, Output
    from contracts.workflows import (
        BuyNode,
        Comparison,
        Edge,
        FilterNode,
        Pricing,
        ScalarCondition,
        SetNode,
        SortNode,
        SortTerm,
        TakeNode,
        TradeRule,
    )

    service, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    now = clock.now()
    stocks = [Security("SZ", f"{i:06}") for i in (3, 1, 2)]
    sources.candidates.side_effect = lambda s, d, deadline: SourceResult(
        s, d, "ready", tuple(stocks if s == "a" else stocks[1:]), now, snapshot_id="source-snapshot"
    )
    use = FormulaUse("f", ("n",), {}, InputSpec("day", "none", False, 1))
    const = FormulaUse("c", ("n",), {}, use.inputs)
    formulas.snapshot.side_effect = lambda tx, r, u: FormulaSnapshot(
        "snap" + u.formula_id, r, Definition(u.formula_id, "公式", "n:1;", (), (Output("n", "number"),)), u
    )
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"n": 2 if snap.use == const else int(i.subject.code)}
    ledger.units.return_value = (SimpleNamespace(unit_id="unit", archived=False),)
    cfg = [
        SourceNode("source", "a"),
        SourceNode("source", "b"),
        SetNode("set", "union", None),
        SortNode("sort", "weighted", (SortTerm(use, "ascending", 1), SortTerm(const, "descending", 1))),
        TakeNode("take", 2),
        FilterNode("filter", (ScalarCondition("rank", Comparison("eq", 2, None)),), "all"),
        BuyNode("buy", "unit", TradeRule(0, Pricing("ask", rank=1))),
    ]
    graph = Graph(
        tuple(Node(str(i), 0, 0, True, c) for i, c in enumerate(cfg)),
        tuple(
            Edge(str(i), str(a), str(b)) for i, (a, b) in enumerate([(0, 2), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6)])
        ),
        plan_seconds=17,
    )
    wid, rev = _ready(service, graph)
    run = service.trigger(wid, rev, "t", "manual")
    assert _finished(service, run.run_id).status == "succeeded"
    result = service.results(run.run_id).items[-1]
    (member,) = service.members(result.result_id).items
    assert (member.subject, member.source_ids, member.score, member.rank, member.sort_node_id) == (
        stocks[2],
        ("a", "b"),
        50,
        2,
        "3",
    )
    filtered = next(n for n in service.results(run.run_id).items if n.node_id == "5")
    assert (filtered.total, filtered.rejected_total) == (1, 1)
    rejected = service.members(filtered.result_id, rejected=True)
    assert (rejected.total, rejected.items[0].rank, rejected.items[0].score, rejected.items[0].conditions) == (
        1,
        1,
        75,
        (False,),
    )
    assert rejected.items[0].outputs and service.members(filtered.result_id, 1, 1, rejected=True).items == ()
    assert service.members(filtered.result_id).items == (member,)
    (batch,) = execution.plan_batch.call_args.args
    assert batch.plan_seconds == 17 and batch.intents[0].deadline == run.deadline
    assert batch.intents[0].result_id == result.result_id
    assert service.trigger(wid, rev, "t", "manual").run_id == run.run_id and execution.plan_batch.call_count == 1


def test_management_routes_use_contract_and_persist_idempotency(workflow_setup):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from management.workbench_api import OPERATIONS
    from scheduler.api import router

    service, *_ = workflow_setup
    app = FastAPI()
    app.include_router(router(service))
    client = TestClient(app)
    paths = app.openapi()["paths"]
    ops = {op["operationId"] for path in paths.values() for op in path.values()}
    assert ops == {o.name for o in OPERATIONS if o.owner == "P04"}
    url = "/api/workbench/workflows"
    headers = {"Idempotency-Key": "example"}
    data = client.post(url, headers=headers, json={"name": "测试图"}).json()
    assert data["paused"] and not data["authorized"]
    assert client.post(url, headers=headers, json={"name": "测试图"}).json() == data
    assert client.get(url).json()["items"] == [data]
    assert len(client.get("/api/workbench/node-types").json()) == 8


def test_nonfinite_draft_is_located_and_does_not_replace_revision(workflow_setup):
    from dataclasses import replace

    svc, *_ = workflow_setup
    w = svc.create("图", "create")
    n = Node("source", float("nan"), 0, True, SourceNode("source", "s"))
    with pytest.raises(Rejected) as err:
        svc.save(w.workflow_id, w.revision_id, Graph((n,), ()), "retry")
    assert err.value.problem.code == "invalid" and err.value.problem.node_id == "source"
    r = svc.save(w.workflow_id, w.revision_id, Graph((replace(n, x=1),), ()), "retry")
    assert svc.get_workflow(w.workflow_id).revision_id == r.revision_id


@pytest.mark.parametrize("command", ["validate", "save"])
def test_source_requires_known_catalog_entry_without_writer_lock(workflow_setup, command):
    from contracts.common import Problem

    service, db, sources, *_ = workflow_setup
    workflow = service.create("目录", "create")
    graph = Graph((Node("n", 0, 0, True, SourceNode("source", "unknown")),), ())

    def run():
        if command == "validate":
            service.validate(workflow.workflow_id, graph)
        else:
            service.save(workflow.workflow_id, workflow.revision_id, graph, "save")

    def empty(deadline):
        with db.write():
            return ()

    sources.strategies.side_effect = empty
    with pytest.raises(Rejected) as err:
        run()
    assert (err.value.problem.code, err.value.problem.node_id, err.value.problem.field) == (
        "invalid",
        "n",
        "strategy_id",
    )
    sources.strategies.side_effect = Rejected(Problem("read_failed", "目录不可用"))
    with pytest.raises(Rejected) as err:
        run()
    assert err.value.problem.code == "read_failed"
    assert service.get_workflow(workflow.workflow_id).revision_id == workflow.revision_id
