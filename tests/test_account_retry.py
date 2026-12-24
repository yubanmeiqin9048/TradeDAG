from pathlib import Path

import pytest

from contracts.common import Problem, Rejected
from contracts.execution import Batch
from contracts.ledger import AccountResources
from contracts.runtime import ReadTx
from execution_rules.planning import EXPIRED_REASON
from tests.test_execution import Books, Scene


class IntermittentResources:
    unavailable = False

    def __init__(self, scene: Scene) -> None:
        self.scene = scene
        scene.execution.submission_resources = self.read

    def read(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources:
        if self.unavailable:
            raise Rejected(Problem("read_failed", "账户证据暂不可用"))
        return self.scene.submission_resources(tx, exclude_order_id=exclude_order_id)


def test_confirmed_plan_waits_for_account_and_submits_once(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    resources = IntermittentResources(scene)
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    resources.unavailable = True
    with pytest.raises(Rejected) as error:
        scene.execution.confirm_plan(plan.plan_id)
    assert error.value.problem.code == "read_failed"
    waiting = scene.execution.get_plan(plan.plan_id)
    assert (waiting.status, waiting.reason) == ("authorized", "等待有效账户证据")
    assert (waiting.shares, waiting.limit_price, waiting.deadline) == (plan.shares, plan.limit_price, plan.deadline)
    resources.unavailable = False
    scene.execution.retry_authorized_plans()
    scene.execution.retry_authorized_plans()
    assert len(scene.terminal.sent) == 1
    submitted = scene.execution.get_plan(plan.plan_id)
    assert (submitted.status, submitted.reason) == ("submitted", None)


@pytest.mark.parametrize("stop", ["authorization", "pause"])
def test_waiting_plan_rechecks_permission(tmp_path: Path, stop: str) -> None:
    scene = Scene(tmp_path / "db")
    resources = IntermittentResources(scene)
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    resources.unavailable = True
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(plan.plan_id)
    if stop == "authorization":
        scene.gate.authorized = False
    else:
        with scene.db.write() as tx:
            scene.execution.invalidate_unsent(tx, "w", "工作流已暂停")
    resources.unavailable = False
    scene.execution.retry_authorized_plans()
    expired = scene.execution.get_plan(plan.plan_id)
    assert expired.status == "invalid"
    assert (
        expired.reason
        == {
            "authorization": "本轮未获授权",
            "pause": "工作流已暂停",
        }[stop]
    )
    assert scene.terminal.sent == []


def test_confirming_waiting_plan_at_deadline_keeps_expiry_reason(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    resources = IntermittentResources(scene)
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    resources.unavailable = True
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(plan.plan_id)
    scene.clock.at = plan.deadline

    with pytest.raises(Rejected) as error:
        scene.execution.confirm_plan(plan.plan_id)
    assert error.value.problem.code == "expired"
    expired = scene.execution.get_plan(plan.plan_id)
    assert (expired.status, expired.reason) == ("invalid", EXPIRED_REASON)
    assert not scene.terminal.sent


def test_resource_revision_race_keeps_fixed_plan_retryable(tmp_path: Path) -> None:
    class RacingBooks(Books):
        busy = True

        def reserve(self, tx, order_id, plan, account, *, valuation_prices=None):
            if self.busy:
                raise Rejected(Problem("busy", "账户证据之后有资源变化"))
            return super().reserve(tx, order_id, plan, account, valuation_prices=valuation_prices)

    scene = Scene(tmp_path / "db")
    books = RacingBooks()
    scene.execution.ledger = books
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 0),)))
    with pytest.raises(Rejected):
        scene.execution.confirm_plan(plan.plan_id)
    assert scene.execution.get_plan(plan.plan_id).status == "authorized"
    books.busy = False
    scene.execution.retry_authorized_plans()
    assert len(scene.terminal.sent) == 1
