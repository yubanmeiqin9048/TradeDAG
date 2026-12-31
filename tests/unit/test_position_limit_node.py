from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from unittest.mock import Mock

import pytest
from tradedag_sdk import BEIJING, Problem, Quote, Rejected, Security, Stamp

from tests.support.scenes import Clock
from tradedag.advice.models import AdviceResult
from tradedag.formula.models import (
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConstantValue,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    Formulas,
    FormulaUse,
    KlineInput,
    PositionContext,
    SetStatValue,
)
from tradedag.kernel.types import PositionKey, Side
from tradedag.market.models import MarketData
from tradedag.sources.models import SourceResult
from tradedag.trading.models import (
    FillRecord,
    Intent,
    OpenOrderSnapshot,
    OrderEventFacts,
    Position,
    Pricing,
    SubmissionPermissions,
    TradeRule,
    TradeSizing,
    Unit,
    UnitConfig,
)
from tradedag.watchlist.models import (
    WatchlistDiff,
    WatchlistMember,
    WatchlistSkippedMember,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
)
from tradedag.workflow.condition_history import RouteGatingInput
from tradedag.workflow.engine import WorkflowEngine, build_initial_states
from tradedag.workflow.fields import (
    ADVICE_FIELD_SPECS,
    FIELD_REGISTRY,
    UNIT_FIELD_SPECS,
    available_fields,
    evaluate_field_ref,
)
from tradedag.workflow.graph import Step, analyze, unit_ids, uses
from tradedag.workflow.models import (
    CancelActionOutcome,
    Edge,
    Graph,
    ManualSchedule,
    Member,
    Node,
    NodeResult,
    OrderScope,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitNode,
    PositionLimitOperation,
    PositionsNode,
    ResultStatus,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    TradeNode,
    TriggerNode,
    WatchlistEventFacts,
)
from tradedag.workflow.nodes.common import BatchEvaluator, Evidence, PortDelivery, RoundCache

SEC_A = Security("SZ", "000001", "平安银行")
SEC_B = Security("SH", "600519", "贵州茅台")
IDX_300 = Security("SH", "000300", "沪深300")
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
DAY = date(2026, 11, 20)


def _quote(sec: Security, last: Decimal) -> Quote:
    stamp = Stamp(f"q-{sec.code}", NOW, NOW, DAY, "mem")
    return Quote(
        security=sec,
        stamp=stamp,
        last=last,
        open=last,
        previous_close=Decimal("10.00"),
        change_rate=last / Decimal("10.00") - 1,
        bids=(),
        asks=(),
        book_stamp=stamp,
        high=last,
        volume_shares=Decimal(10000),
        amount=last * Decimal(10000),
        low=last,
        problems=(),
    )


def _make_unit(
    unit_id: str,
    *,
    cash: Decimal = Decimal(100000),
    reserved_cash: Decimal = Decimal(0),
    base_limit: Decimal = Decimal(1),
    daily_limit: Decimal | None = None,
    daily_date: date | None = None,
) -> Unit:
    return Unit(
        unit_id=unit_id,
        config=UnitConfig(unit_id, 5, base_position_limit_pct=base_limit),
        archived=False,
        cash=cash,
        reserved_cash=reserved_cash,
        occupied_holding_quota=0,
        blockers=(),
        environment="simulated",
        daily_position_limit_pct=daily_limit,
        daily_limit_date=daily_date,
    )


class _MemRoundEnv:
    def __init__(
        self,
        *,
        units: dict[str, Unit] | None = None,
        positions: dict[str, tuple[Position, ...]] | None = None,
        quotes: Mapping[Security, Quote | Problem] | None = None,
        advice_outcomes: list[AdviceResult | Rejected] | None = None,
    ) -> None:
        self.workflow_id = "wf-pl"
        self.run_id = "run-pl"
        self.entry_id = "trig"
        self.result_seconds = 60
        self.plan_seconds = 60
        self.clock = Clock(NOW)
        self.deadline = NOW + timedelta(minutes=5)
        self.trading_day_date = DAY
        self.cancel_stamp_source = "mem"
        self.check_trade_deadline_before_plan = False
        self.use_round_plans = False

        self.units_map: dict[str, Unit] = dict(units or {})
        self.positions_map: dict[str, tuple[Position, ...]] = dict(positions or {})
        self.quote_calls: int = 0

        def _quote_many(
            secs: Sequence[Security], dl: datetime, *, fields: Sequence[str]
        ) -> dict[Security, Quote | Problem]:
            del dl, fields
            self.quote_calls += 1
            return {sec: (quotes or {}).get(sec, Problem("missing_input", "无报价", subject=sec)) for sec in secs}

        self.market = Mock(spec=MarketData)
        self.market.cached_name.return_value = None
        self.market.quote_many.side_effect = _quote_many
        self.formulas = Mock(spec=Formulas)
        self._advice_outcomes = list(advice_outcomes or [])
        self.advice_calls = 0
        self.settled_order: list[str] = []
        self.waiting_calls: list[str] = []
        self.trade_batches: list[tuple[Intent, ...]] = []
        self.trade_seen_limits: list[Decimal] = []

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext:
        del pos_key, day, last, need_held_days
        raise Rejected(Problem("missing_input", "无持仓上下文"))

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]:
        del as_of
        return self.positions_map.get(unit_id, ())

    def read_unit(self, unit_id: str) -> Unit | None:
        return self.units_map.get(unit_id)

    def read_unit_day_start(self, unit_id: str, *, as_of: date) -> dict[PositionKey, int]:
        del unit_id, as_of
        return {}

    def read_unit_trade_fills(self, unit: Unit) -> tuple[FillRecord, ...]:
        del unit
        return ()

    def read_unit_open_orders(self, unit: Unit) -> tuple[OpenOrderSnapshot, ...]:
        del unit
        return ()

    def read_position_advice(self, day: date, deadline: datetime) -> AdviceResult:
        self.advice_calls += 1
        if self._advice_outcomes:
            nxt = self._advice_outcomes.pop(0)
            if isinstance(nxt, Rejected):
                raise nxt
            return nxt
        return AdviceResult(
            status="complete",
            plugin_id="adv-mem",
            trading_date=day,
            position_pct=Decimal("0.6"),
            snapshot_id="adv-snap-1",
            received_at=self.clock.now(),
            available_at=self.clock.now(),
            cutoff=deadline,
        )

    def check_interrupt(self) -> None:
        return None

    def require_open_trading_day(self, day: date) -> None:
        del day

    def event_payload(self) -> tuple[str | None, WatchlistEventFacts | None, OrderEventFacts | None]:
        return None, None, None

    def read_source_candidates(self, plugin_id: str, strategy_id: str, day: date, deadline: datetime) -> SourceResult:
        return SourceResult(
            plugin_id, strategy_id, day, "complete", (), self.clock.now(), deadline, snapshot_id="s-empty"
        )

    def read_watchlist_members(self, watchlist_id: str, *, now: datetime) -> tuple[WatchlistMember, ...]:
        del watchlist_id, now
        return ()

    def read_positions_for_units(self, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        del as_of
        out: list[Position] = []
        for uid in unit_ids:
            out.extend(self.positions_map.get(uid, ()))
        return tuple(out)

    def read_units(self, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        return tuple(self.units_map[u] for u in unit_ids if u in self.units_map)

    def list_open_orders(
        self, unit_ids: tuple[str, ...], *, workflow_id: str | None, side: Side | None
    ) -> tuple[OpenOrderSnapshot, ...]:
        del unit_ids, workflow_id, side
        return ()

    def write_watchlist(
        self,
        node_id: str,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        *,
        update_existing: bool,
        skipped: Sequence[WatchlistSkippedMember],
        now: datetime,
        deadline: datetime,
    ) -> tuple[WatchlistDiff, str]:
        del node_id, watchlist_id, operation, entries, update_existing, skipped, now, deadline
        raise NotImplementedError

    def prepare_cancel_permissions(self, node_id: str, now: datetime) -> SubmissionPermissions | None:
        del node_id, now
        return None

    def cancel_order(
        self,
        node_id: str,
        scope: OrderScope,
        order: OpenOrderSnapshot,
        *,
        perms: SubmissionPermissions | None,
        now: datetime,
        wait_seconds: float,
    ) -> tuple[CancelActionOutcome, str | None]:
        del node_id, scope, order, perms, now, wait_seconds
        return "confirmed", None

    def apply_position_limit(
        self,
        node_id: str,
        unit_id: str,
        *,
        target_pct: Decimal,
        duration: PositionLimitDuration,
        operation: PositionLimitOperation,
        trading_date: date,
        now: datetime,
    ) -> PositionLimitActionRecord:
        del node_id, now
        unit = self.units_map[unit_id]
        prev = unit.effective_position_limit_pct(trading_date)
        if duration == "today":
            applied = target_pct if operation == "set" else min(prev, target_pct)
            changed = unit.daily_position_limit_pct != applied or unit.daily_limit_date != trading_date
            if changed:
                self.units_map[unit_id] = replace(unit, daily_position_limit_pct=applied, daily_limit_date=trading_date)
        else:
            applied = target_pct if operation == "set" else min(unit.config.base_position_limit_pct, target_pct)
            changed = applied != unit.config.base_position_limit_pct or unit.daily_position_limit_pct is not None
            self.units_map[unit_id] = replace(
                unit,
                config=replace(unit.config, base_position_limit_pct=applied),
                daily_position_limit_pct=None,
                daily_limit_date=None,
            )
        return PositionLimitActionRecord(
            unit_id=unit_id,
            environment=unit.environment,
            duration=duration,
            operation=operation,
            previous_effective_pct=prev,
            target_pct=target_pct,
            applied_effective_pct=applied,
            outcome="applied" if changed else "unchanged",
        )

    def classify_rejected(self, step: Step, exc: Rejected) -> ResultStatus:
        del step
        if exc.problem.code == "timeout":
            return "timed_out"
        if exc.problem.code == "read_failed":
            return "read_failed"
        return "failed"

    def on_step_running(self, step: Step, state: NodeResult) -> None:
        del step, state

    def on_step_waiting(
        self,
        step: Step,
        state: NodeResult,
        outcome: SourceResult | AdviceResult,
        wait_until: datetime,
        wait_reason: str,
    ) -> tuple[NodeResult, bool]:
        del outcome, wait_until, wait_reason
        self.waiting_calls.append(step.node.node_id)
        return state, True

    def on_step_idle_wait(self, next_wakeup: datetime) -> None:
        self.clock.at = next_wakeup

    def on_step_settled(
        self,
        step: Step,
        state: NodeResult,
        deliveries: dict[str, PortDelivery] | None,
        *,
        gating: RouteGatingInput | None,
        fingerprints: Mapping[str, str],
        interrupt_route: RouteNode | None,
    ) -> tuple[NodeResult, dict[str, PortDelivery] | None]:
        del gating, fingerprints, interrupt_route
        self.settled_order.append(step.node.node_id)
        return state, deliveries

    def on_trade_batch(self, intents: tuple[Intent, ...], *, plan_seconds: int) -> Problem | None:
        del plan_seconds
        self.trade_batches.append(intents)
        for intent in intents:
            u = self.units_map.get(intent.position.unit_id)
            if u is not None:
                self.trade_seen_limits.append(u.effective_position_limit_pct(self.trading_day_date))
        return None

    def on_submission_problem(self, node_id: str, state: NodeResult, problem: Problem) -> NodeResult:
        del node_id, problem
        return state

    def on_trade_expired_before_plan(self, node_id: str, state: NodeResult) -> NodeResult:
        del node_id
        return state

    def on_round_finished(self, status: str, failure: Problem | None = None) -> None:
        del status, failure


def test_unit_and_advice_fields_valuation_and_quote_skip() -> None:
    assert ("advice", "position_pct") in FIELD_REGISTRY
    assert {s.field for s in ADVICE_FIELD_SPECS} == {"position_pct"}
    assert {"position_limit_pct", "position_ratio", "open_budget"} <= {s.field for s in UNIT_FIELD_SPECS}

    pos = Position(
        PositionKey("u1", SEC_A), shares=2000, sellable_shares=2000, reserved_shares=0, cost_price=Decimal(10)
    )
    member = Member(PositionKey("u1", SEC_A), (), (), None, None, None, 2000, unit_ids=("u1",))

    env_full = _MemRoundEnv(
        units={"u1": _make_unit("u1", cash=Decimal(80000), base_limit=Decimal(1))},
        positions={"u1": (pos,)},
        quotes={SEC_A: _quote(SEC_A, Decimal(10))},
    )
    ev_full = BatchEvaluator(
        env_full, "n1", (member,), RoundCache(), Evidence(NOW + timedelta(minutes=1)), 60, lambda: None
    )
    res_lim = evaluate_field_ref(
        ev_full, FieldRefValue("unit", "position_limit_pct"), (member,), rank_data_backed=True, local_computed={}
    )
    res_bud = evaluate_field_ref(
        ev_full, FieldRefValue("unit", "open_budget"), (member,), rank_data_backed=True, local_computed={}
    )
    assert res_lim[member.subject].value == pytest.approx(1.0)
    assert res_bud[member.subject].value == pytest.approx(80000.0)
    assert env_full.quote_calls == 0

    env_zero = _MemRoundEnv(
        units={"u1": _make_unit("u1", cash=Decimal(80000), base_limit=Decimal(0))},
        positions={"u1": (pos,)},
        quotes={SEC_A: _quote(SEC_A, Decimal(10))},
    )
    ev_zero = BatchEvaluator(
        env_zero, "n1", (member,), RoundCache(), Evidence(NOW + timedelta(minutes=1)), 60, lambda: None
    )
    res_bud0 = evaluate_field_ref(
        ev_zero, FieldRefValue("unit", "open_budget"), (member,), rank_data_backed=True, local_computed={}
    )
    assert res_bud0[member.subject].value == pytest.approx(0.0)
    assert env_zero.quote_calls == 0

    env_mid = _MemRoundEnv(
        units={"u1": _make_unit("u1", cash=Decimal(80000), reserved_cash=Decimal(10000), base_limit=Decimal("0.5"))},
        positions={"u1": (pos,)},
        quotes={SEC_A: _quote(SEC_A, Decimal(10))},
    )
    ev_mid = BatchEvaluator(
        env_mid, "n1", (member,), RoundCache(), Evidence(NOW + timedelta(minutes=1)), 60, lambda: None
    )
    res_ratio = evaluate_field_ref(
        ev_mid, FieldRefValue("unit", "position_ratio"), (member,), rank_data_backed=True, local_computed={}
    )
    res_bud_mid = evaluate_field_ref(
        ev_mid, FieldRefValue("unit", "open_budget"), (member,), rank_data_backed=True, local_computed={}
    )
    assert env_mid.quote_calls == 1
    assert res_ratio[member.subject].value == pytest.approx(0.3)
    assert res_bud_mid[member.subject].value == pytest.approx(20000.0)

    env_empty = _MemRoundEnv(units={"u1": _make_unit("u1", cash=Decimal(0), base_limit=Decimal("0.5"))})
    ev_empty = BatchEvaluator(
        env_empty, "n1", (member,), RoundCache(), Evidence(NOW + timedelta(minutes=1)), 60, lambda: None
    )
    res_ratio0 = evaluate_field_ref(
        ev_empty, FieldRefValue("unit", "position_ratio"), (member,), rank_data_backed=True, local_computed={}
    )
    assert res_ratio0[member.subject].value == pytest.approx(0.0)


def test_position_limit_graph_validation_rules() -> None:
    trig = Node("t", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))
    secs = Node("s", 100, 0, True, SecuritiesNode("securities", (SEC_A,)))

    both_edges = Graph(
        nodes=(trig, secs, Node("pl", 200, 0, True, PositionLimitNode(unit_scope="fixed", unit_ids=("u1",)))),
        edges=(
            Edge("e1", "t", "start", "s", "start", "start"),
            Edge("e2", "t", "start", "pl", "start", "start"),
            Edge("e3", "s", "out", "pl", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as exc:
        analyze(both_edges)
    assert "不能同时连接启动连线和触发集合连线" in exc.value.problem.message

    no_in_inherit = Graph(
        nodes=(trig, Node("pl", 100, 0, True, PositionLimitNode(unit_scope="inherit"))),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(no_in_inherit)

    no_in_set_stat = Graph(
        nodes=(
            trig,
            Node(
                "pl", 100, 0, True, PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=SetStatValue("count"))
            ),
        ),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(no_in_set_stat)

    no_in_unbound_market = Graph(
        nodes=(
            trig,
            Node(
                "pl",
                100,
                0,
                True,
                PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=FieldRefValue("market", "last")),
            ),
        ),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(no_in_unbound_market)

    no_in_unbound_expr = Graph(
        nodes=(
            trig,
            Node(
                "pl",
                100,
                0,
                True,
                PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=ExpressionValue("CLOSE / 10")),
            ),
        ),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(no_in_unbound_expr)

    no_in_const_oob = Graph(
        nodes=(
            trig,
            Node(
                "pl",
                100,
                0,
                True,
                PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=ConstantValue(1.2, "percent")),
            ),
        ),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(no_in_const_oob)

    advice_with_security = Graph(
        nodes=(
            trig,
            Node(
                "pl",
                100,
                0,
                True,
                PositionLimitNode(
                    unit_scope="fixed",
                    unit_ids=("u1",),
                    value=FieldRefValue("advice", "position_pct", security=IDX_300),
                ),
            ),
        ),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(advice_with_security)

    advice_with_fixed_unit = Graph(
        nodes=(
            trig,
            Node(
                "pl",
                100,
                0,
                True,
                PositionLimitNode(
                    unit_scope="fixed",
                    unit_ids=("u1",),
                    value=FieldRefValue("advice", "position_pct", unit_scope="fixed", unit_id="u1"),
                ),
            ),
        ),
        edges=(Edge("e1", "t", "start", "pl", "start", "start"),),
    )
    with pytest.raises(Rejected):
        analyze(advice_with_fixed_unit)

    valid_no_in = Graph(
        nodes=(
            trig,
            Node(
                "pl1",
                100,
                0,
                True,
                PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=FieldRefValue("advice", "position_pct")),
            ),
            Node(
                "pl2",
                100,
                100,
                True,
                PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=ExpressionValue("外部建议仓位 * 0.8")),
            ),
            Node(
                "pl3",
                100,
                200,
                True,
                PositionLimitNode(
                    unit_scope="fixed",
                    unit_ids=("u1",),
                    value=FieldRefValue("unit", "position_limit_pct", unit_scope="current"),
                ),
            ),
            Node(
                "pl4",
                100,
                300,
                True,
                PositionLimitNode(
                    unit_scope="fixed",
                    unit_ids=("u1",),
                    value=FieldRefValue("market", "change_rate", security=IDX_300),
                ),
            ),
        ),
        edges=(
            Edge("e1", "t", "start", "pl1", "start", "start"),
            Edge("e2", "t", "start", "pl2", "start", "start"),
            Edge("e3", "t", "start", "pl3", "start", "start"),
            Edge("e4", "t", "start", "pl4", "start", "start"),
        ),
    )
    steps = analyze(valid_no_in)
    assert len(steps) == 4
    assert unit_ids(valid_no_in.nodes[1].config) == ("u1",)

    avail = available_fields(valid_no_in, "pl1")
    avail_ns = {f.namespace for f in avail}
    assert {"advice", "unit", "market"} <= avail_ns
    assert "position" not in avail_ns

    pl_formula = PositionLimitNode(
        unit_scope="fixed",
        unit_ids=("u1",),
        value=FormulaOutputValue(FormulaUse("f1", ("out",), {}, KlineInput("day", "none", False, 60), IDX_300), "out"),
    )
    assert len(uses(pl_formula)) == 1

    valid_with_in = Graph(
        nodes=(
            trig,
            Node("pos", 100, 0, True, PositionsNode("positions", ("u1",))),
            Node(
                "pl_in",
                200,
                0,
                True,
                PositionLimitNode(
                    unit_scope="inherit",
                    value=SetStatValue(
                        "match_ratio",
                        condition=ConditionGroup(
                            "all",
                            (
                                CompareCondition(
                                    FieldRefValue("market", "change_rate"),
                                    Comparison("gt", ConstantValue(0.0, "percent")),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        ),
        edges=(
            Edge("e1", "t", "start", "pos", "start", "start"),
            Edge("e2", "pos", "out", "pl_in", "in", "data"),
        ),
    )
    assert len(analyze(valid_with_in)) == 2

    incomp_to_pl = Graph(
        nodes=(
            trig,
            secs,
            Node(
                "rt",
                200,
                0,
                True,
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "r1",
                            "条件",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FieldRefValue("market", "last"),
                                        Comparison("gt", ConstantValue(10.0, "yuan")),
                                    ),
                                ),
                            ),
                        ),
                    ),
                    show_incomputable=True,
                ),
            ),
            Node("pl", 300, 0, True, PositionLimitNode(unit_scope="fixed", unit_ids=("u1",))),
        ),
        edges=(
            Edge("e1", "t", "start", "s", "start", "start"),
            Edge("e2", "s", "out", "rt", "in", "data"),
            Edge("e3", "rt", "incomputable", "pl", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as exc_incomp:
        analyze(incomp_to_pl)
    assert "不可计算出口成员" in exc_incomp.value.problem.message


def test_trade_node_sizing_validation_migrated() -> None:
    trig = Node("t", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))
    secs = Node("s", 100, 0, True, SecuritiesNode("securities", (SEC_A,)))

    def _trade_graph(sizing: TradeSizing) -> Graph:
        return Graph(
            nodes=(
                trig,
                secs,
                Node(
                    "buy",
                    200,
                    0,
                    True,
                    TradeNode(
                        "trade",
                        "buy",
                        "fixed",
                        ("u1",),
                        sizing,
                        TradeRule(0, Pricing("value", value=FieldRefValue("market", "last"))),
                    ),
                ),
            ),
            edges=(
                Edge("e1", "t", "start", "s", "start", "start"),
                Edge("e2", "s", "out", "buy", "in", "data"),
            ),
        )

    assert (
        len(
            analyze(
                _trade_graph(
                    TradeSizing("equal_budget", ConstantValue(0.8, "percent"), reserve_for_remaining_quota=True)
                )
            )
        )
        == 2
    )

    with pytest.raises(Rejected):
        analyze(_trade_graph(TradeSizing("equal_budget", ConstantValue(0.0, "percent"))))

    with pytest.raises(Rejected):
        analyze(
            _trade_graph(TradeSizing("fixed_shares", ConstantValue(100.0, "shares"), reserve_for_remaining_quota=True))
        )

    with pytest.raises(Rejected):
        analyze(
            _trade_graph(TradeSizing("equal_budget", ConstantValue(1.0, "percent"), scale_with_position_limit=False))
        )

    with pytest.raises(Rejected):
        analyze(_trade_graph(TradeSizing(cast(Any, "equal_batch"), ConstantValue(0.5, "percent"))))


def test_engine_executes_position_limit_before_trade_and_handles_pending_advice() -> None:
    trig = Node("trig", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))
    secs = Node("secs", 100, 0, True, SecuritiesNode("securities", (SEC_A,)))
    trade = Node(
        "buy",
        200,
        0,
        True,
        TradeNode(
            "trade",
            "buy",
            "fixed",
            ("u1",),
            TradeSizing("equal_budget", ConstantValue(1.0, "percent")),
            TradeRule(0, Pricing("value", value=ConstantValue(10.0, "yuan"))),
        ),
    )
    pl = Node(
        "pl",
        100,
        150,
        True,
        PositionLimitNode(
            unit_scope="fixed",
            unit_ids=("u1",),
            duration="today",
            operation="set",
            value=FieldRefValue("advice", "position_pct"),
        ),
    )
    graph = Graph(
        nodes=(trig, secs, trade, pl),
        edges=(
            Edge("e1", "trig", "start", "secs", "start", "start"),
            Edge("e2", "secs", "out", "buy", "in", "data"),
            Edge("e3", "trig", "start", "pl", "start", "start"),
        ),
    )
    steps = analyze(graph)
    env = _MemRoundEnv(
        units={"u1": _make_unit("u1", base_limit=Decimal(1))},
        advice_outcomes=[
            AdviceResult(
                status="pending",
                plugin_id="adv-mem",
                trading_date=DAY,
                position_pct=None,
                snapshot_id=None,
                received_at=NOW,
                next_check_at=NOW + timedelta(seconds=30),
                cutoff=NOW + timedelta(minutes=2),
            ),
            AdviceResult(
                status="complete",
                plugin_id="adv-mem",
                trading_date=DAY,
                position_pct=Decimal("0.4"),
                snapshot_id="snap-40",
                received_at=NOW + timedelta(seconds=30),
                available_at=NOW + timedelta(seconds=30),
                cutoff=NOW + timedelta(minutes=2),
            ),
        ],
    )
    states = build_initial_states(steps, run_id=env.run_id, deadline=env.deadline, snapshots={})
    outcome = WorkflowEngine(env, steps, {}, states).run()
    assert outcome.status == "succeeded"
    assert env.waiting_calls == ["pl"]
    assert env.settled_order.index("pl") < env.settled_order.index("buy")
    assert env.trade_seen_limits == [Decimal("0.4")]
    assert len(outcome.states["pl"].position_limit_actions) == 1
    action = outcome.states["pl"].position_limit_actions[0]
    assert action.outcome == "applied"
    assert action.previous_effective_pct == Decimal(1)
    assert action.applied_effective_pct == Decimal("0.4")


def test_position_limit_skips_when_in_set_empty_and_rejects_oob_runtime_value() -> None:
    trig = Node("trig", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))
    secs = Node("secs", 100, 0, True, SecuritiesNode("securities", (SEC_A,)))
    route = Node(
        "rt",
        200,
        0,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "high",
                    "高价",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FieldRefValue("market", "last"),
                                Comparison("gt", ConstantValue(999.0, "yuan")),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    pl_empty = Node(
        "pl", 300, 0, True, PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=ConstantValue(0.2, "percent"))
    )
    graph_empty = Graph(
        nodes=(trig, secs, route, pl_empty),
        edges=(
            Edge("e1", "trig", "start", "secs", "start", "start"),
            Edge("e2", "secs", "out", "rt", "in", "data"),
            Edge("e3", "rt", "high", "pl", "in", "data"),
        ),
    )
    steps_empty = analyze(graph_empty)
    env_empty = _MemRoundEnv(
        units={"u1": _make_unit("u1", base_limit=Decimal(1))},
        quotes={SEC_A: _quote(SEC_A, Decimal(10))},
    )
    states_empty = build_initial_states(steps_empty, run_id=env_empty.run_id, deadline=env_empty.deadline, snapshots={})
    out_empty = WorkflowEngine(env_empty, steps_empty, {}, states_empty).run()
    assert out_empty.status == "succeeded"
    assert out_empty.states["pl"].status == "succeeded"
    assert out_empty.states["pl"].position_limit_actions == ()
    assert env_empty.units_map["u1"].effective_position_limit_pct(DAY) == Decimal(1)

    pl_oob = Node(
        "pl_oob",
        100,
        0,
        True,
        PositionLimitNode(unit_scope="fixed", unit_ids=("u1",), value=ExpressionValue("外部建议仓位 * 2")),
    )
    graph_oob = Graph(
        nodes=(trig, pl_oob),
        edges=(Edge("e1", "trig", "start", "pl_oob", "start", "start"),),
    )
    steps_oob = analyze(graph_oob)
    env_oob = _MemRoundEnv(
        units={"u1": _make_unit("u1", base_limit=Decimal(1))},
        advice_outcomes=[
            AdviceResult(
                status="complete",
                plugin_id="adv-mem",
                trading_date=DAY,
                position_pct=Decimal("0.8"),
                snapshot_id="s80",
                received_at=NOW,
                available_at=NOW,
                cutoff=NOW + timedelta(minutes=2),
            )
        ],
    )
    states_oob = build_initial_states(steps_oob, run_id=env_oob.run_id, deadline=env_oob.deadline, snapshots={})
    out_oob = WorkflowEngine(env_oob, steps_oob, {}, states_oob).run()
    assert out_oob.states["pl_oob"].status == "failed"
    assert out_oob.states["pl_oob"].problem is not None
    assert "目标总仓位比例须在 0% 到 100% 之间" in out_oob.states["pl_oob"].problem.message


def test_position_limit_clears_round_plans_cache_for_downstream_identical_routes() -> None:
    trig = Node("trig", 0, 0, True, TriggerNode("trigger", "手动", ManualSchedule("manual")))
    secs = Node("secs", 100, 0, True, SecuritiesNode("securities", (SEC_A,)))
    route_cfg = RouteNode(
        "route",
        (
            RouteRule(
                "high_limit",
                "高仓位上限",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FieldRefValue("unit", "position_limit_pct", unit_scope="fixed", unit_id="u1"),
                            Comparison("gt", ConstantValue(0.5, "percent")),
                        ),
                    ),
                ),
            ),
        ),
    )
    rt_before = Node("rt_before", 200, 0, True, route_cfg)
    pl = Node(
        "pl",
        300,
        0,
        True,
        PositionLimitNode(
            unit_scope="fixed",
            unit_ids=("u1",),
            duration="today",
            operation="set",
            value=ConstantValue(0.2, "percent"),
        ),
    )
    rt_after = Node("rt_after", 200, 150, True, route_cfg)
    buy = Node(
        "buy",
        300,
        150,
        True,
        TradeNode(
            "trade",
            "buy",
            "fixed",
            ("u1",),
            TradeSizing("equal_budget", ConstantValue(1.0, "percent")),
            TradeRule(0, Pricing("value", value=ConstantValue(10.0, "yuan"))),
        ),
    )
    graph = Graph(
        nodes=(trig, secs, rt_before, pl, rt_after, buy),
        edges=(
            Edge("e1", "trig", "start", "secs", "start", "start"),
            Edge("e2", "secs", "out", "rt_before", "in", "data"),
            Edge("e3", "rt_before", "high_limit", "pl", "in", "data"),
            Edge("e4", "secs", "out", "rt_after", "in", "data"),
            Edge("e5", "rt_after", "high_limit", "buy", "in", "data"),
        ),
    )
    steps = analyze(graph)
    env = _MemRoundEnv(
        units={"u1": _make_unit("u1", base_limit=Decimal("0.8"))},
        quotes={SEC_A: _quote(SEC_A, Decimal(10))},
    )
    env.use_round_plans = True
    states = build_initial_states(steps, run_id=env.run_id, deadline=env.deadline, snapshots={})
    outcome = WorkflowEngine(env, steps, {}, states).run()

    assert outcome.status == "succeeded"
    assert outcome.states["rt_before"].ports[0].total == 1
    assert outcome.states["pl"].position_limit_actions[0].applied_effective_pct == Decimal("0.2")
    assert outcome.states["rt_after"].ports[0].total == 0
    assert env.trade_batches == []
