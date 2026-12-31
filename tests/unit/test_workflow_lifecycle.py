from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest

from tests.unit.test_workflow_service import _entry_graph, _finished, _ready
from tradedag.formula.models import ConstantValue
from tradedag.kernel.types import Rejected, Security
from tradedag.platform.db.cluster import WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources.models import SourceResult
from tradedag.workflow.models import Edge, Graph, ManualSchedule, Node, SetNode, SourceNode, TriggerNode
from tradedag.workflow.service import WorkflowService


def _node(key, strategy, plugin_id="niulai"):
    return Node(key, 0, 0, True, SourceNode("source", plugin_id, strategy))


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

    def read(p, s, d, deadline):
        calls.append((s, clock.now(), deadline))
        return SourceResult(
            p,
            s,
            d,
            "pending" if s == "wait" and clock.now() == now else "complete",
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
    other = svc.create("第二张图")
    r = svc.save(other.workflow_id, other.revision_id, _entry_graph(Graph((_node("z", "once"),), ())))
    svc.control(other.workflow_id, "resume")
    svc.control_entry(other.workflow_id, "entry", "resume")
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


def test_late_read_and_failed_join_never_deliver_partial_members(workflow_setup):
    svc, _, sources, *_, clock = workflow_setup
    now = clock.now()
    seq = Event()
    resume = Event()

    def read(p, s, d, deadline):
        if s == "late":
            seq.set()
            assert resume.wait(3)
        return SourceResult(
            p,
            s,
            d,
            "complete",
            (Security("SZ", "000001"),),
            clock.now(),
            min(deadline, now + timedelta(minutes=3)) if s == "late" else deadline,
            snapshot_id=f"source-{s}",
        )

    sources.candidates.side_effect = read
    wid, rev = _ready(
        svc,
        Graph(
            (_node("a", "a"), _node("b", "late"), Node("c", 0, 0, True, SetNode("set", "union"))),
            (Edge("1", "a", "out", "c", "in", "data"), Edge("2", "b", "out", "c", "in", "data")),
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


def test_archiving_interrupts_active_run(workflow_setup):
    svc, _, sources, _, _, _, _, clock = workflow_setup
    entered = Event()
    release = Event()

    def read(p, s, d, deadline):
        entered.set()
        assert release.wait(3)
        return SourceResult(p, s, d, "complete", (), clock.now(), snapshot_id="source-snapshot")

    sources.candidates.side_effect = read
    wid, rev = _ready(svc, Graph((_node("a", "a"),), ()))
    r = svc.trigger(wid, "entry", rev, "t")
    assert entered.wait(2)
    svc.control(wid, "archive")
    assert svc.get_run(r.run_id).status == "interrupted"
    assert svc.results(r.run_id).items[0].status == "interrupted"
    release.set()


def test_restart_keeps_entry_controls_and_interrupts_active_run(disk_workflow_setup):
    svc, db, sources, market, formulas, ledger, execution, clock = disk_workflow_setup
    now = clock.now()
    entered = Event()
    release = Event()

    def read(p, s, d, deadline):
        entered.set()
        assert release.wait(3)
        return SourceResult(p, s, d, "complete", (), clock.now(), snapshot_id="source-snapshot")

    sources.candidates.side_effect = read
    wid, rev = _ready(svc, Graph((_node("a", "a"),), ()), authorized=True)
    svc.trigger(wid, "entry", rev, "before")
    assert entered.wait(2)
    svc.tick(now + timedelta(seconds=10))
    assert svc.list_runs(wid).total == 1
    reopened = WorkflowService(
        WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS),
        sources,
        market,
        formulas,
        ledger,
        execution,
        clock,
    )
    try:
        clock.now.return_value = now + timedelta(seconds=30)
        reopened.recover()
        release.set()
        reopened.tick(clock.now())
        reopened.tick(clock.now() + timedelta(seconds=1))
        (old,) = reopened.list_runs(wid).items
        assert old.status == "interrupted" and not reopened.get_workflow(wid).paused
        (entry,) = reopened.list_entries(wid).items
        assert not entry.paused and entry.live_authorized and entry.simulated_authorized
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


def test_unauthorized_trade_results_appear_while_observer_waits(workflow_setup):
    from types import SimpleNamespace

    from tradedag.workflow.models import Pricing, TradeNode, TradeRule, TradeSizing

    svc, _, sources, _, _, ledger, execution, clock = workflow_setup
    now = clock.now()
    ledger.units.return_value = (SimpleNamespace(unit_id="u", archived=False, environment="live"),)

    def read(p, s, d, deadline):
        pending = s == "observer" or s == "slow" and clock.now() == now
        return SourceResult(
            p,
            s,
            d,
            "pending" if pending else "complete",
            () if pending else (Security("SZ", "000001"),),
            clock.now(),
            deadline,
            clock.now() + timedelta(seconds=10),
            snapshot_id=f"source-{s}",
        )

    sources.candidates.side_effect = read
    buy = TradeNode(
        "trade",
        "buy",
        "fixed",
        ("u",),
        TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
        TradeRule(0, Pricing("counterparty", rank=1)),
    )
    nodes = (
        _node("a", "fast"),
        _node("b", "slow"),
        _node("c", "observer"),
        Node("x", 0, 0, True, buy),
        Node("y", 0, 0, True, buy),
    )
    wid, rev = _ready(
        svc,
        Graph(nodes, (Edge("1", "a", "out", "x", "in", "data"), Edge("2", "b", "out", "y", "in", "data"))),
    )
    r = svc.trigger(wid, "entry", rev, "go")
    _wait(lambda: any(n.node_id == "x" and n.status == "succeeded" for n in svc.results(r.run_id).items))
    assert not execution.plan_batch.called
    clock.now.return_value = now + timedelta(seconds=10)
    _wait(lambda: execution.plan_batch.called)
    assert svc.get_run(r.run_id).status == "running"
    clock.now.return_value = r.deadline
    assert _finished(svc, r.run_id).status == "timed_out" and execution.plan_batch.call_count == 1


def _batched_source_service(clock, db, calls, members_per_call):
    from tradedag_sdk.sources import SourceObservation, SourceStrategy

    from tradedag.kernel.types import Security, market_for
    from tradedag.sources.publication import SourcePublicationService

    window_end = clock.now() + timedelta(minutes=3)

    class _FakeBatchedReader:
        def strategies(self):
            return (SourceStrategy("auction_long", "竞价长龙"),)

        def read(self, strategy_id, trading_date, as_of, deadline, *, observed=(), mode="live"):
            del strategy_id, trading_date, as_of, deadline, mode
            now = clock.now()
            calls.append(now)
            codes = members_per_call(len(calls))
            securities = {Security(market, code, "样本") for code in codes if (market := market_for(code)) is not None}
            ordered = tuple(sorted(securities, key=lambda sec: (sec.market, sec.code)))
            publishing = now < window_end
            if publishing:
                seen = {member.security: member.first_seen_at for member in observed}
                for sec in ordered:
                    seen.setdefault(sec, now)
                complete = len(set(seen.values())) >= 2
                return SourceObservation(
                    "complete" if complete else "pending",
                    members=ordered,
                    received_at=now,
                    available_at=now if complete else None,
                    next_check_at=None if complete else now + timedelta(seconds=10),
                    cutoff=window_end,
                    replace=False,
                )
            return SourceObservation(
                "complete",
                members=ordered,
                received_at=now,
                available_at=now,
                cutoff=None,
                replace=True,
            )

    del db
    return SourcePublicationService(
        clock,
        _FakeBatchedReader(),
        plugin_id="niulai",
        plugin_name="替身来源",
    )


def test_shared_publication_survives_one_entry_pause_and_is_fixed_per_new_round(workflow_setup):
    svc, db, _, _, _, _, _, clock = workflow_setup
    now = clock.now()
    clock.monotonic.side_effect = lambda: (clock.now() - now).total_seconds()
    calls = []
    source = _batched_source_service(clock, db, calls, lambda n: ["000001"] if n == 1 else ["000001", "000002"])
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
            tuple(Edge(e, e, "start", "src", "start", "start") for e in ("first", "second")),
        )
        w = svc.create("双入口")
        first = w.workflow_id
        first_rev = svc.save(first, w.revision_id, graph).revision_id
        svc.control(first, "resume")
        for entry in ("first", "second"):
            svc.control_entry(first, entry, "resume")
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
        svc.control_entry(first, "first", "pause")
        assert svc.get_run(a.run_id).status == "interrupted"
        clock.now.return_value = now + timedelta(seconds=10)
        assert _finished(svc, b.run_id).status == "succeeded"
        complete = svc.results(b.run_id).items[0]
        assert complete.total == 2 and len(calls) == 2
        assert complete.deadline == b.deadline > now + timedelta(minutes=3)
        svc.control_entry(first, "first", "resume")
        clock.now.return_value = now + timedelta(seconds=20)
        fresh = svc.trigger(first, "first", first_rev, "new")
        assert _finished(svc, fresh.run_id).status == "succeeded"
        reused = svc.results(fresh.run_id).items[0]
        assert reused.result_id != complete.result_id and reused.inputs == complete.inputs
        assert reused.inputs[0].received_at == now + timedelta(seconds=10) and len(calls) == 2
    finally:
        source.close()


def test_source_cutoff_does_not_switch_waiting_round_to_after_window_read(workflow_setup):
    svc, db, _, _, _, _, _, clock = workflow_setup
    now = clock.now()
    clock.monotonic.side_effect = lambda: (clock.now() - now).total_seconds()
    calls = []
    source = _batched_source_service(clock, db, calls, lambda _n: ["000001"])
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


def test_rounds_reusing_persisted_source_snapshot_produce_independent_results_and_plans(workflow_setup):
    from types import SimpleNamespace

    from tradedag.workflow.models import Pricing, TradeNode, TradeRule, TradeSizing

    svc, db, _, _, _, ledger, execution, clock = workflow_setup
    now = clock.now()
    clock.monotonic.side_effect = lambda: (clock.now() - now).total_seconds()
    ledger.units.return_value = (SimpleNamespace(unit_id="u", archived=False, environment="live"),)
    calls = []
    source = _batched_source_service(clock, db, calls, lambda _n: ["000001", "000002"])
    clock.now.return_value = now + timedelta(minutes=3)
    svc.sources = source
    try:
        buy = Node(
            "buy",
            0,
            0,
            True,
            TradeNode(
                "trade",
                "buy",
                "fixed",
                ("u",),
                TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                TradeRule(0, Pricing("counterparty", rank=1)),
            ),
        )
        wid, rev = _ready(
            svc, Graph((_node("src", "auction_long"), buy), (Edge("e1", "src", "out", "buy", "in", "data"),))
        )
        svc.authorize_entry(wid, "entry", "live", True)

        first = svc.trigger(wid, "entry", rev, "round-1")
        assert _finished(svc, first.run_id).status == "succeeded"
        clock.now.return_value = now + timedelta(minutes=3, seconds=10)
        second = svc.trigger(wid, "entry", rev, "round-2")
        assert _finished(svc, second.run_id).status == "succeeded"

        assert len(calls) == 1
        first_results = {item.node_id: item for item in svc.results(first.run_id).items}
        second_results = {item.node_id: item for item in svc.results(second.run_id).items}
        assert first_results["src"].inputs == second_results["src"].inputs
        assert first_results["src"].result_id != second_results["src"].result_id
        assert first_results["buy"].result_id != second_results["buy"].result_id
        assert execution.plan_batch.call_count == 2
        batches = [call.args[0] for call in execution.plan_batch.call_args_list]
        assert [batch.run_id for batch in batches] == [first.run_id, second.run_id]
        assert batches[0].batch_id != batches[1].batch_id
        assert {i.intent_id for i in batches[0].intents}.isdisjoint({i.intent_id for i in batches[1].intents})
    finally:
        source.close()
