"""
大型筛选审计读取复用冻结合同；可靠记录变化及提交不确定性仍以数据库为准。
"""

from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import event

from contracts.core import OperationRequest
from contracts.storage import CommitOutcome
from storage.sqlite import repositories
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import buying_scenario
from tests.fakes.sqlite import CommitFaults
from tests.modules.test_factors import factor, screen, setup


@pytest.mark.parametrize(
    "outcome,persist",
    [
        (CommitOutcome.COMMITTED, True),
        (CommitOutcome.FAILED, False),
        (CommitOutcome.UNKNOWN, False),
        (CommitOutcome.UNKNOWN, True),
    ],
)
def test_task_read_cache_tracks_committed_payload_after_uncertain_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: CommitOutcome, persist: bool
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = buying_scenario(tmp_path)
        try:
            core = scenario.application()
            task = core.submit(OperationRequest("cached", "pool-1"))
            loads = []
            load = repositories.load_task

            def read(payload: str):
                loads.append(payload)
                return load(payload)

            monkeypatch.setattr(repositories, "load_task", read)
            assert storage.get_task("cached") == task
            assert storage.get_operation(task.context.operation_id) == task
            assert storage.tasks() == (task,)
            assert len(loads) == 0
            statements = []

            def observe(connection, cursor, statement, parameters, context, executemany):
                statements.append(statement)

            event.listen(storage._engine, "before_cursor_execute", observe)
            assert storage.tasks() == (task,)
            assert not any("FROM tasks" in statement for statement in statements)
            changed = replace(task, message="更新后的可靠任务")
            if outcome != CommitOutcome.COMMITTED:
                faults.fail_next_commit(outcome, persist=persist)
            with storage.transaction() as transaction:
                transaction.put_task(changed)
                assert transaction.commit() == outcome
            expected = changed if persist else task
            statements.clear()
            assert storage.get_operation(task.context.operation_id) == expected
            assert storage.tasks() == (expected,)
            if outcome == CommitOutcome.COMMITTED:
                assert not any("FROM tasks ORDER BY" in statement for statement in statements)
            assert len(loads) == (1 if outcome == CommitOutcome.UNKNOWN and persist else 0)
            assert storage.get_operation("missing") is None
        finally:
            storage.close()


def test_repeated_calendar_reads_reuse_evidence_and_observe_other_committed_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contracts.common import Exchange
    from contracts.market import CalendarDay, CalendarRequest, CalendarResult, ResultStatus

    scenario, storage = buying_scenario(tmp_path)
    day = scenario.clock.now().date()
    result = CalendarResult(CalendarRequest(Exchange.SH, day, day), (CalendarDay(day, True),), ResultStatus.AVAILABLE)
    try:
        storage.put_calendar_cache(result)
        first = storage.read_market_cache()
        statements = []

        def observe(connection, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(storage._engine, "before_cursor_execute", observe)

        def unexpected(payload: str):
            raise AssertionError("未变化的日历不应再次反序列化")

        with monkeypatch.context() as patch:
            patch.setattr(repositories, "load_calendar", unexpected)
            assert storage.read_market_cache() == first
        assert not any("FROM market_cache" in statement for statement in statements)
        other = SQLiteStorage.open(tmp_path / "data")
        try:
            changed = replace(result, days=(CalendarDay(day, False),))
            other.put_calendar_cache(changed)
            assert storage.read_market_cache().calendars == (changed,)
            assert storage.read_market_cache().calendar_days == changed.days
        finally:
            other.close()
    finally:
        storage.close()


def test_reopened_screening_shares_equal_calendar_evidence_without_losing_audit(tmp_path: Path) -> None:
    core, storage, _, _ = setup(
        tmp_path,
        (factor("volume_ratio", period=2, threshold=2), factor("average_amount", period=2, lower=25, upper=25)),
    )
    task = screen(core)
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    try:
        restored = reopened.get_operation(task.context.operation_id)
        assert restored == task and restored.screening is not None
        first, second = restored.screening.candidates[0].factors
        assert first.calendar is second.calendar and first.calendar is not None
        assert first.history and second.history
    finally:
        reopened.close()
