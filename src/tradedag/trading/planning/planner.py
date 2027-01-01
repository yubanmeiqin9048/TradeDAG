"""
单账户同轮收拢、统一目标仓位换算、全量资金分配与对称优先级裁决。
行情读取在事务外，规划读取同一事务中的最新单元资源，并同时支持事务化 WorkbenchLedger 与纯内存 LedgerState。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from threading import Lock
from typing import Literal
from uuid import uuid4

from pydantic_core import to_jsonable_python
from tradedag_sdk.data import Quote, SecurityFacts
from tradedag_sdk.types import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Side

from tradedag.formula.models import ConstantValue
from tradedag.kernel.rules import CENT
from tradedag.kernel.tx import ReadTx, UnitOfWork, WriteTx
from tradedag.kernel.types import deadline_after
from tradedag.market.models import MarketData
from tradedag.trading.ledger.state import LedgerState
from tradedag.trading.models import (
    BOOK_PRICING_MODES,
    Batch,
    DryRunPreviewSkip,
    FeeRule,
    Intent,
    Ledger,
    Plan,
    PlanningDecision,
    PlanningStore,
    Position,
    PricingSourceKind,
    SubmissionGate,
    SubmissionPermissions,
    TradeAction,
    TradeRule,
    TradingEnvironment,
    TradingTerminal,
    Unit,
    compute_open_budget,
)
from tradedag.trading.rules import (
    PriceResolution,
    allows_same_day_sale,
    buy_quantity,
    legal_buy_shares,
    max_affordable_buy_shares,
    phase_end,
    price_at,
    quantity_rule,
    resolve_buy_shares,
    resolve_sell_shares,
)

EXPIRED_REASON = "固定计划已过期"
PLANNED_REASON = "已规划"
MISSING_VALUATION = "持仓缺少有效估值，无法确定单元总资产"
_ZERO_POSITION_LIMIT_REASON = "单元当前生效总仓位上限为 0%（仅允许卖出）"
_LIMIT_SHORTAGE = "受单元当前生效总仓位上限约束，可开仓预算不足，按策略跳过"
_LIMIT_MINIMUM = "受单元当前生效总仓位上限约束，可开仓预算不足以买入最低申报数量"
_LIMIT_ALLOCATION = "受单元当前生效总仓位上限约束，可开仓预算不足以分配买入预算"
POSITION_LIMIT_SKIP_REASONS = frozenset(
    {_ZERO_POSITION_LIMIT_REASON, _LIMIT_SHORTAGE, _LIMIT_MINIMUM, _LIMIT_ALLOCATION}
)
type ConflictScope = tuple[Literal["live"]] | tuple[Literal["simulated"], str]

_ACTION_LABEL: dict[TradeAction, str] = {
    "buy": "买入",
    "sell": "卖出",
    "rebalance": "调仓",
}
_SIDE_LABEL: dict[Side, str] = {
    "buy": "买入",
    "sell": "卖出",
}
_TOTAL_ASSET_SIZING_MODES = frozenset({"total_assets_pct", "target_weight_pct", "equal_weight_batch"})
_PLANNER_FACT_FIELDS = (
    "name",
    "ordinary_a_share",
    "exchange_traded_etf",
    "t_plus_zero",
    "st",
    "suspended",
    "upper_limit",
    "lower_limit",
)
_PLANNER_QUOTE_FIELDS = ("last", "open", "previous_close")
_PLANNER_VALUATION_QUOTE_FIELDS = ("last", "previous_close")


class _LedgerStateAdapter:
    def __init__(self, state: LedgerState) -> None:
        self._state = state

    def units(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...],
        *,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Unit, ...]:
        del tx
        return self._state.units(unit_ids, environment=environment)

    def positions(
        self,
        tx: ReadTx,
        unit_ids: tuple[str, ...],
        *,
        as_of: date | None = None,
    ) -> tuple[Position, ...]:
        del tx
        return self._state.positions(unit_ids, as_of=as_of)

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        del tx
        return self._state.fee_rule()

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: Decimal, security: Security) -> Decimal:
        return self._state.cumulative_fee(rule, side, amount, security)


def _opposite_side(side: Side) -> Side:
    return "buy" if side == "sell" else "sell"


def _conflict_scope(unit_id: str, environment: TradingEnvironment | None) -> ConflictScope:
    return ("live",) if environment == "live" else ("simulated", unit_id)


def _execution_key(rule: TradeRule) -> tuple[object, ...]:
    pricing_key = json.dumps(to_jsonable_python(rule.pricing), sort_keys=True, separators=(",", ":"))
    return (
        pricing_key,
        rule.confirmation,
        rule.shortage_policy,
    )


def _valuation_price(quote: Quote | None) -> Decimal | None:
    if quote is None:
        return None
    if quote.last is not None and quote.last.is_finite() and quote.last > 0:
        return quote.last
    if quote.previous_close is not None and quote.previous_close.is_finite() and quote.previous_close > 0:
        return quote.previous_close
    return None


def _resolve_sizing_decimal(intent: Intent) -> Decimal | None:
    if intent.sizing_value is not None:
        return intent.sizing_value if intent.sizing_value.is_finite() else None
    spec = intent.sizing.value
    if isinstance(spec, ConstantValue) and not isinstance(spec.value, bool) and isfinite(spec.value):
        return Decimal(str(spec.value))
    return None


def _resolve_min_delta_decimal(intent: Intent) -> Decimal | None:
    if intent.min_delta_value is not None:
        return intent.min_delta_value if intent.min_delta_value.is_finite() else None
    spec = intent.sizing.min_delta
    if isinstance(spec, ConstantValue) and not isinstance(spec.value, bool) and isfinite(spec.value):
        return Decimal(str(spec.value))
    return None


def _describe_intent(intent: Intent, target_shares: int) -> str:
    return f"{intent.node_id}（{_ACTION_LABEL[intent.action]}→目标 {target_shares} 股）"


def _decorate_position_limit_reason(
    skip_reason: str | None,
    shortage_note: str | None,
    *,
    limited_by_position_cap: bool,
) -> tuple[str | None, str | None]:
    if not limited_by_position_cap:
        return skip_reason, shortage_note
    if skip_reason == "可用资金不足，按策略跳过":
        skip_reason = _LIMIT_SHORTAGE
    elif skip_reason == "可用资金不足以买入最低申报数量":
        skip_reason = _LIMIT_MINIMUM
    if shortage_note is not None and "可用资金不足" in shortage_note:
        shortage_note = shortage_note.replace("可用资金不足", "受单元当前生效总仓位上限约束，可开仓预算不足")
    return skip_reason, shortage_note


@dataclass(frozen=True)
class _UnitBaseline:
    unit: Unit
    available_cash: Decimal
    total_assets: Decimal | None
    remaining_holding_quota: int
    fee_rule: FeeRule
    effective_position_limit_pct: Decimal
    open_budget: Decimal | None


@dataclass(frozen=True)
class _ConvertedIntent:
    intent: Intent
    current_shares: int
    target_shares: int
    delta_shares: int
    desired_shares: int
    side: Side | None
    price: Decimal
    val_price: Decimal | None
    input_ids: tuple[str, ...]
    pricing_source_kind: PricingSourceKind = "realtime"
    pricing_observed_at: datetime | None = None
    planned_budget: Decimal | None = None
    no_trade_reason: str | None = None
    same_day_sellable: bool = False

    @property
    def signature(self) -> tuple[int, tuple[object, ...]]:
        return (self.target_shares, _execution_key(self.intent.rule))


@dataclass(frozen=True)
class _UnitCandidate:
    position: PositionKey
    unit: Unit
    baseline: _UnitBaseline
    scope: ConflictScope
    sources: tuple[Intent, ...]
    main: Intent
    current_shares: int
    target_shares: int
    delta_shares: int
    desired_shares: int
    side: Side
    price: Decimal
    val_price: Decimal | None
    input_ids: tuple[str, ...]
    pricing_source_kind: PricingSourceKind
    pricing_observed_at: datetime | None
    fee_rule: FeeRule
    deadline: datetime
    deadline_reason: str
    order_shares: int
    replacing_plan: Plan | None = None
    planned_budget: Decimal | None = None
    shortage_note: str | None = None
    same_day_sellable: bool = False


@dataclass
class _PlanSink:
    write_tx: WriteTx | None
    preview_skips: list[DryRunPreviewSkip] | None = None


class Planner:
    """
    计算固定计划，不预占资产。每实例绑定一个账户工作队列，按统一目标仓位、批次基准与显式优先级对称裁决。
    同时支持事务化 Ledger 与纯内存 LedgerState。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        gate: SubmissionGate,
        ledger: Ledger | LedgerState,
        market: MarketData,
        clock: Clock,
        *,
        planning_store: PlanningStore,
        terminal: TradingTerminal | None = None,
        allow_book_approximation: bool = False,
        on_book_approximation: Callable[[], None] | None = None,
        allow_optional_limits: bool = False,
        discrete_backtest: bool = False,
    ) -> None:
        self.uow = uow
        self.gate = gate
        self._raw_ledger = ledger
        self._ledger_view: Ledger | _LedgerStateAdapter = (
            _LedgerStateAdapter(ledger) if isinstance(ledger, LedgerState) else ledger
        )
        self.market = market
        self.terminal = terminal
        self.clock = clock
        self._planning_store = planning_store
        self._allow_book_approximation = allow_book_approximation
        self._on_book_approximation = on_book_approximation
        self._allow_optional_limits = allow_optional_limits
        self._discrete_backtest = discrete_backtest
        self._account_plan_lock = Lock()

    def plan(self, batch: Batch) -> tuple[Plan, ...]:
        """
        为单批意图生成并持久化固定交易计划（不预占资产）。
        """
        with self._account_plan_lock:
            return self._plan(batch)

    def preview_plan(self, batch: Batch) -> tuple[tuple[Plan, ...], tuple[DryRunPreviewSkip, ...]]:
        """
        试运行模式规划：复用正式裁决与换算逻辑，只读不落盘并返回预览计划与跳过原因。
        """
        with self._account_plan_lock:
            return self._preview_plan(batch)

    def _market_inputs(self, security: Security, deadline: datetime) -> tuple[Quote, SecurityFacts]:
        if self.market.trading_day(self.clock.now().astimezone(BEIJING).date()) != "open":
            raise Rejected(Problem("blocked", "未确认当前为交易日"))
        return self.market.quote(security, deadline), self.market.facts(security, deadline)

    def _fetch_quotes_for_deadline(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
    ) -> dict[Security, Quote | Problem]:
        if not securities:
            return {}
        try:
            fetched = self.market.quote_many(securities, deadline, fields=fields)
        except Rejected as exc:
            if len(securities) == 1:
                return {securities[0]: exc.problem}
            out: dict[Security, Quote | Problem] = {}
            for sec in securities:
                try:
                    out[sec] = self.market.quote(sec, deadline)
                except Rejected as item_exc:
                    out[sec] = item_exc.problem
            return out
        return {sec: fetched.get(sec, Problem("missing_input", "缺少行情依据", subject=sec)) for sec in securities}

    def _fetch_facts_for_deadline(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
    ) -> dict[Security, SecurityFacts | Problem]:
        if not securities:
            return {}
        try:
            fetched = self.market.facts_many(securities, deadline, fields=_PLANNER_FACT_FIELDS)
        except Rejected as exc:
            if len(securities) == 1:
                return {securities[0]: exc.problem}
            out: dict[Security, SecurityFacts | Problem] = {}
            for sec in securities:
                try:
                    out[sec] = self.market.facts(sec, deadline)
                except Rejected as item_exc:
                    out[sec] = item_exc.problem
            return out
        return {sec: fetched.get(sec, Problem("missing_input", "缺少证券状态依据", subject=sec)) for sec in securities}

    def _prepare_market_inputs(
        self,
        batch: Batch,
        now: datetime,
    ) -> tuple[
        Batch,
        dict[Security, datetime],
        dict[Security, tuple[Quote, SecurityFacts] | Problem],
        dict[Security, Quote],
    ]:
        deadlines: dict[Security, datetime] = {}
        book_pricing_secs: set[Security] = set()
        asset_needed_uids: set[str] = set()
        for intent in batch.intents:
            if intent.deadline > now:
                sec = intent.position.security
                deadlines[sec] = max(deadlines.get(sec, intent.deadline), intent.deadline)
                if not self._discrete_backtest and intent.rule.pricing.mode in BOOK_PRICING_MODES:
                    book_pricing_secs.add(sec)
                if intent.sizing.mode in _TOTAL_ASSET_SIZING_MODES or (
                    (intent.sizing.min_delta is not None or intent.min_delta_value is not None)
                    and intent.sizing.min_delta_unit == "weight_pct"
                ):
                    asset_needed_uids.add(intent.position.unit_id)
        extra_valuation_secs: dict[Security, datetime] = {}
        if deadlines:
            day = now.astimezone(BEIJING).date()
            target_uids = tuple(dict.fromkeys(i.position.unit_id for i in batch.intents if i.deadline > now))
            max_deadline = max(deadlines.values())
            with self.uow.read() as tx:
                valuation_uids = tuple(
                    u.unit_id
                    for u in self._ledger_view.units(tx, target_uids)
                    if u.config.max_single_position_pct is not None
                    or u.unit_id in asset_needed_uids
                    or Decimal(0) < u.effective_position_limit_pct(day) < Decimal(1)
                )
                if valuation_uids:
                    for pos in self._ledger_view.positions(tx, valuation_uids):
                        if pos.position.security not in deadlines:
                            extra_valuation_secs[pos.position.security] = max_deadline

        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem] = {}
        if deadlines:
            if self.market.trading_day(self.clock.now().astimezone(BEIJING).date()) != "open":
                closed_problem = Problem("blocked", "未确认当前为交易日")
                for sec in deadlines:
                    inputs[sec] = closed_problem
            else:
                by_deadline: dict[datetime, list[Security]] = defaultdict(list)
                for sec, end in deadlines.items():
                    by_deadline[end].append(sec)
                for end, secs in by_deadline.items():
                    quotes_by_sec: dict[Security, Quote | Problem] = {}
                    batch_quote_secs = tuple(sec for sec in secs if sec not in book_pricing_secs)
                    if batch_quote_secs:
                        quotes_by_sec.update(
                            self._fetch_quotes_for_deadline(batch_quote_secs, end, fields=_PLANNER_QUOTE_FIELDS)
                        )
                    for sec in secs:
                        if sec in book_pricing_secs:
                            try:
                                quotes_by_sec[sec] = self.market.quote(sec, end)
                            except Rejected as exc:
                                quotes_by_sec[sec] = exc.problem
                    ok_secs = tuple(sec for sec in secs if isinstance(quotes_by_sec.get(sec), Quote))
                    facts_by_sec = self._fetch_facts_for_deadline(ok_secs, end) if ok_secs else {}
                    for sec in secs:
                        q_entry = quotes_by_sec.get(sec)
                        if not isinstance(q_entry, Quote):
                            inputs[sec] = (
                                q_entry
                                if isinstance(q_entry, Problem)
                                else Problem("missing_input", "缺少行情依据", subject=sec)
                            )
                            continue
                        f_entry = facts_by_sec.get(sec)
                        if not isinstance(f_entry, SecurityFacts):
                            inputs[sec] = (
                                f_entry
                                if isinstance(f_entry, Problem)
                                else Problem("missing_input", "缺少证券状态依据", subject=sec)
                            )
                            continue
                        inputs[sec] = (q_entry, f_entry)

        valuation_quotes: dict[Security, Quote] = {}
        for sec, data in inputs.items():
            if isinstance(data, tuple):
                valuation_quotes[sec] = data[0]
        if extra_valuation_secs:
            extra_by_deadline: dict[datetime, list[Security]] = defaultdict(list)
            for sec, end in extra_valuation_secs.items():
                extra_by_deadline[end].append(sec)
            for end, secs in extra_by_deadline.items():
                fetched = self._fetch_quotes_for_deadline(tuple(secs), end, fields=_PLANNER_VALUATION_QUOTE_FIELDS)
                valuation_quotes.update({sec: entry for sec, entry in fetched.items() if isinstance(entry, Quote)})
        named_intents = []
        for intent in batch.intents:
            data = inputs.get(intent.position.security)
            if not intent.position.security.name and isinstance(data, tuple) and data[1].security.name:
                intent = replace(intent, position=replace(intent.position, security=data[1].security))
            named_intents.append(intent)
        return replace(batch, intents=tuple(named_intents)), deadlines, inputs, valuation_quotes

    def _plan(self, batch: Batch) -> tuple[Plan, ...]:
        now = self.clock.now()
        batch, deadlines, inputs, valuation_quotes = self._prepare_market_inputs(batch, now)
        with self.uow.write() as tx:
            perms = self.gate.require_planning(tx, batch.workflow_id, batch.run_id, self.clock.now())
            self._planning_store.save_batch(tx, batch)
            sink = _PlanSink(write_tx=tx)
            if not deadlines:
                self._record_decision(sink, batch, batch.intents, "交易意图已到期")
                return ()
            return self._allocate(tx, sink, batch, inputs, valuation_quotes, perms)

    def _preview_plan(self, batch: Batch) -> tuple[tuple[Plan, ...], tuple[DryRunPreviewSkip, ...]]:
        now = self.clock.now()
        batch, deadlines, inputs, valuation_quotes = self._prepare_market_inputs(batch, now)
        preview_skips: list[DryRunPreviewSkip] = []
        sink = _PlanSink(write_tx=None, preview_skips=preview_skips)
        if not deadlines:
            self._record_decision(sink, batch, batch.intents, "交易意图已到期")
            return (), tuple(preview_skips)
        with self.uow.read() as tx:
            plans = self._allocate(
                tx,
                sink,
                batch,
                inputs,
                valuation_quotes,
                SubmissionPermissions(live=False, simulated=False),
            )
        return plans, tuple(preview_skips)

    def _allocate(
        self,
        tx: ReadTx,
        sink: _PlanSink,
        batch: Batch,
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        valuation_quotes: dict[Security, Quote],
        perms: SubmissionPermissions,
    ) -> tuple[Plan, ...]:
        now = self.clock.now()
        active_intents: list[Intent] = []
        by_position: dict[PositionKey, list[Intent]] = defaultdict(list)
        for item in sorted(batch.intents, key=lambda i: (i.rule.priority, i.node_id, i.sequence, i.intent_id)):
            if now < item.deadline:
                active_intents.append(item)
                by_position[item.position].append(item)
            else:
                self._record_decision(sink, batch, (item,), "交易意图已到期")
        if sink.write_tx is not None:
            self._expire(sink.write_tx, now)
        units = {u.unit_id: u for u in self._ledger_view.units(tx, ())}
        positions = {p.position: p for p in self._ledger_view.positions(tx, ())}

        def scope_of(unit_id: str, environment: TradingEnvironment | None = None) -> ConflictScope:
            u = units.get(unit_id)
            env = u.environment if u is not None else (environment or "live")
            return _conflict_scope(unit_id, env)

        unsent_by_pos: dict[PositionKey, tuple[Plan, str]] = {}
        order_by_pos: dict[PositionKey, tuple[str, Side]] = {}
        scope_unsent: dict[tuple[ConflictScope, Security, Side], list[Plan]] = defaultdict(list)
        scope_orders: dict[tuple[ConflictScope, Security, Side], str] = {}
        for p in self._planning_store.list_unsent_plans(tx):
            if sink.write_tx is None and p.deadline <= now:
                continue
            old_wf = self._planning_store.get_batch(tx, p.batch_id).workflow_id
            unsent_by_pos[p.position] = (p, old_wf)
            scope_unsent[scope_of(p.position.unit_id, p.environment), p.position.security, p.side].append(p)
        for order in self._planning_store.list_unreconciled_orders(tx):
            p = self._planning_store.get_plan(tx, order.plan_id)
            order_by_pos[p.position] = (order.order_id, p.side)
            scope_orders.setdefault(
                (scope_of(p.position.unit_id, p.environment), p.position.security, p.side), order.order_id
            )

        scope_holdings: Counter[tuple[ConflictScope, Security]] = Counter()
        unit_positions: dict[str, list[Position]] = defaultdict(list)
        for p in positions.values():
            scope_holdings[scope_of(p.position.unit_id), p.position.security] += p.shares
            unit_positions[p.position.unit_id].append(p)

        target_unit_ids = {pos.unit_id for pos in by_position}
        cached_account_fee: FeeRule | None = None
        account_fee_error: Problem | None = None

        def resolve_unit_fee(unit: Unit) -> FeeRule:
            nonlocal cached_account_fee, account_fee_error
            if unit.fee_rule is not None:
                return unit.fee_rule
            if account_fee_error is not None:
                raise Rejected(account_fee_error)
            if cached_account_fee is None:
                try:
                    cached_account_fee = self._ledger_view.fee_rule(tx)
                except Rejected as exc:
                    account_fee_error = exc.problem
                    raise
            return cached_account_fee

        baselines: dict[str, _UnitBaseline] = {}
        unit_fee_errors: dict[str, Problem] = {}
        day = now.astimezone(BEIJING).date()
        for uid in target_unit_ids:
            unit = units.get(uid)
            if unit is None or unit.archived:
                continue
            try:
                fee_rule = resolve_unit_fee(unit)
            except Rejected as exc:
                unit_fee_errors[uid] = exc.problem
                continue
            total_assets: Decimal | None = unit.cash
            for held in unit_positions[uid]:
                if held.shares == 0:
                    continue
                valuation = _valuation_price(valuation_quotes.get(held.position.security))
                if valuation is None:
                    total_assets = None
                    break
                total_assets += valuation * held.shares
            available_cash = max(Decimal(0), unit.cash - unit.reserved_cash)
            eff_limit = unit.effective_position_limit_pct(day)
            baselines[uid] = _UnitBaseline(
                unit=unit,
                available_cash=available_cash,
                total_assets=total_assets,
                remaining_holding_quota=max(0, unit.config.max_holdings - unit.occupied_holding_quota),
                fee_rule=fee_rule,
                effective_position_limit_pct=eff_limit,
                open_budget=compute_open_budget(available_cash, total_assets, eff_limit),
            )

        equal_budget_divisors = self._compute_equal_budget_divisors(
            batch.workflow_id,
            active_intents,
            now,
            baselines,
            positions,
            inputs,
            scope_of,
            order_by_pos,
            unsent_by_pos,
            scope_orders,
            scope_unsent,
        )
        equal_weight_divisors = self._compute_equal_weight_divisors(active_intents)

        staged_eval: list[tuple[PositionKey, Unit, _UnitBaseline, tuple[_ConvertedIntent, ...], Plan | None]] = []
        replaced_plan_ids: set[str] = set()
        for pos, sources in by_position.items():
            unit = units.get(pos.unit_id)
            if not unit or unit.archived:
                self._record_decision(sink, batch, sources, "交易单元不存在或已归档")
                continue
            if pos.unit_id in unit_fee_errors:
                self._record_decision(sink, batch, sources, unit_fee_errors[pos.unit_id].message)
                continue
            baseline = baselines[pos.unit_id]
            winning = self._arbitrate_same_unit(
                sink,
                batch,
                now,
                pos,
                baseline,
                sources,
                positions,
                inputs,
                equal_budget_divisors,
                equal_weight_divisors,
            )
            if winning is None:
                continue
            lead = winning[0]
            win_sources = tuple(c.intent for c in winning)
            order_blocker = order_by_pos.get(pos)
            if order_blocker is not None:
                order_id, blocked_side = order_blocker
                if lead.side is None:
                    reason = "已有未决原单"
                else:
                    direction = "同向" if blocked_side == lead.side else "反向"
                    reason = f"已有{direction}未决原单"
                self._record_decision(sink, batch, win_sources, reason, blocking_order_id=order_id)
                continue

            replacing_plan: Plan | None = None
            existing_entry = unsent_by_pos.get(pos)
            if existing_entry is not None:
                old_plan, old_wf = existing_entry
                old_nodes = frozenset(old_plan.source_node_ids or (old_plan.main_node_id,))
                new_nodes = frozenset(c.intent.node_id for c in winning)
                same_source = old_wf == batch.workflow_id and old_nodes == new_nodes
                if same_source:
                    target_changed = lead.target_shares != old_plan.target_shares or lead.side != old_plan.side
                    if not target_changed:
                        self._record_decision(
                            sink,
                            batch,
                            win_sources,
                            "同来源已有同向计划且目标未变，保留原计划限价与期限",
                            blocking_plan_id=old_plan.plan_id,
                        )
                        continue
                    replaced_plan_ids.add(old_plan.plan_id)
                    if lead.delta_shares == 0 or lead.side is None:
                        if sink.write_tx is not None:
                            self._planning_store.save_plan(
                                sink.write_tx,
                                replace(
                                    old_plan,
                                    status="invalid",
                                    reason=f"同来源新轮目标变更为当前持仓（{lead.target_shares} 股），原计划已失效",
                                    replaced_by_plan_id=None,
                                ),
                            )
                        self._record_decision(
                            sink,
                            batch,
                            win_sources,
                            f"当前持仓已达目标 {lead.target_shares} 股，已使原计划失效",
                        )
                        continue
                    replacing_plan = old_plan
                else:
                    if lead.delta_shares == 0 or lead.side is None:
                        reason = (
                            f"当前持仓已达目标 {lead.target_shares} 股，无需交易"
                            if lead.intent.action == "rebalance"
                            else "当前无持仓可卖"
                        )
                        self._record_decision(sink, batch, win_sources, reason)
                        continue
                    direction = "同向" if old_plan.side == lead.side else "反向"
                    self._record_decision(
                        sink,
                        batch,
                        win_sources,
                        f"已有{direction}计划",
                        blocking_plan_id=old_plan.plan_id,
                    )
                    continue
            staged_eval.append((pos, unit, baseline, winning, replacing_plan))

        unit_candidates: list[_UnitCandidate] = []
        for pos, unit, baseline, winning, replacing_plan in staged_eval:
            candidate = self._evaluate_candidate(
                sink,
                batch,
                now,
                pos,
                baseline,
                scope_of(pos.unit_id, unit.environment),
                winning,
                positions,
                scope_holdings,
                scope_unsent,
                scope_orders,
                replaced_plan_ids,
                replacing_plan,
            )
            if candidate is not None:
                unit_candidates.append(candidate)

        surviving = self._arbitrate_cross_unit(sink, batch, unit_candidates)
        return self._build_plans(sink, batch, now, surviving, perms)

    def _compute_equal_budget_divisors(
        self,
        workflow_id: str,
        active_intents: list[Intent],
        now: datetime,
        baselines: dict[str, _UnitBaseline],
        positions: dict[PositionKey, Position],
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        scope_of: Callable[[str, TradingEnvironment | None], ConflictScope],
        order_by_pos: dict[PositionKey, tuple[str, Side]],
        unsent_by_pos: dict[PositionKey, tuple[Plan, str]],
        scope_orders: dict[tuple[ConflictScope, Security, Side], str],
        scope_unsent: dict[tuple[ConflictScope, Security, Side], list[Plan]],
    ) -> dict[tuple[str, str], int]:
        grouped: dict[tuple[str, str], list[Intent]] = defaultdict(list)
        for item in active_intents:
            if (
                item.action == "buy"
                and item.sizing.mode == "equal_budget"
                and not item.sizing.reserve_for_remaining_quota
            ):
                grouped[item.node_id, item.position.unit_id].append(item)
        divisors: dict[tuple[str, str], int] = {}
        for (node_id, uid), items in grouped.items():
            baseline = baselines.get(uid)
            if baseline is None:
                continue
            seen_secs: set[Security] = set()
            eligible = 0
            new_slots = 0
            limit = items[0].max_buy_count
            scope = scope_of(uid, baseline.unit.environment)
            for item in sorted(items, key=lambda i: (i.sequence, i.intent_id)):
                sec = item.position.security
                if sec in seen_secs:
                    continue
                seen_secs.add(sec)
                if item.sizing_problem or item.pricing_error:
                    continue
                if item.position in order_by_pos or (scope, sec, "sell") in scope_orders:
                    continue
                existing_entry = unsent_by_pos.get(item.position)
                if existing_entry is not None:
                    old_plan, old_wf = existing_entry
                    old_nodes = frozenset(old_plan.source_node_ids or (old_plan.main_node_id,))
                    if not (old_wf == workflow_id and old_nodes == {item.node_id}):
                        continue
                opp_plans = scope_unsent.get((scope, sec, "sell"), ())
                if opp_plans:
                    continue
                data = inputs.get(sec)
                if not isinstance(data, tuple):
                    continue
                quote_val, facts_val = data
                try:
                    price_at(
                        sec,
                        item.rule,
                        quote_val,
                        facts_val,
                        now,
                        side="buy",
                        resolved_base_price=item.resolved_base_price,
                        resolved_input_ids=item.pricing_input_ids,
                        resolved_realtime=item.pricing_realtime,
                        resolved_observed_at=item.pricing_observed_at,
                        allow_book_approximation=self._allow_book_approximation,
                        allow_optional_limits=self._allow_optional_limits,
                        discrete_backtest=self._discrete_backtest,
                    )
                except Rejected:
                    continue
                current_shares = positions[item.position].shares if item.position in positions else 0
                if current_shares == 0:
                    if new_slots >= baseline.remaining_holding_quota:
                        continue
                    new_slots += 1
                eligible += 1
                if limit is not None and eligible >= limit:
                    break
            divisors[node_id, uid] = max(1, eligible)
        return divisors

    @staticmethod
    def _compute_equal_weight_divisors(active_intents: list[Intent]) -> dict[tuple[str, str], int]:
        secs_by_group: dict[tuple[str, str], set[Security]] = defaultdict(set)
        for item in active_intents:
            if item.action == "rebalance" and item.sizing.mode == "equal_weight_batch":
                secs_by_group[item.node_id, item.position.unit_id].add(item.position.security)
        return {key: max(1, len(secs)) for key, secs in secs_by_group.items()}

    def _convert_intent(
        self,
        intent: Intent,
        now: datetime,
        baseline: _UnitBaseline,
        positions: dict[PositionKey, Position],
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        equal_budget_divisors: dict[tuple[str, str], int],
        equal_weight_divisors: dict[tuple[str, str], int],
    ) -> tuple[_ConvertedIntent | None, str | None]:
        pos = intent.position
        sec = pos.security
        held = positions.get(pos)
        current_shares = held.shares if held is not None else 0
        sellable = held.sellable_shares if held is not None else 0

        if intent.sizing_problem:
            return None, intent.sizing_problem

        sizing = intent.sizing
        val = _resolve_sizing_decimal(intent)
        if intent.action == "sell" and current_shares <= 0:
            return (
                _ConvertedIntent(intent, 0, 0, 0, 0, None, Decimal(0), None, (), no_trade_reason="当前无持仓可卖"),
                None,
            )
        if intent.action == "rebalance" and sizing.mode == "target_shares":
            if val is None or val < 0:
                return None, "调仓目标股数无效或缺失"
            if int(val) == current_shares:
                return (
                    _ConvertedIntent(
                        intent,
                        current_shares,
                        current_shares,
                        0,
                        0,
                        None,
                        Decimal(0),
                        None,
                        (),
                        no_trade_reason=f"当前持仓已达目标 {current_shares} 股，无需交易",
                    ),
                    None,
                )

        data = inputs.get(sec)
        if data is None:
            return None, "缺少行情或证券状态依据"
        if isinstance(data, Problem):
            return None, data.message
        if intent.pricing_error is not None:
            return None, intent.pricing_error

        def resolve_price(side: Side) -> PriceResolution:
            return price_at(
                sec,
                intent.rule,
                *data,
                now,
                side=side,
                resolved_base_price=intent.resolved_base_price,
                resolved_input_ids=intent.pricing_input_ids,
                resolved_realtime=intent.pricing_realtime,
                resolved_observed_at=intent.pricing_observed_at,
                allow_book_approximation=self._allow_book_approximation,
                on_book_approximation=self._on_book_approximation,
                allow_optional_limits=self._allow_optional_limits,
                discrete_backtest=self._discrete_backtest,
            )

        val_price = _valuation_price(data[0])
        same_day_sellable = allows_same_day_sale(sec, data[1])

        def fee_fn(amt: Decimal, rule: FeeRule = baseline.fee_rule, target: Security = sec) -> Decimal:
            return self._ledger_view.cumulative_fee(rule, "buy", amt, target)

        if intent.action == "buy":
            try:
                resolved = resolve_price("buy")
            except Rejected as exc:
                return None, exc.problem.message
            conv, err = self._convert_buy_intent(
                intent,
                baseline,
                current_shares,
                resolved.price,
                val_price,
                resolved.input_ids,
                val,
                fee_fn,
                equal_budget_divisors,
            )
            if conv is None:
                return None, err
            return (
                replace(
                    conv,
                    pricing_source_kind=resolved.source_kind,
                    pricing_observed_at=resolved.observed_at,
                    same_day_sellable=same_day_sellable,
                ),
                None,
            )
        if intent.action == "sell":
            try:
                resolved = resolve_price("sell")
            except Rejected as exc:
                return None, exc.problem.message
            conv, err = self._convert_sell_intent(
                intent, current_shares, sellable, resolved.price, val_price, resolved.input_ids, val
            )
            if conv is None:
                return None, err
            return (
                replace(conv, pricing_source_kind=resolved.source_kind, pricing_observed_at=resolved.observed_at),
                None,
            )
        conv, err = self._convert_rebalance_intent(
            intent,
            baseline,
            current_shares,
            resolve_price,
            val_price,
            val,
            equal_weight_divisors,
        )
        if conv is None:
            return None, err
        return replace(conv, same_day_sellable=(conv.side == "buy" and same_day_sellable)), None

    def _convert_buy_intent(
        self,
        intent: Intent,
        baseline: _UnitBaseline,
        current_shares: int,
        limit_price: Decimal,
        val_price: Decimal | None,
        input_ids: tuple[str, ...],
        val: Decimal | None,
        fee_fn: Callable[[Decimal], Decimal],
        equal_budget_divisors: dict[tuple[str, str], int],
    ) -> tuple[_ConvertedIntent | None, str | None]:
        sec = intent.position.security
        mode = intent.sizing.mode
        if mode == "fixed_shares":
            if val is None or val <= 0:
                return None, "买入股数无效或缺失"
            desired = int(val)
            if desired <= 0:
                return None, "买入股数须大于 0"
            return (
                _ConvertedIntent(
                    intent,
                    current_shares,
                    current_shares + desired,
                    desired,
                    desired,
                    "buy",
                    limit_price,
                    val_price,
                    input_ids,
                ),
                None,
            )

        if mode == "fixed_amount":
            if val is None or val <= 0:
                return None, "买入预算无效或缺失"
            budget = val
        elif mode == "total_assets_pct":
            if val is None or val <= 0 or val > 1:
                return None, "总资产比例须在 (0, 1] 范围内"
            eff_pct = val * baseline.effective_position_limit_pct if intent.sizing.scale_with_position_limit else val
            if eff_pct == 0 or baseline.effective_position_limit_pct <= 0:
                return None, _ZERO_POSITION_LIMIT_REASON
            if baseline.total_assets is None:
                return None, MISSING_VALUATION
            budget = baseline.total_assets * eff_pct
        elif mode == "equal_budget":
            if val is None or val <= 0 or val > 1:
                return None, "预算分配比例须在 (0, 1] 范围内"
            if baseline.effective_position_limit_pct <= 0:
                return None, _ZERO_POSITION_LIMIT_REASON
            if baseline.open_budget is None:
                return None, MISSING_VALUATION
            pool = baseline.open_budget * val
            if intent.sizing.reserve_for_remaining_quota:
                if current_shares > 0:
                    return None, "按剩余名额留余仅用于新开仓，当前已持有该证券"
                if baseline.remaining_holding_quota <= 0:
                    return None, "交易单元剩余持股名额不足"
                budget = pool / Decimal(baseline.remaining_holding_quota)
            else:
                divisor = equal_budget_divisors.get((intent.node_id, baseline.unit.unit_id), 1)
                budget = pool / Decimal(divisor)
        else:
            return None, "不支持的买入数量方式"

        if budget <= 0:
            if baseline.open_budget is not None and baseline.open_budget < baseline.available_cash:
                return None, _LIMIT_ALLOCATION
            return None, "可用资金不足以分配买入预算"
        desired = buy_quantity(budget, limit_price, sec, fee_fn)
        if desired <= 0:
            _min, _step, maximum = quantity_rule(sec)
            max_amount = limit_price * maximum
            if max_amount + fee_fn(max_amount) < budget:
                return None, "买入预算超过单笔申报上限，不拆单"
            return None, "买入预算不足以买入最低申报数量"
        return (
            _ConvertedIntent(
                intent,
                current_shares,
                current_shares + desired,
                desired,
                desired,
                "buy",
                limit_price,
                val_price,
                input_ids,
                planned_budget=budget.quantize(CENT),
            ),
            None,
        )

    @staticmethod
    def _convert_sell_intent(
        intent: Intent,
        current_shares: int,
        sellable: int,
        limit_price: Decimal,
        val_price: Decimal | None,
        input_ids: tuple[str, ...],
        val: Decimal | None,
    ) -> tuple[_ConvertedIntent | None, str | None]:
        mode = intent.sizing.mode
        if mode == "all":
            return (
                _ConvertedIntent(
                    intent,
                    current_shares,
                    0,
                    -current_shares,
                    current_shares,
                    "sell",
                    limit_price,
                    val_price,
                    input_ids,
                ),
                None,
            )
        if mode == "fixed_shares":
            if val is None or val <= 0:
                return None, "卖出股数无效或缺失"
            req = int(val)
            if req <= 0:
                return None, "卖出股数须大于 0"
        elif mode == "fixed_amount":
            if val is None or val <= 0:
                return None, "卖出金额无效或缺失"
            req = int(val // limit_price)
            if req <= 0:
                return None, "卖出金额不足以卖出最低申报数量"
        elif mode == "position_pct":
            if val is None or val <= 0 or val > 1:
                return None, "持仓比例须在 (0, 1] 范围内"
            req = int(Decimal(current_shares) * val)
            if req <= 0:
                return None, "按持仓比例换算后无合法可申报数量"
        elif mode == "sellable_pct":
            if val is None or val <= 0 or val > 1:
                return None, "可卖比例须在 (0, 1] 范围内"
            if sellable <= 0:
                return None, "当前无可卖股数（受 T+1 或在途冻结约束）"
            req = int(Decimal(sellable) * val)
            if req <= 0:
                return None, "按可卖比例换算后无合法可申报数量"
        else:
            return None, "不支持的卖出数量方式"

        target = max(0, current_shares - req)
        delta = target - current_shares
        desired = req if intent.rule.shortage_policy == "skip" else min(current_shares, req)
        return (
            _ConvertedIntent(intent, current_shares, target, delta, desired, "sell", limit_price, val_price, input_ids),
            None,
        )

    @staticmethod
    def _convert_rebalance_intent(
        intent: Intent,
        baseline: _UnitBaseline,
        current_shares: int,
        resolve_price: Callable[[Side], PriceResolution],
        val_price: Decimal | None,
        val: Decimal | None,
        equal_weight_divisors: dict[tuple[str, str], int],
    ) -> tuple[_ConvertedIntent | None, str | None]:
        sizing = intent.sizing
        mode = sizing.mode
        direction = sizing.direction

        resolved: PriceResolution | None = None
        if mode == "target_shares":
            if val is None or val < 0:
                return None, "调仓目标股数无效或缺失"
            target_shares = int(val)
            delta_shares = target_shares - current_shares
            if delta_shares == 0:
                return None, f"当前持仓已达目标 {target_shares} 股，无需交易"
            if direction == "buy_only" and delta_shares < 0:
                return None, "调仓方向设为仅买入，跳过减仓需求"
            if direction == "sell_only" and delta_shares > 0:
                return None, "调仓方向设为仅卖出，跳过加仓需求"
            side: Side = "buy" if delta_shares > 0 else "sell"
            try:
                resolved = resolve_price(side)
            except Rejected as exc:
                return None, exc.problem.message
            ref_price = val_price or resolved.price
            diff_shares = abs(Decimal(delta_shares))
            diff_amount = diff_shares * ref_price
        else:
            if val_price is None:
                return None, "缺少当前有效估值，无法换算目标仓位"
            if mode == "target_value":
                if val is None or val < 0:
                    return None, "目标市值无效或缺失"
                target_val = val
            elif mode == "target_weight_pct":
                if val is None or val < 0 or val > 1:
                    return None, "目标仓位比例须在 [0, 1] 范围内"
                eff_pct = val * baseline.effective_position_limit_pct if sizing.scale_with_position_limit else val
                if eff_pct == 0:
                    target_val = Decimal(0)
                else:
                    if baseline.total_assets is None:
                        return None, MISSING_VALUATION
                    if baseline.total_assets <= 0:
                        return None, "单元总资产为零，无法按目标仓位比例换算"
                    target_val = baseline.total_assets * eff_pct
            elif mode == "equal_weight_batch":
                if val is None or val <= 0 or val > 1:
                    return None, "本批等权总仓位比例须在 (0, 1] 范围内"
                eff_pct = val * baseline.effective_position_limit_pct if sizing.scale_with_position_limit else val
                if eff_pct == 0:
                    target_val = Decimal(0)
                else:
                    if baseline.total_assets is None:
                        return None, MISSING_VALUATION
                    if baseline.total_assets <= 0:
                        return None, "单元总资产为零，无法按本批等权换算"
                    divisor = (
                        intent.batch_size
                        if intent.batch_size is not None and intent.batch_size > 0
                        else equal_weight_divisors.get((intent.node_id, baseline.unit.unit_id), 1)
                    )
                    target_val = baseline.total_assets * eff_pct / Decimal(divisor)
            else:
                return None, "不支持的调仓数量方式"

            current_val = Decimal(current_shares) * val_price
            raw_diff_val = target_val - current_val
            if raw_diff_val == 0:
                return None, "当前持仓已达目标仓位，无需交易"
            if direction == "buy_only" and raw_diff_val < 0:
                return None, "调仓方向设为仅买入，跳过减仓需求"
            if direction == "sell_only" and raw_diff_val > 0:
                return None, "调仓方向设为仅卖出，跳过加仓需求"

            diff_amount = abs(raw_diff_val)
            diff_shares = diff_amount / val_price

            if raw_diff_val > 0:
                delta_shares = int(raw_diff_val // val_price)
                target_shares = current_shares + delta_shares
            else:
                sell_delta = int((-raw_diff_val) // val_price)
                target_shares = current_shares - sell_delta
                delta_shares = -sell_delta

        if sizing.min_delta is not None or intent.min_delta_value is not None:
            min_delta_val = _resolve_min_delta_decimal(intent)
            if min_delta_val is None or min_delta_val <= 0:
                return None, "调仓最小调整差额阈值无效或缺失"
            if sizing.min_delta_unit == "shares":
                actual_metric = diff_shares
            elif sizing.min_delta_unit == "amount":
                actual_metric = diff_amount
            else:
                if baseline.total_assets is None:
                    return None, MISSING_VALUATION
                if baseline.total_assets <= 0:
                    return None, "单元总资产为零，无法校验最小调整仓位比例"
                actual_metric = diff_amount / baseline.total_assets
            if actual_metric < min_delta_val:
                return None, "调仓差额未达最小调整阈值，已跳过"

        if delta_shares == 0:
            return None, "调仓差额不足以形成合法申报数量"

        side = "buy" if delta_shares > 0 else "sell"
        if resolved is None:
            try:
                resolved = resolve_price(side)
            except Rejected as exc:
                return None, exc.problem.message
        return (
            _ConvertedIntent(
                intent,
                current_shares,
                target_shares,
                delta_shares,
                abs(delta_shares),
                side,
                resolved.price,
                val_price,
                resolved.input_ids,
                pricing_source_kind=resolved.source_kind,
                pricing_observed_at=resolved.observed_at,
            ),
            None,
        )

    def _arbitrate_same_unit(
        self,
        sink: _PlanSink,
        batch: Batch,
        now: datetime,
        pos: PositionKey,
        baseline: _UnitBaseline,
        sources: list[Intent],
        positions: dict[PositionKey, Position],
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        equal_budget_divisors: dict[tuple[str, str], int],
        equal_weight_divisors: dict[tuple[str, str], int],
    ) -> tuple[_ConvertedIntent, ...] | None:
        del pos
        valid_converted: list[_ConvertedIntent] = []
        for item in sources:
            conv, skip_reason = self._convert_intent(
                item, now, baseline, positions, inputs, equal_budget_divisors, equal_weight_divisors
            )
            if conv is None:
                self._record_decision(sink, batch, (item,), skip_reason or "无法换算交易目标")
            elif conv.side == "buy" and baseline.effective_position_limit_pct <= 0:
                self._record_decision(sink, batch, (item,), _ZERO_POSITION_LIMIT_REASON)
            elif conv.side == "buy" and (
                baseline.open_budget is None
                or (baseline.unit.config.max_single_position_pct is not None and baseline.total_assets is None)
            ):
                self._record_decision(sink, batch, (item,), MISSING_VALUATION)
            else:
                valid_converted.append(conv)
        if not valid_converted:
            return None
        converted = tuple(valid_converted)
        signatures = {c.signature for c in converted}
        if len(signatures) == 1:
            return converted
        best_priority = min(c.intent.rule.priority for c in converted)
        top = tuple(c for c in converted if c.intent.rule.priority == best_priority)
        lower = tuple(c for c in converted if c.intent.rule.priority > best_priority)
        top_signatures = {c.signature for c in top}
        if len(top_signatures) == 1:
            top_nodes = tuple(dict.fromkeys(c.intent.node_id for c in top))
            top_ids = tuple(c.intent.intent_id for c in top)
            summary = "、".join(_describe_intent(c.intent, c.target_shares) for c in top)
            self._record_decision(
                sink,
                batch,
                (c.intent for c in lower),
                f"同单元同股存在更高优先级意图（优先级 {best_priority}：{summary}）",
                conflicting_intent_ids=top_ids,
                conflicting_node_ids=top_nodes,
            )
            return top
        top_nodes = tuple(dict.fromkeys(c.intent.node_id for c in top))
        top_ids = tuple(c.intent.intent_id for c in top)
        detail = "；".join(_describe_intent(c.intent, c.target_shares) for c in top)
        diff_kind = "目标仓位" if len({c.target_shares for c in top}) > 1 else "执行要求"
        reason = f"同单元同股最高优先级（{best_priority}）存在{diff_kind}冲突，已跳过：{detail}"
        self._record_decision(
            sink,
            batch,
            (c.intent for c in converted),
            reason,
            conflicting_intent_ids=top_ids,
            conflicting_node_ids=top_nodes,
        )
        return None

    def _invalidate_replaced_plan(self, sink: _PlanSink, old_plan: Plan | None, reason: str) -> None:
        if old_plan is None or sink.write_tx is None:
            return
        self._planning_store.save_plan(
            sink.write_tx,
            replace(old_plan, status="invalid", reason=reason, replaced_by_plan_id=None),
        )

    def _evaluate_candidate(
        self,
        sink: _PlanSink,
        batch: Batch,
        now: datetime,
        pos: PositionKey,
        baseline: _UnitBaseline,
        scope: ConflictScope,
        winning: tuple[_ConvertedIntent, ...],
        positions: dict[PositionKey, Position],
        scope_holdings: Counter[tuple[ConflictScope, Security]],
        scope_unsent: dict[tuple[ConflictScope, Security, Side], list[Plan]],
        scope_orders: dict[tuple[ConflictScope, Security, Side], str],
        replaced_plan_ids: set[str],
        replacing_plan: Plan | None,
    ) -> _UnitCandidate | None:
        sources = tuple(c.intent for c in winning)
        lead = winning[0]
        main = lead.intent
        if lead.delta_shares == 0 or lead.side is None:
            reason = lead.no_trade_reason or (
                f"当前持仓已达目标 {lead.target_shares} 股，无需交易"
                if main.action == "rebalance"
                else "当前无持仓可卖"
            )
            self._invalidate_replaced_plan(sink, replacing_plan, f"同来源目标变更且无需交易：{reason}")
            self._record_decision(sink, batch, sources, reason)
            return None
        side = lead.side
        sec = pos.security
        unit = baseline.unit

        opp_order_id = scope_orders.get((scope, sec, _opposite_side(side)))
        if opp_order_id is not None:
            reason = "已有反向未决原单"
            self._invalidate_replaced_plan(sink, replacing_plan, f"同来源目标变更但新目标被阻挡：{reason}")
            self._record_decision(sink, batch, sources, reason, blocking_order_id=opp_order_id)
            return None
        opp_plans = [
            p for p in scope_unsent.get((scope, sec, _opposite_side(side)), ()) if p.plan_id not in replaced_plan_ids
        ]
        if opp_plans:
            reason = "已有反向计划"
            self._invalidate_replaced_plan(sink, replacing_plan, f"同来源目标变更但新目标被阻挡：{reason}")
            self._record_decision(sink, batch, sources, reason, blocking_plan_id=opp_plans[0].plan_id)
            return None

        try:
            fee = baseline.fee_rule
            earliest_intent = min(sources, key=lambda i: i.deadline)
            end, deadline_reason = min(
                (
                    (deadline_after(now, batch.plan_seconds), "计划有效期"),
                    (earliest_intent.deadline, earliest_intent.deadline_reason or "实时结果有效期"),
                    (
                        phase_end(now, discrete_backtest=self._discrete_backtest),
                        "当前交易时段截止",
                    ),
                ),
                key=lambda item: item[0],
            )
            shortage_note: str | None = None
            if side == "buy":
                if baseline.effective_position_limit_pct <= 0:
                    raise Rejected(Problem("blocked", _ZERO_POSITION_LIMIT_REASON))
                if baseline.open_budget is None:
                    raise Rejected(Problem("missing_input", MISSING_VALUATION))
                if lead.current_shares == 0 and baseline.remaining_holding_quota <= 0:
                    raise Rejected(Problem("blocked", "交易单元剩余持股名额不足"))
                affordable = max_affordable_buy_shares(
                    baseline.open_budget,
                    lead.price,
                    sec,
                    lambda amt, rule=fee, target=sec: self._ledger_view.cumulative_fee(rule, "buy", amt, target),
                )
                max_add = self._single_position_max_additional(
                    baseline, lead.current_shares, lead.price, lead.val_price
                )
                shares, skip_reason, shortage_note = resolve_buy_shares(
                    lead.desired_shares, affordable, max_add, sec, main.rule.shortage_policy
                )
                skip_reason, shortage_note = _decorate_position_limit_reason(
                    skip_reason,
                    shortage_note,
                    limited_by_position_cap=baseline.open_budget < baseline.available_cash,
                )
            else:
                sellable = positions[pos].sellable_shares if pos in positions else 0
                shares, skip_reason, shortage_note = resolve_sell_shares(
                    lead.desired_shares, sellable, scope_holdings[scope, sec], sec, main.rule.shortage_policy
                )
            if not shares:
                raise Rejected(Problem("insufficient_assets", skip_reason or "无合法可申报数量"))
        except Rejected as exc:
            self._invalidate_replaced_plan(
                sink, replacing_plan, f"同来源目标变更但新目标未形成计划：{exc.problem.message}"
            )
            self._record_decision(sink, batch, sources, exc.problem.message)
            return None

        return _UnitCandidate(
            position=pos,
            unit=unit,
            baseline=baseline,
            scope=scope,
            sources=sources,
            main=main,
            current_shares=lead.current_shares,
            target_shares=lead.target_shares,
            delta_shares=lead.delta_shares,
            desired_shares=lead.desired_shares,
            side=side,
            price=lead.price,
            val_price=lead.val_price,
            input_ids=lead.input_ids,
            pricing_source_kind=lead.pricing_source_kind,
            pricing_observed_at=lead.pricing_observed_at,
            fee_rule=fee,
            deadline=end,
            deadline_reason=deadline_reason,
            order_shares=shares,
            replacing_plan=replacing_plan,
            planned_budget=lead.planned_budget,
            shortage_note=shortage_note,
            same_day_sellable=(side == "buy" and lead.same_day_sellable),
        )

    def _arbitrate_cross_unit(
        self,
        sink: _PlanSink,
        batch: Batch,
        candidates: list[_UnitCandidate],
    ) -> list[_UnitCandidate]:
        by_scope_sec: dict[tuple[ConflictScope, Security], list[_UnitCandidate]] = defaultdict(list)
        for cand in candidates:
            by_scope_sec[cand.scope, cand.position.security].append(cand)
        surviving: list[_UnitCandidate] = []
        for group in by_scope_sec.values():
            sides = {c.side for c in group}
            if len(sides) < 2:
                surviving.extend(group)
                continue
            best_priority = min(c.main.rule.priority for c in group)
            top = [c for c in group if c.main.rule.priority == best_priority]
            top_sides = {c.side for c in top}
            if len(top_sides) == 1:
                winning_side = next(iter(top_sides))
                winners = [c for c in group if c.side == winning_side]
                losers = [c for c in group if c.side != winning_side]
                surviving.extend(winners)
                top_winners = [c for c in top if c.side == winning_side]
                conflict_ids = tuple(i.intent_id for c in top_winners for i in c.sources)
                conflict_nodes = tuple(dict.fromkeys(i.node_id for c in top_winners for i in c.sources))
                desc = "、".join(f"{c.unit.config.name}/{c.main.node_id}" for c in top_winners)
                reason = (
                    f"同实盘账户同股存在更高优先级{_SIDE_LABEL[winning_side]}意图（优先级 {best_priority}：{desc}）"
                )
                for loser in losers:
                    self._invalidate_replaced_plan(
                        sink, loser.replacing_plan, f"同来源目标变更但新目标未通过跨单元裁决：{reason}"
                    )
                self._record_decision(
                    sink,
                    batch,
                    (i for c in losers for i in c.sources),
                    reason,
                    conflicting_intent_ids=conflict_ids,
                    conflicting_node_ids=conflict_nodes,
                )
                continue
            conflict_ids = tuple(i.intent_id for c in top for i in c.sources)
            conflict_nodes = tuple(dict.fromkeys(i.node_id for c in top for i in c.sources))
            detail = "；".join(f"{c.unit.config.name}/{c.main.node_id}（{_SIDE_LABEL[c.side]}）" for c in top)
            reason = f"同实盘账户同股最高优先级（{best_priority}）存在双向冲突，已跳过：{detail}"
            for cand in group:
                self._invalidate_replaced_plan(
                    sink, cand.replacing_plan, f"同来源目标变更但新目标未通过跨单元裁决：{reason}"
                )
            self._record_decision(
                sink,
                batch,
                (i for c in group for i in c.sources),
                reason,
                conflicting_intent_ids=conflict_ids,
                conflicting_node_ids=conflict_nodes,
            )
        surviving.sort(key=lambda c: (c.main.rule.priority, c.main.node_id, c.main.sequence, c.main.intent_id))
        return surviving

    def _compute_equal_weight_scaled_budgets(
        self,
        group: list[_UnitCandidate],
        available_budget: Decimal,
        remaining_new_slots: int,
    ) -> dict[PositionKey, Decimal]:
        if available_budget <= 0:
            return {}
        demands: list[tuple[PositionKey, Decimal, Decimal]] = []
        used_new_slots = 0
        for cand in group:
            if cand.main.rule.shortage_policy == "skip":
                continue
            if cand.current_shares == 0:
                if used_new_slots >= remaining_new_slots:
                    continue
                used_new_slots += 1
            sec = cand.position.security
            max_add = self._single_position_max_additional(
                cand.baseline, cand.current_shares, cand.price, cand.val_price
            )
            desired = cand.desired_shares
            if max_add is not None:
                desired = min(desired, max_add)
            wanted = legal_buy_shares(desired, sec)
            if wanted <= 0:
                continue
            raw_amt = cand.price * wanted
            total_needed = raw_amt + self._ledger_view.cumulative_fee(cand.fee_rule, "buy", raw_amt, sec)
            demands.append((cand.position, raw_amt, total_needed))
        total_budget_needed = sum((item[2] for item in demands), Decimal(0))
        sum_raw = sum((item[1] for item in demands), Decimal(0))
        if total_budget_needed <= available_budget or sum_raw <= 0:
            return {}
        return {pos: (available_budget * raw_amt / sum_raw) for pos, raw_amt, _ in demands}

    def _build_plans(
        self,
        sink: _PlanSink,
        batch: Batch,
        now: datetime,
        candidates: list[_UnitCandidate],
        perms: SubmissionPermissions,
    ) -> tuple[Plan, ...]:
        remaining_cash: dict[str, Decimal] = {}
        remaining_budget: dict[str, Decimal] = {}
        selected_new_slots: Counter[str] = Counter()
        node_unit_buy_count: Counter[tuple[str, str]] = Counter()
        ew_scaled_budgets: dict[tuple[str, str], dict[PositionKey, Decimal]] = {}
        plans: list[Plan] = []

        ew_groups: dict[tuple[str, str], list[_UnitCandidate]] = defaultdict(list)
        for cand in candidates:
            if cand.side == "buy" and cand.main.action == "rebalance" and cand.main.sizing.mode == "equal_weight_batch":
                ew_groups[cand.main.node_id, cand.unit.unit_id].append(cand)

        for cand in candidates:
            unit = cand.unit
            sec = cand.position.security
            fee = cand.fee_rule
            if unit.unit_id not in remaining_cash:
                remaining_cash[unit.unit_id] = cand.baseline.available_cash
            if unit.unit_id not in remaining_budget:
                remaining_budget[unit.unit_id] = (
                    cand.baseline.open_budget if cand.baseline.open_budget is not None else Decimal(0)
                )

            active_sources = cand.sources
            main = cand.main
            planned_budget = cand.planned_budget
            shortage_note = cand.shortage_note

            if cand.side == "buy":
                exhausted: list[Intent] = []
                kept: list[Intent] = []
                for src in active_sources:
                    if (
                        src.action == "buy"
                        and src.max_buy_count is not None
                        and node_unit_buy_count[src.node_id, unit.unit_id] >= src.max_buy_count
                    ):
                        exhausted.append(src)
                    else:
                        kept.append(src)
                if exhausted:
                    for src in exhausted:
                        self._record_decision(
                            sink, batch, (src,), f"已达买入节点本次最多买入 {src.max_buy_count} 只上限"
                        )
                    if not kept:
                        self._invalidate_replaced_plan(
                            sink, cand.replacing_plan, "同来源目标变更但新目标未形成计划：已达买入节点本次最多买入上限"
                        )
                        continue
                    active_sources = tuple(kept)
                    main = active_sources[0]

                if (
                    cand.current_shares == 0
                    and selected_new_slots[unit.unit_id] >= cand.baseline.remaining_holding_quota
                ):
                    self._invalidate_replaced_plan(
                        sink, cand.replacing_plan, "同来源目标变更但新目标未形成计划：交易单元剩余持股名额不足"
                    )
                    self._record_decision(sink, batch, active_sources, "交易单元剩余持股名额不足")
                    continue

                ew_key = (main.node_id, unit.unit_id)
                if (
                    main.action == "rebalance"
                    and main.sizing.mode == "equal_weight_batch"
                    and ew_key not in ew_scaled_budgets
                ):
                    ew_scaled_budgets[ew_key] = self._compute_equal_weight_scaled_budgets(
                        ew_groups[ew_key],
                        remaining_budget[unit.unit_id],
                        cand.baseline.remaining_holding_quota - selected_new_slots[unit.unit_id],
                    )
                scaled_budget = ew_scaled_budgets.get(ew_key, {}).get(cand.position)
                budget_cap = (
                    min(remaining_budget[unit.unit_id], scaled_budget)
                    if scaled_budget is not None
                    else remaining_budget[unit.unit_id]
                )
                affordable = max_affordable_buy_shares(
                    budget_cap,
                    cand.price,
                    sec,
                    lambda amt, rule=fee, target=sec: self._ledger_view.cumulative_fee(rule, "buy", amt, target),
                )
                max_add = self._single_position_max_additional(
                    cand.baseline, cand.current_shares, cand.price, cand.val_price
                )
                limited_by_position_cap = remaining_budget[unit.unit_id] < remaining_cash[unit.unit_id]
                shares, skip_reason, build_note = resolve_buy_shares(
                    cand.desired_shares, affordable, max_add, sec, main.rule.shortage_policy
                )
                skip_reason, build_note = _decorate_position_limit_reason(
                    skip_reason,
                    build_note,
                    limited_by_position_cap=limited_by_position_cap,
                )
                if not shares:
                    reason = skip_reason or "无合法可申报数量"
                    self._invalidate_replaced_plan(
                        sink, cand.replacing_plan, f"同来源目标变更但新目标未形成计划：{reason}"
                    )
                    self._record_decision(sink, batch, active_sources, reason)
                    continue
                if scaled_budget is not None:
                    planned_budget = scaled_budget.quantize(CENT)
                    if limited_by_position_cap:
                        shortage_note = f"受单元当前生效总仓位上限约束，本批等权可开仓预算不足，已按比例分配 {planned_budget} 元并尽量缩减至 {shares} 股"
                    else:
                        shortage_note = (
                            f"本批等权可用资金不足，已按比例分配 {planned_budget} 元并尽量缩减至 {shares} 股"
                        )
                else:
                    shortage_note = build_note
                amount = cand.price * shares
                cost = self._ledger_view.cumulative_fee(fee, "buy", amount, sec)
                spent = amount + cost
                remaining_cash[unit.unit_id] -= spent
                remaining_budget[unit.unit_id] -= spent
                if cand.current_shares == 0:
                    selected_new_slots[unit.unit_id] += 1
                counted_nodes: set[str] = set()
                for src in active_sources:
                    if src.action == "buy" and src.max_buy_count is not None and src.node_id not in counted_nodes:
                        node_unit_buy_count[src.node_id, unit.unit_id] += 1
                        counted_nodes.add(src.node_id)
            else:
                shares = cand.order_shares
                amount = cand.price * shares
                cost = self._ledger_view.cumulative_fee(fee, "sell", amount, sec)

            if sink.write_tx is None:
                plan_status: Literal["preview", "pending", "authorized"] = "preview"
                plan_reason: str | None = "试运行预览计划（不创建正式计划或委托）"
            elif perms.allows(unit.environment):
                plan_status = "pending" if main.rule.confirmation == "manual" else "authorized"
                plan_reason = None
            else:
                env_name = "实盘" if unit.environment == "live" else "模拟"
                plan_status = "preview"
                plan_reason = f"未获{env_name}提交授权，仅供预览"

            old_plan = cand.replacing_plan
            plan = Plan(
                uuid4().hex,
                batch.batch_id,
                tuple(i.intent_id for i in active_sources),
                main.node_id,
                cand.position,
                cand.side,
                cand.price,
                shares,
                cost,
                fee,
                main.rule,
                cand.input_ids,
                now,
                cand.deadline,
                plan_status,
                plan_reason,
                cycle_id=unit.cycle_id,
                environment=unit.environment,
                deadline_reason=cand.deadline_reason,
                action=main.action,
                current_shares=cand.current_shares,
                target_shares=cand.target_shares,
                delta_shares=cand.delta_shares,
                source_node_ids=tuple(dict.fromkeys(i.node_id for i in active_sources)),
                source_actions=tuple(i.action for i in active_sources),
                pricing_source_kind=cand.pricing_source_kind,
                pricing_observed_at=cand.pricing_observed_at,
                replaces_plan_id=old_plan.plan_id if old_plan is not None and plan_status != "preview" else None,
                planned_budget=planned_budget,
                shortage_note=shortage_note,
                same_day_sellable=(cand.side == "buy" and cand.same_day_sellable),
            )
            if sink.write_tx is not None:
                self._planning_store.save_plan(sink.write_tx, plan)
                if old_plan is not None:
                    replacement_id = plan.plan_id if plan_status != "preview" else None
                    replace_reason = (
                        f"已被同来源新计划替换（{_SIDE_LABEL[old_plan.side]} {old_plan.shares} 股 → {_SIDE_LABEL[plan.side]} {plan.shares} 股）"
                        if replacement_id is not None
                        else "同来源新目标已生成预览，原计划已失效"
                    )
                    self._planning_store.save_plan(
                        sink.write_tx,
                        replace(old_plan, status="invalid", reason=replace_reason, replaced_by_plan_id=replacement_id),
                    )
            plans.append(plan)
            self._record_decision(sink, batch, active_sources, PLANNED_REASON)
        return tuple(plans)

    @staticmethod
    def _single_position_max_additional(
        baseline: _UnitBaseline,
        current_shares: int,
        price: Decimal,
        val_price: Decimal | None,
    ) -> int | None:
        pct = baseline.unit.config.max_single_position_pct
        if pct is None:
            return None
        if baseline.total_assets is None:
            return 0
        max_value = baseline.total_assets * pct
        current_value = (val_price or price) * current_shares
        room = max(Decimal(0), max_value - current_value)
        return int(room // price)

    def _record_decision(
        self,
        sink: _PlanSink,
        batch: Batch,
        sources: Iterable[Intent],
        reason: str,
        *,
        blocking_plan_id: str | None = None,
        blocking_order_id: str | None = None,
        conflicting_intent_ids: tuple[str, ...] = (),
        conflicting_node_ids: tuple[str, ...] = (),
    ) -> None:
        source_tuple = tuple(sources)
        if sink.write_tx is not None:
            self._planning_store.insert_decisions(
                sink.write_tx,
                batch.batch_id,
                tuple(
                    PlanningDecision(
                        intent.intent_id,
                        reason,
                        blocking_plan_id,
                        blocking_order_id,
                        conflicting_intent_ids,
                        conflicting_node_ids,
                    )
                    for intent in source_tuple
                ),
            )
        elif sink.preview_skips is not None and reason != PLANNED_REASON:
            for intent in source_tuple:
                sink.preview_skips.append(
                    DryRunPreviewSkip(
                        intent_id=intent.intent_id,
                        node_id=intent.node_id,
                        position=intent.position,
                        action=intent.action,
                        reason=reason,
                        blocking_plan_id=blocking_plan_id,
                        blocking_order_id=blocking_order_id,
                        conflicting_intent_ids=conflicting_intent_ids,
                        conflicting_node_ids=conflicting_node_ids,
                    )
                )

    def _expire(self, tx: WriteTx, now: datetime) -> None:
        for p in self._planning_store.list_unsent_plans(tx):
            if p.deadline <= now:
                self._planning_store.save_plan(tx, replace(p, status="invalid", reason=EXPIRED_REASON))

    def invalidate_unsent(
        self,
        tx: WriteTx,
        workflow_id: str,
        reason: str,
        *,
        run_ids: frozenset[str] | None = None,
        environment: TradingEnvironment | None = None,
    ) -> None:
        """
        与暂停、关闭授权同事务按环境失效；不影响已经持久化的原单。
        """
        for p in self._planning_store.list_unsent_plans(tx):
            if environment is not None and p.environment != environment:
                continue
            batch = self._planning_store.get_batch(tx, p.batch_id)
            if batch.workflow_id == workflow_id and (run_ids is None or batch.run_id in run_ids):
                self._planning_store.save_plan(tx, replace(p, status="invalid", reason=reason))


__all__ = [
    "EXPIRED_REASON",
    "MISSING_VALUATION",
    "PLANNED_REASON",
    "POSITION_LIMIT_SKIP_REASONS",
    "ConflictScope",
    "Planner",
]
