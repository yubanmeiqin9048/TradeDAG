from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

from tradedag_sdk import BEIJING, Problem, Quote, Rejected, Security, Stamp

from tests.support.scenes import Clock
from tradedag.advice.models import AdviceResult
from tradedag.formula.models import (
    ConstantValue,
    FieldRefValue,
    Formulas,
    PositionContext,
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
    SubmissionPermissions,
    Unit,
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
from tradedag.workflow.graph import Step, analyze
from tradedag.workflow.models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    CancelActionOutcome,
    CompareCondition,
    Comparison,
    ComputedField,
    ComputeNode,
    ConditionGroup,
    Edge,
    Graph,
    ManualSchedule,
    Node,
    NodeResult,
    OrderScope,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitOperation,
    ResultStatus,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TriggerNode,
    WatchlistEventFacts,
)
from tradedag.workflow.nodes.common import PortDelivery

SEC_A = Security("SZ", "000001", "平安银行")
SEC_B = Security("SH", "600519", "贵州茅台")
SEC_C = Security("SZ", "000002", "万科A")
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
        change_pct=(last / Decimal("10.00") - 1) * 100,
        upper_limit=Decimal(2000),
        lower_limit=Decimal(1),
        bids=(),
        asks=(),
        book_stamp=stamp,
        high=last,
        volume_shares=Decimal(10000),
        amount=last * Decimal(10000),
        low=last,
        problems=(),
    )


class _PureMemoryRoundEnv:
    def __init__(
        self,
        quotes: Mapping[Security, Quote | Problem],
        *,
        source_outcomes: list[SourceResult | Rejected] | None = None,
    ) -> None:
        self.workflow_id = "wf-mem"
        self.run_id = "run-mem"
        self.entry_id = "trig"
        self.result_seconds = 60
        self.plan_seconds = 60
        self.clock = Clock(NOW)
        self.deadline = NOW + timedelta(minutes=5)
        self.trading_day_date = DAY
        self.cancel_stamp_source = "mem"
        self.check_trade_deadline_before_plan = False
        self.use_round_plans = True

        self.market = Mock(spec=MarketData)
        self.market.cached_name.return_value = None
        self.market.quote_many.side_effect = lambda secs, dl, *, fields: {
            sec: quotes.get(sec, Problem("missing_input", "无报价", subject=sec)) for sec in secs
        }
        self.formulas = Mock(spec=Formulas)
        self._source_outcomes = list(source_outcomes or [])
        self.settled_order: list[str] = []
        self.waiting_calls: list[str] = []
        self.finished_status: str | None = None

    def read_position_context(
        self, pos_key: PositionKey, day: date, last: Decimal | None, *, need_held_days: bool
    ) -> PositionContext:
        del pos_key, day, last, need_held_days
        raise Rejected(Problem("missing_input", "无持仓上下文"))

    def read_unit_positions(self, unit_id: str, *, as_of: date | None = None) -> tuple[Position, ...]:
        del unit_id, as_of
        return ()

    def read_unit(self, unit_id: str) -> Unit | None:
        del unit_id
        return None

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
        del day, deadline
        raise Rejected(Problem("missing_input", "未选用仓位建议插件"))

    def check_interrupt(self) -> None:
        return None

    def require_open_trading_day(self, day: date) -> None:
        del day

    def event_payload(self) -> tuple[str | None, WatchlistEventFacts | None, OrderEventFacts | None]:
        return None, None, None

    def read_source_candidates(self, plugin_id: str, strategy_id: str, day: date, deadline: datetime) -> SourceResult:
        if self._source_outcomes:
            nxt = self._source_outcomes.pop(0)
            if isinstance(nxt, Rejected):
                raise nxt
            return nxt
        return SourceResult(plugin_id, strategy_id, day, "ready", (), self.clock.now(), deadline, snapshot_id="s-empty")

    def read_watchlist_members(self, watchlist_id: str, *, now: datetime) -> tuple[WatchlistMember, ...]:
        del watchlist_id, now
        return ()

    def read_positions_for_units(self, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        del unit_ids, as_of
        return ()

    def read_units(self, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        del unit_ids
        return ()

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
        return PositionLimitActionRecord(
            unit_id=unit_id,
            environment="simulated",
            duration=duration,
            operation=operation,
            previous_effective_pct=Decimal(1),
            target_pct=target_pct,
            applied_effective_pct=target_pct,
            outcome="applied",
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
        del intents, plan_seconds
        return None

    def on_submission_problem(self, node_id: str, state: NodeResult, problem: Problem) -> NodeResult:
        del node_id, problem
        return state

    def on_trade_expired_before_plan(self, node_id: str, state: NodeResult) -> NodeResult:
        del node_id
        return state

    def on_round_finished(self, status: str, failure: Problem | None = None) -> None:
        del failure
        self.finished_status = status


def test_workflow_engine_executes_pure_memory_compute_route_sort_take_dag() -> None:
    graph = Graph(
        nodes=(
            Node("trig", 0.0, 0.0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("secs", 100.0, 0.0, True, SecuritiesNode("securities", (SEC_A, SEC_B, SEC_C))),
            Node(
                "comp",
                200.0,
                0.0,
                True,
                ComputeNode("compute", (ComputedField("px", FieldRefValue("market", "last")),)),
            ),
            Node(
                "rt",
                300.0,
                0.0,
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
                                        FieldRefValue("computed", "px"),
                                        Comparison("ge", ConstantValue(20)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                    match_mode="exclusive",
                    show_other=True,
                    show_incomputable=True,
                ),
            ),
            Node(
                "sort",
                400.0,
                0.0,
                True,
                SortNode("sort", "weighted", (SortTerm(FieldRefValue("computed", "px"), "descending", 1),)),
            ),
            Node("take", 500.0, 0.0, True, TakeNode("take", 1)),
        ),
        edges=(
            Edge("e0", "trig", "start", "secs", "start", "start"),
            Edge("e1", "secs", "out", "comp", "in", "data"),
            Edge("e2", "comp", "out", "rt", "in", "data"),
            Edge("e3", "rt", "high", "sort", "in", "data"),
            Edge("e4", "sort", "out", "take", "in", "data"),
        ),
    )
    steps = analyze(graph)
    env = _PureMemoryRoundEnv(
        {
            SEC_A: _quote(SEC_A, Decimal("12.00")),
            SEC_B: _quote(SEC_B, Decimal("1500.00")),
            SEC_C: Problem("missing_input", "停牌无报价", subject=SEC_C),
        }
    )
    states = build_initial_states(steps, run_id=env.run_id, deadline=env.deadline, snapshots={})
    outcome = WorkflowEngine(env, steps, {}, states).run()

    assert outcome.status in ("succeeded", "partial")
    assert env.finished_status == outcome.status
    assert env.settled_order == ["secs", "comp", "rt", "sort", "take"]

    rt_deliveries = {d.port_id: d for d in outcome.deliveries_by_node["rt"]}
    assert [m.security for m in rt_deliveries["high"].delivered] == [SEC_B]
    assert [m.security for m in rt_deliveries[ROUTE_OTHER_PORT_ID].delivered] == [SEC_A]
    assert [m.security for m in rt_deliveries[ROUTE_INCOMPUTABLE_PORT_ID].delivered] == [SEC_C]

    take_delivery = outcome.deliveries_by_node["take"][0]
    assert [m.security for m in take_delivery.delivered] == [SEC_B]
    assert take_delivery.delivered[0].rank == 1


def test_workflow_engine_retries_waiting_source_and_propagates_upstream_block() -> None:
    graph = Graph(
        nodes=(
            Node("trig", 0.0, 0.0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("src", 100.0, 0.0, True, SourceNode("source", "demo_src", "alpha")),
            Node("take", 200.0, 0.0, True, TakeNode("take", 2)),
        ),
        edges=(
            Edge("e0", "trig", "start", "src", "start", "start"),
            Edge("e1", "src", "out", "take", "in", "data"),
        ),
    )
    steps = analyze(graph)

    t_next = NOW + timedelta(seconds=10)
    env_retry = _PureMemoryRoundEnv(
        {},
        source_outcomes=[
            SourceResult(
                "demo_src", "alpha", DAY, "pending", (), NOW, NOW + timedelta(minutes=1), next_check_at=t_next
            ),
            SourceResult(
                "demo_src",
                "alpha",
                DAY,
                "ready",
                (SEC_A, SEC_B),
                t_next,
                t_next + timedelta(minutes=1),
                snapshot_id="snap-2",
            ),
        ],
    )
    states_retry = build_initial_states(steps, run_id=env_retry.run_id, deadline=env_retry.deadline, snapshots={})
    outcome_retry = WorkflowEngine(env_retry, steps, {}, states_retry).run()
    assert outcome_retry.status == "succeeded"
    assert env_retry.waiting_calls == ["src"]
    assert [m.security for m in outcome_retry.deliveries_by_node["take"][0].delivered] == [SEC_B, SEC_A]

    env_fail = _PureMemoryRoundEnv(
        {},
        source_outcomes=[Rejected(Problem("read_failed", "外部来源临时失败"))],
    )
    states_fail = build_initial_states(steps, run_id=env_fail.run_id, deadline=env_fail.deadline, snapshots={})
    outcome_fail = WorkflowEngine(env_fail, steps, {}, states_fail).run()
    assert outcome_fail.states["src"].status == "read_failed"
    assert outcome_fail.states["take"].status == "blocked"
