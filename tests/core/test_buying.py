"""
通过公开核心、SQLite 与模拟终端验证整批买入，预期金额取独立业务算例。
"""

import sqlite3
import tomllib
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.common import Exchange, Security
from contracts.configuration import BuyingConfiguration, CombinationConfiguration, PoolConfiguration
from contracts.core import OperationRequest, OperationTrigger, TaskStatus
from contracts.errors import RequestConflict, StorageUnavailable
from contracts.execution_rules import BuyPlan
from contracts.factors import FactorCatalogReader, Screening
from contracts.lifecycle import ExecutionMode
from contracts.market import ResultStatus
from contracts.pools import Candidate, Pools
from contracts.portfolio import Holding, Ledger, Reservation
from contracts.storage import CommitOutcome
from contracts.terminal import AccountPosition, ExternalOrderReference, FillEvidence, OrderEvidence, Side
from core.application import Application
from core.workflow import Workflow
from execution_rules.buying import BuyingService
from execution_rules.selling import SellingService
from factors.registry import FactorRegistry
from factors.screening import ScreeningService
from portfolio.service import PortfolioService
from storage.config import DATABASE_VERSION
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario
from tests.fakes.sqlite import CommitFaults


class BuyingScenario:
    """
    独立买入装配夹具，真实规则与核算通过合同协作，外部能力全部模拟。
    """

    def __init__(self) -> None:
        fixed = Scenario()
        self.clock = fixed.clock
        self.security = fixed.security
        self.snapshot = fixed.snapshot
        self.candidates = fixed.candidates
        self.market = fixed.market
        self.screening: Screening = fixed.screening
        self.rules = fixed.rules
        self.rule_inputs = fixed.rule_inputs
        self.terminal = fixed.terminal
        self.acceptance = fixed.acceptance
        self.send_gate = fixed.send_gate
        self.buying = BuyingService()
        self.portfolio = PortfolioService()
        self.storage: SQLiteStorage

    def application(self, *, pools: Pools | None = None, catalog: FactorCatalogReader | None = None) -> Application:
        """
        显式装配完整买入合同，无真实行情、账户、窗口或发送。
        """
        workflow = Workflow(
            self.storage,
            self.clock,
            self.candidates,
            self.screening,
            self.market,
            self.rules,
            self.buying,
            self.portfolio,
            self.terminal,
            self.acceptance,
            rule_inputs=self.rule_inputs,
            mode=ExecutionMode.SIMULATION,
            send_gate=self.send_gate,
            selling=SellingService(),
        )
        return Application(self.storage, self.clock, workflow, pools=pools, catalog=catalog)


def buying_scenario(tmp_path: Path) -> tuple[BuyingScenario, SQLiteStorage]:
    """
    真实买入与资金模块，其他外部能力留在显式隔离边界。
    """
    scenario = BuyingScenario()
    buying = BuyingConfiguration(Decimal(10000), "equal_cash", None, Decimal(0), Decimal(5), Decimal(0), "隔离费率")
    configuration = PoolConfiguration("买入池", "source-1", 1, True, "09:30", "15:00", 30, "source", (), buying)
    scenario.snapshot = replace(scenario.snapshot, configuration=configuration, factors=())
    scenario.candidates.batch = replace(
        scenario.candidates.batch,
        candidates=(Candidate(scenario.security, 0), Candidate(Security(Exchange.SZ, "000002", True), 1)),
    )
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, Ledger(Decimal(10000)))
    scenario.storage = storage
    return scenario, storage


def test_confirmed_combination_alone_sends_at_a_future_tick(tmp_path: Path) -> None:
    from contracts.core import OperationAction
    from contracts.management import AutomationChange, AutomationSettings
    from pools.service import PoolService
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    config = scenario.snapshot.configuration
    assert config is not None
    combo = CombinationConfiguration("alpha", "auction_long", True, "10:00", "11:30", 10)
    app.save_pool(
        "pool-1", replace(config, combinations=(combo, replace(combo, combination_id="beta", source="morning_star")))
    )
    scenario.candidates.acquire = lambda snapshot, trading_date: replace(
        scenario.candidates.batch, source_id=snapshot.source_id
    )
    app.save_automation_settings(AutomationSettings(5, False))
    scheduler = SchedulerService(app, scenario.clock)
    scheduler.rebuild()

    def dispatch():
        scenario.clock.current += timedelta(seconds=10)
        scenario.clock.seconds += 10
        scheduler.dispatch()
        tasks = (app.run_next(), app.run_next())
        assert all(item and item.request.action == OperationAction.POOL_POLL and item.screening for item in tasks)
        return tasks

    assert all(item and not item.orders for item in dispatch())
    preview = app.automation_preview("buy", "pool-1", "alpha")
    app.automation_change(
        AutomationChange("alpha-on", "buy", True, preview.preview_token, ("pool-1",), "pool-1", "alpha")
    )
    alpha, beta = dispatch()
    assert alpha is not None and alpha.snapshot.combination_id == "alpha" and alpha.orders
    assert beta is not None and beta.snapshot.combination_id == "beta" and not beta.orders
    assert [item.security.code for item in scenario.terminal.sent] == ["000001", "000002"]
    storage.close()


def test_combination_authorization_scope_survives_only_unrelated_configuration_edits(tmp_path: Path) -> None:
    from contracts.configuration import SellingConfiguration
    from contracts.management import AutomationChange
    from pools.service import PoolService

    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    buying = config.buying
    alpha = CombinationConfiguration("alpha", "auction_long", True, "10:00", "11:30", 10)
    beta = replace(alpha, combination_id="beta", source="morning_star")
    config = replace(config, combinations=(alpha, beta), selling=SellingConfiguration(take_profit_pct=Decimal(5)))
    app.save_pool("pool-1", config)
    for side, combo in (("buy", "alpha"), ("buy", "beta"), ("sell", None)):
        preview = app.automation_preview(side, "pool-1", combo)
        app.automation_change(
            AutomationChange(f"on-{side}-{combo}", side, True, preview.preview_token, ("pool-1",), "pool-1", combo)
        )
    enabled = lambda: tuple(
        app.automation_preview(side, "pool-1", combo).enabled
        for side, combo in (("buy", "alpha"), ("buy", "beta"), ("sell", None))
    )
    config = replace(config, name="新显示名称", combinations=(replace(alpha, polling_interval_seconds=17), beta))
    app.save_pool("pool-1", config)
    assert enabled() == (True, True, True)
    config = replace(config, selling=SellingConfiguration(take_profit_pct=Decimal(6)))
    app.save_pool("pool-1", config)
    assert enabled() == (True, True, False)
    app.save_pool("pool-1", replace(config, combinations=(replace(alpha, source="gold_230"), beta)))
    assert enabled() == (False, True, False)
    app.save_pool("pool-1", config)
    assert enabled() == (False, True, False)
    app.save_pool("pool-1", replace(config, buying=replace(buying, budget_yuan=Decimal(9000))))
    assert enabled() == (False, False, False)
    app.prepare_recovery()
    assert enabled() == (False, False, False)
    storage.close()


@pytest.mark.parametrize(
    "edit", ["budget", "slots", "buy_execution", "disable", "window", "terminal_window", "cosmetic"]
)
def test_inflight_combination_send_checks_current_window_and_never_recovers_old_authority(
    tmp_path: Path, edit: str
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from contracts.management import AutomationChange, AutomationSettings
    from pools.service import PoolService
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    buying = replace(config.buying, allocation="slots", slots=2)
    combo = CombinationConfiguration("alpha", "auction_long", True, "09:30", "11:30", 10)
    config = replace(config, buying=buying, combinations=(combo,))
    scenario.candidates.batch = replace(scenario.candidates.batch, source_id=combo.source)
    app.save_pool("pool-1", config)
    app.save_automation_settings(AutomationSettings(5, False))

    def confirm(request_id: str) -> None:
        preview = app.automation_preview("buy", "pool-1", "alpha")
        app.automation_change(
            AutomationChange(request_id, "buy", True, preview.preview_token, ("pool-1",), "pool-1", "alpha")
        )

    confirm("initial")
    scheduler = SchedulerService(app, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=10)
    scenario.clock.seconds += 10
    scheduler.dispatch()
    entered, release = Event(), Event()
    account = scenario.terminal.account
    submit = scenario.terminal.submit

    def blocked_account(trading_date, *, call=None):
        entered.set()
        assert release.wait(5)
        return account(trading_date, call=call)

    def queued_submit(request, *, call=None):
        from contracts.terminal import SendEvidence, SendStatus

        entered.set()
        assert release.wait(5) and call and call.stop
        if call.stop.is_set():
            return SendEvidence(SendStatus.NOT_SENT, None, "隔离终端确认未发送。")
        return submit(request, call=call)

    if edit == "terminal_window":
        scenario.terminal.submit = queued_submit
    else:
        scenario.terminal.account = blocked_account
    with ThreadPoolExecutor(1) as executor:
        running = executor.submit(app.run_next)
        assert entered.wait(5)
        try:
            if edit in ("budget", "slots", "buy_execution", "disable"):
                changed = {
                    "budget": replace(config, buying=replace(buying, budget_yuan=Decimal(9000))),
                    "slots": replace(config, buying=replace(buying, slots=3)),
                    "buy_execution": replace(config, buying=replace(buying, buy_slippage_pct=Decimal(1))),
                    "disable": replace(config, combinations=(replace(combo, polling_enabled=False),)),
                }[edit]
                app.save_pool("pool-1", changed)
                assert not app.automation_preview("buy", "pool-1", "alpha").enabled
                app.save_pool("pool-1", config)
                confirm("fresh-authority")
            elif edit in ("window", "terminal_window"):
                app.save_pool("pool-1", replace(config, combinations=(replace(combo, polling_end="10:00"),)))
            else:
                app.save_pool(
                    "pool-1",
                    replace(config, name="新名称", combinations=(replace(combo, polling_interval_seconds=20),)),
                )
        finally:
            release.set()
        task = running.result(timeout=5)
    assert task and task.screening and task.snapshot.configuration
    assert task.snapshot.configuration.buying == buying
    assert task.snapshot.configuration.polling_end == "11:30"
    if edit == "cosmetic":
        assert [item.security.code for item in scenario.terminal.sent] == ["000001", "000002"]
    elif edit == "terminal_window":
        assert task.orders[0].send_evidence and task.orders[0].send_evidence.status.value == "not_sent"
        assert not scenario.terminal.sent
    else:
        assert task.status == TaskStatus.BLOCKED and not scenario.terminal.sent and not app.get_ledger().reservations
    storage.close()


@pytest.mark.parametrize("allocation", ["slots", "equal_cash"])
def test_authorized_combinations_share_pool_capacity_and_sell_once_per_holding_pool(
    tmp_path: Path, allocation: str
) -> None:
    from contracts.configuration import SellingConfiguration
    from contracts.core import OperationAction
    from contracts.management import AutomationChange, AutomationSettings
    from pools.service import PoolService
    from scheduler.service import SchedulerService

    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    alpha = CombinationConfiguration("alpha", "auction_long", True, "10:00", "11:30", 5)
    beta = replace(alpha, combination_id="beta", source="morning_star")
    app.save_pool(
        "pool-1",
        replace(
            config,
            combinations=(alpha, beta),
            buying=replace(
                config.buying,
                budget_yuan=Decimal(10000),
                allocation=allocation,
                slots=2 if allocation == "slots" else None,
            ),
            selling=SellingConfiguration(take_profit_pct=Decimal(5)),
        ),
    )
    holding = Holding("pool-1", scenario.security, 100, Decimal(1000), Decimal(1000))
    with storage.transaction() as transaction:
        transaction.put_ledger(replace(transaction.get_ledger(), holdings=(holding,)))
        transaction.commit()
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 100, 100),)
    )
    held, second = scenario.candidates.batch.candidates
    third = Candidate(Security(Exchange.SZ, "000003", True), 2)
    scenario.candidates.acquire = lambda snapshot, trading_date: replace(
        scenario.candidates.batch,
        source_id=snapshot.source_id,
        candidates=(held, second) if snapshot.source_id == alpha.source else (second, third),
    )
    for side, combo in (("buy", "alpha"), ("buy", "beta"), ("sell", None)):
        preview = app.automation_preview(side, "pool-1", combo)
        app.automation_change(
            AutomationChange(f"on-{side}-{combo}", side, True, preview.preview_token, ("pool-1",), "pool-1", combo)
        )
    app.save_automation_settings(AutomationSettings(5, False))
    scheduler = SchedulerService(app, scenario.clock)
    scheduler.rebuild()
    scenario.clock.current += timedelta(seconds=5)
    scenario.clock.seconds += 5
    scheduler.dispatch()
    accepted = app.get_management().tasks
    assert [item.request.action for item in accepted] == [
        OperationAction.POOL_POLL,
        OperationAction.POOL_POLL,
        OperationAction.SELL,
    ]
    assert accepted[-1].context.pool_id == "pool-1" and accepted[-1].snapshot.combination_id is None
    first, second_task = app.run_next(), app.run_next()
    assert (
        first
        and second_task
        and first.snapshot.combination_id == "alpha"
        and second_task.snapshot.combination_id == "beta"
    )
    assert [item.security.code for item in scenario.terminal.sent] == ["000002"]
    assert [(item.security.code, item.plan is not None) for item in first.buy_items] == [
        ("000001", False),
        ("000002", True),
    ]
    assert [(item.security.code, item.plan is not None) for item in second_task.buy_items] == [
        ("000002", False),
        ("000003", False),
    ]
    assert app.get_ledger().holdings == (holding,)
    app.prepare_recovery()
    assert not app.automation_preview("buy", "pool-1", "alpha").enabled
    assert not app.automation_preview("buy", "pool-1", "beta").enabled
    assert not app.automation_preview("sell", "pool-1").enabled
    assert app.run_next() is None
    assert len(app.get_ledger().reservations) == 1
    storage.close()


def test_full_batch_keeps_fixed_cash_allocation_and_atomic_order_identities(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("buy-batch", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.AWAITING_FILLS
    assert [(item.security.code, item.quantity, item.limit_price) for item in scenario.terminal.sent] == [
        ("000001", 400, Decimal(10)),
        ("000002", 400, Decimal(10)),
    ]
    assert all(isinstance(item.plan, BuyPlan) for item in progress.orders)
    assert [item.plan.allocation for item in progress.orders if isinstance(item.plan, BuyPlan)] == [
        Decimal(5000),
        Decimal(5000),
    ]
    assert len({item.order_id for item in progress.orders}) == 2
    assert [item.amount for item in app.get_ledger().reservations] == [Decimal(4005), Decimal(4005)]
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("buy-batch") == progress
    assert len(reopened.get_ledger().reservations) == 2
    reopened.close()


def test_account_position_blocks_stock_across_all_pools_without_losing_other_candidate(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 100, 100),)
    )
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None
    assert [(value.security.code, value.quantity) for value in scenario.terminal.sent] == [("000002", 900)]
    assert progress.buy_items[0].plan is None
    assert "持仓" in progress.buy_items[0].reason
    storage.close()


def test_lower_cash_before_send_does_not_shrink_or_redistribute_fixed_plan(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    account = scenario.terminal.account
    calls = 0

    def latest_account(trading_date, *, call=None):
        nonlocal calls
        calls += 1
        result = account(trading_date, call=call)
        return replace(result, available_cash=Decimal(3000)) if calls > 1 else result

    scenario.terminal.account = latest_account
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    assert [order.plan.quantity for order in progress.orders] == [400, 400]
    assert app.get_ledger().reservations == ()
    storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
@pytest.mark.parametrize("stage", [0, 1])
def test_batch_and_possible_send_commits_never_send_when_not_reliably_confirmed(
    tmp_path: Path, outcome: CommitOutcome, persist: bool, stage: int
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = buying_scenario(tmp_path)
        app = scenario.application()
        app.submit(OperationRequest("buy", "pool-1"))
        faults.fail_commit_after(stage, outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            app.run_next()
        assert scenario.terminal.sent == []
        progress = app.get_progress("buy")
        assert progress is not None
        ledger = app.get_ledger()
        assert len(progress.orders) == len(ledger.reservations)
        if progress.orders:
            assert len(progress.orders) == 2
        storage.close()
        reopened = SQLiteStorage.open(tmp_path / "data")
        scenario.storage = reopened
        rebuilt = scenario.application()
        assert rebuilt.submit(OperationRequest("buy", "pool-1")) == progress
        assert rebuilt.run_next() is None
        assert scenario.terminal.sent == []
        reopened.close()


def test_stop_before_release_keeps_possible_send_reservation_and_pause_after_reopen(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.send_gate.stop()
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.REVIEW_REQUIRED
    assert scenario.terminal.sent == []
    assert progress.orders[0].possibly_sent_at is not None
    assert len(app.get_ledger().reservations) == 2
    assert app.get_ledger().pauses[0].security == scenario.security
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_task("buy") == progress
    assert len(reopened.get_ledger().reservations) == 2
    reopened.close()


def test_receipt_save_failure_preserves_possible_fact_and_prevents_second_send(tmp_path: Path) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = buying_scenario(tmp_path)
        app = scenario.application()
        app.submit(OperationRequest("buy", "pool-1"))
        faults.fail_commit_after(2, CommitOutcome.FAILED)
        with pytest.raises(StorageUnavailable):
            app.run_next()
        progress = app.get_progress("buy")
        assert progress is not None and progress.status == TaskStatus.POSSIBLY_SENT
        assert progress.orders[0].send_evidence is None
        assert progress.orders[0].possibly_sent_at is not None
        assert len(app.get_ledger().reservations) == 2
        assert app.get_ledger().pauses
        assert len(scenario.terminal.sent) == 1
        storage.close()


def test_production_never_uses_simulated_acceptance_to_send(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    workflow = Workflow(
        storage,
        scenario.clock,
        scenario.candidates,
        scenario.screening,
        scenario.market,
        scenario.rules,
        scenario.buying,
        scenario.portfolio,
        scenario.terminal,
        scenario.acceptance,
        rule_inputs=scenario.rule_inputs,
        mode=ExecutionMode.PRODUCTION,
        send_gate=scenario.send_gate,
    )
    app = Application(storage, scenario.clock, workflow)
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    storage.close()


def test_opening_revision_after_plan_blocks_send_and_sort_keeps_source_order_for_ties(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    scenario.snapshot = replace(scenario.snapshot, configuration=replace(config, sort="open_rise_desc"))
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.commit()
    opening = scenario.market.opening
    calls = 0

    def revised_opening(request, deadline, *, refresh=False):
        nonlocal calls
        calls += 1
        value = opening(request, deadline, refresh=refresh)
        return replace(value, version="revised") if refresh else value

    scenario.market.opening = revised_opening
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    assert [order.plan.security.code for order in progress.orders] == ["000001", "000002"]
    assert all(item.opening is not None for item in progress.buy_items)
    assert [item.opening.version for item in progress.buy_items if item.opening] == ["opening-1", "opening-1"]
    assert calls == 6
    storage.close()


def test_unconfirmed_opening_has_no_candidate_price_fallback(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    config = scenario.snapshot.configuration
    assert config is not None
    scenario.snapshot = replace(scenario.snapshot, configuration=replace(config, sort="open_rise_desc"))
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.commit()
    opening = scenario.market.opening

    def unconfirmed_opening(request, deadline, *, refresh=False):
        return replace(opening(request, deadline, refresh=refresh), status=ResultStatus.UNAVAILABLE)

    scenario.market.opening = unconfirmed_opening
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert scenario.terminal.sent == []
    assert len(progress.buy_items) == 2
    assert all(item.plan is None for item in progress.buy_items)
    storage.close()


def test_other_stock_revision_stops_the_old_selection_without_sending_later_orders(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    registry = FactorRegistry()
    config = scenario.snapshot.configuration
    assert config is not None
    config = replace(config, sort="open_rise_desc")
    with storage.transaction() as transaction:
        transaction.put_configuration(
            replace(scenario.snapshot, configuration=config, selection=registry.selection_identity(config))
        )
        transaction.commit()
    today = scenario.clock.now().date()
    scenario.screening = ScreeningService(
        registry, scenario.clock, calendar_start=today - timedelta(days=10), timeout_seconds=5
    )
    opening = scenario.market.opening
    revisions = 0

    def revised_opening(request, deadline, *, refresh=False):
        nonlocal revisions
        value = opening(request, deadline, refresh=refresh)
        if refresh and request.security.code == "000002":
            revisions += 1
            if revisions == 1:
                return replace(value, percent=Decimal(2), opening=replace(value.opening, value=Decimal("10.2")))
        return value

    scenario.market.opening = revised_opening
    app = scenario.application()
    app.submit(OperationRequest("old-selection", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.BLOCKED
    assert progress.screening is not None and progress.screening.ordered is not None
    assert [item.code for item in progress.screening.ordered] == ["000001", "000002"]
    assert scenario.terminal.sent == []
    assert not app.get_ledger().reservations
    storage.close()


@pytest.mark.parametrize("change_batch", [False, True])
def test_manual_check_sends_only_the_ordered_selection_from_a_confirmed_batch(
    tmp_path: Path, change_batch: bool
) -> None:
    from contracts.core import OperationAction
    from contracts.factors import CandidateScreening, FactorVerdict, SelectionDecision, SelectionPlan, SelectionRun
    from pools.service import PoolService

    def select(run: SelectionRun) -> SelectionDecision:
        first, second, third = run.candidates
        return SelectionDecision(
            (third.security, second.security),
            (
                CandidateScreening(first.security, FactorVerdict.REJECT, (), "后置剔除，不递补。", rank=1),
                CandidateScreening(second.security, FactorVerdict.PASS, (), "入选。", rank=3),
                CandidateScreening(third.security, FactorVerdict.PASS, (), "入选。", rank=2),
            ),
        )

    registry = FactorRegistry(
        plans=(SelectionPlan("test-order", "1", "顺序测试", ("按方案排序并仅交付两只。",), select),)
    )
    scenario, storage = buying_scenario(tmp_path)
    today = scenario.clock.now().date()
    scenario.screening = ScreeningService(
        registry, scenario.clock, calendar_start=today - timedelta(days=10), timeout_seconds=5
    )
    app = scenario.application(pools=PoolService(scenario.candidates, registry))
    config = scenario.snapshot.configuration
    assert config is not None
    combo = CombinationConfiguration("alpha", "auction_long", True, "10:00", "11:30", 10, "test-order")
    first, second = scenario.candidates.batch.candidates
    third = Candidate(Security(Exchange.SZ, "000003", True), 2)
    scenario.candidates.batch = replace(
        scenario.candidates.batch, source_id=combo.source, candidates=(first, second, third)
    )
    app.save_pool("pool-1", replace(config, sort="open_rise_desc", combinations=(combo,)))
    app.submit(OperationRequest("observe", "pool-1", OperationAction.PULL_AND_SCREEN, combination_id="alpha"))
    observed = app.run_next()
    assert observed and observed.screening and observed.screening.ordered == (third.security, second.security)
    assert not scenario.terminal.sent
    if change_batch:
        scenario.candidates.batch = replace(scenario.candidates.batch, candidates=(second, first, third))
    app.submit(OperationRequest("manual-buy", "pool-1", OperationAction.BUY, combination_id="alpha"))
    task = app.run_next()
    assert (
        task
        and task.batch == observed.batch
        and task.screening
        and task.screening.ordered == observed.screening.ordered
    )
    assert [item.security.code for item in scenario.terminal.sent] == ([] if change_batch else ["000003", "000002"])
    if change_batch:
        assert task.status == TaskStatus.BLOCKED and not app.get_ledger().reservations
    storage.close()


def test_each_order_accounts_actual_principal_fee_and_fill_date_atomically(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    app.run_next()
    orders = []
    fills = []
    for index, request in enumerate(scenario.terminal.sent, 1):
        reference = ExternalOrderReference(scenario.terminal.account_id, request.order_date, f"{index:05d}")
        orders.append(OrderEvidence(reference, request.security, Side.BUY, 400, Decimal(10), 400, Decimal(3960), True))
        fills.append(
            FillEvidence(
                reference,
                request.order_date,
                f"fill-{index}",
                request.security,
                Side.BUY,
                400,
                Decimal(3960),
                Decimal(2),
            )
        )
    scenario.terminal.result = replace(scenario.terminal.result, orders=tuple(orders), fills=tuple(fills))
    progress = app.reconcile("buy")
    assert progress.status == TaskStatus.COMPLETED
    assert [order.status for order in progress.orders] == [TaskStatus.COMPLETED, TaskStatus.COMPLETED]
    ledger = app.get_ledger()
    assert ledger.cash == Decimal(2076)
    assert [(value.principal, value.cost) for value in ledger.holdings] == [(Decimal(3960), Decimal(3962))] * 2
    assert len(ledger.lots) == 2
    assert ledger.reservations == ()
    progress = app.reconcile("buy")
    assert app.get_ledger() == ledger
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_ledger() == ledger
    assert reopened.get_task("buy") == progress
    reopened.close()


@pytest.mark.parametrize(
    "code,budget,quantity",
    [
        ("000001", "2015", 200),
        ("300001", "2015", 200),
        ("688001", "2015", 201),
        ("830001", "2015", 201),
        ("000001", "1005", 100),
        ("688001", "2005", 200),
    ],
)
def test_market_step_minimum_and_fee_have_independent_fixed_quantities(
    tmp_path: Path, code: str, budget: str, quantity: int
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    exchange = Exchange.SH if code.startswith("688") else Exchange.BJ if code.startswith("830") else Exchange.SZ
    security = Security(exchange, code, True)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=(Candidate(security, 0),))
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        budget=Decimal(budget),
        configuration=replace(config, buying=replace(config.buying, budget_yuan=Decimal(budget))),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.commit()
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.AWAITING_FILLS
    assert [request.quantity for request in scenario.terminal.sent] == [quantity]
    storage.close()


def test_invalid_star_minimum_does_not_redistribute_allocation_to_second_stock(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(
        scenario.candidates.batch,
        candidates=(Candidate(Security(Exchange.SH, "688001", True), 0), Candidate(scenario.security, 1)),
    )
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        budget=Decimal(3000),
        configuration=replace(config, buying=replace(config.buying, budget_yuan=Decimal(3000))),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.commit()
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None
    assert [request.quantity for request in scenario.terminal.sent] == [100]
    assert progress.buy_items[0].plan is None
    assert isinstance(progress.orders[0].plan, BuyPlan)
    assert progress.orders[0].plan.allocation == Decimal(1500)
    storage.close()


@pytest.mark.parametrize("slippage,price", [("0.01", "10.01"), ("20", "11")])
def test_slippage_rounds_up_to_cent_and_clamps_to_native_upper_limit(tmp_path: Path, slippage: str, price: str) -> None:
    scenario, storage = buying_scenario(tmp_path)
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        configuration=replace(config, buying=replace(config.buying, buy_slippage_pct=Decimal(slippage))),
    )
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.commit()
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    app.run_next()
    assert [request.limit_price for request in scenario.terminal.sent] == [Decimal(price), Decimal(price)]
    storage.close()


def test_slots_keep_configured_fraction_and_principal_excludes_fee_and_other_pool(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    config = scenario.snapshot.configuration
    assert config is not None and config.buying is not None
    scenario.snapshot = replace(
        scenario.snapshot,
        budget=Decimal(15000),
        configuration=replace(
            config, buying=replace(config.buying, budget_yuan=Decimal(15000), allocation="slots", slots=3)
        ),
    )
    third = Security(Exchange.SZ, "000003", True)
    other = Security(Exchange.SZ, "000004", True)
    with storage.transaction() as transaction:
        ledger = transaction.get_ledger()
        transaction.put_configuration(scenario.snapshot)
        transaction.put_ledger(
            replace(
                ledger,
                holdings=(
                    Holding("pool-1", third, 400, Decimal(4505), Decimal(4500)),
                    Holding("pool-other", other, 400, Decimal(9005), Decimal(9000)),
                ),
                reservations=(
                    Reservation(
                        "other-order",
                        "other-plan",
                        "pool-other",
                        Security(Exchange.SZ, "000005", True),
                        Decimal(1005),
                        100,
                        Decimal(1000),
                        Decimal(5),
                    ),
                ),
            )
        )
        transaction.commit()
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None and progress.status == TaskStatus.AWAITING_FILLS
    assert [order.plan.allocation for order in progress.orders if isinstance(order.plan, BuyPlan)] == [
        Decimal(5000),
        Decimal(5000),
    ]
    assert [order.plan.quantity for order in progress.orders] == [400, 400]
    assert [order.plan.principal for order in progress.orders if isinstance(order.plan, BuyPlan)] == [
        Decimal(4000),
        Decimal(4000),
    ]
    storage.close()


@pytest.mark.parametrize("trigger,expected_calls", [(OperationTrigger.MANUAL, 2), (OperationTrigger.AUTOMATIC, 0)])
def test_manual_buy_works_with_automatic_authorization_disabled_but_auto_is_blocked(
    tmp_path: Path, trigger: OperationTrigger, expected_calls: int
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.snapshot = replace(scenario.snapshot, trading_enabled=False)
    with storage.transaction() as transaction:
        transaction.put_configuration(scenario.snapshot)
        transaction.commit()
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1", trigger=trigger))
    app.run_next()
    assert len(scenario.terminal.sent) == expected_calls
    storage.close()


def test_a_later_candidate_still_sends_when_first_candidate_fails_fresh_rule_inputs(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    provider = scenario.rule_inputs.get
    first_calls = 0

    def failed_input(security, trading_date):
        nonlocal first_calls
        if security == scenario.security:
            first_calls += 1
            if first_calls > 1:
                raise TimeoutError("隔离规则证据失效")
        return provider(security, trading_date)

    scenario.rule_inputs.get = failed_input
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None
    assert [(request.security.code, request.quantity) for request in scenario.terminal.sent] == [("000002", 400)]
    assert progress.orders[0].status == TaskStatus.BLOCKED
    assert len(app.get_ledger().reservations) == 1
    storage.close()


def test_slow_acceptance_cannot_send_with_expired_account_or_quote(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    evaluate = scenario.acceptance.evaluate

    def slow_acceptance(request):
        decision = evaluate(request)
        scenario.clock.current += timedelta(seconds=6)
        scenario.clock.seconds += 6
        return decision

    scenario.acceptance.evaluate = slow_acceptance
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    app.run_next()
    assert scenario.terminal.sent == []
    storage.close()


def test_saved_execution_identity_and_possible_send_evidence_cannot_be_erased(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    progress = app.run_next()
    assert progress is not None
    for changed in (
        replace(progress, orders=()),
        replace(progress, orders=(replace(progress.orders[0], possibly_sent_at=None), progress.orders[1])),
        replace(progress, orders=(replace(progress.orders[0], send_evidence=None), progress.orders[1])),
        replace(
            progress,
            orders=(
                replace(progress.orders[0], plan=replace(progress.orders[0].plan, quantity=300)),
                progress.orders[1],
            ),
        ),
    ):
        with pytest.raises(RequestConflict), storage.transaction() as transaction:
            transaction.put_task(changed)
            transaction.commit()
    assert app.get_progress("buy") == progress
    storage.close()


@pytest.mark.parametrize(
    "toml_version,identity_version", [(4, 4), (5, 5), (5, 6), (6, 5), (6, 6), (7, 7), (7, 8), (8, 7)]
)
def test_current_db_has_matching_versions_and_old_formats_are_preserved_on_rejection(
    tmp_path: Path, toml_version: int, identity_version: int
) -> None:
    scenario, storage = buying_scenario(tmp_path)
    app = scenario.application()
    app.submit(OperationRequest("buy", "pool-1"))
    app.run_next()
    storage.close()
    path = tmp_path / "data"
    configuration = path / "config.toml"
    with configuration.open("rb") as file:
        assert tomllib.load(file)["database_version"] == DATABASE_VERSION
    with sqlite3.connect(path / "trading.sqlite3") as connection:
        assert connection.execute("SELECT database_version FROM database_identity").fetchone() == (DATABASE_VERSION,)
        connection.execute("UPDATE database_identity SET database_version=?", (identity_version,))
    configuration.write_text(
        configuration.read_text(encoding="utf-8").replace(
            f"database_version = {DATABASE_VERSION}", f"database_version = {toml_version}"
        ),
        encoding="utf-8",
    )
    before = {file.name: file.read_bytes() for file in path.iterdir()}
    with pytest.raises(StorageUnavailable, match="保留原目录.*重新初始化"):
        SQLiteStorage.open(path)
    assert {file.name: file.read_bytes() for file in path.iterdir()} == before
