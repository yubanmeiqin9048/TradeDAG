"""
从同一公共核心观察稳定队列、授权代次和持久时间门禁，外部能力均隔离。
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.configuration import BuyingConfiguration, PoolConfiguration
from contracts.core import OperationRequest
from contracts.storage import CommitOutcome
from tests.core.test_buying import buying_scenario


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_automatic_enable_requires_a_specific_scope(tmp_path: Path, side: str) -> None:
    from contracts.errors import RequestConflict
    from contracts.management import AutomationChange
    from factors.registry import FactorRegistry
    from pools.service import PoolService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    configuration = scenario.snapshot.configuration
    assert configuration is not None
    core.save_pool("pool-2", replace(configuration, source="auction_long"))
    global_preview = core.automation_preview(side)
    with pytest.raises(RequestConflict, match="股池"):
        core.automation_change(
            AutomationChange(
                "all", side, True, global_preview.preview_token, tuple(item.pool_id for item in global_preview.pools)
            )
        )

    for pool_id in ("pool-1", "pool-2"):
        preview = core.automation_preview(side, pool_id)
        assert not preview.enabled
        result = core.automation_change(
            AutomationChange(pool_id, side, True, preview.preview_token, (pool_id,), pool_id)
        )
        assert result.status == "passed"
    assert core.automation_change(AutomationChange("off", side, False)).status == "passed"
    assert not core.automation_preview(side, "pool-1").enabled
    assert not core.automation_preview(side, "pool-2").enabled
    storage.close()


def test_core_persists_independent_settings_and_authorization_preview(tmp_path: Path) -> None:
    from contracts.management import AutomationChange, AutomationSettings

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    assert core.automation_settings() == AutomationSettings()
    assert core.save_automation_settings(AutomationSettings(8, False)) == AutomationSettings(8, False)
    preview = core.automation_preview("buy", "pool-1")
    assert preview.blockers == () and preview.enabled is False
    request = AutomationChange("enable-buy", "buy", True, preview.preview_token, ("pool-1",), "pool-1")
    result = core.automation_change(request)
    assert result.status == "passed"
    assert core.get_recovery().authorization.buy.enabled
    assert not core.get_recovery().authorization.sell.enabled
    assert core.automation_change(request) == result
    storage.close()
    from storage.sqlite.repositories import SQLiteStorage

    scenario.storage = SQLiteStorage.open(tmp_path / "data")
    reopened = scenario.application()
    assert reopened.automation_settings() == AutomationSettings(8, False)
    assert reopened.automation_change(request) == result
    scenario.storage.close()


def test_manual_request_cannot_forge_pool_poll_even_with_automatic_trigger(tmp_path: Path) -> None:
    from contracts.core import OperationAction, OperationTrigger
    from contracts.errors import RequestConflict

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    for trigger in OperationTrigger:
        with pytest.raises(RequestConflict, match="调度"):
            core.submit(OperationRequest("forged", "pool-1", OperationAction.POOL_POLL, trigger))
    assert core.get_management().tasks == ()
    storage.close()


def test_clock_pause_survives_correction_and_only_explicit_recovery_reanchors(tmp_path: Path) -> None:
    from datetime import timedelta

    from contracts.management import TimeRecoveryRequest

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    scenario.clock.current += timedelta(seconds=60)
    core.submit(OperationRequest("jump", "pool-1"))
    progress = core.run_next()
    assert progress is not None and progress.status.value == "blocked"
    assert scenario.terminal.sent == []
    scenario.clock.current -= timedelta(seconds=60)
    core.submit(OperationRequest("corrected", "pool-1"))
    progress = core.run_next()
    assert progress is not None and progress.status.value == "blocked"
    assert scenario.terminal.sent == []
    result = core.recover_time(TimeRecoveryRequest("wrong", "clock", scenario.clock.now().date(), "closed", "隔离核验"))
    assert result.status == "failed"
    storage.close()


def test_clock_pause_blocks_existing_order_cancel_after_wall_clock_is_corrected(tmp_path: Path) -> None:
    from datetime import timedelta

    from contracts.errors import ContractViolation

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    core.submit(OperationRequest("original", "pool-1"))
    progress = core.run_next()
    assert progress is not None and progress.orders
    scenario.clock.current += timedelta(seconds=60)
    core.schedule_view()
    scenario.clock.current -= timedelta(seconds=60)
    with pytest.raises(ContractViolation, match="暂停"):
        core.cancel("original", progress.orders[0].order_id, "cancel")
    saved = core.get_progress("original")
    assert saved is not None and all(not order.cancel_actions for order in saved.orders)
    storage.close()


def test_time_recovery_revalidates_full_persistent_calendar_and_preserves_other_pauses(tmp_path: Path) -> None:
    from datetime import timedelta

    from contracts.common import Deadline, Exchange
    from contracts.lifecycle import ExecutionMode
    from contracts.management import AutomationChange, TimeRecoveryRequest
    from contracts.market import CalendarRequest
    from core.application import Application
    from core.workflow import Workflow
    from market.adapters.baostock import BaoStockAdapter
    from market.adapters.eltdx import EltdxAdapter
    from market.service import MarketService
    from tests.modules.market.test_calendar import CalendarBao, EmptyTdx

    scenario, storage = buying_scenario(tmp_path)
    authority = scenario.application()
    preview = authority.automation_preview("buy", "pool-1")
    authority.automation_change(
        AutomationChange("enabled-before-clock", "buy", True, preview.preview_token, ("pool-1",), "pool-1")
    )
    from contracts.core import OperationAction, OperationTrigger
    from contracts.scheduler import ScheduledTrigger

    old = ScheduledTrigger(
        OperationRequest("before-reanchor", "pool-1", OperationAction.POOL_POLL, OperationTrigger.AUTOMATIC),
        scenario.clock.now(),
        1,
        1,
        0,
    )
    sdk = CalendarBao()
    sdk.rows.append(["2026-11-16", "1"])
    market = MarketService(
        EltdxAdapter(EmptyTdx(), scenario.clock),
        BaoStockAdapter(sdk, scenario.clock),
        scenario.clock,
        cache_reader=storage,
        cache_writer=storage,
    )
    request = CalendarRequest(Exchange.SH, scenario.clock.now().date() - timedelta(days=3), scenario.clock.now().date())
    market.calendar(request, Deadline(110))
    sdk.rows[0][1] = "0"
    assert market.calendar(request, Deadline(110), refresh=True).days[0].is_trading_day is None
    workflow = Workflow(
        storage,
        scenario.clock,
        scenario.candidates,
        scenario.screening,
        market,
        scenario.rules,
        scenario.buying,
        scenario.portfolio,
        scenario.terminal,
        scenario.acceptance,
        rule_inputs=scenario.rule_inputs,
        mode=ExecutionMode.SIMULATION,
        send_gate=scenario.send_gate,
        calendar_recovery=market,
    )
    core = Application(storage, scenario.clock, workflow, market_cache=storage)
    # 日历冲突已存在，先保留独立旧授权任务由原核心接收。
    authority.submit_triggers((old,))
    assert any(item.scope == "calendar" for item in core.schedule_view().state.pauses)
    scenario.clock.current += timedelta(seconds=60)
    core.schedule_view()
    scenario.clock.current -= timedelta(seconds=60)
    sdk.rows[0][1] = "1"
    sdk.failed = True
    failure = core.recover_time(
        TimeRecoveryRequest("incomplete", "calendar", scenario.clock.now().date(), "morning", "隔离完整覆盖核查")
    )
    assert failure.status == "failed"
    sdk.failed = False
    success = core.recover_time(
        TimeRecoveryRequest("calendar", "calendar", scenario.clock.now().date(), "morning", "隔离完整覆盖核查")
    )
    assert success.status == "passed"
    assert [item.scope for item in core.schedule_view().state.pauses] == ["clock"]
    success = core.recover_time(
        TimeRecoveryRequest("clock", "clock", scenario.clock.now().date(), "morning", "隔离时钟核查")
    )
    assert success.status == "passed"
    assert not core.schedule_view().state.pauses
    assert core.schedule_view().state.epoch == 2
    assert core.get_recovery().authorization.buy.enabled
    assert core.get_recovery().authorization.buy.generation == 1
    old_progress = authority.run_next()
    assert old_progress is not None and old_progress.status.value == "blocked"
    assert (
        core.recover_time(TimeRecoveryRequest("clock", "clock", scenario.clock.now().date(), "morning", "隔离时钟核查"))
        == success
    )
    storage.close()


def test_off_on_during_quote_fetch_never_revives_old_automatic_task(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Event

    from contracts.management import AutomationChange, AutomationSettings
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    core.save_automation_settings(AutomationSettings(5, False))
    preview = core.automation_preview("buy", "pool-1")
    core.automation_change(AutomationChange("on", "buy", True, preview.preview_token, ("pool-1",), "pool-1"))
    scheduler = SchedulerService(core, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=30)
    scenario.clock.seconds += 30
    scheduler.dispatch()
    entered, release = Event(), Event()
    quote = scenario.market.quote

    def blocked_quote(request, deadline, *, refresh=False):
        entered.set()
        assert release.wait(5)
        return quote(request, deadline, refresh=refresh)

    scenario.market.quote = blocked_quote
    with ThreadPoolExecutor(1) as executor:
        running = executor.submit(core.run_next)
        assert entered.wait(5)
        try:
            core.automation_change(AutomationChange("off", "buy", False))
            preview = core.automation_preview("buy", "pool-1")
            core.automation_change(
                AutomationChange("on-again", "buy", True, preview.preview_token, ("pool-1",), "pool-1")
            )
        finally:
            release.set()
        progress = running.result(timeout=5)
    assert progress is not None and progress.status.value == "blocked"
    assert scenario.terminal.sent == [] and core.get_ledger().reservations == ()
    assert all(order.possibly_sent_at is None for order in progress.orders)
    assert core.get_recovery().authorization.buy.generation == 3
    storage.close()


@pytest.mark.parametrize(
    "wall_change,mono_change,paused", [(30, 0, False), (30.001, 0, True), (-60, 0, True), (0, -0.01, True)]
)
def test_clock_deviation_boundary_and_pause_survive_storage_reopen(
    tmp_path: Path, wall_change: float, mono_change: float, paused: bool
) -> None:
    from datetime import timedelta

    from storage.sqlite.repositories import SQLiteStorage

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    scenario.clock.current += timedelta(seconds=wall_change)
    scenario.clock.seconds += mono_change
    assert bool(core.schedule_view().state.pauses) is paused
    storage.close()
    scenario.storage = SQLiteStorage.open(tmp_path / "data")
    restarted = scenario.application()
    restarted.prepare_recovery()
    assert bool(restarted.schedule_view().state.pauses) is paused
    assert not restarted.get_recovery().authorization.buy.enabled
    assert not restarted.get_recovery().authorization.sell.enabled
    scenario.storage.close()


def test_two_pools_compete_in_configured_order_without_resizing(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    configuration = PoolConfiguration(
        "先行池",
        "source-1",
        1,
        True,
        "09:30",
        "15:00",
        5,
        "source",
        (),
        BuyingConfiguration(Decimal(5000), "equal_cash", None, Decimal(0), Decimal(5), Decimal(0), "隔离费率"),
    )
    first = replace(scenario.snapshot, pool_id="a", configuration=configuration, budget=Decimal(5000))
    last = replace(
        first, pool_id="b", snapshot_id="snapshot-b", configuration=replace(configuration, processing_order=3)
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(first)
        transaction.put_configuration(last)
        transaction.put_ledger(replace(transaction.get_ledger(), cash=Decimal(6000)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    acquire = scenario.candidates.acquire

    def batch(snapshot, trading_date):
        return replace(
            acquire(snapshot, trading_date),
            pool_id=snapshot.pool_id,
            batch_id=f"batch-{snapshot.pool_id}",
            candidates=(
                replace(
                    scenario.candidates.batch.candidates[0],
                    security=replace(scenario.security, code="000001" if snapshot.pool_id == "a" else "000002"),
                ),
            ),
        )

    scenario.candidates.acquire = batch
    account = scenario.terminal.account
    scenario.terminal.account = lambda trading_date, call=None: replace(
        account(trading_date, call=call), available_cash=Decimal(6000)
    )
    core = scenario.application()
    core.submit(OperationRequest("last", "b"))
    core.submit(OperationRequest("first", "a"))
    first_progress = core.run_next()
    last_progress = core.run_next()
    assert first_progress is not None and first_progress.context.pool_id == "a"
    assert last_progress is not None and last_progress.context.pool_id == "b"
    assert [(sent.security.code, sent.quantity) for sent in scenario.terminal.sent] == [("000001", 400)]
    assert last_progress.orders[0].plan.quantity == 400
    assert [reserve.principal for reserve in core.get_ledger().reservations] == [Decimal(4000)]
    storage.close()
