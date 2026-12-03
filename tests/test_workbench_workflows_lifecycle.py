from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest

from contracts.common import Rejected, Security
from contracts.data import SourceResult
from contracts.workflows import DailySchedule, Edge, Graph, ManualSchedule, Node, SetNode, SourceNode, TriggerNode
from scheduler.service import WorkflowService
from scheduler.store import SubmissionGate
from storage.workbench import WorkbenchDatabase
from tests.test_workbench_workflows_service import _entry_graph, _finished, _ready


def _node(key, strategy):
    return Node(key, 0, 0, True, SourceNode("source", strategy))


def _wait(check):
    end = monotonic() + 3
    while monotonic() < end:
        if check():
            return
        sleep(0.01)
    pytest.fail("条件未在测试期限内满足")


def test_pending_waits_per_round_without_blocking_another_graph(workflow_setup):
    svc, _, sources, *_, clock = workflow_setup
    now = clock.now()
    calls = []

    def read(s, d, deadline):
        calls.append((s, clock.now(), deadline))
        return SourceResult(
            s,
            d,
            "pending" if s == "wait" and clock.now() == now else "ready",
            (),
            clock.now(),
            min(deadline, now + timedelta(minutes=3)) if s == "wait" else deadline,
            now + timedelta(seconds=10),
            snapshot_id=f"source-{s}",
        )

    sources.candidates.side_effect = read
    wid, rev = _ready(svc, Graph((_node("n", "wait"),), ()))
    run = svc.trigger(wid, "entry", rev, "first")
    _wait(lambda: len(calls) == 1)
    other = svc.create("第二张图", "other")
    r = svc.save(other.workflow_id, other.revision_id, _entry_graph(Graph((_node("z", "once"),), ())), "s")
    svc.control(other.workflow_id, "resume", "start")
    svc.control_entry(other.workflow_id, "entry", "resume", "start")
    assert (
        _finished(svc, svc.trigger(other.workflow_id, "entry", r.revision_id, "another").run_id).status == "succeeded"
    )
    with pytest.raises(Rejected) as busy:
        svc.trigger(wid, "entry", rev, "cannot_queue")
    assert busy.value.problem.code == "busy"
    clock.now.return_value = now + timedelta(seconds=9)
    assert svc.get_run(run.run_id).status == "running"
    clock.now.return_value = now + timedelta(seconds=10)
    assert _finished(svc, run.run_id).status == "succeeded"
    assert calls == [
        ("wait", now, now + timedelta(minutes=5)),
        ("once", now, now + timedelta(minutes=5)),
        ("wait", now + timedelta(seconds=10), now + timedelta(minutes=3)),
    ]
    (result,) = svc.results(run.run_id).items
    assert result.status == "succeeded" and result.total == 0


def test_pending_check_time_passed_during_handoff_is_rechecked_with_original_cutoff(workflow_setup):
    svc, _, sources, *_, clock = workflow_setup
    now = clock.now()
    cutoff = now + timedelta(minutes=3)

    def read(s, d, deadline):
        if clock.now() == now:
            clock.now.return_value = now + timedelta(seconds=11)
            return SourceResult(s, d, "pending", (), now, cutoff, now + timedelta(seconds=10))
        assert deadline == cutoff
        return SourceResult(s, d, "ready", (), clock.now(), cutoff, snapshot_id="complete")

    sources.candidates.side_effect = read
    wid, rev = _ready(svc, Graph((_node("n", "wait"),), ()))
    run = svc.trigger(wid, "entry", rev, "first")
    assert _finished(svc, run.run_id).status == "succeeded"
    assert sources.candidates.call_count == 2


def test_late_read_and_failed_join_never_deliver_partial_members(workflow_setup):
    svc, _, sources, *_, clock = workflow_setup
    now = clock.now()
    seq = Event()
    resume = Event()

    def read(s, d, deadline):
        if s == "late":
            seq.set()
            assert resume.wait(3)
        return SourceResult(
            s,
            d,
            "ready",
            (Security("SZ", "000001"),),
            clock.now(),
            min(deadline, now + timedelta(minutes=3)) if s == "late" else deadline,
            snapshot_id=f"source-{s}",
        )

    sources.candidates.side_effect = read
    wid, rev = _ready(
        svc,
        Graph(
            (_node("a", "a"), _node("b", "late"), Node("c", 0, 0, True, SetNode("set", "union", None))),
            (Edge("1", "a", "c", "data"), Edge("2", "b", "c", "data")),
        ),
    )
    r = svc.trigger(wid, "entry", rev, "x")
    assert seq.wait(2)
    clock.now.return_value = now + timedelta(minutes=3)
    resume.set()
    assert _finished(svc, r.run_id).status == "partial"
    assert [(s.status, s.total) for s in svc.results(r.run_id).items] == [
        ("succeeded", 1),
        ("timed_out", 0),
        ("blocked", 0),
    ]


def test_archiving_interrupts_and_restore_cannot_revive_permissions(workflow_setup):
    svc, db, sources, _, _, _, execution, clock = workflow_setup
    entered = Event()
    release = Event()

    def read(s, d, deadline):
        entered.set()
        assert release.wait(3)
        return SourceResult(s, d, "ready", (), clock.now(), snapshot_id="source-snapshot")

    sources.candidates.side_effect = read
    wid, rev = _ready(svc, Graph((_node("a", "a"),), ()))
    r = svc.trigger(wid, "entry", rev, "t")
    assert entered.wait(2)
    with db.read() as tx, pytest.raises(Rejected) as initial:
        SubmissionGate().require_submission(tx, wid, r.run_id, clock.now())
    assert initial.value.problem.code == "unauthorized"
    svc.control(wid, "authorization", "off", False)
    svc.control(wid, "authorization", "on2", True)
    with db.read() as tx, pytest.raises(Rejected) as no:
        SubmissionGate().require_submission(tx, wid, r.run_id, clock.now())
    assert no.value.problem.code == "unauthorized"
    svc.control(wid, "archive", "archive")
    assert svc.get_run(r.run_id).status == "interrupted"
    assert svc.results(r.run_id).items[0].status == "interrupted"
    release.set()
    w = svc.control(wid, "restore", "restore")
    assert not w.archived and w.paused and not w.authorized
    assert execution.invalidate_unsent.call_count == 2


def test_restart_keeps_entry_controls_and_interrupts_active_run(workflow_setup):
    svc, db, sources, market, formulas, ledger, execution, clock = workflow_setup
    now = clock.now()
    entered = Event()
    release = Event()

    def read(s, d, deadline):
        entered.set()
        assert release.wait(3)
        return SourceResult(s, d, "ready", (), clock.now(), snapshot_id="source-snapshot")

    sources.candidates.side_effect = read
    wid, rev = _ready(svc, Graph((_node("a", "a"),), ()))
    svc.trigger(wid, "entry", rev, "before")
    assert entered.wait(2)
    svc.tick(now + timedelta(seconds=10))
    assert svc.list_runs(wid).total == 1
    reopened = WorkflowService(
        WorkbenchDatabase.open(db.directory), sources, market, formulas, ledger, execution, clock
    )
    try:
        clock.now.return_value = now + timedelta(seconds=30)
        reopened.recover(now.date())
        release.set()
        reopened.tick(clock.now())
        reopened.tick(clock.now() + timedelta(seconds=1))
        (old,) = reopened.list_runs(wid).items
        assert (
            old.status == "interrupted"
            and not reopened.get_workflow(wid).authorized
            and not reopened.get_workflow(wid).paused
        )
        clock.now.return_value = now + timedelta(seconds=50)
        reopened.tick(clock.now())
        assert reopened.list_runs(wid).total == 1
        latest = reopened.trigger(wid, "entry", rev, "after")
        assert (
            latest.revision_id == rev
            and latest.run_id != old.run_id
            and _finished(reopened, latest.run_id).status == "succeeded"
        )
        reopened.tick(now + timedelta(seconds=60))
        assert reopened.list_runs(wid).total == 2
    finally:
        release.set()
        reopened.close()


def test_concurrent_revision_only_one_wins(workflow_setup):
    svc, *_ = workflow_setup
    w = svc.create("并发", "create")
    graph = Graph((_node("a", "a"),), ())

    def save(key):
        try:
            return svc.save(w.workflow_id, w.revision_id, graph, key).revision_id
        except Rejected as exc:
            return exc.problem.code

    with ThreadPoolExecutor(2) as pool:
        revisions = list(pool.map(save, ["1", "2"]))
    assert sorted(revisions) == sorted([svc.get_workflow(w.workflow_id).revision_id, "revision_conflict"])


def test_saving_layout_during_scheduled_second_preserves_entry_eligibility(workflow_setup):
    svc, *_, clock = workflow_setup
    wid, rev = _ready(svc, Graph((_node("source", "once"),), ()))
    graph = svc.get_revision(wid, rev).graph
    entry, src = graph.nodes
    assert isinstance(entry.config, TriggerNode)
    due = clock.now() + timedelta(seconds=5)
    schedule = DailySchedule("daily", due.strftime("%H:%M:%S"))
    graph = replace(graph, nodes=(replace(entry, config=replace(entry.config, schedule=schedule)), src))
    scheduled = svc.save(wid, rev, graph, "setup")
    clock.now.return_value = due
    saved = svc.save(wid, scheduled.revision_id, replace(graph, nodes=(graph.nodes[0], replace(src, x=80))), "layout")
    assert saved.affected_entries == ()
    svc.tick(due)
    (run,) = svc.list_runs(wid).items
    assert (run.revision_id, run.entry_id, run.scheduled_at) == (saved.revision_id, "entry", due)


def test_unauthorized_trade_results_appear_while_observer_waits(workflow_setup):
    from types import SimpleNamespace

    from contracts.workflows import BuyNode, Pricing, TradeRule

    svc, _, sources, _, _, ledger, execution, clock = workflow_setup
    now = clock.now()
    ledger.units.return_value = (SimpleNamespace(unit_id="u", archived=False),)

    def read(s, d, deadline):
        pending = s == "observer" or s == "slow" and clock.now() == now
        return SourceResult(
            s,
            d,
            "pending" if pending else "ready",
            () if pending else (Security("SZ", "000001"),),
            clock.now(),
            deadline,
            clock.now() + timedelta(seconds=10),
            snapshot_id=f"source-{s}",
        )

    sources.candidates.side_effect = read
    buy = BuyNode("buy", "u", TradeRule(0, Pricing("ask", rank=1)))
    nodes = (
        _node("a", "fast"),
        _node("b", "slow"),
        _node("c", "observer"),
        Node("x", 0, 0, True, buy),
        Node("y", 0, 0, True, buy),
    )
    wid, rev = _ready(svc, Graph(nodes, (Edge("1", "a", "x", "data"), Edge("2", "b", "y", "data"))))
    r = svc.trigger(wid, "entry", rev, "go")
    _wait(lambda: any(n.node_id == "x" and n.status == "succeeded" for n in svc.results(r.run_id).items))
    assert not execution.plan_batch.called
    clock.now.return_value = now + timedelta(seconds=10)
    _wait(lambda: {n.node_id for n in svc.results(r.run_id).items if n.submission_problem} == {"x", "y"})
    assert svc.get_run(r.run_id).status == "running"
    clock.now.return_value = r.deadline
    assert _finished(svc, r.run_id).status == "timed_out" and not execution.plan_batch.called


def test_shared_publication_survives_one_entry_pause_and_is_fixed_per_new_round(workflow_setup):
    import httpx2

    from market.sources import GushiSources
    from tests.test_workbench_data import payload

    svc, db, _, _, _, _, _, clock = workflow_setup
    now = clock.now()
    clock.monotonic.side_effect = lambda: (clock.now() - now).total_seconds()
    calls = []

    def send(_):
        calls.append(clock.now())
        return httpx2.Response(200, json=payload(["000001"] if len(calls) == 1 else ["000001", "000002"]))

    source = GushiSources(clock, db, token="offline", transport=httpx2.MockTransport(send))
    svc.sources = source

    try:
        graph = Graph(
            (
                _node("src", "auction_long"),
                *(
                    Node(e, 0, 0, True, TriggerNode("trigger", e, ManualSchedule("manual")))
                    for e in ("first", "second")
                ),
            ),
            tuple(Edge(e, e, "src", "start") for e in ("first", "second")),
        )
        w = svc.create("双入口", "create")
        first = w.workflow_id
        first_rev = svc.save(first, w.revision_id, graph, "save").revision_id
        svc.control(first, "resume", "resume")
        for entry in ("first", "second"):
            svc.control_entry(first, entry, "resume", "resume")
        a = svc.trigger(first, "first", first_rev, "a")
        b = svc.trigger(first, "second", first_rev, "b")
        _wait(
            lambda: (
                len(calls) == 1
                and all(
                    svc.results(r.run_id).items[0].status == "waiting"
                    and svc.results(r.run_id).items[0].deadline == now + timedelta(minutes=3)
                    for r in (a, b)
                )
            )
        )
        assert len(calls) == 1
        svc.control_entry(first, "first", "pause", "pause")
        assert svc.get_run(a.run_id).status == "interrupted"
        clock.now.return_value = now + timedelta(seconds=10)
        assert _finished(svc, b.run_id).status == "succeeded"
        complete = svc.results(b.run_id).items[0]
        assert complete.total == 2 and len(calls) == 2
        assert complete.deadline == b.deadline > now + timedelta(minutes=3)
        svc.control_entry(first, "first", "resume", "again")
        clock.now.return_value = now + timedelta(seconds=20)
        fresh = svc.trigger(first, "first", first_rev, "new")
        assert _finished(svc, fresh.run_id).status == "succeeded"
        reused = svc.results(fresh.run_id).items[0]
        assert reused.result_id != complete.result_id and reused.inputs == complete.inputs
        assert reused.inputs[0].received_at == now + timedelta(seconds=10) and len(calls) == 2
    finally:
        source.close()


def test_source_cutoff_does_not_switch_waiting_round_to_after_window_read(workflow_setup):
    import httpx2

    from market.sources import GushiSources
    from tests.test_workbench_data import payload

    svc, db, _, _, _, _, _, clock = workflow_setup
    now = clock.now()
    clock.monotonic.side_effect = lambda: (clock.now() - now).total_seconds()
    calls = []

    def send(_):
        calls.append(clock.now())
        return httpx2.Response(200, json=payload(["000001"]))

    source = GushiSources(clock, db, token="offline", transport=httpx2.MockTransport(send))
    svc.sources = source
    try:
        wid, rev = _ready(svc, Graph((_node("src", "auction_long"),), ()))
        run = svc.trigger(wid, "entry", rev, "first")
        _wait(
            lambda: (
                len(calls) == 1
                and svc.results(run.run_id).items[0].status == "waiting"
                and svc.results(run.run_id).items[0].deadline == now + timedelta(minutes=3)
            )
        )
        clock.now.return_value = now + timedelta(minutes=3)
        assert _finished(svc, run.run_id).status == "failed"
        result = svc.results(run.run_id).items[0]
        assert result.status == "timed_out" and result.total == 0 and len(calls) == 1
        new = svc.trigger(wid, "entry", rev, "after")
        assert _finished(svc, new.run_id).status == "succeeded"
        assert svc.results(new.run_id).items[0].total == 1 and len(calls) == 2
    finally:
        source.close()
