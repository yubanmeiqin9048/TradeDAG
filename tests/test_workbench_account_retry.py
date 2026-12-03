"""
通过执行服务验证固定计划等待账户证据；替身仅位于外部终端边界。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier, Event

import pytest

from contracts.common import Problem, Rejected
from contracts.execution import Batch
from contracts.ledger import AccountSnapshot
from execution_rules.planning import EXPIRED_REASON
from tests.test_workbench_execution import Books, Scene, Terminal


class IntermittentTerminal(Terminal):
    unavailable = False

    def account(self, deadline: datetime) -> AccountSnapshot:
        if self.unavailable:
            raise TimeoutError
        return super().account(deadline)


class DeadlineFailureTerminal(Terminal):
    """账户读取推进到计划截止时间后失败，用于验证失败原因不覆盖过期语义。"""

    def account(self, deadline: datetime) -> AccountSnapshot:
        self.clock.at = deadline
        raise TimeoutError


def test_confirmed_plan_waits_for_account_and_submits_once(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    terminal = IntermittentTerminal(scene.clock, scene.db)
    scene.execution.terminal = terminal
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    terminal.unavailable = True
    with pytest.raises(Rejected) as error:
        scene.execution.confirm_plan(plan.plan_id)
    assert error.value.problem.code == "read_failed"
    waiting = scene.execution.get_plan(plan.plan_id)
    assert (waiting.status, waiting.reason) == ("authorized", "等待有效账户证据")
    assert (waiting.shares, waiting.limit_price, waiting.deadline) == (plan.shares, plan.limit_price, plan.deadline)
    terminal.unavailable = False
    scene.execution.track_open()
    scene.execution.track_open()
    assert len(terminal.sent) == 1
    submitted = scene.execution.get_plan(plan.plan_id)
    assert (submitted.status, submitted.reason) == ("submitted", None)


@pytest.mark.parametrize("stop", ["deadline", "authorization", "pause"])
def test_waiting_plan_rechecks_deadline_and_permission(tmp_path: Path, stop: str) -> None:
    scene = Scene(tmp_path / "db")
    terminal = IntermittentTerminal(scene.clock, scene.db)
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
    expired = scene.execution.get_plan(plan.plan_id)
    assert expired.status == "invalid"
    assert (
        expired.reason
        == {
            "deadline": EXPIRED_REASON,
            "authorization": "本轮未获授权",
            "pause": "工作流已暂停",
        }[stop]
    )
    assert terminal.sent == []


@pytest.mark.parametrize("during_read", [False, True])
def test_confirming_waiting_plan_at_deadline_keeps_expiry_reason(tmp_path: Path, during_read: bool) -> None:
    scene = Scene(tmp_path / "db")
    terminal = IntermittentTerminal(scene.clock, scene.db)
    scene.execution.terminal = terminal
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    terminal.unavailable = True
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(plan.plan_id)
    if during_read:
        scene.execution.terminal = DeadlineFailureTerminal(scene.clock, scene.db)
    else:
        scene.clock.at = plan.deadline

    with pytest.raises(Rejected) as error:
        scene.execution.confirm_plan(plan.plan_id)
    assert error.value.problem.code == "expired"
    expired = scene.execution.get_plan(plan.plan_id)
    assert (expired.status, expired.reason) == ("invalid", EXPIRED_REASON)
    assert not terminal.sent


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


@pytest.mark.parametrize("expires", [False, True])
def test_account_ages_behind_writer_then_concurrent_retry_uses_original_deadline(
    tmp_path: Path, monkeypatch, expires: bool
) -> None:
    scene = Scene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    account = scene.terminal.account

    captured = Event()
    retries = Barrier(2, timeout=5)

    def read_account(deadline: datetime) -> AccountSnapshot:
        assert deadline == plan.deadline
        evidence = account(deadline)
        if captured.is_set():
            retries.wait()
        else:
            captured.set()
        return evidence

    monkeypatch.setattr(scene.terminal, "account", read_account)
    with ThreadPoolExecutor(max_workers=2) as workers:
        with scene.db.write():
            confirming = workers.submit(scene.execution.confirm_plan, plan.plan_id)
            assert captured.wait(5)
            scene.clock.at = plan.deadline if expires else scene.clock.at + timedelta(seconds=6)
        with pytest.raises(Rejected) as refused:
            confirming.result(timeout=5)
        assert not scene.terminal.sent
        waiting = scene.execution.get_plan(plan.plan_id)
        if expires:
            assert refused.value.problem.code == "expired"
            assert waiting == replace(plan, status="invalid", reason=EXPIRED_REASON)
            scene.execution.track_open()
            assert not scene.terminal.sent
        else:
            assert refused.value.problem.code == "read_failed"
            assert waiting == replace(plan, status="authorized", reason="等待有效账户证据")
            orders = list(workers.map(scene.execution.confirm_plan, (plan.plan_id, plan.plan_id)))
            assert scene.terminal.sent == [orders[0].order_id] == [orders[1].order_id]
