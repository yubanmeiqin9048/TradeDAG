"""
触发入口的公开保存、运行和结果归属行为。
"""

from datetime import timedelta
from decimal import Decimal

import pytest

from contracts.common import Rejected, Security
from contracts.data import SourceResult
from contracts.ledger import Unit, UnitConfig
from contracts.workflows import (
    BuyNode,
    Edge,
    Graph,
    Node,
    Pricing,
    SetNode,
    SourceNode,
    TakeNode,
    TradeRule,
    TriggerNode,
)


def test_validation_derives_entry_scope_and_marks_unconnected_nodes(workflow_setup):
    service, *_ = workflow_setup
    workflow = service.create("多入口", "create")
    graph = Graph(
        nodes=(
            Node("trigger", 0, 0, True, TriggerNode("trigger", "buy-entry", "买入入口")),
            Node("source", 200, 0, True, SourceNode("source", "first")),
            Node("take", 400, 0, True, TakeNode("take", 5)),
            Node("spare", 200, 120, True, SourceNode("source", "a")),
        ),
        edges=(
            Edge("launch", "trigger", "source", "launch"),
            Edge("data", "source", "take", "data"),
        ),
    )

    summary = service.validate(workflow.workflow_id, graph)

    assert [(scope.trigger_id, scope.node_ids) for scope in summary.triggers] == [
        ("buy-entry", ("trigger", "source", "take"))
    ]
    assert summary.unscoped_node_ids == ("spare",)


def test_save_rejects_merge_input_owned_only_by_another_entry(workflow_setup):
    service, *_ = workflow_setup
    workflow = service.create("入口隔离", "create")
    graph = Graph(
        nodes=(
            Node("trigger-a", 0, 0, True, TriggerNode("trigger", "entry-a", "买入")),
            Node("trigger-b", 0, 80, True, TriggerNode("trigger", "entry-b", "卖出")),
            Node("source-a", 200, 0, True, SourceNode("source", "first")),
            Node("source-b", 200, 80, True, SourceNode("source", "a")),
            Node("merge", 400, 40, True, SetNode("set", "union", None)),
        ),
        edges=(
            Edge("launch-a", "trigger-a", "source-a", "launch"),
            Edge("launch-b", "trigger-b", "source-b", "launch"),
            Edge("data-a", "source-a", "merge", "data"),
            Edge("data-b", "source-b", "merge", "data"),
        ),
    )

    with pytest.raises(Rejected) as caught:
        service.save(workflow.workflow_id, workflow.revision_id, graph, "save-incomplete")

    assert (
        caught.value.problem.trigger_id,
        caught.value.problem.node_id,
        caught.value.problem.edge_id,
    ) == ("entry-a", "merge", "data-b")
    assert service.get_workflow(workflow.workflow_id).revision_id == workflow.revision_id


def test_new_entry_is_paused_then_manual_run_fixes_its_scope(workflow_setup):
    service, *_ = workflow_setup
    workflow = service.create("手动入口", "create")
    graph = Graph(
        (
            Node("trigger", 0, 0, True, TriggerNode("trigger", "entry", "手动买入")),
            Node("source", 200, 0, True, SourceNode("source", "first")),
        ),
        (Edge("launch", "trigger", "source", "launch"),),
    )
    revision = service.save(workflow.workflow_id, workflow.revision_id, graph, "save")
    saved = service.get_workflow(workflow.workflow_id)
    assert [(trigger.trigger_id, trigger.paused) for trigger in saved.triggers] == [("entry", True)]
    service.control(workflow.workflow_id, "resume", "resume-workflow")

    with pytest.raises(Rejected) as paused:
        service.trigger(workflow.workflow_id, revision.revision_id, "entry", "run-paused")
    assert paused.value.problem.code == "paused"

    service.resume_trigger(workflow.workflow_id, "entry", "resume-entry")
    run = service.trigger(workflow.workflow_id, revision.revision_id, "entry", "run")
    assert (run.trigger_id, run.scope_node_ids) == ("entry", ("trigger", "source"))
    assert run.started_at == service.clock.now()
    finished = _finished(service, run.run_id)
    assert finished.status == "succeeded"


def _finished(service, run_id: str):
    import time

    stop = time.monotonic() + 4
    while time.monotonic() < stop:
        run = service.get_run(run_id)
        if run.status != "running":
            return run
        time.sleep(0.01)
    pytest.fail("轮次未结束")


def test_copy_remaps_entry_identity_and_starts_every_entry_paused(workflow_setup):
    service, *_ = workflow_setup
    workflow = service.create("原件", "create")
    graph = Graph(
        (
            Node("trigger", 0, 0, True, TriggerNode("trigger", "shared", "买入")),
            Node("source", 200, 0, True, SourceNode("source", "first")),
        ),
        (Edge("launch", "trigger", "source", "launch"),),
    )
    service.save(workflow.workflow_id, workflow.revision_id, graph, "save")
    copied = service.copy(workflow.workflow_id, "副本", "copy")
    copied_revision = service.get_revision(copied.workflow_id, copied.revision_id)
    copied_trigger = next(node.config for node in copied_revision.graph.nodes if isinstance(node.config, TriggerNode))

    assert copied_trigger.trigger_id != "shared"
    assert [(item.trigger_id, item.paused, item.authorized) for item in copied.triggers] == [
        (copied_trigger.trigger_id, True, False)
    ]
    launch = next(edge for edge in copied_revision.graph.edges if edge.kind == "launch")
    assert launch.source_node_id == "trigger"


def test_same_entry_is_busy_while_another_entry_runs_and_command_retry_wins(workflow_setup):
    service, _, sources, *_, clock = workflow_setup
    sources.candidates.side_effect = lambda strategy, day, deadline: SourceResult(
        strategy,
        day,
        "pending",
        (),
        clock.now(),
        deadline,
        next_check_at=clock.now() + timedelta(seconds=1),
    )
    workflow = service.create("并行入口", "create")
    graph = Graph(
        (
            Node("trigger-a", 0, 0, True, TriggerNode("trigger", "entry-a", "买入")),
            Node("trigger-b", 0, 80, True, TriggerNode("trigger", "entry-b", "卖出")),
            Node("source", 200, 40, True, SourceNode("source", "first")),
        ),
        (
            Edge("launch-a", "trigger-a", "source", "launch"),
            Edge("launch-b", "trigger-b", "source", "launch"),
        ),
    )
    revision = service.save(workflow.workflow_id, workflow.revision_id, graph, "save")
    service.control(workflow.workflow_id, "resume", "resume-workflow")
    service.resume_trigger(workflow.workflow_id, "entry-a", "resume-a")
    service.resume_trigger(workflow.workflow_id, "entry-b", "resume-b")

    first = service.trigger(workflow.workflow_id, revision.revision_id, "entry-a", "run-a")
    assert service.trigger(workflow.workflow_id, revision.revision_id, "entry-a", "run-a").run_id == first.run_id
    with pytest.raises(Rejected) as busy:
        service.trigger(workflow.workflow_id, revision.revision_id, "entry-a", "run-a-new")
    assert (busy.value.problem.trigger_id, busy.value.problem.current_run_id) == ("entry-a", first.run_id)

    second = service.trigger(workflow.workflow_id, revision.revision_id, "entry-b", "run-b")
    assert second.run_id != first.run_id
    assert service.get_run(second.run_id).status == "running"

    next_revision = service.save(workflow.workflow_id, revision.revision_id, graph, "save-while-busy")
    with pytest.raises(Rejected) as still_busy:
        service.trigger(workflow.workflow_id, next_revision.revision_id, "entry-a", "run-after-save")
    assert still_busy.value.problem.current_run_id == first.run_id

    service.pause_trigger(workflow.workflow_id, "entry-a", "pause-a")
    assert service.get_run(first.run_id).status == "interrupted"
    assert service.get_run(second.run_id).status == "running"


def test_same_command_key_cannot_change_entry(workflow_setup):
    service, *_ = workflow_setup
    workflow = service.create("命令身份", "create")
    graph = Graph(
        (
            Node("trigger-a", 0, 0, True, TriggerNode("trigger", "entry-a", "甲")),
            Node("trigger-b", 0, 80, True, TriggerNode("trigger", "entry-b", "乙")),
            Node("source", 200, 40, True, SourceNode("source", "first")),
        ),
        (
            Edge("launch-a", "trigger-a", "source", "launch"),
            Edge("launch-b", "trigger-b", "source", "launch"),
        ),
    )
    revision = service.save(workflow.workflow_id, workflow.revision_id, graph, "save")
    service.control(workflow.workflow_id, "resume", "resume-workflow")
    service.resume_trigger(workflow.workflow_id, "entry-a", "resume-a")
    service.resume_trigger(workflow.workflow_id, "entry-b", "resume-b")
    first = service.trigger(workflow.workflow_id, revision.revision_id, "entry-a", "same-key")

    with pytest.raises(Rejected) as changed:
        service.trigger(workflow.workflow_id, revision.revision_id, "entry-b", "same-key")

    assert (changed.value.problem.code, changed.value.problem.trigger_id, changed.value.problem.current_run_id) == (
        "busy",
        "entry-b",
        first.run_id,
    )


def test_saving_removed_entry_interrupts_only_its_active_run(workflow_setup):
    service, _, sources, *_, clock = workflow_setup
    sources.candidates.side_effect = lambda strategy, day, deadline: SourceResult(
        strategy,
        day,
        "pending",
        (),
        clock.now(),
        deadline,
        next_check_at=clock.now() + timedelta(seconds=1),
    )
    workflow = service.create("删除入口", "create")
    graph = Graph(
        (
            Node("trigger-a", 0, 0, True, TriggerNode("trigger", "entry-a", "保留")),
            Node("trigger-b", 0, 80, True, TriggerNode("trigger", "entry-b", "删除")),
            Node("source", 200, 40, True, SourceNode("source", "first")),
        ),
        (
            Edge("launch-a", "trigger-a", "source", "launch"),
            Edge("launch-b", "trigger-b", "source", "launch"),
        ),
    )
    revision = service.save(workflow.workflow_id, workflow.revision_id, graph, "save")
    service.control(workflow.workflow_id, "resume", "resume-workflow")
    service.resume_trigger(workflow.workflow_id, "entry-a", "resume-a")
    service.resume_trigger(workflow.workflow_id, "entry-b", "resume-b")
    kept = service.trigger(workflow.workflow_id, revision.revision_id, "entry-a", "run-a")
    removed = service.trigger(workflow.workflow_id, revision.revision_id, "entry-b", "run-b")

    without_b = Graph(
        tuple(node for node in graph.nodes if node.node_id != "trigger-b"),
        tuple(edge for edge in graph.edges if edge.edge_id != "launch-b"),
    )
    service.save(workflow.workflow_id, revision.revision_id, without_b, "save-without-b")

    assert service.get_run(removed.run_id).status == "interrupted"
    assert service.get_run(kept.run_id).status == "running"
    assert [control.trigger_id for control in service.get_workflow(workflow.workflow_id).triggers] == ["entry-a"]


def test_unauthorized_trade_result_keeps_reason_and_never_plans(workflow_setup):
    service, _, sources, _, _, ledger, execution, clock = workflow_setup
    security = Security("SH", "600000")
    sources.candidates.side_effect = lambda strategy, day, deadline: SourceResult(
        strategy, day, "ready", (security,), clock.now(), deadline, snapshot_id="snapshot"
    )
    ledger.units.return_value = (
        Unit(
            "unit",
            UnitConfig("单元", 1, "equal_batch"),
            False,
            Decimal(100000),
            Decimal(0),
            0,
            (),
        ),
    )
    workflow = service.create("未授权计算", "create")
    graph = Graph(
        (
            Node("trigger", 0, 0, True, TriggerNode("trigger", "entry", "入口")),
            Node("source", 200, 0, True, SourceNode("source", "first")),
            Node(
                "buy",
                400,
                0,
                True,
                BuyNode("buy", "unit", TradeRule(1, Pricing("fixed", price=Decimal(10)))),
            ),
        ),
        (
            Edge("launch", "trigger", "source", "launch"),
            Edge("data", "source", "buy", "data"),
        ),
    )
    revision = service.save(workflow.workflow_id, workflow.revision_id, graph, "save")
    service.control(workflow.workflow_id, "authorization", "authorize-all", True)
    service.control(workflow.workflow_id, "resume", "resume")
    service.resume_trigger(workflow.workflow_id, "entry", "resume-entry")
    run = service.trigger(workflow.workflow_id, revision.revision_id, "entry", "run")
    _finished(service, run.run_id)
    result = next(item for item in service.results(run.run_id).items if item.node_id == "buy")

    assert result.status == "succeeded"
    assert result.submission_problem is not None
    assert result.submission_problem.code == "unauthorized"
    execution.plan_batch.assert_not_called()
