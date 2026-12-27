from __future__ import annotations

import sqlite3
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, create_autospec

import pytest
from tradedag_sdk import InputSpec, Security
from tradedag_sdk.types import Clock, Problem, Rejected

from tests.support.market_fake import configure_batches
from tests.support.memory_uow import MemoryUnitOfWork
from tests.support.scenes import Scene, source, trade
from tradedag.formula.models import CompareCondition, Definition, FormulaOutputValue, FormulaUse, Output
from tradedag.formula.service import FormulaService
from tradedag.kernel.tx import TransactionError, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.market.models import MarketData
from tradedag.platform.db import DATABASE_NAME, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources.models import SourceResult, Sources, Strategy
from tradedag.trading.models import Execution, Ledger
from tradedag.workflow import WORKFLOWS_SCHEMA, WorkflowReferences, WorkflowService, WorkflowSubmissionGate
from tradedag.workflow._sql import PortMemberBatch, WorkflowStore
from tradedag.workflow.models import (
    Comparison,
    ConditionEvaluation,
    ConditionGroup,
    ConditionHistoryRecord,
    ConstantOperand,
    DailySchedule,
    Edge,
    Graph,
    ManualSchedule,
    Member,
    Node,
    NodeResult,
    PortResult,
    PositionsNode,
    Revision,
    RouteNode,
    RouteRule,
    RuleEvaluation,
    Run,
    ScheduleSkip,
    SourceNode,
    TriggerNode,
    Workflow,
)

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING)

type WorkflowBundle = tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock]


def _finished(service: WorkflowService, run_id: str) -> Run:
    stop = time.monotonic() + 4.0
    while time.monotonic() < stop:
        run = service.get_run(run_id)
        if run.status != "running":
            return run
        time.sleep(0.01)
    pytest.fail("轮次未结束")


def _node(node_id: str, config: dict[str, Any]) -> dict[str, Any]:
    if config["kind"] == "trigger":
        config = {
            "schedule": {"mode": "manual"},
            "run_seconds": 300,
            "result_seconds": 60,
            "plan_seconds": 60,
            **config,
        }
    return {"node_id": node_id, "config": config, "x": 0, "y": 0, "enabled": True, "name": ""}


def _edge(
    a: str,
    b: str,
    kind: str,
    source_port: str | None = None,
    target_port: str | None = None,
    edge_id: str | None = None,
) -> dict[str, Any]:
    sp = source_port or ("start" if kind == "start" else "out")
    tp = target_port or ("start" if kind == "start" else "in")
    default_id = f"{a}:{sp}-{b}:{tp}" if (source_port is not None or target_port is not None) else f"{a}-{b}"
    return {
        "edge_id": edge_id or default_id,
        "source_node_id": a,
        "source_port_id": sp,
        "target_node_id": b,
        "target_port_id": tp,
        "kind": kind,
    }


def _sample_graph(entry_id: str = "entry-a") -> Graph:
    return Graph(
        nodes=(
            Node(entry_id, 0, 0, True, TriggerNode("trigger", "早盘入口", ManualSchedule("manual"))),
            Node("src", 10, 0, True, SourceNode("source", "niulai", "a")),
        ),
        edges=(Edge("e1", entry_id, "start", "src", "start", "start"),),
    )


def test_workflows_schema_is_registered() -> None:
    assert WORKFLOWS_SCHEMA in ALL_SCHEMA_COMPONENTS


def test_workflow_store_round_trip_summaries_entries_skips_runs_results_and_members() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = WorkflowStore()
    try:
        graph = _sample_graph()
        wf = Workflow(
            "wf-1", "测试图", "rev-1", paused=True, live_authorized=False, simulated_authorized=False, archived=False
        )
        rev = Revision("wf-1", "rev-1", graph)
        entry_cfg = TriggerNode("trigger", "早盘入口", DailySchedule("daily", ("09:35:00",)))

        with uow.write() as tx:
            store.insert_workflow(tx, wf)
            store.insert_revision(tx, rev)
            store.upsert_entry(tx, "wf-1", "entry-a", entry_cfg)

        assert published == [("workflows",)]

        with uow.write() as tx:
            store.update_workflow(tx, wf)
            store.set_entry_paused(tx, "wf-1", "entry-a", True)
            store.set_entry_authorized(tx, "wf-1", "entry-a", "live", False)

        assert published == [("workflows",)]

        with uow.write() as tx:
            store.set_entry_authorized(tx, "wf-1", "entry-a", "live", True)
        with uow.read() as tx:
            summary = store.get_workflow_summary(tx, "wf-1")
            assert summary is not None and summary.live_authorized is True and summary.simulated_authorized is False
            items, total = store.list_workflow_summaries(tx, offset=0, limit=10)
            assert total == 1 and items == (summary,)
            revs = store.list_current_revisions(tx)
            assert revs == ((wf, rev),)
            entries, entry_total = store.list_entries_page(tx, "wf-1", offset=0, limit=10)
            assert (
                entry_total == 1
                and entries[0].entry_id == "entry-a"
                and entries[0].live_authorized is True
                and entries[0].simulated_authorized is False
            )

        run = Run(
            run_id="run-1",
            workflow_id="wf-1",
            revision_id="rev-1",
            entry_id="entry-a",
            node_ids=("src",),
            run_seconds=300,
            result_seconds=60,
            plan_seconds=60,
            trigger_id="trig-1",
            started_at=NOW,
            deadline=NOW + timedelta(seconds=300),
            ended_at=None,
            status="running",
            scheduled_at=None,
        )
        result = NodeResult(
            result_id="res-1",
            run_id="run-1",
            node_id="src",
            status="partial",
            total=2,
            deadline=NOW + timedelta(seconds=60),
            inputs=(),
            snapshot_ids=(),
            problem=None,
            skipped_total=1,
            ports=(
                PortResult("res-1", "run-1", "src", "rule-1", "partial", total=1, skipped_total=1),
                PortResult("res-1", "run-1", "src", "other", "partial", total=1, skipped_total=1),
            ),
        )
        m_ok = Member(
            Security("SH", "600000", "浦发银行"),
            ("niulai/a",),
            {},
            (
                RuleEvaluation(
                    "rule-1",
                    "matched",
                    ConditionEvaluation("group", "matched", "all", (ConditionEvaluation("compare", "matched"),)),
                ),
            ),
            None,
            None,
            None,
            None,
        )
        m_other = Member(
            Security("SZ", "000001", "平安银行"),
            ("niulai/a",),
            {},
            (
                RuleEvaluation(
                    "rule-1",
                    "not_matched",
                    ConditionEvaluation(
                        "group", "not_matched", "all", (ConditionEvaluation("compare", "not_matched"),)
                    ),
                ),
            ),
            None,
            None,
            None,
            None,
        )
        m_skip = Member(
            Security("SZ", "000002", "万科A"),
            ("niulai/a",),
            {},
            (),
            None,
            None,
            None,
            None,
            problem=Problem("missing_input", "缺价", subject=Security("SZ", "000002")),
        )
        skip = ScheduleSkip("rev-1", NOW + timedelta(minutes=5), NOW + timedelta(minutes=5), "busy", "run-1")

        with uow.write() as tx:
            store.insert_run(tx, run, live_permitted=True, simulated_permitted=False)
            store.insert_result(tx, result)
            store.insert_members(tx, "res-1", (m_ok,), port_id="rule-1", kind="delivered")
            store.insert_members(tx, "res-1", (m_other,), port_id="other", kind="delivered")
            store.insert_members(tx, "res-1", (m_skip,), port_id="rule-1", kind="skipped")
            store.record_schedule_skip(tx, "wf-1", "entry-a", skip.scheduled_at.isoformat(), skip)

        with uow.read() as tx:
            assert store.find_run_by_trigger(tx, "wf-1", "entry-a", "trig-1") == run
            assert store.find_active_run_id(tx, "wf-1", "entry-a") == "run-1"
            assert store.is_run_active(tx, "run-1") is True
            gate = store.get_submission_gate_state(tx, "wf-1", "run-1")
            assert (
                gate is not None
                and gate.entry_paused is True
                and gate.entry_live_authorized is True
                and gate.entry_simulated_authorized is False
                and gate.run_live_permitted is True
                and gate.run_simulated_permitted is False
            )
            skips, skip_total = store.list_skips_page(tx, "wf-1", "entry-a", offset=0, limit=10)
            assert skip_total == 1 and skips == (skip,)
            assert store.get_result(tx, "res-1") == result
            assert store.get_node_result(tx, "run-1", "src") == result
            assert store.get_port_result(tx, "run-1", "src", "rule-1") == result.ports[0]
            assert store.get_port_result(tx, "run-1", "src", "other") == result.ports[1]
            assert store.get_port_result(tx, "run-1", "src", "missing") is None
            ok_page, ok_total = store.list_members_page(
                tx, "res-1", port_id="rule-1", kind="delivered", offset=0, limit=10
            )
            other_page, other_total = store.list_members_page(
                tx, "res-1", port_id="other", kind="delivered", offset=0, limit=10
            )
            skip_page, skipped_total = store.list_members_page(
                tx, "res-1", port_id="rule-1", kind="skipped", offset=0, limit=10
            )
            assert (ok_total, ok_page) == (1, (m_ok,))
            assert (other_total, other_page) == (1, (m_other,))
            assert (skipped_total, skip_page) == (1, (m_skip,))
    finally:
        uow.close()


def test_workflow_store_atomic_multi_port_publish_and_rollback() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = WorkflowStore()
    try:
        wf = Workflow(
            "wf-p",
            "多出口存储测试",
            "rev-p",
            paused=True,
            live_authorized=False,
            simulated_authorized=False,
            archived=False,
        )
        rev = Revision("wf-p", "rev-p", _sample_graph())
        run = Run(
            run_id="run-p",
            workflow_id="wf-p",
            revision_id="rev-p",
            entry_id="entry-a",
            node_ids=("route",),
            run_seconds=300,
            result_seconds=60,
            plan_seconds=60,
            trigger_id="trig-p",
            started_at=NOW,
            deadline=NOW + timedelta(seconds=300),
            ended_at=None,
            status="running",
            scheduled_at=None,
        )
        waiting = NodeResult(
            result_id="res-p",
            run_id="run-p",
            node_id="route",
            status="waiting",
            total=0,
            deadline=NOW + timedelta(seconds=60),
            inputs=(),
            snapshot_ids=(),
            problem=None,
            ports=(
                PortResult("res-p", "run-p", "route", "high", "waiting", 0, 0),
                PortResult("res-p", "run-p", "route", "low", "waiting", 0, 0),
                PortResult("res-p", "run-p", "route", "unconnected", "waiting", 0, 0),
            ),
        )
        m1 = Member(Security("SH", "600000", "浦发银行"), ("niulai/a",), {}, (), None, None, None, None)
        m2 = Member(Security("SZ", "000001", "平安银行"), ("niulai/a",), {}, (), None, None, None, None)
        with uow.write() as tx:
            store.insert_workflow(tx, wf)
            store.insert_revision(tx, rev)
            store.insert_run(tx, run, live_permitted=True, simulated_permitted=False)
            store.insert_result(tx, waiting)
        published.clear()

        done = replace(
            waiting,
            status="succeeded",
            total=2,
            ports=(
                PortResult("res-p", "run-p", "route", "high", "succeeded", 1, 0),
                PortResult("res-p", "run-p", "route", "low", "succeeded", 0, 0),
                PortResult("res-p", "run-p", "route", "unconnected", "succeeded", 1, 0),
            ),
        )
        with pytest.raises(RuntimeError, match="写入中断"), uow.write() as tx:
            store.publish_node_result(
                tx,
                done,
                (
                    PortMemberBatch("high", "delivered", (m1,)),
                    PortMemberBatch("low", "delivered", ()),
                    PortMemberBatch("unconnected", "delivered", (m2,)),
                ),
            )
            raise RuntimeError("写入中断")

        assert published == []
        with uow.read() as tx:
            assert store.get_result(tx, "res-p") == waiting
            for port_id in ("high", "low", "unconnected"):
                port_res = store.get_port_result(tx, "run-p", "route", port_id)
                assert port_res is not None and port_res.status == "waiting" and port_res.total == 0
                items, count = store.list_members_page(tx, "res-p", port_id=port_id, kind="delivered")
                assert (count, items) == (0, ())

        with uow.write() as tx:
            store.publish_node_result(
                tx,
                done,
                (
                    PortMemberBatch("high", "delivered", (m1,)),
                    PortMemberBatch("low", "delivered", ()),
                    PortMemberBatch("unconnected", "delivered", (m2,)),
                ),
            )

        assert published == [("runs",)]
        with uow.read() as tx:
            assert store.get_result(tx, "res-p") == done
            assert store.list_members_page(tx, "res-p", port_id="high", kind="delivered") == ((m1,), 1)
            assert store.list_members_page(tx, "res-p", port_id="low", kind="delivered") == ((), 0)
            assert store.list_members_page(tx, "res-p", port_id="unconnected", kind="delivered") == ((m2,), 1)
    finally:
        uow.close()


def test_workflow_store_rejects_write_on_read_tx() -> None:
    uow = MemoryUnitOfWork()
    store = WorkflowStore()
    try:
        wf = Workflow(
            "wf-ro", "只读拒绝", "rev-1", paused=True, live_authorized=False, simulated_authorized=False, archived=False
        )
        with uow.read() as tx, pytest.raises(TransactionError):
            store.insert_workflow(cast(WriteTx, tx), wf)
    finally:
        uow.close()


def test_workflow_store_rejects_corrupted_revision_json_as_read_failed(tmp_path: Path) -> None:
    db = replace(
        WorkbenchDatabase.initialize(tmp_path / "corrupt", components=ALL_SCHEMA_COMPONENTS),
        synchronous="OFF",
    )
    store = WorkflowStore()
    with db.write() as tx:
        store.insert_workflow(
            tx,
            Workflow(
                "wf-bad",
                "损坏测试",
                "rev-bad",
                paused=True,
                live_authorized=False,
                simulated_authorized=False,
                archived=False,
            ),
        )
    with sqlite3.connect(db.directory / DATABASE_NAME) as conn:
        conn.execute("INSERT INTO wf_revisions VALUES ('rev-bad', 'wf-bad', '{\"broken\": true}')")
    with db.read() as tx, pytest.raises(Rejected) as exc:
        store.get_revision(tx, "wf-bad", "rev-bad")
    assert exc.value.problem.code == "read_failed"
    assert (exc.value.problem.workflow_id, exc.value.problem.revision_id) == ("wf-bad", "rev-bad")


def test_save_deleting_entry_rolls_back_atomically_when_execution_invalidation_fails(
    workflow_setup: WorkflowBundle,
) -> None:
    svc, db, _, _, _, _, execution, _ = workflow_setup
    w = svc.create("原子回滚图")
    wid = w.workflow_id
    e1 = Node("e1", 0, 0, True, TriggerNode("trigger", "入口甲", ManualSchedule("manual")))
    e2 = Node("e2", 0, 0, True, TriggerNode("trigger", "入口乙", DailySchedule("daily", ("10:00:00",))))
    src = Node("src", 10, 0, True, SourceNode("source", "niulai", "a"))
    first = svc.save(
        wid,
        w.revision_id,
        Graph(
            (e1, e2, src),
            (Edge("s1", "e1", "start", "src", "start", "start"), Edge("s2", "e2", "start", "src", "start", "start")),
        ),
    )
    svc.control(wid, "resume")
    svc.control_entry(wid, "e1", "resume")
    svc.authorize_entry(wid, "e1", "live", True)
    run = svc.trigger(wid, "e1", first.revision_id, "t-atom")

    def fail_invalidate(
        tx: WriteTx,
        workflow_id: str,
        reason: str,
        *,
        run_ids: frozenset[str] | None = None,
        environment: str | None = None,
    ) -> None:
        del tx, environment
        assert workflow_id == wid and reason == "入口已删除" and run_ids == frozenset({run.run_id})
        raise Rejected(Problem("busy", "模拟执行失效失败"))

    execution.invalidate_unsent.side_effect = fail_invalidate
    with pytest.raises(Rejected) as exc:
        svc.save(wid, first.revision_id, Graph((e2, src), (Edge("s2", "e2", "start", "src", "start", "start"),)))
    assert exc.value.problem.code == "busy"
    assert svc.get_workflow(wid).revision_id == first.revision_id
    assert {e.entry_id for e in svc.list_entries(wid).items} == {"e1", "e2"}
    gate = WorkflowSubmissionGate()
    with db.read() as tx:
        gate.require_submission(tx, wid, run.run_id, run.started_at)


def test_same_second_savepoint_rolls_back_failing_entry_and_suppresses_stale_notification() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = WorkflowStore()
    formulas = FormulaService(uow, WorkflowReferences(_store=store))
    sources, market, ledger, execution, clock = (
        create_autospec(t, instance=True) for t in (Sources, MarketData, Ledger, Execution, Clock)
    )
    start = datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING)
    due = start + timedelta(seconds=5)
    clock.now.return_value = start
    sources.strategies.return_value = (Strategy("niulai", "a", "a"),)
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", (), clock.now(), deadline, snapshot_id="src-snap"
    )
    market.trading_day.return_value = "open"
    market.cached_name.return_value = None
    configure_batches(market)

    formulas.save_formula(Definition("f-ok", "正常公式", "out:1;", (), (Output("out", "number"),)))
    formulas.save_formula(Definition("f-bad", "失败公式", "out:1;", (), (Output("out", "number"),)))

    use_ok = FormulaUse("f-ok", ("out",), {}, InputSpec("day", "none", False, 10))
    use_bad = FormulaUse("f-bad", ("out",), {}, InputSpec("day", "none", False, 10))
    real_snapshot = formulas.snapshot
    snap_calls: list[str] = []
    reverted_snapshot_ids: list[str] = []

    def flaky_snapshot(tx: WriteTx, run_id: str, use: FormulaUse) -> Any:
        snap_calls.append(use.formula_id)
        if use.formula_id == "f-bad":
            raise Rejected(Problem("not_found", "模拟第二公式快照失败"))
        snap = real_snapshot(tx, run_id, use)
        if len(snap_calls) == 1:
            reverted_snapshot_ids.append(snap.snapshot_id)
        return snap

    formulas_proxy = Mock(wraps=formulas)
    formulas_proxy.snapshot.side_effect = flaky_snapshot

    svc = WorkflowService(uow, sources, market, formulas_proxy, ledger, execution, clock)
    try:
        w = svc.create("同秒双入口")
        wid = w.workflow_id
        schedule = DailySchedule("daily", (due.strftime("%H:%M:%S"),))
        bad_entry = Node("bad_entry", 0, 0, True, TriggerNode("trigger", "失败入口", schedule))
        good_entry = Node("good_entry", 0, 0, True, TriggerNode("trigger", "正常入口", schedule))
        src_bad = Node("src_bad", 10, 0, True, SourceNode("source", "niulai", "a"))
        src_good = Node("src_good", 10, 10, True, SourceNode("source", "niulai", "a"))
        flt_bad = Node(
            "flt_bad",
            20,
            0,
            True,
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
                                    FormulaOutputValue(use_ok, "out"), Comparison("ge", ConstantOperand(0))
                                ),
                                CompareCondition(
                                    FormulaOutputValue(use_bad, "out"), Comparison("ge", ConstantOperand(0))
                                ),
                            ),
                        ),
                    ),
                ),
                match_mode="exclusive",
            ),
        )
        flt_good = Node(
            "flt_good",
            20,
            10,
            True,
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
                                    FormulaOutputValue(use_ok, "out"), Comparison("ge", ConstantOperand(0))
                                ),
                            ),
                        ),
                    ),
                ),
                match_mode="exclusive",
            ),
        )
        graph = Graph(
            (bad_entry, good_entry, src_bad, src_good, flt_bad, flt_good),
            (
                Edge("s1", "bad_entry", "start", "src_bad", "start", "start"),
                Edge("s2", "good_entry", "start", "src_good", "start", "start"),
                Edge("d1", "src_bad", "out", "flt_bad", "in", "data"),
                Edge("d2", "src_good", "out", "flt_good", "in", "data"),
            ),
        )
        svc.save(wid, w.revision_id, graph)
        svc.control(wid, "resume")
        svc.control_entry(wid, "bad_entry", "resume")
        svc.control_entry(wid, "good_entry", "resume")
        published.clear()

        clock.now.return_value = due
        svc.tick(due)

        runs = svc.list_runs(wid).items
        assert len(runs) == 1 and runs[0].entry_id == "good_entry"
        assert len(reverted_snapshot_ids) == 1
        with pytest.raises(Rejected) as missing_snap:
            formulas.get_snapshot(reverted_snapshot_ids[0])
        assert missing_snap.value.problem.code == "not_found"
        with uow.read() as tx:
            assert store.has_schedule_check(tx, wid, "bad_entry", due.isoformat()) is False
            assert store.has_schedule_check(tx, wid, "good_entry", due.isoformat()) is True
        assert any("runs" in topics for topics in published)

        due2 = due + timedelta(seconds=10)
        bad_only = Node(
            "bad_only",
            0,
            0,
            True,
            TriggerNode("trigger", "单独失败", DailySchedule("daily", (due2.strftime("%H:%M:%S"),))),
        )
        w2 = svc.create("单独失败图")
        svc.save(
            w2.workflow_id,
            w2.revision_id,
            Graph(
                (bad_only, src_bad, flt_bad),
                (
                    Edge("s1", "bad_only", "start", "src_bad", "start", "start"),
                    Edge("d1", "src_bad", "out", "flt_bad", "in", "data"),
                ),
            ),
        )
        svc.control(w2.workflow_id, "resume")
        svc.control_entry(w2.workflow_id, "bad_only", "resume")

        _finished(svc, runs[0].run_id)
        published.clear()
        clock.now.return_value = due2
        svc.tick(due2)
        assert svc.list_runs(w2.workflow_id).total == 0
        assert published == []
    finally:
        svc.close()
        uow.close()


def test_shared_read_tx_query_interfaces_do_not_nest_transactions(workflow_setup: WorkflowBundle) -> None:
    svc, db, _, _, _, ledger, _, clock = workflow_setup
    ledger.units.return_value = (SimpleNamespace(unit_id="u-1", archived=False),)

    w = svc.create("共享快照图")
    wid = w.workflow_id
    graph = Graph(
        (
            Node("entry", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("pos", 10, 0, True, PositionsNode("positions", ("u-1",))),
        ),
        (Edge("s1", "entry", "start", "pos", "start", "start"),),
    )
    rev = svc.save(wid, w.revision_id, graph).revision_id
    svc.control(wid, "resume")
    svc.control_entry(wid, "entry", "resume")
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "shared-read")

    finished = _finished(svc, run.run_id)
    refs = WorkflowReferences()
    gate = WorkflowSubmissionGate()

    with db.read() as tx:
        assert svc.get_workflow_in_tx(tx, wid).workflow_id == wid
        assert svc.get_run_in_tx(tx, run.run_id).run_id == run.run_id
        assert tuple(item.workflow_id for item in svc.workflows_in_tx(tx)) == (wid,)
        assert tuple(item.run_id for item in svc.runs_in_tx(tx, status=finished.status)) == (run.run_id,)
        assert refs.unit_references(tx, "u-1") == (wid,)
        gate.require_submission(tx, wid, run.run_id, clock.now())


def test_workbench_save_conflict_duplicate_trigger_revoke_race_and_savepoint_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "workbench-wf")
    with scene.open() as s:
        start = s.clock.at
        unit = s.setup_unit("工作流集成单元", 6000)
        use_ok = s.formula("1")
        bad_formula = {
            "formula_id": "flaky_formula",
            "name": "局部回滚公式",
            "text": "值:3;",
            "parameters": [],
            "outputs": [{"name": "值", "kind": "number"}],
            "archived": False,
        }
        assert s.http.put("formulas/flaky_formula", json=bad_formula).is_success
        use_bad = {
            "formula_id": "flaky_formula",
            "outputs": ["值"],
            "parameters": {},
            "inputs": use_ok["inputs"],
        }

        w = s.call("POST", "workflows", {"name": "工作台原子路径"})
        wid = w["workflow_id"]
        path = f"workflows/{wid}"
        due = start + timedelta(seconds=10)
        schedule = {"mode": "daily", "times": [due.strftime("%H:%M:%S")]}
        graph = {
            "nodes": [
                _node("manual", {"kind": "trigger", "name": "手动下单"}),
                _node("auto_bad", {"kind": "trigger", "name": "同秒失败入口", "schedule": schedule}),
                _node("auto_good", {"kind": "trigger", "name": "同秒成功入口", "schedule": schedule}),
                _node("src_manual", source("morning_star")),
                _node("src_bad", source("morning_star")),
                _node("src_good", source("morning_star")),
                _node(
                    "sort_manual",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": use_ok, "output": "值"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
                _node(
                    "sort_bad",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": use_bad, "output": "值"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
                _node(
                    "sort_good",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": use_ok, "output": "值"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
                _node("buy", trade(unit)),
            ],
            "edges": [
                _edge("manual", "src_manual", "start"),
                _edge("auto_bad", "src_bad", "start"),
                _edge("auto_good", "src_good", "start"),
                _edge("src_manual", "sort_manual", "data"),
                _edge("sort_manual", "buy", "data"),
                _edge("src_bad", "sort_bad", "data"),
                _edge("src_good", "sort_good", "data"),
            ],
        }
        saved = s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        rev1 = saved["revision_id"]

        conflict = s.http.post(path + "/revisions", json={"expected_revision_id": w["revision_id"], "graph": graph})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "revision_conflict"
        assert conflict.json()["current_revision_id"] == rev1

        s.call("POST", path + "/resume")
        for eid in ("manual", "auto_bad", "auto_good"):
            s.call("POST", path + f"/entries/{eid}/resume")
        s.call("PUT", path + "/entries/manual/authorization", {"environment": "live", "authorized": True})

        first_resp = s.http.post(
            path + "/entries/manual/runs", json={"revision_id": rev1}, headers={"Idempotency-Key": "dup-key"}
        )
        assert first_resp.is_success
        run1 = first_resp.json()
        dup_resp = s.http.post(
            path + "/entries/manual/runs", json={"revision_id": rev1}, headers={"Idempotency-Key": "dup-key"}
        )
        assert dup_resp.is_success and dup_resp.json()["run_id"] == run1["run_id"]
        s.wait_run(run1["run_id"], advance_clock=False)

        (batch,) = s.call("GET", f"batches?run_id={run1['run_id']}")["items"]
        (plan,) = s.call("GET", "plans?status=pending")["items"]
        assert plan["batch_id"] == batch["batch_id"] and batch["workflow_id"] == wid
        s.call("PUT", path + "/entries/manual/authorization", {"environment": "live", "authorized": False})
        assert s.call("GET", f"plans/{plan['plan_id']}")["status"] == "invalid"
        s.call("PUT", path + "/entries/manual/authorization", {"environment": "live", "authorized": True})
        assert s.call("GET", f"plans/{plan['plan_id']}")["status"] == "invalid"

        s.formula("2")
        run1_results = {item["node_id"]: item for item in s.call("GET", f"runs/{run1['run_id']}/results")["items"]}
        (snap_id,) = run1_results["sort_manual"]["snapshot_ids"]
        assert s.call("GET", f"snapshots/{snap_id}")["definition"]["text"] == "值:1;"

        app = cast(Any, s.http.app)
        real_snapshot = app.state.formulas.snapshot

        def fail_on_bad(tx: WriteTx, run_id: str, use: FormulaUse) -> Any:
            if use.formula_id == "flaky_formula":
                raise Rejected(Problem("not_found", "模拟同秒入口快照失败"))
            return real_snapshot(tx, run_id, use)

        monkeypatch.setattr(app.state.formulas, "snapshot", fail_on_bad)
        s.advance(due)

        runs = s.call("GET", path + "/runs")["items"]
        auto_runs = [item for item in runs if item["entry_id"] != "manual"]
        assert len(auto_runs) == 1 and auto_runs[0]["entry_id"] == "auto_good"
        s.wait_run(auto_runs[0]["run_id"], advance_clock=False)
        good_results = {
            item["node_id"]: item for item in s.call("GET", f"runs/{auto_runs[0]['run_id']}/results")["items"]
        }
        (good_snap_id,) = good_results["sort_good"]["snapshot_ids"]
        assert s.call("GET", f"snapshots/{good_snap_id}")["definition"]["text"] == "值:2;"
        assert s.call("GET", f"snapshots/{snap_id}")["definition"]["text"] == "值:1;"


def test_workflow_summary_reports_partial_and_full_entry_authorization_counts(workflow_setup: WorkflowBundle) -> None:
    svc, _, _, _, _, _, _, _ = workflow_setup
    w = svc.create("入口汇总计数图")
    wid = w.workflow_id
    assert (w.entry_count, w.live_authorized_entries, w.simulated_authorized_entries) == (0, 0, 0)

    e1 = Node("e1", 0, 0, True, TriggerNode("trigger", "买入口", ManualSchedule("manual")))
    e2 = Node("e2", 0, 10, True, TriggerNode("trigger", "卖入口", ManualSchedule("manual")))
    src = Node("src", 10, 0, True, SourceNode("source", "niulai", "a"))
    svc.save(
        wid,
        w.revision_id,
        Graph(
            (e1, e2, src),
            (
                Edge("s1", "e1", "start", "src", "start", "start"),
                Edge("s2", "e2", "start", "src", "start", "start"),
            ),
        ),
    )

    partial_before = svc.get_workflow(wid)
    assert (
        partial_before.entry_count,
        partial_before.live_authorized_entries,
        partial_before.simulated_authorized_entries,
    ) == (
        2,
        0,
        0,
    )
    assert partial_before.live_authorized is False
    assert partial_before.simulated_authorized is False

    svc.authorize_entry(wid, "e1", "live", True)
    svc.authorize(wid, "simulated", True)
    (listed,) = svc.list_workflows().items
    assert listed.workflow_id == wid
    assert (listed.entry_count, listed.live_authorized_entries, listed.simulated_authorized_entries) == (2, 1, 2)
    assert listed.live_authorized is False
    assert listed.simulated_authorized is True

    copied = svc.copy(wid, "复制计数图")
    assert (copied.entry_count, copied.live_authorized_entries, copied.simulated_authorized_entries) == (2, 0, 0)


def test_condition_history_store_crud_interrupt_and_schema_registration() -> None:
    assert "wf_condition_history" in WORKFLOWS_SCHEMA.tables
    uow = MemoryUnitOfWork()
    store = WorkflowStore()
    day = date(2026, 6, 1)
    t1 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BEIJING)
    t2 = datetime(2026, 6, 1, 10, 1, 0, tzinfo=BEIJING)
    sec_a = Security("SZ", "000001", "平安银行")
    sec_b = Security("SH", "600519", "贵州茅台")

    try:
        with uow.write() as tx:
            store.insert_workflow(tx, Workflow("wf-1", "条件历史图", "rev-1", True, False, False, False))
            rec_a = ConditionHistoryRecord(
                "wf-1",
                "r1",
                "p1",
                "fp-1",
                "",
                sec_a,
                day,
                streak_count=2,
                streak_started_at=t1,
                last_observed_at=t2,
                last_status="matched",
                passed_in_streak=True,
                seen_not_matched=True,
            )
            rec_b = ConditionHistoryRecord(
                "wf-1",
                "r1",
                "p1",
                "fp-1",
                "u1",
                sec_b,
                day,
                streak_count=1,
                streak_started_at=t2,
                last_observed_at=t2,
                last_status="matched",
                passed_in_streak=False,
                seen_not_matched=False,
            )
            store.upsert_condition_history(tx, (rec_a, rec_b))

        with uow.read() as tx:
            loaded = store.list_condition_history(tx, "wf-1", "r1", "p1", "fp-1", day)
            assert loaded == {("", sec_a): rec_a, ("u1", sec_b): rec_b}
            assert store.list_condition_history(tx, "wf-1", "r1", "p1", "fp-other", day) == {}
            assert store.list_condition_history(tx, "wf-1", "r1", "p1", "fp-1", date(2026, 6, 2)) == {}

        with uow.write() as tx:
            store.interrupt_condition_streaks(tx, workflow_id="wf-1")

        with uow.read() as tx:
            interrupted = store.list_condition_history(tx, "wf-1", "r1", "p1", "fp-1", day)
            assert interrupted[("", sec_a)].streak_count == 0
            assert interrupted[("", sec_a)].streak_started_at is None
            assert interrupted[("", sec_a)].passed_in_streak is True
            assert interrupted[("", sec_a)].seen_not_matched is True
            assert interrupted[("", sec_a)].last_status == "interrupted"
            assert interrupted[("u1", sec_b)].streak_count == 0
            assert interrupted[("u1", sec_b)].passed_in_streak is False
    finally:
        uow.close()
