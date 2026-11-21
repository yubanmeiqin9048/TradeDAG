"""
可控时钟经调度公共入口产生未来轮次，观察同一个核心的可靠任务。
"""

from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from tests.core.test_buying import buying_scenario


@pytest.mark.parametrize("fail", [False, True])
def test_slow_dispatch_waits_for_completion_without_overlaps_and_resumes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fail: bool
) -> None:
    from threading import Event

    from apscheduler.events import EVENT_JOB_MAX_INSTANCES, EVENT_JOB_SUBMITTED, JobSubmissionEvent

    from contracts.common import Deadline
    from contracts.core import TaskProgress
    from contracts.scheduler import ScheduledTrigger, ScheduleView
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    entered, release, resumed = Event(), Event(), Event()
    submissions: list[int] = []

    class SlowCore:
        calls = 0

        def schedule_view(self) -> ScheduleView:
            self.calls += 1
            if self.calls == 2:
                entered.set()
                assert release.wait(5)
                if fail:
                    raise RuntimeError("模拟分派读取失败")
            elif self.calls >= 3:
                resumed.set()
            return core.schedule_view()

        def submit_triggers(self, triggers: tuple[ScheduledTrigger, ...]) -> tuple[TaskProgress, ...]:
            return core.submit_triggers(triggers)

    def observe(event: JobSubmissionEvent) -> None:
        submissions.append(event.code)

    scheduler = SchedulerService(SlowCore(), scenario.clock)
    scheduler._scheduler.add_listener(observe, EVENT_JOB_MAX_INSTANCES | EVENT_JOB_SUBMITTED)
    try:
        scheduler.start()
        assert entered.wait(3)
        assert not resumed.wait(0.35)
        assert submissions == [EVENT_JOB_SUBMITTED]
        release.set()
        assert resumed.wait(3)
    finally:
        release.set()
        assert scheduler.close(Deadline(scenario.clock.monotonic() + 3))
        storage.close()
    assert EVENT_JOB_MAX_INSTANCES not in submissions
    assert "maximum number of running instances reached" not in caplog.text


def test_committed_combinations_poll_independently_and_reopen_on_future_ticks(tmp_path: Path) -> None:
    from contracts.management import AutomationSettings
    from management.views import configuration as project_configuration
    from scheduler.service import SchedulerService
    from storage.sqlite.repositories import SQLiteStorage
    from tests.fakes.scenario import Scenario
    from tests.management.test_api import ORIGIN, http_client
    from tests.modules.test_pools import application, configuration

    scenario = Scenario()
    with closing(
        SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    ) as storage:
        core = application(scenario, storage)
        core.save_automation_settings(AutomationSettings(5, False))
        client = http_client(core)
        payload = project_configuration(configuration())
        assert payload is not None
        payload["combinations"] = [
            {
                "combination_id": "a",
                "source": "auction_long",
                "polling_enabled": True,
                "polling_start": "10:00",
                "polling_end": "10:01",
                "polling_interval_seconds": 15,
            },
            {
                "combination_id": "b",
                "source": "morning_star",
                "polling_enabled": True,
                "polling_start": "10:00",
                "polling_end": "10:02",
                "polling_interval_seconds": 30,
            },
        ]
        scheduler = SchedulerService(core, scenario.clock)

        def save(version: int) -> None:
            result = client.put("/api/pools/pool-1", headers={**ORIGIN, "If-Match": str(version)}, json=payload)
            assert result.status_code == 200, result.text
            scheduler.rebuild()

        def dispatch(seconds: int) -> list[str | None]:
            scenario.clock.current += timedelta(seconds=seconds)
            scenario.clock.seconds += seconds
            count = len(core.get_management().tasks)
            scheduler.dispatch()
            return [item.snapshot.combination_id for item in core.get_management().tasks[count:]]

        save(1)
        assert dispatch(15) == ["a"]
        combinations = payload["combinations"]
        assert isinstance(combinations, list)
        combinations[1]["polling_interval_seconds"] = 40
        save(2)
        assert dispatch(15) == ["a"]
        combinations[1]["polling_interval_seconds"] = 30
        save(3)
        assert dispatch(0) == []
        combinations[0]["polling_enabled"] = False
        save(4)
        assert dispatch(15) == []
        combinations[0]["polling_enabled"] = True
        save(5)
        assert dispatch(0) == []
        assert dispatch(15) == ["b"]
        assert dispatch(30) == ["b"]
        assert dispatch(30) == []
        assert not scenario.terminal.sent


def test_http_configuration_triggers_same_core_and_keeps_independent_generation(tmp_path: Path) -> None:
    from contracts.management import AutomationChange
    from scheduler.service import SchedulerService
    from tests.management.test_api import ORIGIN, http_client

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    client = http_client(core)
    assert (
        client.put(
            "/api/automation/settings", headers=ORIGIN, json={"sell_interval_seconds": 8, "order_tracking": False}
        ).status_code
        == 200
    )
    preview = client.get("/api/automation/preview/buy", params={"pool_id": "pool-1"}).json()
    assert (
        client.post(
            "/api/automation",
            headers=ORIGIN,
            json={
                "request_id": "enable",
                "side": "buy",
                "enabled": True,
                "preview_token": preview["preview_token"],
                "confirmed_pool_ids": ["pool-1"],
                "pool_id": "pool-1",
            },
        ).status_code
        == 200
    )
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=30)
    scenario.clock.seconds += 30
    scheduler.dispatch()
    progress = core.run_next()
    assert progress is not None and progress.request.action.value == "pool_poll"
    assert len(scenario.terminal.sent) == 2
    generation = core.get_recovery().authorization.buy.generation
    assert core.automation_change(AutomationChange("off", "buy", False)).status == "passed"
    assert core.get_recovery().authorization.buy.generation == generation + 1
    assert core.get_recovery().authorization.sell.generation == 0
    storage.close()


def test_future_poll_ticks_skip_missed_rounds_and_keep_original_operation(tmp_path: Path) -> None:
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scheduler.dispatch()
    assert core.get_management().tasks == ()
    scenario.clock.current += timedelta(seconds=30)
    scenario.clock.seconds += 30
    scheduler.dispatch()
    assert [task.request.action.value for task in core.get_management().tasks] == ["pool_poll"]
    scheduler.dispatch()
    assert len(core.get_management().tasks) == 1
    scenario.clock.current += timedelta(seconds=47)
    scenario.clock.seconds += 47
    scheduler.dispatch()
    assert len(core.get_management().tasks) == 1
    storage.close()


def test_default_pool_poll_audits_every_conflicting_candidate_as_not_run(tmp_path: Path) -> None:
    from dataclasses import replace

    from contracts.core import TaskStatus
    from contracts.factors import FactorVerdict
    from contracts.management import AutomationSettings
    from contracts.pools import BatchStatus
    from factors.registry import FactorRegistry
    from pools.service import PoolService
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    core.save_automation_settings(AutomationSettings(5, False))
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()

    def dispatch() -> None:
        scenario.clock.current += timedelta(seconds=30)
        scenario.clock.seconds += 30
        scheduler.dispatch()

    dispatch()
    original = core.run_next()
    assert original is not None and original.status == TaskStatus.COMPLETED
    scenario.candidates.batch = replace(
        scenario.candidates.batch,
        batch_id="changed-batch",
        candidates=tuple(
            replace(item, source_order=order)
            for order, item in enumerate(reversed(scenario.candidates.batch.candidates))
        ),
    )
    dispatch()
    blocked = core.run_next()
    assert blocked is not None and blocked.status == TaskStatus.BLOCKED
    assert blocked.batch is not None and blocked.batch.status == BatchStatus.CONFLICT
    audited = core.get_operation(blocked.context.operation_id)
    assert audited is not None and audited.screening is not None
    assert audited.screening.ordered == () and audited.screening.blocked_reason
    assert [(row.security.code, row.verdict) for row in audited.screening.candidates] == [
        ("000002", FactorVerdict.NOT_RUN),
        ("000001", FactorVerdict.NOT_RUN),
    ]
    day = core.get_pool("pool-1").day
    assert day is not None and day.batch == original.batch and day.latest == blocked.batch
    assert not scenario.terminal.sent
    storage.close()


@pytest.mark.parametrize("late,expected", [(0, 1), (0.999, 1), (1, 0)])
def test_poll_window_start_is_inclusive_end_exclusive_and_lateness_is_less_than_one(
    tmp_path: Path, late: float, expected: int
) -> None:
    from dataclasses import replace

    from contracts.management import AutomationSettings
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    config = scenario.snapshot.configuration
    assert config is not None
    with storage.transaction() as transaction:
        transaction.put_configuration(
            replace(scenario.snapshot, configuration=replace(config, polling_start="10:00", polling_end="10:01"))
        )
        transaction.commit()
    scenario.clock.current -= timedelta(seconds=1)
    core = scenario.application()
    core.save_automation_settings(AutomationSettings(5, False))
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=1 + late)
    scenario.clock.seconds += 1 + late
    scheduler.dispatch()
    assert len(core.get_management().tasks) == expected
    scenario.clock.current = scenario.clock.current.replace(minute=1, second=0, microsecond=0)
    scenario.clock.seconds += 60
    scheduler.dispatch()
    assert len(core.get_management().tasks) == expected
    storage.close()


def test_poll_pause_does_not_stop_selling_or_existing_order_queries(tmp_path: Path) -> None:
    from dataclasses import replace

    from contracts.management import AutomationChange, AutomationSettings
    from scheduler.service import SchedulerService
    from tests.core.test_selling import selling_scenario

    scenario, storage = selling_scenario(tmp_path)
    config = scenario.snapshot.configuration
    assert config is not None
    with storage.transaction() as transaction:
        transaction.put_configuration(replace(scenario.snapshot, configuration=replace(config, polling_enabled=False)))
        transaction.commit()
    core = scenario.application()
    for pool_id in ("pool-1", "pool-2"):
        preview = core.automation_preview("sell", pool_id)
        core.automation_change(AutomationChange(pool_id, "sell", True, preview.preview_token, (pool_id,), pool_id))
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=5)
    scenario.clock.seconds += 5
    scheduler.dispatch()
    assert [task.request.action.value for task in core.get_management().tasks] == ["sell", "sell", "order_query"]
    core.automation_change(AutomationChange("sell-off", "sell", False))
    scenario.clock.current += timedelta(seconds=5)
    scenario.clock.seconds += 5
    scheduler.dispatch()
    assert [task.request.action.value for task in core.get_management().tasks] == [
        "sell",
        "sell",
        "order_query",
        "order_query",
    ]
    core.save_automation_settings(AutomationSettings(8, False))
    scenario.clock.current += timedelta(seconds=5)
    scenario.clock.seconds += 5
    scheduler.dispatch()
    assert len(core.get_management().tasks) == 4
    storage.close()


def test_same_processing_order_uses_pool_id_and_restarts_only_future_ticks(tmp_path: Path) -> None:
    from dataclasses import replace

    from contracts.management import AutomationSettings
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    with storage.transaction() as transaction:
        for pool_id in ("b", "a"):
            transaction.put_configuration(replace(scenario.snapshot, pool_id=pool_id, snapshot_id=f"snap-{pool_id}"))
        transaction.commit()
    core = scenario.application()
    core.save_automation_settings(AutomationSettings(5, False))
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=30)
    scenario.clock.seconds += 30
    scheduler.dispatch()
    assert [task.context.pool_id for task in core.get_management().tasks] == ["a", "b", "pool-1"]
    restarted = scenario.application()
    restarted.prepare_recovery()
    next_scheduler = SchedulerService(restarted, scenario.clock)
    next_scheduler.rebuild()
    next_scheduler.dispatch()
    assert restarted.run_next() is None
    assert not restarted.get_recovery().authorization.buy.enabled
    assert not restarted.get_recovery().authorization.sell.enabled
    assert len(restarted.get_management().tasks) == 3
    storage.close()


def test_beijing_day_change_rebuilds_strictly_future_and_never_replays_old_poll(tmp_path: Path) -> None:
    from contracts.management import AutomationSettings
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    core.save_automation_settings(AutomationSettings(5, False))
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(days=1)
    scenario.clock.seconds += 86400
    scheduler.dispatch()
    assert core.get_management().tasks == ()
    scenario.clock.current += timedelta(seconds=30)
    scenario.clock.seconds += 30
    scheduler.dispatch()
    tasks = core.get_management().tasks
    assert len(tasks) == 1 and tasks[0].context.trading_date.isoformat() == "2026-11-17"
    storage.close()


def test_close_retains_dispatch_until_clock_barrier_releases(tmp_path: Path) -> None:
    from threading import Event, Thread

    from contracts.common import Deadline
    from scheduler.service import SchedulerService
    from tests.fakes.scenario import ControlledClock

    entered, release = Event(), Event()

    class BarrierClock(ControlledClock):
        blocking = False

        def now(self):
            if self.blocking:
                entered.set()
                assert release.wait(5)
            return super().now()

    scenario, storage = buying_scenario(tmp_path)
    scenario.clock = clock = BarrierClock()
    core = scenario.application()
    scheduler = SchedulerService(core, clock)
    scheduler.rebuild()
    clock.blocking = True
    dispatch = Thread(target=scheduler.dispatch)
    dispatch.start()
    assert entered.wait(5)
    try:
        assert scheduler.close(Deadline(100.01)) is False
        assert core.get_ledger().cash == 10000
    finally:
        release.set()
        dispatch.join(5)
    assert scheduler.close(Deadline(101)) is True
    assert core.get_progress("unused") is None
    storage.close()
