from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest
from pydantic import TypeAdapter, ValidationError

from contracts.common import PositionKey, Problem, Rejected, Security, Side
from contracts.data import BookLevel, Quote, SecurityFacts
from contracts.execution import Batch, Intent
from contracts.formulas import ConstantValue
from contracts.ledger import FeeRule, Position, UnitConfig
from contracts.runtime import ReadTx
from contracts.workflows import BUY_SIZING_MODES, Pricing, TradeAction, TradeRule, TradeSizing, default_trade_sizing
from execution_rules import WorkbenchExecution
from tests.test_execution import Books, Clock, Market, Scene


class _SizingMarket(Market):
    def __init__(self, clock: Clock, scene: _SizingScene) -> None:
        super().__init__(clock)
        self._scene = scene

    def quote(self, security: Security, deadline: datetime) -> Quote:
        if security.code in self._scene.missing_quote_codes:
            raise Rejected(Problem("missing_input", "行情缺失"))
        base = super().quote(security, deadline)
        px = self._scene.price_by_code.get(security.code)
        last_px = self._scene.last_by_code.get(security.code, px)
        if px is None and last_px is None:
            return base
        eff_px = px if px is not None else D(10)
        eff_last = last_px if last_px is not None else eff_px
        levels = tuple(BookLevel(i, eff_px + D("0.01") * (i - 1), D(5000)) for i in range(1, 6))
        bid_levels = tuple(BookLevel(i, max(D("0.01"), eff_px - D("0.01") * (i - 1)), D(5000)) for i in range(1, 6))
        return replace(
            base,
            last=eff_last,
            previous_close=eff_last,
            upper_limit=eff_px * 2,
            lower_limit=D("0.01"),
            asks=levels,
            bids=bid_levels,
        )

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        base = super().facts(security, deadline, financial=financial)
        if security.code in self._scene.suspended_codes:
            return replace(base, suspended=True)
        return base


class _ZeroFeeBooks(Books):
    def fee_rule(self, tx: ReadTx) -> FeeRule:
        return FeeRule(D(0), D(0), D(0), D(0))

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: D) -> D:
        return D(0)


class _SizingScene(Scene):
    def __init__(self, *, zero_fee: bool = False) -> None:
        super().__init__()
        self.suspended_codes: set[str] = set()
        self.missing_quote_codes: set[str] = set()
        self.price_by_code: dict[str, D] = {}
        self.last_by_code: dict[str, D] = {}
        self.market = _SizingMarket(self.clock, self)
        if zero_fee:
            self.books = _ZeroFeeBooks(record_events=True)
        self.execution = WorkbenchExecution(
            self.db,
            self.gate,
            self.books,
            self.market,
            self.terminal,
            self.clock,
            submission_resources=self.submission_resources,
            account_submission_check=lambda tx, plan: None,
        )


def _intent(
    scene: Scene,
    code: str,
    node: str,
    *,
    unit_id: str = "u",
    action: TradeAction = "buy",
    sizing: TradeSizing,
    rule: TradeRule | None = None,
    sequence: int = 1,
    sizing_value: D | None = None,
    min_delta_value: D | None = None,
    batch_size: int | None = None,
    max_buy_count: int | None = None,
) -> Intent:
    resolved_rule = rule if rule is not None else TradeRule(0, Pricing("ask", 1))
    return Intent(
        f"{node}-{unit_id}-{code}-{sequence}",
        f"res-{node}",
        node,
        sequence,
        PositionKey(unit_id, Security("SH", code)),
        action,
        sizing,
        resolved_rule,
        scene.clock.at + timedelta(minutes=3),
        sizing_value=sizing_value,
        min_delta_value=min_delta_value,
        batch_size=batch_size,
        max_buy_count=max_buy_count,
    )


def test_buy_fixed_amount_fee_inclusive_and_budget_immutable_on_suspension() -> None:
    scene = _SizingScene(zero_fee=False)
    scene.books.cash = D(20_000)
    scene.suspended_codes.add("600002")

    intents = (
        _intent(
            scene,
            "600001",
            "n_buy",
            sizing=TradeSizing("fixed_amount", value=ConstantValue(6000.0, "yuan")),
            sequence=1,
            sizing_value=D(6000),
        ),
        _intent(
            scene,
            "600002",
            "n_buy",
            sizing=TradeSizing("fixed_amount", value=ConstantValue(3000.0, "yuan")),
            sequence=2,
            sizing_value=D(3000),
        ),
        _intent(
            scene,
            "600003",
            "n_buy",
            sizing=TradeSizing("fixed_amount", value=ConstantValue(1000.0, "yuan")),
            sequence=3,
            sizing_value=D(1000),
        ),
    )
    plans = scene.execution.plan_batch(Batch("b-fixed-amt", "w", "r1", intents))
    by_code = {p.position.security.code: p for p in plans}
    assert set(by_code) == {"600001"}
    assert by_code["600001"].shares == 500
    assert by_code["600001"].planned_budget == D(6000)
    with scene.db.read() as tx:
        skips = {s.intent_id: s.reason for s in scene.execution.batch_skips_in_tx(tx, "b-fixed-amt")}
    assert "停牌" in skips[intents[1].intent_id]
    assert "预算" in skips[intents[2].intent_id] or "不足" in skips[intents[2].intent_id]


def test_buy_sizing_modes_converged_and_total_assets_pct_uses_unified_batch_baseline() -> None:
    assert BUY_SIZING_MODES == ("fixed_shares", "fixed_amount", "total_assets_pct", "equal_batch")
    ew_default = default_trade_sizing("rebalance", "equal_weight_batch")
    assert ew_default.value is not None and ew_default.value.kind == "constant" and ew_default.value.value == 1.0

    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(60_000)
    scene.books.config = UnitConfig("主仓", max_holdings=5)
    scene.books.holdings = (Position(PositionKey("u", Security("SH", "600009")), 4000, 4000, 0, D(10)),)
    (plan_assets,) = scene.execution.plan_batch(
        Batch(
            "b-assets-pct",
            "w",
            "r2",
            (
                _intent(
                    scene,
                    "600001",
                    "n_assets",
                    sizing=TradeSizing("total_assets_pct", value=ConstantValue(0.25, "percent")),
                    sequence=1,
                ),
            ),
        )
    )
    assert plan_assets.shares == 2500
    assert plan_assets.planned_budget == D(25_000)

    sizing_adapter = TypeAdapter(TradeSizing)
    for removed_mode in ("available_cash_pct", "remaining_quota"):
        with pytest.raises(ValidationError):
            sizing_adapter.validate_python({"mode": removed_mode})


def test_missing_holding_valuation_under_cap_skips_buy_and_rebalance_buy_allows_sell(monkeypatch) -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(60_000)
    scene.books.config = UnitConfig("控仓单元", max_holdings=10, max_total_position_pct=D("0.50"))
    scene.books.holdings = (
        Position(PositionKey("u", Security("SH", "600009")), 2000, 2000, 0, D(10)),
        Position(PositionKey("u", Security("SH", "600002")), 500, 500, 0, D(10)),
        Position(PositionKey("u", Security("SH", "600005")), 500, 500, 0, D(10)),
    )
    scene.missing_quote_codes.add("600009")
    base_units = scene.books.units
    monkeypatch.setattr(
        scene.books,
        "units",
        lambda tx, ids: (replace(base_units(tx, ())[0], effective_total_position_pct=D("0.50")),),
    )

    intents = (
        _intent(scene, "600001", "b_shares", sizing=TradeSizing("fixed_shares", ConstantValue(100.0, "shares"))),
        _intent(scene, "600003", "b_amt", sizing=TradeSizing("fixed_amount", ConstantValue(2000.0, "yuan"))),
        _intent(scene, "600004", "b_pct", sizing=TradeSizing("total_assets_pct", ConstantValue(0.1, "percent"))),
        _intent(scene, "600006", "b_eq", sizing=TradeSizing("equal_batch", ConstantValue(1.0, "percent"))),
        _intent(
            scene,
            "600007",
            "rb_shares",
            action="rebalance",
            sizing=TradeSizing("target_shares", ConstantValue(200.0, "shares")),
        ),
        _intent(
            scene,
            "600008",
            "rb_val",
            action="rebalance",
            sizing=TradeSizing("target_value", ConstantValue(2000.0, "yuan")),
        ),
        _intent(scene, "600002", "s_all", action="sell", sizing=TradeSizing("all")),
        _intent(
            scene,
            "600005",
            "rb_sell",
            action="rebalance",
            sizing=TradeSizing("target_shares", ConstantValue(200.0, "shares")),
        ),
    )
    plans = scene.execution.plan_batch(Batch("b-cap-missing-val", "w", "r1", intents))
    assert {(p.position.security.code, p.side, p.shares) for p in plans} == {
        ("600002", "sell", 500),
        ("600005", "sell", 300),
    }
    with scene.db.read() as tx:
        skips = {s.intent_id: s.reason for s in scene.execution.batch_skips_in_tx(tx, "b-cap-missing-val")}
    assert {i.intent_id for i in intents[:6]} == {k for k, v in skips.items() if "缺少有效估值" in v}


def test_effective_trading_mode_blocks_buys_in_reduce_only_and_all_in_paused(monkeypatch) -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(50_000)
    scene.books.config = UnitConfig("风控单元", max_holdings=10, max_total_position_pct=D("0.50"))
    scene.books.holdings = (
        Position(PositionKey("u", Security("SH", "600001")), 4000, 4000, 0, D(10)),
        Position(PositionKey("u", Security("SH", "600002")), 1000, 1000, 0, D(10)),
    )
    base_units = scene.books.units
    monkeypatch.setattr(
        scene.books,
        "units",
        lambda tx, ids: (
            replace(
                base_units(tx, ())[0],
                effective_trading_mode="reduce_only",
                effective_total_position_pct=D("0.50"),
            ),
        ),
    )

    ew = TradeSizing("equal_weight_batch", ConstantValue(1.0, "percent"))
    ro_intents = (
        _intent(scene, "600003", "b1", sizing=TradeSizing("fixed_shares", ConstantValue(100.0, "shares"))),
        _intent(scene, "600001", "rb_ew", action="rebalance", sizing=ew, sequence=1, batch_size=2),
        _intent(scene, "600002", "rb_ew", action="rebalance", sizing=ew, sequence=2, batch_size=2),
        _intent(
            scene, "600002", "s1", action="sell", sizing=TradeSizing("fixed_shares", ConstantValue(200.0, "shares"))
        ),
    )
    ro_plans = scene.execution.plan_batch(Batch("b-reduce-only", "w", "r1", ro_intents))
    assert {(p.position.security.code, p.side, p.shares) for p in ro_plans} == {
        ("600001", "sell", 1500),
        ("600002", "sell", 200),
    }
    with scene.db.read() as tx:
        skips = {s.intent_id: s.reason for s in scene.execution.batch_skips_in_tx(tx, "b-reduce-only")}
    assert "只减不增" in skips[ro_intents[0].intent_id]
    assert "只减不增" in skips[ro_intents[2].intent_id]
    for p in ro_plans:
        scene.execution.cancel_plan(p.plan_id)

    monkeypatch.setattr(
        scene.books,
        "units",
        lambda tx, ids: (replace(base_units(tx, ())[0], effective_trading_mode="paused"),),
    )
    paused_intents = (
        _intent(scene, "600003", "b2", sizing=TradeSizing("fixed_shares", ConstantValue(100.0, "shares"))),
        _intent(scene, "600001", "s2", action="sell", sizing=TradeSizing("all")),
    )
    assert scene.execution.plan_batch(Batch("b-paused", "w", "r2", paused_intents)) == ()
    with scene.db.read() as tx:
        paused_skips = {s.intent_id: s.reason for s in scene.execution.batch_skips_in_tx(tx, "b-paused")}
    assert all("暂停委托" in paused_skips[i.intent_id] for i in paused_intents)


def test_missing_holding_valuation_blocks_total_asset_planning_instead_of_using_cost_price() -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(60_000)
    held_security = Security("SH", "600009")
    scene.books.holdings = (Position(PositionKey("u", held_security), 4000, 4000, 0, D(10)),)
    scene.missing_quote_codes.add(held_security.code)
    intent = _intent(
        scene,
        "600001",
        "n_assets",
        sizing=TradeSizing("total_assets_pct", value=ConstantValue(0.25, "percent")),
    )

    threshold = _intent(
        scene,
        "600002",
        "threshold",
        action="rebalance",
        sizing=TradeSizing(
            "target_shares",
            ConstantValue(float(100), "shares"),
            min_delta=ConstantValue(0.01, "percent"),
            min_delta_unit="weight_pct",
        ),
    )
    independent = _intent(
        scene, "600003", "fixed", sizing=TradeSizing("fixed_shares", ConstantValue(float(100), "shares"))
    )
    plans = scene.execution.plan_batch(Batch("b-no-valuation", "w", "r1", (intent, threshold, independent)))

    assert [(plan.position, plan.shares) for plan in plans] == [(independent.position, 100)]
    with scene.db.read() as tx:
        skips = scene.execution.batch_skips_in_tx(tx, "b-no-valuation")
    assert {skip.intent_id for skip in skips if "缺少有效估值" in skip.reason} == {
        intent.intent_id,
        threshold.intent_id,
    }


def test_missing_valuation_blocks_capped_increases_but_not_independent_sales() -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.config = UnitConfig("主仓", 5, max_single_position_pct=D("0.50"))
    scene.books.cash = D(60_000)
    scene.books.holdings = tuple(
        Position(PositionKey("u", Security("SH", code)), 500, 500, 0, D(10)) for code in ("600002", "600009")
    )
    scene.missing_quote_codes.add("600009")
    buy = _intent(scene, "600001", "buy", sizing=TradeSizing("fixed_shares", ConstantValue(float(100), "shares")))
    sell = _intent(scene, "600002", "sell", action="sell", sizing=TradeSizing("all"))
    increase = _intent(
        scene,
        "600003",
        "rebalance",
        action="rebalance",
        sizing=TradeSizing("target_shares", ConstantValue(float(100), "shares")),
    )
    plans = scene.execution.plan_batch(Batch("capped", "w", "r", (buy, sell, increase)))

    assert [(plan.side, plan.shares) for plan in plans] == [("sell", 500)]
    with scene.db.read() as tx:
        skips = scene.execution.batch_skips_in_tx(tx, "capped")
    assert {skip.intent_id for skip in skips if "缺少有效估值" in skip.reason} == {buy.intent_id, increase.intent_id}


def test_buy_equal_batch_splits_incrementable_budget_under_cap_and_full_cap(monkeypatch) -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(100_000)
    scene.books.holdings = (Position(PositionKey("u", Security("SH", "600009")), 2000, 2000, 0, D(10)),)
    scene.books.config = UnitConfig("主仓", max_holdings=5, max_total_position_pct=D("0.50"))
    base_units = scene.books.units

    def capped_units(tx, ids):
        (one,) = base_units(tx, ())
        return (replace(one, effective_total_position_pct=D("0.50")),)

    monkeypatch.setattr(scene.books, "units", capped_units)
    eq_intents = (
        _intent(
            scene,
            "600001",
            "n_eq",
            sizing=TradeSizing("equal_batch", value=ConstantValue(0.8, "percent")),
            sequence=1,
        ),
        _intent(
            scene,
            "600002",
            "n_eq",
            sizing=TradeSizing("equal_batch", value=ConstantValue(0.8, "percent")),
            sequence=2,
        ),
    )
    eq_plans = scene.execution.plan_batch(Batch("b-eq-cap", "w", "r1", eq_intents))
    assert [(p.position.security.code, p.shares, p.planned_budget) for p in eq_plans] == [
        ("600001", 1600, D(16_000)),
        ("600002", 1600, D(16_000)),
    ]
    for p in eq_plans:
        scene.execution.cancel_plan(p.plan_id)

    monkeypatch.setattr(scene.books, "units", base_units)
    scene.books.config = UnitConfig("主仓", max_holdings=5)
    scene.missing_quote_codes.add("600009")
    full_plans = scene.execution.plan_batch(Batch("b-eq-full", "w", "r2", eq_intents))
    assert [(p.position.security.code, p.shares, p.planned_budget) for p in full_plans] == [
        ("600001", 4000, D(40_000)),
        ("600002", 4000, D(40_000)),
    ]


def test_rebalance_equal_weight_batch_scales_by_effective_total_position_pct(monkeypatch) -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(60_000)
    scene.books.holdings = (Position(PositionKey("u", Security("SH", "600009")), 4000, 4000, 0, D(10)),)
    scene.books.config = UnitConfig("调仓单元", max_holdings=5, max_total_position_pct=D("0.80"))
    base_units = scene.books.units

    def capped_units(tx, ids):
        (one,) = base_units(tx, ())
        return (replace(one, effective_total_position_pct=D("0.80")),)

    monkeypatch.setattr(scene.books, "units", capped_units)
    sizing = TradeSizing("equal_weight_batch", value=ConstantValue(1.0, "percent"))
    intents = (
        _intent(scene, "600001", "n_ew", action="rebalance", sizing=sizing, sequence=1, batch_size=2),
        _intent(scene, "600002", "n_ew", action="rebalance", sizing=sizing, sequence=2, batch_size=2),
    )
    plans = scene.execution.plan_batch(Batch("b-ew-cap", "w", "r1", intents))
    by_code = {p.position.security.code: p for p in plans}
    assert set(by_code) == {"600001", "600002"}
    assert by_code["600001"].shares == 2000
    assert by_code["600002"].shares == 2000


def test_sell_fixed_amount_position_pct_sellable_pct_and_oddlot() -> None:
    scene = _SizingScene(zero_fee=False)
    pos = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(pos, 1000, 400, 600, D(10)),)

    (plan_amt,) = scene.execution.plan_batch(
        Batch(
            "b-sell-amt",
            "w",
            "r1",
            (
                _intent(
                    scene,
                    "600001",
                    "n_sell",
                    action="sell",
                    sizing=TradeSizing("fixed_amount", value=ConstantValue(3000.0, "yuan")),
                    rule=TradeRule(0, Pricing("bid", 1)),
                ),
            ),
        )
    )
    assert plan_amt.shares == 300
    assert plan_amt.estimated_fee > 0
    scene.execution.cancel_plan(plan_amt.plan_id)

    (plan_pos_be,) = scene.execution.plan_batch(
        Batch(
            "b-sell-pos-be",
            "w",
            "r2",
            (
                _intent(
                    scene,
                    "600001",
                    "n_sell",
                    action="sell",
                    sizing=TradeSizing("position_pct", value=ConstantValue(0.5, "percent")),
                    rule=TradeRule(0, Pricing("bid", 1), shortage_policy="best_effort"),
                ),
            ),
        )
    )
    assert plan_pos_be.shares == 400
    assert plan_pos_be.shortage_note and "400" in plan_pos_be.shortage_note
    scene.execution.cancel_plan(plan_pos_be.plan_id)

    assert (
        scene.execution.plan_batch(
            Batch(
                "b-sell-pos-skip",
                "w",
                "r3",
                (
                    _intent(
                        scene,
                        "600001",
                        "n_sell",
                        action="sell",
                        sizing=TradeSizing("position_pct", value=ConstantValue(0.5, "percent")),
                        rule=TradeRule(0, Pricing("bid", 1), shortage_policy="skip"),
                    ),
                ),
            )
        )
        == ()
    )

    (plan_sellable,) = scene.execution.plan_batch(
        Batch(
            "b-sell-able",
            "w",
            "r4",
            (
                _intent(
                    scene,
                    "600001",
                    "n_sell",
                    action="sell",
                    sizing=TradeSizing("sellable_pct", value=ConstantValue(0.5, "percent")),
                    rule=TradeRule(0, Pricing("bid", 1)),
                ),
            ),
        )
    )
    assert plan_sellable.shares == 200
    scene.execution.cancel_plan(plan_sellable.plan_id)

    scene.books.holdings = (Position(pos, 350, 350, 0, D(10)),)
    (plan_350,) = scene.execution.plan_batch(
        Batch(
            "b-reb-350",
            "w",
            "r5",
            (
                _intent(
                    scene,
                    "600001",
                    "n_reb",
                    action="rebalance",
                    sizing=TradeSizing("target_shares", value=ConstantValue(200.0, "shares")),
                    rule=TradeRule(0, Pricing("bid", 1)),
                ),
            ),
        )
    )
    assert plan_350.shares == 100
    scene.execution.cancel_plan(plan_350.plan_id)

    scene.books.holdings = (Position(pos, 50, 50, 0, D(10)),)
    (plan_odd,) = scene.execution.plan_batch(
        Batch(
            "b-odd",
            "w",
            "r6",
            (
                _intent(
                    scene,
                    "600001",
                    "n_sell",
                    action="sell",
                    sizing=TradeSizing("all"),
                    rule=TradeRule(0, Pricing("bid", 1)),
                ),
            ),
        )
    )
    assert plan_odd.shares == 50


def test_rebalance_valuation_direction_and_min_delta_full_delta_trigger() -> None:
    scene = _SizingScene(zero_fee=True)
    scene.last_by_code["600001"] = D(10)
    scene.price_by_code["600001"] = D(11)
    scene.books.cash = D(100_000)
    pos1 = PositionKey("u", Security("SH", "600001"))
    pos_outside = PositionKey("u", Security("SH", "600099"))
    scene.books.holdings = (
        Position(pos1, 1000, 1000, 0, D(10)),
        Position(pos_outside, 1000, 1000, 0, D(10)),
    )
    (plan_val,) = scene.execution.plan_batch(
        Batch(
            "b-reb-val",
            "w",
            "r1",
            (
                _intent(
                    scene,
                    "600001",
                    "n_reb",
                    action="rebalance",
                    sizing=TradeSizing("target_value", value=ConstantValue(15_000.0, "yuan")),
                    rule=TradeRule(0, Pricing("ask", 1)),
                ),
            ),
        )
    )
    assert (plan_val.side, plan_val.target_shares, plan_val.shares) == ("buy", 1500, 500)
    scene.execution.cancel_plan(plan_val.plan_id)

    scene.price_by_code["600001"] = D(10)
    scene.last_by_code["600001"] = D(10)
    scene.books.cash = D(157_000)
    scene.books.holdings = (Position(pos1, 4300, 4300, 0, D(10)),)
    (plan_full,) = scene.execution.plan_batch(
        Batch(
            "b-min-delta-hit",
            "w",
            "r2",
            (
                _intent(
                    scene,
                    "600001",
                    "n_reb",
                    action="rebalance",
                    sizing=TradeSizing(
                        "target_weight_pct",
                        value=ConstantValue(0.20, "percent"),
                        min_delta=ConstantValue(0.01, "percent"),
                        min_delta_unit="weight_pct",
                    ),
                    rule=TradeRule(0, Pricing("bid", 1)),
                ),
            ),
        )
    )
    assert (plan_full.side, plan_full.target_shares, plan_full.delta_shares, plan_full.shares) == (
        "sell",
        4000,
        -300,
        300,
    )
    scene.execution.cancel_plan(plan_full.plan_id)

    scene.books.cash = D(159_000)
    scene.books.holdings = (Position(pos1, 4100, 4100, 0, D(10)),)
    assert (
        scene.execution.plan_batch(
            Batch(
                "b-min-delta-miss",
                "w",
                "r3",
                (
                    _intent(
                        scene,
                        "600001",
                        "n_reb",
                        action="rebalance",
                        sizing=TradeSizing(
                            "target_weight_pct",
                            value=ConstantValue(0.20, "percent"),
                            min_delta=ConstantValue(0.01, "percent"),
                            min_delta_unit="weight_pct",
                        ),
                        rule=TradeRule(0, Pricing("bid", 1)),
                    ),
                ),
            )
        )
        == ()
    )
    with scene.db.read() as tx:
        (skip,) = scene.execution.batch_skips_in_tx(tx, "b-min-delta-miss")
    assert "最小调整阈值" in skip.reason

    assert (
        scene.execution.plan_batch(
            Batch(
                "b-dir-buy-only",
                "w",
                "r4",
                (
                    _intent(
                        scene,
                        "600001",
                        "n_reb",
                        action="rebalance",
                        sizing=TradeSizing(
                            "target_shares", value=ConstantValue(3000.0, "shares"), direction="buy_only"
                        ),
                        rule=TradeRule(0, Pricing("bid", 1)),
                    ),
                ),
            )
        )
        == ()
    )
    assert (
        scene.execution.plan_batch(
            Batch(
                "b-dir-sell-only",
                "w",
                "r5",
                (
                    _intent(
                        scene,
                        "600001",
                        "n_reb",
                        action="rebalance",
                        sizing=TradeSizing(
                            "target_shares", value=ConstantValue(5000.0, "shares"), direction="sell_only"
                        ),
                        rule=TradeRule(0, Pricing("ask", 1)),
                    ),
                ),
            )
        )
        == ()
    )


def test_rebalance_equal_weight_batch_proportional_scale_down_30k_10k_with_20k() -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(20_000)
    scene.books.config = UnitConfig("调仓单元", max_holdings=5)
    scene.books.holdings = (
        Position(PositionKey("u", Security("SH", "600001")), 1000, 1000, 0, D(10)),
        Position(PositionKey("u", Security("SH", "600002")), 3000, 3000, 0, D(10)),
        Position(PositionKey("u", Security("SH", "600099")), 4000, 4000, 0, D(10)),
    )
    sizing = TradeSizing("equal_weight_batch", value=ConstantValue(0.80, "percent"))
    intents = (
        _intent(scene, "600001", "n_ew", action="rebalance", sizing=sizing, sequence=1, batch_size=2),
        _intent(scene, "600002", "n_ew", action="rebalance", sizing=sizing, sequence=2, batch_size=2),
    )
    plans = scene.execution.plan_batch(Batch("b-ew-scale", "w", "r1", intents))
    by_code = {p.position.security.code: p for p in plans}
    assert set(by_code) == {"600001", "600002"}
    assert by_code["600001"].shares == 1500
    assert by_code["600001"].planned_budget == D("15000.00")
    assert by_code["600001"].shortage_note and "1500" in by_code["600001"].shortage_note
    assert by_code["600002"].shares == 500
    assert by_code["600002"].planned_budget == D("5000.00")
    assert by_code["600002"].shortage_note and "500" in by_code["600002"].shortage_note


def test_max_buy_count_planning_backfill_and_no_backfill_after_cancel() -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(100_000)
    scene.books.config = UnitConfig("主仓", max_holdings=10)
    scene.books.holdings = (Position(PositionKey("u", Security("SH", "600001")), 100, 100, 0, D(10)),)
    scene.suspended_codes.add("600002")

    sizing = TradeSizing("fixed_shares", value=ConstantValue(200.0, "shares"))
    intents = tuple(
        _intent(scene, code, "n_buy", sizing=sizing, sequence=idx, max_buy_count=3)
        for idx, code in enumerate(("600001", "600002", "600003", "600004", "600005"), 1)
    )
    plans = scene.execution.plan_batch(Batch("b-limit", "w", "r1", intents))
    assert [p.position.security.code for p in plans] == ["600001", "600003", "600004"]
    with scene.db.read() as tx:
        skips = {s.intent_id: s.reason for s in scene.execution.batch_skips_in_tx(tx, "b-limit")}
    assert "停牌" in skips[intents[1].intent_id]
    assert "最多买入 3 只" in skips[intents[4].intent_id]

    scene.execution.cancel_plan(plans[0].plan_id)
    with scene.db.read() as tx:
        all_plans = scene.execution.store.list_plans(tx)
    assert [p.position.security.code for p in all_plans] == ["600001", "600003", "600004"]


def test_max_buy_count_backfills_past_unaffordable_and_isolates_per_node_and_unit(monkeypatch) -> None:
    scene = _SizingScene(zero_fee=True)
    scene.books.cash = D(2500)
    scene.books.config = UnitConfig("主仓", max_holdings=10)
    scene.price_by_code["600002"] = D(100)
    sizing = TradeSizing("fixed_shares", value=ConstantValue(100.0, "shares"))
    intents = tuple(
        _intent(scene, code, "n_buy", sizing=sizing, sequence=idx, max_buy_count=2)
        for idx, code in enumerate(("600001", "600002", "600003", "600004"), 1)
    )
    plans = scene.execution.plan_batch(Batch("b-unafford-backfill", "w", "r1", intents))
    assert [p.position.security.code for p in plans] == ["600001", "600003"]
    with scene.db.read() as tx:
        skips = {s.intent_id: s.reason for s in scene.execution.batch_skips_in_tx(tx, "b-unafford-backfill")}
    assert "不足" in skips[intents[1].intent_id]
    assert "最多买入 2 只" in skips[intents[3].intent_id]

    for p in plans:
        scene.execution.cancel_plan(p.plan_id)

    scene.books.cash = D(100_000)
    scene.price_by_code.clear()
    base_units = scene.books.units

    def two_units(tx, ids):
        (one,) = base_units(tx, ())
        res = (
            replace(one, unit_id="u1", environment="simulated", cycle_id="c1", config=UnitConfig("模拟1", 10)),
            replace(one, unit_id="u2", environment="simulated", cycle_id="c2", config=UnitConfig("模拟2", 10)),
        )
        return tuple(u for u in res if not ids or u.unit_id in ids)

    monkeypatch.setattr(scene.books, "units", two_units)
    multi_intents = (
        _intent(scene, "600001", "n_a", unit_id="u1", sizing=sizing, sequence=1, max_buy_count=1),
        _intent(scene, "600002", "n_a", unit_id="u1", sizing=sizing, sequence=2, max_buy_count=1),
        _intent(scene, "600001", "n_a", unit_id="u2", sizing=sizing, sequence=1, max_buy_count=1),
        _intent(scene, "600003", "n_b", unit_id="u1", sizing=sizing, sequence=1, max_buy_count=1),
    )
    multi_plans = scene.execution.plan_batch(Batch("b-iso", "w", "r2", multi_intents))
    assert {(p.position.unit_id, p.main_node_id, p.position.security.code) for p in multi_plans} == {
        ("u1", "n_a", "600001"),
        ("u2", "n_a", "600001"),
        ("u1", "n_b", "600003"),
    }
