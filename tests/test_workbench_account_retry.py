"""
通过执行服务验证固定计划等待账户证据；替身仅位于外部终端边界。
"""

from datetime import datetime
from pathlib import Path

import pytest

from contracts.common import Problem, Rejected
from contracts.execution import Batch
from contracts.ledger import AccountSnapshot
from tests.test_workbench_execution import Books, Scene, Terminal


class IntermittentTerminal(Terminal):
    unavailable = False

    def account(self, deadline: datetime) -> AccountSnapshot:
        if self.unavailable:
            raise TimeoutError
        return super().account(deadline)


def test_confirmed_plan_waits_for_account_and_submits_once(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    terminal = IntermittentTerminal(scene.clock)
    scene.execution.terminal = terminal
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    terminal.unavailable = True
    with pytest.raises(Rejected) as error:
        scene.execution.confirm_plan(plan.plan_id)
    assert error.value.problem.code == "read_failed"
    waiting = scene.execution.get_plan(plan.plan_id)
    assert waiting.status == "authorized"
    assert (waiting.shares, waiting.limit_price, waiting.deadline) == (plan.shares, plan.limit_price, plan.deadline)
    terminal.unavailable = False
    scene.execution.track_open()
    scene.execution.track_open()
    assert len(terminal.sent) == 1
    assert scene.execution.get_plan(plan.plan_id).status == "submitted"


@pytest.mark.parametrize("stop", ["deadline", "authorization", "pause"])
def test_waiting_plan_rechecks_deadline_and_permission(tmp_path: Path, stop: str) -> None:
    scene = Scene(tmp_path / "db")
    terminal = IntermittentTerminal(scene.clock)
    scene.execution.terminal = terminal
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    terminal.unavailable = True
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(plan.plan_id)
    if stop == "deadline":
        scene.clock.at = plan.deadline
    elif stop == "authorization":
        scene.gate.authorized = False
    else:
        with scene.db.write() as tx:
            scene.execution.invalidate_unsent(tx, "w", "工作流已暂停")
    terminal.unavailable = False
    scene.execution.track_open()
    assert scene.execution.get_plan(plan.plan_id).status == "invalid"
    assert terminal.sent == []


def test_resource_revision_race_keeps_fixed_plan_retryable(tmp_path: Path) -> None:
    class RacingBooks(Books):
        busy = True

        def reserve(self, tx, order_id, plan, account):
            if self.busy:
                raise Rejected(Problem("busy", "账户证据之后有资源变化"))
            return super().reserve(tx, order_id, plan, account)

    scene = Scene(tmp_path / "db")
    books = RacingBooks()
    scene.execution.ledger = books
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(plan.plan_id)
    assert scene.execution.get_plan(plan.plan_id).status == "authorized"
    books.busy = False
    scene.execution.track_open()
    assert len(scene.terminal.sent) == 1
