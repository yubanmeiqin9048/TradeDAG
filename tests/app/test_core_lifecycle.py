"""
通过共享核心入口验证停止封口、可靠排队中断与排队预算。
"""

from dataclasses import replace
from threading import Event, Thread

import pytest

from contracts.common import current_deadline
from contracts.core import OperationRequest, TaskStatus
from contracts.errors import ContractViolation
from core.send_gate import SynchronizedSendGate
from tests.fakes.scenario import FixedCandidates, FixedMarket, Scenario, SimulatedTerminal


def test_stopped_core_interrupts_queue_and_rejects_new_requests() -> None:
    scenario = Scenario()
    core = scenario.application()
    core.submit(OperationRequest("queued", "pool-1"))
    core.stop_accepting()
    core.interrupt_pending()
    progress = core.get_progress("queued")
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert core.run_next() is None
    with pytest.raises(ContractViolation, match="停止"):
        core.submit(OperationRequest("new", "pool-1"))
    assert not scenario.terminal.sent


def test_queue_wait_consumes_original_operation_budget() -> None:
    scenario = Scenario()
    core = scenario.application()
    core.submit(OperationRequest("expired", "pool-1"))
    scenario.clock.seconds += 6
    progress = core.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert not scenario.terminal.sent


def test_configuration_and_authorization_change_blocks_old_plan() -> None:
    scenario = Scenario()
    core = scenario.application()
    core.submit(OperationRequest("old", "pool-1"))
    with scenario.storage.transaction() as transaction:
        transaction.put_configuration(replace(scenario.snapshot, authorization_generation=2, trading_enabled=False))
        transaction.commit()
    progress = core.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert not scenario.terminal.sent


def test_public_request_keeps_one_deadline_through_queue_market_and_final_adapter() -> None:
    scenario = Scenario()
    deadlines = []

    class Source(FixedCandidates):
        def acquire(self, snapshot, trading_date):
            deadlines.append(current_deadline(scenario.clock).expires_at)
            scenario.clock.seconds += 0.5
            return super().acquire(snapshot, trading_date)

    class Market(FixedMarket):
        def quote(self, request, deadline, *, refresh=False):
            deadlines.append(deadline.expires_at)
            scenario.clock.seconds += 0.1
            return super().quote(request, deadline, refresh=refresh)

        def opening(self, request, deadline, *, refresh=False):
            deadlines.append(deadline.expires_at)
            if not hasattr(self, "fixed_opening"):
                self.fixed_opening = super().opening(request, deadline, refresh=refresh)
            return self.fixed_opening

    class Terminal(SimulatedTerminal):
        def account(self, trading_date, *, call=None):
            if call is not None:
                deadlines.append(call.deadline)
            scenario.clock.seconds += 0.1
            return super().account(trading_date, call=call)

        def query(self, order_date, *, call=None):
            assert call is not None
            deadlines.append(call.deadline)
            return super().query(order_date, call=call)

        def submit(self, request, *, call=None):
            assert call is not None
            deadlines.append(call.deadline)
            return super().submit(request, call=call)

    scenario.candidates = Source(scenario.candidates.batch)
    scenario.market = Market(scenario.clock)
    scenario.terminal = Terminal(scenario.clock)
    core = scenario.application()
    core.submit(OperationRequest("budget", "pool-1"))
    scenario.clock.seconds += 1
    core.run_next()
    assert len(scenario.terminal.sent) == 1
    assert len(deadlines) >= 6
    assert set(deadlines) == {105}


@pytest.mark.parametrize("stop_first", [True, False])
def test_stop_and_send_release_compete_at_one_barrier(stop_first: bool) -> None:
    scenario = Scenario()
    entered, proceed = Event(), Event()
    gate = scenario.send_gate

    class BarrierGate(SynchronizedSendGate):
        def stop(self):
            gate.stop()

        def is_set(self):
            return gate.is_set()

        def release(self):
            if stop_first:
                entered.set()
                assert proceed.wait(2)
                return gate.release()
            released = gate.release()
            entered.set()
            assert proceed.wait(2)
            return released

    scenario.send_gate = BarrierGate()
    core = scenario.application()
    core.submit(OperationRequest("race", "pool-1"))
    worker = Thread(target=core.run_next)
    worker.start()
    try:
        assert entered.wait(2)
        core.stop_accepting()
    finally:
        proceed.set()
        worker.join(2)
    assert not worker.is_alive()
    assert len(scenario.terminal.sent) == (0 if stop_first else 1)
    assert core.get_ledger().reservations
    assert core.run_next() is None


def test_authorization_change_after_release_prevents_old_action_from_reaching_terminal() -> None:
    scenario = Scenario()
    entered, proceed = Event(), Event()

    class Gate(SynchronizedSendGate):
        def release(self):
            released = super().release()
            entered.set()
            assert proceed.wait(2)
            return released

    scenario.send_gate = Gate()
    core = scenario.application()
    core.submit(OperationRequest("changed-after-release", "pool-1"))
    worker = Thread(target=core.run_next)
    worker.start()
    try:
        assert entered.wait(2)
        with scenario.storage.transaction() as transaction:
            transaction.put_configuration(replace(scenario.snapshot, authorization_generation=2, trading_enabled=False))
            transaction.commit()
    finally:
        proceed.set()
        worker.join(2)
    assert not worker.is_alive() and not scenario.terminal.sent
    progress = core.get_progress("changed-after-release")
    assert progress is not None and progress.status == TaskStatus.REVIEW_REQUIRED
    assert core.get_ledger().reservations
