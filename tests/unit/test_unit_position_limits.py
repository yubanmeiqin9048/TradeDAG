from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Literal

import pytest
from tradedag_sdk.data import BookLevel, Quote, SecurityFacts
from tradedag_sdk.types import BEIJING, PositionKey, Problem, Rejected, Security

from tests.unit.test_execution import Clock, Gate, Market, Terminal
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import ReadTx
from tradedag.platform.db import DATABASE_NAME, SCHEMA_VERSION, WorkbenchDatabase
from tradedag.platform.db.tx_runtime import write_conn
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading.execution.service import ResourceCheckDemand, StagedOrder, WorkbenchExecution
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.ledger.state import LedgerState, validate_unit_config
from tradedag.trading.models import (
    BUY_SIZING_MODES,
    AccountResources,
    Batch,
    FeeRule,
    Intent,
    Pricing,
    TradeAction,
    TradeRule,
    TradeSizing,
    Unit,
    UnitConfig,
    compute_open_budget,
    default_trade_sizing,
    resolve_manual_limit_trading_date,
)

FEE_ZERO = FeeRule(D(0), D(0), D(0), D(0), D(0), D(0))
FEE_STD = FeeRule(D("0.00025"), D(5), D("0.00001"), D("0.0005"), D("0.00025"), D(5))


class _MutableClock(Clock):
    def __init__(self, at: datetime) -> None:
        self.at = at


class _DynamicMarket(Market):
    def __init__(self, clock: _MutableClock) -> None:
        super().__init__(clock)
        self.price_by_code: dict[str, D] = {}
        self.missing_codes: set[str] = set()

    def quote(self, security: Security, deadline: datetime) -> Quote:
        if security.code in self.missing_codes:
            raise Rejected(Problem("missing_input", "缺少报价"))
        base = super().quote(security, deadline)
        px = self.price_by_code.get(security.code, D(10))
        asks = tuple(BookLevel(i, px + D("0.01") * (i - 1), D(10_000)) for i in range(1, 6))
        bids = tuple(BookLevel(i, max(D("0.01"), px - D("0.01") * (i - 1)), D(10_000)) for i in range(1, 6))
        return replace(
            base,
            last=px,
            previous_close=px,
            asks=asks,
            bids=bids,
        )

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        result: dict[Security, Quote | Problem] = {}
        for sec in securities:
            try:
                result[sec] = self.quote(sec, deadline)
            except Rejected as exc:
                result[sec] = exc.problem
        return result

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        base = super().facts(security, deadline, financial=financial)
        px = self.price_by_code.get(security.code, D(10))
        return replace(base, upper_limit=px * 2, lower_limit=D("0.01"))


def _make_intent(
    clock: _MutableClock,
    unit_id: str,
    code: str,
    node_id: str,
    *,
    action: TradeAction = "buy",
    sizing: TradeSizing,
    rule: TradeRule | None = None,
    sequence: int = 1,
    batch_size: int | None = None,
) -> Intent:
    resolved_rule = rule or TradeRule(0, Pricing("ask" if action != "sell" else "bid", 1))
    return Intent(
        f"{node_id}-{unit_id}-{code}-{sequence}",
        f"res-{node_id}",
        node_id,
        sequence,
        PositionKey(unit_id, Security("SH", code)),
        action,
        sizing,
        resolved_rule,
        clock.at + timedelta(minutes=5),
        batch_size=batch_size,
    )


def _setup_workbench_execution(
    tmp_path: Path,
    *,
    now: datetime = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING),
    fee_rule: FeeRule = FEE_ZERO,
) -> tuple[WorkbenchDatabase, WorkbenchLedger, WorkbenchExecution, _DynamicMarket, _MutableClock, Gate]:
    db = replace(
        WorkbenchDatabase.initialize(tmp_path / "wb", components=ALL_SCHEMA_COMPONENTS),
        synchronous="OFF",
    )
    clock = _MutableClock(now)
    market = _DynamicMarket(clock)
    ledger = WorkbenchLedger(db, market, clock)
    ledger.set_fee_rule(fee_rule)
    gate = Gate()
    terminal = Terminal(clock, db)

    def submission_resources(tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources:
        del exclude_order_id
        live_units = ledger.units(tx, (), environment="live")
        cash = sum((max(D(0), u.cash - u.reserved_cash) for u in live_units), D(0))
        return AccountResources(None, cash, (), ())

    execution = WorkbenchExecution(
        db,
        gate,
        ledger,
        market,
        terminal,
        clock,
        account_submission_check=lambda tx, plan: None,
        submission_resources=submission_resources,
    )
    return db, ledger, execution, market, clock, gate


def test_buy_sizing_modes_convergence_and_defaults() -> None:
    assert BUY_SIZING_MODES == ("fixed_shares", "fixed_amount", "total_assets_pct", "equal_budget")
    eq_default = default_trade_sizing("buy", "equal_budget")
    assert eq_default.mode == "equal_budget"
    assert eq_default.value == ConstantValue(1.0, "percent")
    assert eq_default.scale_with_position_limit is True
    assert eq_default.reserve_for_remaining_quota is False


def test_unit_config_base_position_limit_validation_and_effective_limit() -> None:
    validate_unit_config(UnitConfig("满仓", 5))
    validate_unit_config(UnitConfig("零仓", 5, base_position_limit_pct=D(0)))
    validate_unit_config(UnitConfig("半仓", 5, base_position_limit_pct=D("0.5")))

    for invalid in (D("-0.01"), D("1.01"), D("NaN"), D("Infinity")):
        with pytest.raises(Rejected) as exc_info:
            validate_unit_config(UnitConfig("异常", 5, base_position_limit_pct=invalid))
        assert exc_info.value.problem.code == "invalid"

    day1 = date(2026, 11, 20)
    day2 = date(2026, 11, 23)
    unit = Unit(
        "u1",
        UnitConfig("主仓", 5, base_position_limit_pct=D("0.80")),
        False,
        D(100_000),
        D(0),
        0,
        (),
        daily_position_limit_pct=D("0.30"),
        daily_limit_date=day1,
    )
    assert unit.effective_position_limit_pct(day1) == D("0.30")
    assert unit.effective_position_limit_pct(day2) == D("0.80")


def test_compute_open_budget_formula_and_quote_free_extremes() -> None:
    assert compute_open_budget(D(80_000), None, D(0)) == D(0)
    assert compute_open_budget(D(80_000), None, D(1)) == D(80_000)
    assert compute_open_budget(D(80_000), None, D("0.50")) is None
    assert compute_open_budget(D(60_000), D(100_000), D("0.50")) == D(10_000)
    assert compute_open_budget(D(40_000), D(100_000), D("0.50")) == D(0)
    assert compute_open_budget(D(100_000), D(100_000), D("0.60")) == D(60_000)


def test_resolve_manual_limit_trading_date_intraday_after_close_weekend_and_unknown() -> None:
    friday = date(2026, 11, 20)
    saturday = date(2026, 11, 21)
    monday = date(2026, 11, 23)
    open_days = {friday, monday}

    def cal(day: date) -> Literal["open", "closed", "unknown"]:
        return "open" if day in open_days else "closed"

    assert resolve_manual_limit_trading_date(datetime(2026, 11, 20, 9, 15, tzinfo=BEIJING), cal) == friday
    assert resolve_manual_limit_trading_date(datetime(2026, 11, 20, 14, 59, 59, tzinfo=BEIJING), cal) == friday
    assert resolve_manual_limit_trading_date(datetime(2026, 11, 20, 15, 0, 0, tzinfo=BEIJING), cal) == monday
    assert resolve_manual_limit_trading_date(datetime(2026, 11, 21, 10, 0, 0, tzinfo=BEIJING), cal) == monday
    assert (
        resolve_manual_limit_trading_date(
            datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING),
            lambda d: "unknown" if d == friday else ("open" if d == monday else "closed"),
        )
        == monday
    )
    assert resolve_manual_limit_trading_date(
        datetime(2026, 11, 20, 15, 5, tzinfo=BEIJING),
        lambda d: "open" if d == friday + timedelta(days=30) else "closed",
    ) == friday + timedelta(days=30)
    with pytest.raises(Rejected) as exc_info:
        resolve_manual_limit_trading_date(
            datetime(2026, 11, 20, 15, 5, tzinfo=BEIJING),
            lambda _d: "closed",
        )
    assert exc_info.value.problem.code == "blocked"
    assert saturday not in open_days


def test_ledger_persistence_lazy_expiry_copy_reset_and_action_semantics(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 25
    day1 = date(2026, 11, 20)
    day2 = date(2026, 11, 23)
    day3 = date(2026, 11, 24)
    db, ledger, _execution, _market, clock, _gate = _setup_workbench_execution(
        tmp_path,
        now=datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING),
    )

    unit = ledger.create_unit(
        UnitConfig("模拟主仓", 5, base_position_limit_pct=D("0.80")),
        environment="simulated",
        initial_cash=D(100_000),
    )
    assert unit.config.base_position_limit_pct == D("0.80")
    assert unit.daily_position_limit_pct is None
    assert unit.daily_limit_date is None

    with sqlite3.connect(db.directory / DATABASE_NAME) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE wb_unit SET daily_position_limit_pct='0.5' WHERE id=?", (unit.unit_id,))

    updated = ledger.set_daily_position_limit(unit.unit_id, D("0.40"), effective_date=day1)
    assert updated.daily_position_limit_pct == D("0.40")
    assert updated.daily_limit_date == day1
    assert updated.effective_position_limit_pct(day1) == D("0.40")

    copied = ledger.copy_unit(unit.unit_id, "复制仓", "simulated", D(50_000))
    assert copied.config.base_position_limit_pct == D("0.80")
    assert copied.daily_position_limit_pct is None
    assert copied.daily_limit_date is None

    assert unit.cycle_id is not None
    reset = ledger.reset_simulation(unit.unit_id, unit.cycle_id, D(100_000))
    assert reset.config.base_position_limit_pct == D("0.80")
    assert reset.daily_position_limit_pct is None
    assert reset.daily_limit_date is None

    ledger.set_daily_position_limit(unit.unit_id, D("0.30"), effective_date=day2)
    with db.read() as tx:
        preset_unit = ledger.get_unit(tx, unit.unit_id)
    assert preset_unit.daily_position_limit_pct == D("0.30")
    assert preset_unit.daily_limit_date == day2
    assert preset_unit.effective_position_limit_pct(day1) == D("0.80")
    assert preset_unit.effective_position_limit_pct(day2) == D("0.30")

    clock.at = datetime(2026, 11, 24, 9, 35, tzinfo=BEIJING)
    with db.read() as tx:
        expired_unit = ledger.get_unit(tx, unit.unit_id)
    assert expired_unit.daily_position_limit_pct is None
    assert expired_unit.daily_limit_date is None
    assert expired_unit.effective_position_limit_pct(day3) == D("0.80")

    with db.write() as tx:
        prev, new_eff, changed = ledger.apply_position_limit_action_in_tx(
            tx,
            unit.unit_id,
            target_pct=D("0.90"),
            duration="today",
            operation="lower_only",
            trading_date=day3,
        )
        assert (prev, new_eff, changed) == (D("0.80"), D("0.80"), False)
        u_after_noop = ledger.get_unit(tx, unit.unit_id)
        assert u_after_noop.daily_position_limit_pct is None

        prev, new_eff, changed = ledger.apply_position_limit_action_in_tx(
            tx,
            unit.unit_id,
            target_pct=D("0.50"),
            duration="today",
            operation="lower_only",
            trading_date=day3,
        )
        assert (prev, new_eff, changed) == (D("0.80"), D("0.50"), True)

        prev, new_eff, changed = ledger.apply_position_limit_action_in_tx(
            tx,
            unit.unit_id,
            target_pct=D("0.35"),
            duration="persistent",
            operation="lower_only",
            trading_date=day3,
        )
        assert (prev, new_eff, changed) == (D("0.50"), D("0.35"), True)
        u_after_p_lower = ledger.get_unit(tx, unit.unit_id)
        assert u_after_p_lower.config.base_position_limit_pct == D("0.35")
        assert u_after_p_lower.daily_position_limit_pct == D("0.35")
        assert u_after_p_lower.daily_limit_date == day3

        prev, new_eff, changed = ledger.apply_position_limit_action_in_tx(
            tx,
            unit.unit_id,
            target_pct=D("0.70"),
            duration="persistent",
            operation="set",
            trading_date=day3,
        )
        assert (prev, new_eff, changed) == (D("0.35"), D("0.70"), True)
        u_after_p_set = ledger.get_unit(tx, unit.unit_id)
        assert u_after_p_set.config.base_position_limit_pct == D("0.70")
        assert u_after_p_set.daily_position_limit_pct is None
        assert u_after_p_set.daily_limit_date is None

    reopened = WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS)
    reopened_ledger = WorkbenchLedger(reopened, _market, clock)
    with reopened.read() as tx:
        persisted = reopened_ledger.get_unit(tx, unit.unit_id)
    assert persisted.config.base_position_limit_pct == D("0.70")


def test_ledger_state_parity_for_position_limits_lazy_expiry_and_reset() -> None:
    day1 = date(2026, 11, 20)
    day2 = date(2026, 11, 23)
    clock = _MutableClock(datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING))
    state = LedgerState(clock, account_fee_rule=FEE_ZERO)
    u = state.add_unit(
        UnitConfig("回测仓", 5, base_position_limit_pct=D("0.75")),
        environment="simulated",
        initial_cash=D(100_000),
    )

    assert state.apply_position_limit_action(
        u.unit_id, target_pct=D("0.90"), duration="today", operation="lower_only", trading_date=day1
    ) == (D("0.75"), D("0.75"), False)
    assert state.get_unit(u.unit_id).daily_position_limit_pct is None

    assert state.apply_position_limit_action(
        u.unit_id, target_pct=D("0.40"), duration="today", operation="lower_only", trading_date=day1
    ) == (D("0.75"), D("0.40"), True)
    assert state.get_unit(u.unit_id).effective_position_limit_pct(day1) == D("0.40")

    clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    u_day2 = state.get_unit(u.unit_id)
    assert u_day2.daily_position_limit_pct is None
    assert u_day2.daily_limit_date is None
    assert u_day2.effective_position_limit_pct(day2) == D("0.75")

    state.set_daily_position_limit(u.unit_id, D("0.20"), effective_date=day2)
    cleared = state.clear_daily_position_limit(u.unit_id)
    assert cleared.daily_position_limit_pct is None

    state.set_daily_position_limit(u.unit_id, D("0.20"), effective_date=day2)
    reset = state.reset_simulation_cycle(u.unit_id, D(100_000))
    assert reset.daily_position_limit_pct is None
    assert reset.config.base_position_limit_pct == D("0.75")


def test_planner_zero_limit_blocks_buys_quote_free_and_allows_sells_and_rebalance_down(tmp_path: Path) -> None:
    db, ledger, execution, market, clock, _gate = _setup_workbench_execution(tmp_path)
    unit = ledger.create_unit(
        UnitConfig("清仓仓", 5, base_position_limit_pct=D(0)),
        environment="simulated",
        initial_cash=D(100_000),
    )
    sec_held = Security("SH", "600001")
    sec_missing = Security("SH", "600099")
    with db.write() as tx:
        conn = write_conn(tx)
        conn.execute(
            "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?,NULL,0)",
            ("lot-1", unit.unit_id, sec_held.market, sec_held.code, None, "2026-11-19", 1000, "10000", "0"),
        )
        conn.execute(
            "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?,NULL,0)",
            ("lot-2", unit.unit_id, sec_missing.market, sec_missing.code, None, "2026-11-19", 500, "5000", "0"),
        )
    market.missing_codes.add(sec_missing.code)

    buy_fixed = _make_intent(
        clock,
        unit.unit_id,
        "600002",
        "n_buy_fixed",
        sizing=TradeSizing("fixed_shares", ConstantValue(200.0, "shares")),
        sequence=1,
    )
    buy_eq = _make_intent(
        clock,
        unit.unit_id,
        "600003",
        "n_buy_eq",
        sizing=TradeSizing("equal_budget", ConstantValue(1.0, "percent")),
        sequence=2,
    )
    buy_pct = _make_intent(
        clock,
        unit.unit_id,
        "600004",
        "n_buy_pct",
        sizing=TradeSizing("total_assets_pct", ConstantValue(0.2, "percent")),
        sequence=3,
    )
    sell_held = _make_intent(
        clock,
        unit.unit_id,
        sec_held.code,
        "n_sell",
        action="sell",
        sizing=TradeSizing("all"),
        sequence=4,
    )
    plans = execution.plan_batch(Batch("b-zero-1", "w", "r1", (buy_fixed, buy_eq, buy_pct, sell_held)))
    assert [(p.side, p.position.security.code, p.shares) for p in plans] == [("sell", "600001", 1000)]
    with db.read() as tx:
        skips = {s.intent_id: s.reason for s in execution.batch_skips_in_tx(tx, "b-zero-1")}
    for intent in (buy_fixed, buy_eq, buy_pct):
        assert "0%" in skips[intent.intent_id]

    execution.cancel_plan(plans[0].plan_id)

    reb_down = _make_intent(
        clock,
        unit.unit_id,
        sec_held.code,
        "n_reb",
        action="rebalance",
        sizing=TradeSizing("target_weight_pct", ConstantValue(0.5, "percent"), scale_with_position_limit=True),
        rule=TradeRule(0, Pricing("bid", 1)),
        sequence=1,
    )
    reb_plans = execution.plan_batch(Batch("b-zero-reb", "w", "r2", (reb_down,)))
    assert [(p.side, p.position.security.code, p.target_shares, p.shares) for p in reb_plans] == [
        ("sell", "600001", 0, 1000)
    ]


def test_planner_shared_open_budget_deduction_and_equal_weight_scaling(tmp_path: Path) -> None:
    db, ledger, execution, _market, clock, _gate = _setup_workbench_execution(tmp_path)
    unit = ledger.create_unit(
        UnitConfig("半仓单元", 5, base_position_limit_pct=D("0.50")),
        environment="simulated",
        initial_cash=D(100_000),
    )

    intents = (
        _make_intent(
            clock,
            unit.unit_id,
            "600001",
            "n_buy",
            sizing=TradeSizing("fixed_amount", ConstantValue(35_000.0, "yuan")),
            sequence=1,
        ),
        _make_intent(
            clock,
            unit.unit_id,
            "600002",
            "n_buy",
            sizing=TradeSizing("fixed_amount", ConstantValue(30_000.0, "yuan")),
            sequence=2,
        ),
        _make_intent(
            clock,
            unit.unit_id,
            "600003",
            "n_buy",
            sizing=TradeSizing("fixed_amount", ConstantValue(10_000.0, "yuan")),
            sequence=3,
        ),
    )
    plans = execution.plan_batch(Batch("b-budget-pool", "w", "r1", intents))
    by_code = {p.position.security.code: p for p in plans}
    assert set(by_code) == {"600001", "600002"}
    assert by_code["600001"].shares == 3500
    assert by_code["600002"].shares == 1500
    assert by_code["600002"].shortage_note and "总仓位上限" in by_code["600002"].shortage_note
    with db.read() as tx:
        skips = {s.intent_id: s.reason for s in execution.batch_skips_in_tx(tx, "b-budget-pool")}
    assert "总仓位上限" in skips[intents[2].intent_id]

    for p in plans:
        execution.cancel_plan(p.plan_id)

    ew_sizing = TradeSizing(
        "equal_weight_batch",
        value=ConstantValue(0.80, "percent"),
        scale_with_position_limit=False,
    )
    ew_intents = (
        _make_intent(
            clock, unit.unit_id, "600001", "n_ew", action="rebalance", sizing=ew_sizing, sequence=1, batch_size=2
        ),
        _make_intent(
            clock, unit.unit_id, "600002", "n_ew", action="rebalance", sizing=ew_sizing, sequence=2, batch_size=2
        ),
    )
    ew_plans = execution.plan_batch(Batch("b-ew-limit", "w", "r2", ew_intents))
    assert [(p.position.security.code, p.shares, p.planned_budget) for p in ew_plans] == [
        ("600001", 2500, D("25000.00")),
        ("600002", 2500, D("25000.00")),
    ]
    assert all(p.shortage_note and "总仓位上限" in p.shortage_note for p in ew_plans)


def test_execution_presubmit_atomic_checks_simulated_lowered_limit_concurrent_and_single_cap(tmp_path: Path) -> None:
    _db, ledger, execution, market, clock, _gate = _setup_workbench_execution(tmp_path)
    day = clock.at.astimezone(BEIJING).date()
    unit = ledger.create_unit(
        UnitConfig("模拟原子复核", 5, base_position_limit_pct=D(1)),
        environment="simulated",
        initial_cash=D(100_000),
    )

    p1, p2 = execution.plan_batch(
        Batch(
            "b-sim-1",
            "w",
            "r1",
            (
                _make_intent(
                    clock,
                    unit.unit_id,
                    "600001",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(3000.0, "shares")),
                    sequence=1,
                ),
                _make_intent(
                    clock,
                    unit.unit_id,
                    "600002",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(3000.0, "shares")),
                    sequence=2,
                ),
            ),
        )
    )

    ledger.set_daily_position_limit(unit.unit_id, D("0.50"), effective_date=day)
    ord1 = execution.confirm_plan(p1.plan_id)
    assert ord1.environment == "simulated"
    assert ord1.termination == "open"

    with pytest.raises(Rejected) as exc_info:
        execution.confirm_plan(p2.plan_id)
    assert exc_info.value.problem.code == "blocked"
    assert "总仓位上限" in exc_info.value.problem.message
    assert execution.get_plan(p2.plan_id).status == "invalid"

    (p3,) = execution.plan_batch(
        Batch(
            "b-sim-2",
            "w",
            "r2",
            (
                _make_intent(
                    clock,
                    unit.unit_id,
                    "600003",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(1000.0, "shares")),
                    sequence=1,
                ),
            ),
        )
    )
    ledger.set_daily_position_limit(unit.unit_id, D(0), effective_date=day)
    with pytest.raises(Rejected) as exc_zero:
        execution.confirm_plan(p3.plan_id)
    assert exc_zero.value.problem.code == "blocked"
    assert "0%" in exc_zero.value.problem.message
    assert execution.get_plan(p3.plan_id).status == "invalid"

    unit_single = ledger.create_unit(
        UnitConfig("单股复核", 5, max_single_position_pct=D("0.30"), base_position_limit_pct=D(1)),
        environment="simulated",
        initial_cash=D(100_000),
    )
    (p_single,) = execution.plan_batch(
        Batch(
            "b-sim-single",
            "w",
            "r3",
            (
                _make_intent(
                    clock,
                    unit_single.unit_id,
                    "600005",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(2500.0, "shares")),
                    sequence=1,
                ),
            ),
        )
    )
    ledger.edit_unit(
        unit_single.unit_id,
        UnitConfig("单股复核", 5, max_single_position_pct=D("0.20"), base_position_limit_pct=D(1)),
    )
    with pytest.raises(Rejected) as exc_single:
        execution.confirm_plan(p_single.plan_id)
    assert exc_single.value.problem.code == "blocked"
    assert "单股最大仓位上限" in exc_single.value.problem.message
    assert execution.get_plan(p_single.plan_id).status == "invalid"
    assert market.price_by_code == {}


def test_execution_presubmit_live_blocked_without_refresh_loop_and_preserves_adr0004(tmp_path: Path) -> None:
    db, ledger, execution, _market, clock, _gate = _setup_workbench_execution(tmp_path, fee_rule=FEE_STD)
    day = clock.at.astimezone(BEIJING).date()
    unit = ledger.create_unit(UnitConfig("实盘仓", 5, base_position_limit_pct=D(1)), environment="live")
    with db.write() as tx:
        write_conn(tx).execute("UPDATE wb_unit SET cash='100000' WHERE id=?", (unit.unit_id,))

    p1, p2 = execution.plan_batch(
        Batch(
            "b-live-1",
            "w",
            "r1",
            (
                _make_intent(
                    clock,
                    unit.unit_id,
                    "600001",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(3000.0, "shares")),
                    sequence=1,
                ),
                _make_intent(
                    clock,
                    unit.unit_id,
                    "600002",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(3000.0, "shares")),
                    sequence=2,
                ),
            ),
        )
    )

    ledger.set_daily_position_limit(unit.unit_id, D("0.50"), effective_date=day)
    staged1 = execution.attempt_stage_plan(p1.plan_id, allow_refresh=True)
    assert isinstance(staged1, StagedOrder)
    assert staged1.staged is True

    with pytest.raises(Rejected) as exc_cap:
        execution.attempt_stage_plan(p2.plan_id, allow_refresh=True)
    assert exc_cap.value.problem.code == "blocked"
    assert "总仓位上限" in exc_cap.value.problem.message
    assert execution.get_plan(p2.plan_id).status == "invalid"

    ledger.clear_daily_position_limit(unit.unit_id)
    (p_adr,) = execution.plan_batch(
        Batch(
            "b-live-adr",
            "w",
            "r2",
            (
                _make_intent(
                    clock,
                    unit.unit_id,
                    "600004",
                    "n_buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(5000.0, "shares")),
                    sequence=1,
                ),
            ),
        )
    )
    with db.write() as tx:
        write_conn(tx).execute("UPDATE wb_unit SET cash='40000' WHERE id=?", (unit.unit_id,))
    demand = execution.attempt_stage_plan(p_adr.plan_id, allow_refresh=True)
    assert isinstance(demand, ResourceCheckDemand)
    assert demand.reason.problem.code == "insufficient_assets"

    ledger.set_daily_position_limit(unit.unit_id, D(0), effective_date=day)
    with pytest.raises(Rejected) as exc_zero:
        execution.attempt_stage_plan(p_adr.plan_id, allow_refresh=True)
    assert exc_zero.value.problem.code == "blocked"
    assert "0%" in exc_zero.value.problem.message
    assert execution.get_plan(p_adr.plan_id).status == "invalid"
