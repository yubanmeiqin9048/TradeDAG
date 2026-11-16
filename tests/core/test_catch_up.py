"""
备份补核通过唯一 Core 入口验证，系统成交与外部初始份额不能重复入账。
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from cli import main
from contracts.common import Side
from contracts.core import OrderState, TaskStatus
from contracts.execution_rules import BuyPlan
from contracts.recovery import RecoveryCatchUp, RecoveryDifference, RecoverySource, ResumeRequest
from contracts.storage import CommitOutcome
from contracts.terminal import AccountPosition
from storage.config import DATABASE_VERSION
from storage.sqlite.repositories import SQLiteStorage
from tests.app.test_configuration import configuration_text
from tests.core.test_external_reconciliation import external_fill, external_scenario, request_for


def test_catch_up_uses_full_history_preserves_system_accounting_and_separate_resume(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    state = app.get_recovery()
    assert state.boundary is not None
    source = RecoverySource(
        "backup-1",
        "instance",
        DATABASE_VERSION,
        scenario.clock.now(),
        state.boundary.history_start,
        (),
        True,
        account_id=scenario.terminal.account_id,
    )
    with storage.transaction() as transaction:
        transaction.put_recovery(replace(state, sources=(source,)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    before = app.get_ledger()
    request = RecoveryCatchUp("catch-up", "backup-1", (), "逐笔与原单复核")
    audit = app.catch_up(request)
    assert audit.status == "passed"
    assert app.catch_up(request) == audit
    assert replace(app.get_ledger(), pauses=before.pauses) == before
    assert app.get_ledger().pauses
    assert app.get_recovery().quantities[0].expected_quantity == 1400
    assert app.resume(ResumeRequest("resume", "account")).status == "passed"
    assert len(scenario.terminal.sent) == 0
    storage.close()


def test_actual_cli_restore_partial_system_fill_requires_history_and_accounts_once(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    directory, backup = tmp_path / "data", tmp_path / "backup"
    system = scenario.terminal.result.fills[0]
    task = storage.get_task("system-buy")
    assert task is not None
    original_state = app.get_recovery()
    storage.close()
    # 仅隔离夹具回到受理零成交记录；真实生产现场绝不回写。
    import sqlite3
    from contextlib import closing

    from contracts.portfolio import Ledger
    from storage.sqlite.records import dump_ledger, dump_task
    from storage.sqlite.recovery_records import dump_recovery

    prior = replace(
        task,
        status=TaskStatus.AWAITING_FILLS,
        orders=(
            replace(task.orders[0], state=OrderState.ACCEPTED, status=TaskStatus.AWAITING_FILLS, order_evidence=None),
        ),
    )
    plan = task.orders[0].plan
    assert isinstance(plan, BuyPlan)
    initial = scenario.portfolio.reserve(Ledger(Decimal(10000)), task.snapshot, plan, task.orders[0].order_id)
    state = replace(
        original_state,
        system_fills=(),
        quantities=tuple(
            replace(item, observed_quantity=500, expected_quantity=500) for item in original_state.quantities
        ),
    )
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        connection.execute("UPDATE recovery SET payload=?", (dump_recovery(state),))
        connection.execute("UPDATE ledger SET payload=?", (dump_ledger(initial),))
        connection.execute("UPDATE tasks SET payload=? WHERE request_id='system-buy'", (dump_task(prior),))
    config_path = directory / "config.toml"
    config_path.write_text(config_path.read_text(encoding="utf-8") + configuration_text(), encoding="utf-8")
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    scenario.storage = storage = SQLiteStorage.open(directory)
    app = scenario.application()
    partial = replace(system, quantity=200, amount=Decimal(1980), fee=Decimal(2))
    evidence = replace(
        scenario.terminal.result.orders[0],
        filled_quantity=200,
        filled_amount=Decimal(1980),
        full_fill=False,
        status="cancelled",
        cancelled_quantity=700,
    )
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(partial,),
        orders=(evidence,),
        positions=(AccountPosition(scenario.security, 700, 500),),
    )
    app.query("system-buy")
    assert app.get_ledger().holdings[0].quantity == 200
    storage.close()
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    scenario.storage = storage = SQLiteStorage.open(directory)
    app = scenario.application()
    source = app.get_recovery().sources[-1]
    request = RecoveryCatchUp(
        "partial-catch", source.recovery_id, tuple(item.identity for item in source.differences), "逐笔复核200股"
    )
    history = scenario.terminal.result.history
    assert history is not None
    scenario.terminal.result = replace(scenario.terminal.result, history=replace(history, complete=False))
    assert app.catch_up(request).status == "failed"
    scenario.terminal.result = replace(scenario.terminal.result, history=history)
    assert app.catch_up(replace(request, request_id="complete")).status == "passed"
    assert (app.get_ledger().holdings[0].quantity, app.get_ledger().holdings[0].principal) == (200, Decimal(1980))
    assert len(app.get_ledger().fills) == 1
    assert app.get_ledger().cash == Decimal(8018)
    assert app.get_ledger().reservations == ()
    assert app.catch_up(replace(request, request_id="again")).status == "passed"
    assert len(app.get_ledger().fills) == 1 and app.get_ledger().cash == Decimal(8018)
    assert app.resume(ResumeRequest("account-resume", "account")).status == "passed"
    storage.close()


def test_catch_up_does_not_double_add_reflected_external_identity(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    fill = external_fill(scenario, "external", 100)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, fill),
        positions=(AccountPosition(scenario.security, 1500, 600),),
    )
    assert app.reconcile_external(request_for(scenario, "external", (fill,))).status == "passed"
    state = app.get_recovery()
    assert state.boundary is not None
    source = RecoverySource(
        "external-backup",
        "instance",
        DATABASE_VERSION,
        scenario.clock.now(),
        state.boundary.history_start,
        (RecoveryDifference("external_fills", ("external",), scenario.security, (fill,)),),
        True,
        account_id=scenario.terminal.account_id,
    )
    with storage.transaction() as transaction:
        transaction.put_recovery(replace(state, sources=(source,)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    request = RecoveryCatchUp("external-catch", source.recovery_id, (("external",),), "已核验外部身份复核")
    assert app.catch_up(request).status == "passed"
    assert app.get_recovery().quantities[0].external_quantity == 600
    assert app.get_recovery().quantities[0].expected_quantity == 1500
    assert len(app.get_recovery().external_fills) == 1
    storage.close()


@pytest.mark.parametrize("later_days", [0, 3])
def test_catch_up_rejects_external_oversell_before_same_or_future_buy(tmp_path: Path, later_days: int) -> None:
    from datetime import timedelta

    from contracts.terminal import HistoryCoverage

    scenario, storage, app = external_scenario(tmp_path)
    state = app.get_recovery()
    assert state.boundary is not None
    source = RecoverySource(
        "oversell",
        "instance",
        DATABASE_VERSION,
        scenario.clock.now(),
        state.boundary.history_start,
        (),
        True,
        account_id=scenario.terminal.account_id,
    )
    with storage.transaction() as transaction:
        transaction.put_recovery(replace(state, sources=(source,)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    sold, bought = external_fill(scenario, "sell", 600, Side.SELL), external_fill(scenario, "buy", 700, days=later_days)
    scenario.clock.current += timedelta(days=later_days)
    today = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, sold, bought),
        positions=(AccountPosition(scenario.security, 1500, 600),),
        history=HistoryCoverage(state.boundary.history_start, today, state.boundary.history_start, today, True),
    )
    request = RecoveryCatchUp(
        "oversell",
        source.recovery_id,
        (),
        "按实际成交日复核",
        request_for(scenario, "declared", (bought, sold)).external_fills,
    )
    assert app.catch_up(request).status == "failed"
    assert app.get_recovery().external_fills == ()
    assert app.get_ledger().holdings[0].principal == Decimal(8910)
    storage.close()


def test_cli_restore_preserves_partial_lots_sell_reservation_cancel_bad_audit_and_cache(tmp_path: Path) -> None:
    from datetime import date

    from contracts.common import Deadline, Exchange
    from contracts.core import CancelAction
    from contracts.market import CalendarRequest
    from contracts.terminal import CancelRequest, SendEvidence, SendStatus
    from market.adapters.baostock import BaoStockAdapter
    from market.adapters.eltdx import EltdxAdapter
    from market.service import MarketService
    from tests.core.test_selling import publish_sell, run_sell, selling_scenario
    from tests.core.test_selling_recovery import trusted_selling_boundary
    from tests.modules.market.test_calendar import CalendarBao, EmptyTdx
    from tests.modules.market.test_history import Clock

    scenario, storage = selling_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    trusted_selling_boundary(scenario, storage)
    app = scenario.application()
    task = run_sell(app)
    assert task is not None
    publish_sell(scenario, 200, Decimal(2100), Decimal(2))
    task = app.query("sell")
    order = task.orders[0]
    assert order.send_evidence is not None and order.send_evidence.reference is not None
    action = CancelAction(
        CancelRequest(
            "cancel",
            order.send_evidence.reference,
            order.plan.security,
            Side.SELL,
            order.plan.quantity,
            order.plan.limit_price,
        ),
        scenario.clock.now(),
        SendEvidence(SendStatus.ECHO, order.send_evidence.reference, "回显不释放"),
    )
    with storage.transaction() as transaction:
        transaction.put_task(replace(task, orders=(replace(order, cancel_actions=(action,)),)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    bad = replace(external_fill(scenario, "bad", 100), side=None)
    scenario.terminal.result = replace(scenario.terminal.result, fills=(*scenario.terminal.result.fills, bad))
    assert app.reconcile_external(request_for(scenario, "bad-audit", (replace(bad, side=Side.BUY),))).status == "failed"
    clock = Clock()
    calendar = MarketService(EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(CalendarBao(), clock), clock).calendar(
        CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110)
    )
    storage.put_calendar_cache(calendar)
    assert storage.consume_baostock_quota(date(2026, 11, 16), requests=49999)
    ledger, recovery, saved = app.get_ledger(), app.get_recovery(), storage.get_task("sell")
    directory, backup = tmp_path / "data", tmp_path / "backup"
    config_path = directory / "config.toml"
    config_path.write_text(config_path.read_text(encoding="utf-8") + configuration_text(), encoding="utf-8")
    storage.close()
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    reopened = SQLiteStorage.open(directory)
    try:
        restored = reopened.get_ledger()
        assert replace(restored, pauses=ledger.pauses) == ledger
        assert restored.sell_reservations[0].remaining_quantity == 700
        assert restored.lots[0].quantity == 700
        assert reopened.get_task("sell") == saved
        assert reopened.get_recovery().audits == recovery.audits
        observation = reopened.get_recovery().audits[-1].observation
        assert observation is not None and observation.result is not None
        assert observation.result.fills[-1].side is None
        assert reopened.read_market_cache().calendars == (calendar,)
        assert not reopened.consume_baostock_quota(date(2026, 11, 16), requests=2)
    finally:
        reopened.close()


def test_catch_up_clears_only_security_with_proven_external_fills_and_retains_other_risk(tmp_path: Path) -> None:
    from contracts.common import Exchange, Security
    from contracts.recovery import AccountQuantity

    scenario, storage, app = external_scenario(tmp_path)
    state = app.get_recovery()
    assert state.boundary is not None
    other = Security(Exchange.SH, "600001", True)
    source = RecoverySource(
        "only-proven",
        "instance",
        DATABASE_VERSION,
        scenario.clock.now(),
        state.boundary.history_start,
        (
            RecoveryDifference("unresolved_stocks", ("risk", "000001"), scenario.security),
            RecoveryDifference("unresolved_stocks", ("risk", "600001"), other),
        ),
        True,
        account_id=scenario.terminal.account_id,
    )
    with storage.transaction() as transaction:
        transaction.put_recovery(
            replace(
                state,
                quantities=(*state.quantities, AccountQuantity(other, 200, 200, 200, 200, scenario.clock.now(), 200)),
                unresolved_stocks=(scenario.security, other),
                sources=(source,),
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    sold, bought = external_fill(scenario, "out", 100, Side.SELL), external_fill(scenario, "in", 100)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, sold, bought),
        positions=(*scenario.terminal.result.positions, AccountPosition(other, 200, 200)),
    )
    request = RecoveryCatchUp(
        "only-proven",
        source.recovery_id,
        tuple(item.identity for item in source.differences),
        "只核实000001完整往返",
        request_for(scenario, "declared", (sold, bought)).external_fills,
    )
    assert app.catch_up(request).status == "passed"
    assert app.get_recovery().unresolved_stocks == (other,)
    assert app.resume(ResumeRequest("early-stock", "stock:000001")).status == "failed"
    assert app.resume(ResumeRequest("account-still-risk", "account")).status == "failed"
    assert app.get_recovery().authorization.buy.enabled is False
    storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_catch_up_commit_failure_or_unknown_keeps_audit_and_no_duplicate_external(
    tmp_path: Path, outcome: CommitOutcome, persist: bool
) -> None:
    from tests.fakes.sqlite import CommitFaults

    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage, app = external_scenario(tmp_path)
        state = app.get_recovery()
        assert state.boundary is not None
        source = RecoverySource(
            "commit",
            "instance",
            DATABASE_VERSION,
            scenario.clock.now(),
            state.boundary.history_start,
            (),
            True,
            account_id=scenario.terminal.account_id,
        )
        with storage.transaction() as transaction:
            transaction.put_recovery(replace(state, sources=(source,)))
            assert transaction.commit() == CommitOutcome.COMMITTED
        fill = external_fill(scenario, "commit-fill", 100)
        scenario.terminal.result = replace(
            scenario.terminal.result,
            fills=(*scenario.terminal.result.fills, fill),
            positions=(AccountPosition(scenario.security, 1500, 600),),
        )
        request = RecoveryCatchUp(
            "commit", source.recovery_id, (), "事务断点复核", request_for(scenario, "declared", (fill,)).external_fills
        )
        faults.fail_next_commit(outcome, persist=persist)
        audit = app.catch_up(request)
        assert audit.status == ("passed" if persist else "failed")
        assert app.catch_up(request) == audit
        assert app.get_recovery().quantities[0].external_quantity == (600 if persist else 500)
        assert len(app.get_recovery().external_fills) == int(persist)
        storage.close()
        reopened = SQLiteStorage.open(tmp_path / "data")
        assert reopened.get_recovery().audits[-1] == audit
        reopened.close()


def test_restore_catch_up_resume_preserve_time_scopes_and_time_recovery_keeps_switches(tmp_path: Path) -> None:
    from contracts.lifecycle import ExecutionMode
    from contracts.management import AutomationSettings, TimeRecoveryRequest
    from contracts.recovery import AutomaticAuthorization, SideAuthorization
    from contracts.scheduler import SchedulerState, TimePause
    from core.application import Application
    from core.workflow import Workflow
    from market.adapters.baostock import BaoStockAdapter
    from market.adapters.eltdx import EltdxAdapter
    from market.service import MarketService
    from tests.modules.market.test_calendar import CalendarBao, EmptyTdx

    scenario, storage, app = external_scenario(tmp_path)
    scheduler = SchedulerState(
        AutomationSettings(11, False),
        (
            TimePause("clock", scenario.clock.now(), "备份时钟暂停"),
            TimePause("calendar", scenario.clock.now(), "备份日历暂停"),
        ),
        6,
    )
    with storage.transaction() as transaction:
        transaction.put_scheduler(scheduler)
        recovery = transaction.get_recovery()
        transaction.put_recovery(
            replace(
                recovery, authorization=AutomaticAuthorization(SideAuthorization(True, 4), SideAuthorization(True, 9))
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    directory, backup = tmp_path / "data", tmp_path / "backup"
    config = directory / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + configuration_text(), encoding="utf-8")
    storage.close()
    assert main(["backup", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    assert main(["restore", "--data-dir", str(directory), "--backup", str(backup)]) == 0
    scenario.storage = storage = SQLiteStorage.open(directory)
    app = scenario.application()
    source = app.get_recovery().sources[-1]
    assert (
        app.catch_up(
            RecoveryCatchUp(
                "combo-catch", source.recovery_id, tuple(item.identity for item in source.differences), "完整逐笔补核"
            )
        ).status
        == "passed"
    )
    assert app.get_ledger().pauses
    assert app.resume(ResumeRequest("combo-resume", "account")).status == "passed"
    with storage.transaction() as transaction:
        assert transaction.get_scheduler() == scheduler
    assert app.resume(ResumeRequest("bypass-time", "clock")).status == "failed"
    sdk = CalendarBao()
    sdk.rows.append([scenario.clock.now().date().isoformat(), "1"])
    market = MarketService(
        EltdxAdapter(EmptyTdx(), scenario.clock),
        BaoStockAdapter(sdk, scenario.clock),
        scenario.clock,
        cache_reader=storage,
        cache_writer=storage,
    )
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
    authorization = core.get_recovery().authorization
    assert (
        core.recover_time(
            TimeRecoveryRequest("combo-clock", "clock", scenario.clock.now().date(), "morning", "隔离日历与时钟核验")
        ).status
        == "passed"
    )
    assert [item.scope for item in core.schedule_view().state.pauses] == ["calendar"]
    assert core.get_recovery().authorization == authorization
    assert (
        core.recover_time(
            TimeRecoveryRequest(
                "combo-calendar", "calendar", scenario.clock.now().date(), "morning", "隔离完整日历核验"
            )
        ).status
        == "passed"
    )
    state = core.schedule_view().state
    assert not state.pauses and state.epoch == 8 and len(state.audits) == 2
    assert core.get_recovery().authorization == authorization
    assert (authorization.buy.generation, authorization.sell.generation) == (4, 9)
    assert not authorization.buy.enabled and not authorization.sell.enabled
    assert scenario.terminal.sent == []
    storage.close()
    reopened = SQLiteStorage.open(directory)
    with reopened.transaction() as transaction:
        assert transaction.get_scheduler() == state
    assert reopened.get_recovery().authorization == authorization
    reopened.close()
