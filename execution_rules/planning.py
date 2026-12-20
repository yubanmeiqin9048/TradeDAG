"""
单账户同轮收拢、统一目标仓位换算与对称优先级裁决。行情读取在事务外，规划读取同一事务中的最新单元资源。
"""

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from threading import Lock
from typing import Literal
from uuid import uuid4

from pydantic_core import to_jsonable_python

from contracts.common import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Side, deadline_after
from contracts.data import MarketData, Quote, SecurityFacts
from contracts.execution import Batch, Intent, Plan, TradingTerminal
from contracts.ledger import FeeRule, Ledger, Position, TradingEnvironment, Unit
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workflows import PricingSourceKind, SubmissionPermissions, TradeAction, TradeRule, WorkflowGate
from storage.execution import ExecutionStore, PlanningDecision

from .rules import buy_quantity, phase_end, price_at, resolve_buy_shares, resolve_sell_shares

EXPIRED_REASON = "固定计划已过期"
PLANNED_REASON = "已规划"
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
        rule.opening_auction,
        rule.closing_auction,
        rule.pre_submit,
    )


def _convert_target(intent: Intent, current_shares: int) -> tuple[int, int, Side | None]:
    sizing = intent.sizing
    if intent.action == "buy":
        delta = sizing.shares or 0
        return current_shares + delta, delta, "buy" if delta > 0 else None
    if intent.action == "sell":
        if sizing.mode == "all":
            return 0, -current_shares, "sell" if current_shares > 0 else None
        requested = sizing.shares or 0
        target = max(0, current_shares - requested)
        delta = target - current_shares
        return target, delta, "sell" if delta < 0 else None
    target = sizing.shares if sizing.shares is not None else current_shares
    delta = target - current_shares
    if delta > 0:
        return target, delta, "buy"
    if delta < 0:
        return target, delta, "sell"
    return target, 0, None


def _describe_intent(intent: Intent, target_shares: int) -> str:
    return f"{intent.node_id}（{_ACTION_LABEL[intent.action]}→目标 {target_shares} 股）"


@dataclass(frozen=True)
class _ConvertedIntent:
    intent: Intent
    current_shares: int
    target_shares: int
    delta_shares: int
    side: Side | None

    @property
    def signature(self) -> tuple[int, tuple[object, ...]]:
        return (self.target_shares, _execution_key(self.intent.rule))


@dataclass(frozen=True)
class _UnitCandidate:
    position: PositionKey
    unit: Unit
    scope: ConflictScope
    sources: tuple[Intent, ...]
    main: Intent
    current_shares: int
    target_shares: int
    delta_shares: int
    side: Side
    price: Decimal
    input_ids: tuple[str, ...]
    pricing_source_kind: PricingSourceKind
    pricing_observed_at: datetime | None
    fee_rule: FeeRule
    deadline: datetime
    deadline_reason: str
    order_shares: int
    replacing_plan: Plan | None = None


class Planner:
    """
    计算固定计划，不预占资产。每实例绑定一个账户工作队列，按统一目标仓位与显式优先级对称裁决。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        gate: WorkflowGate,
        ledger: Ledger,
        market: MarketData,
        terminal: TradingTerminal,
        clock: Clock,
        *,
        store: ExecutionStore | None = None,
    ) -> None:
        self.uow, self.gate, self.ledger, self.market, self.terminal, self.clock = (
            uow,
            gate,
            ledger,
            market,
            terminal,
            clock,
        )
        self.store = store or ExecutionStore()
        self._account_plan_lock = Lock()

    def _market_inputs(self, security: Security, deadline: datetime) -> tuple[Quote, SecurityFacts]:
        if self.market.trading_day(self.clock.now().astimezone(BEIJING).date()) != "open":
            raise Rejected(Problem("blocked", "未确认当前为交易日"))
        return self.market.quote(security, deadline), self.market.facts(security, deadline)

    def _plan(self, batch: Batch) -> tuple[Plan, ...]:
        now = self.clock.now()
        deadlines: dict[Security, datetime] = {}
        for intent in batch.intents:
            if intent.deadline > now:
                sec = intent.position.security
                deadlines[sec] = max(deadlines.get(sec, intent.deadline), intent.deadline)
        extra_valuation_secs: dict[Security, datetime] = {}
        if deadlines:
            target_uids = tuple(dict.fromkeys(i.position.unit_id for i in batch.intents if i.deadline > now))
            max_deadline = max(deadlines.values())
            with self.uow.read() as tx:
                capped_uids = tuple(
                    u.unit_id
                    for u in self.ledger.units(tx, target_uids)
                    if u.config.max_single_position_pct is not None
                )
                if capped_uids:
                    for pos in self.ledger.positions(tx, capped_uids):
                        if pos.position.security not in deadlines:
                            extra_valuation_secs[pos.position.security] = max_deadline
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem] = {}
        for sec, end in deadlines.items():
            try:
                inputs[sec] = self._market_inputs(sec, end)
            except Rejected as exc:
                inputs[sec] = exc.problem
        valuation_quotes: dict[Security, Quote] = {}
        for sec, data in inputs.items():
            if isinstance(data, tuple):
                valuation_quotes[sec] = data[0]
        for sec, end in extra_valuation_secs.items():
            try:
                valuation_quotes[sec] = self.market.quote(sec, end)
            except Rejected:
                continue
        named_intents = []
        for intent in batch.intents:
            data = inputs.get(intent.position.security)
            if not intent.position.security.name and isinstance(data, tuple) and data[1].security.name:
                intent = replace(intent, position=replace(intent.position, security=data[1].security))
            named_intents.append(intent)
        batch = replace(batch, intents=tuple(named_intents))
        with self.uow.write() as tx:
            perms = self.gate.require_planning(tx, batch.workflow_id, batch.run_id, self.clock.now())
            self.store.save_batch(tx, batch)
            if not deadlines:
                self._record_decision(tx, batch, batch.intents, "交易意图已到期")
                return ()
            return self._allocate(tx, batch, inputs, valuation_quotes, perms)

    def _allocate(
        self,
        tx: WriteTx,
        batch: Batch,
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        valuation_quotes: dict[Security, Quote],
        perms: SubmissionPermissions,
    ) -> tuple[Plan, ...]:
        now = self.clock.now()
        by_position: dict[PositionKey, list[Intent]] = defaultdict(list)
        for item in sorted(batch.intents, key=lambda i: (i.rule.priority, i.node_id, i.sequence, i.intent_id)):
            if now < item.deadline:
                by_position[item.position].append(item)
            else:
                self._record_decision(tx, batch, (item,), "交易意图已到期")
        self._expire(tx, now)
        units = {u.unit_id: u for u in self.ledger.units(tx, ())}
        positions = {p.position: p for p in self.ledger.positions(tx, ())}

        def scope_of(unit_id: str, environment: TradingEnvironment | None = None) -> ConflictScope:
            u = units.get(unit_id)
            env = u.environment if u is not None else (environment or "live")
            return _conflict_scope(unit_id, env)

        unsent_by_pos: dict[PositionKey, tuple[Plan, str]] = {}
        order_by_pos: dict[PositionKey, tuple[str, Side]] = {}
        scope_unsent: dict[tuple[ConflictScope, Security, Side], list[Plan]] = defaultdict(list)
        scope_orders: dict[tuple[ConflictScope, Security, Side], str] = {}
        for p in self.store.list_unsent_plans(tx):
            old_wf = self.store.get_batch(tx, p.batch_id).workflow_id
            unsent_by_pos[p.position] = (p, old_wf)
            scope_unsent[scope_of(p.position.unit_id, p.environment), p.position.security, p.side].append(p)
        for order in self.store.list_unreconciled_orders(tx):
            p = self.store.get_plan(tx, order.plan_id)
            order_by_pos[p.position] = (order.order_id, p.side)
            scope_orders.setdefault(
                (scope_of(p.position.unit_id, p.environment), p.position.security, p.side), order.order_id
            )

        scope_holdings: Counter[tuple[ConflictScope, Security]] = Counter()
        unit_positions: dict[str, list[Position]] = defaultdict(list)
        for p in positions.values():
            scope_holdings[scope_of(p.position.unit_id), p.position.security] += p.shares
            unit_positions[p.position.unit_id].append(p)

        staged_eval: list[tuple[PositionKey, Unit, tuple[_ConvertedIntent, ...], Plan | None]] = []
        replaced_plan_ids: set[str] = set()
        for pos, sources in by_position.items():
            unit = units.get(pos.unit_id)
            if not unit or unit.archived:
                self._record_decision(tx, batch, sources, "交易单元不存在或已归档")
                continue
            winning = self._arbitrate_same_unit(tx, batch, pos, sources, positions)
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
                self._record_decision(tx, batch, win_sources, reason, blocking_order_id=order_id)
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
                            tx,
                            batch,
                            win_sources,
                            "同来源已有同向计划且目标未变，保留原计划限价与期限",
                            blocking_plan_id=old_plan.plan_id,
                        )
                        continue
                    replaced_plan_ids.add(old_plan.plan_id)
                    if lead.delta_shares == 0 or lead.side is None:
                        self.store.save_plan(
                            tx,
                            replace(
                                old_plan,
                                status="invalid",
                                reason=f"同来源新轮目标变更为当前持仓（{lead.target_shares} 股），原计划已失效",
                                replaced_by_plan_id=None,
                            ),
                        )
                        self._record_decision(
                            tx,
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
                        self._record_decision(tx, batch, win_sources, reason)
                        continue
                    direction = "同向" if old_plan.side == lead.side else "反向"
                    self._record_decision(
                        tx,
                        batch,
                        win_sources,
                        f"已有{direction}计划",
                        blocking_plan_id=old_plan.plan_id,
                    )
                    continue
            staged_eval.append((pos, unit, winning, replacing_plan))

        unit_candidates: list[_UnitCandidate] = []
        for pos, unit, winning, replacing_plan in staged_eval:
            candidate = self._evaluate_candidate(
                tx,
                batch,
                now,
                pos,
                unit,
                scope_of(pos.unit_id, unit.environment),
                winning,
                inputs,
                valuation_quotes,
                positions,
                unit_positions[unit.unit_id],
                scope_holdings,
                scope_unsent,
                scope_orders,
                replaced_plan_ids,
                replacing_plan,
            )
            if candidate is not None:
                unit_candidates.append(candidate)

        surviving = self._arbitrate_cross_unit(tx, batch, unit_candidates)
        return self._build_plans(tx, batch, now, surviving, valuation_quotes, unit_positions, perms)

    def _arbitrate_same_unit(
        self,
        tx: WriteTx,
        batch: Batch,
        pos: PositionKey,
        sources: list[Intent],
        positions: dict[PositionKey, Position],
    ) -> tuple[_ConvertedIntent, ...] | None:
        current_shares = positions[pos].shares if pos in positions else 0
        converted = tuple(
            _ConvertedIntent(item, current_shares, *_convert_target(item, current_shares)) for item in sources
        )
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
                tx,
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
            tx,
            batch,
            (c.intent for c in converted),
            reason,
            conflicting_intent_ids=top_ids,
            conflicting_node_ids=top_nodes,
        )
        return None

    def _invalidate_replaced_plan(self, tx: WriteTx, old_plan: Plan | None, reason: str) -> None:
        if old_plan is None:
            return
        self.store.save_plan(
            tx,
            replace(old_plan, status="invalid", reason=reason, replaced_by_plan_id=None),
        )

    def _evaluate_candidate(
        self,
        tx: WriteTx,
        batch: Batch,
        now: datetime,
        pos: PositionKey,
        unit: Unit,
        scope: ConflictScope,
        winning: tuple[_ConvertedIntent, ...],
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        valuation_quotes: dict[Security, Quote],
        positions: dict[PositionKey, Position],
        held_positions: list[Position],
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
            if main.action == "rebalance":
                reason = f"当前持仓已达目标 {lead.target_shares} 股，无需交易"
            else:
                reason = "当前无持仓可卖"
            self._invalidate_replaced_plan(tx, replacing_plan, f"同来源目标变更且无需交易：{reason}")
            self._record_decision(tx, batch, sources, reason)
            return None
        side = lead.side
        sec = pos.security

        opp_order_id = scope_orders.get((scope, sec, _opposite_side(side)))
        if opp_order_id is not None:
            reason = "已有反向未决原单"
            self._invalidate_replaced_plan(tx, replacing_plan, f"同来源目标变更但新目标被阻挡：{reason}")
            self._record_decision(tx, batch, sources, reason, blocking_order_id=opp_order_id)
            return None
        opp_plans = [
            p for p in scope_unsent.get((scope, sec, _opposite_side(side)), ()) if p.plan_id not in replaced_plan_ids
        ]
        if opp_plans:
            reason = "已有反向计划"
            self._invalidate_replaced_plan(tx, replacing_plan, f"同来源目标变更但新目标被阻挡：{reason}")
            self._record_decision(tx, batch, sources, reason, blocking_plan_id=opp_plans[0].plan_id)
            return None

        try:
            fee = unit.fee_rule or self.ledger.fee_rule(tx)
            earliest_intent = min(sources, key=lambda i: i.deadline)
            end, deadline_reason = min(
                (
                    (deadline_after(now, batch.plan_seconds), "计划有效期"),
                    (earliest_intent.deadline, earliest_intent.deadline_reason or "实时结果有效期"),
                    (phase_end(now, main.rule), "当前交易时段截止"),
                ),
                key=lambda item: item[0],
            )
            data = inputs[sec]
            if isinstance(data, Problem):
                raise Rejected(data)
            if main.pricing_error is not None:
                raise Rejected(Problem("missing_input", main.pricing_error))
            resolved = price_at(
                sec,
                main.rule,
                *data,
                now,
                side=side,
                resolved_base_price=main.resolved_base_price,
                resolved_input_ids=main.pricing_input_ids,
                resolved_realtime=main.pricing_realtime,
                resolved_observed_at=main.pricing_observed_at,
            )
            price = resolved.price
            input_ids = resolved.input_ids
            if side == "buy":
                if lead.current_shares == 0 and unit.occupied_holding_quota >= unit.config.max_holdings:
                    raise Rejected(Problem("blocked", "交易单元剩余持股名额不足"))
                affordable = buy_quantity(
                    unit.cash - unit.reserved_cash,
                    price,
                    sec,
                    lambda amt, rule=fee: self.ledger.cumulative_fee(rule, "buy", amt),
                )
                max_add = self._single_position_max_additional(
                    unit, sec, lead.current_shares, price, held_positions, valuation_quotes
                )
                shares, skip_reason = resolve_buy_shares(
                    lead.delta_shares, affordable, max_add, sec, main.rule.shortage_policy
                )
            else:
                sellable = positions[pos].sellable_shares if pos in positions else 0
                shares, skip_reason = resolve_sell_shares(
                    -lead.delta_shares, sellable, scope_holdings[scope, sec], sec, main.rule.shortage_policy
                )
            if not shares:
                raise Rejected(Problem("insufficient_assets", skip_reason or "无合法可申报数量"))
        except Rejected as exc:
            self._invalidate_replaced_plan(
                tx, replacing_plan, f"同来源目标变更但新目标未形成计划：{exc.problem.message}"
            )
            self._record_decision(tx, batch, sources, exc.problem.message)
            return None

        return _UnitCandidate(
            position=pos,
            unit=unit,
            scope=scope,
            sources=sources,
            main=main,
            current_shares=lead.current_shares,
            target_shares=lead.target_shares,
            delta_shares=lead.delta_shares,
            side=side,
            price=price,
            input_ids=input_ids,
            pricing_source_kind=resolved.source_kind,
            pricing_observed_at=resolved.observed_at,
            fee_rule=fee,
            deadline=end,
            deadline_reason=deadline_reason,
            order_shares=shares,
            replacing_plan=replacing_plan,
        )

    def _arbitrate_cross_unit(
        self,
        tx: WriteTx,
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
                        tx, loser.replacing_plan, f"同来源目标变更但新目标未通过跨单元裁决：{reason}"
                    )
                self._record_decision(
                    tx,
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
                    tx, cand.replacing_plan, f"同来源目标变更但新目标未通过跨单元裁决：{reason}"
                )
            self._record_decision(
                tx,
                batch,
                (i for c in group for i in c.sources),
                reason,
                conflicting_intent_ids=conflict_ids,
                conflicting_node_ids=conflict_nodes,
            )
        surviving.sort(key=lambda c: (c.main.rule.priority, c.main.node_id, c.main.sequence, c.main.intent_id))
        return surviving

    def _build_plans(
        self,
        tx: WriteTx,
        batch: Batch,
        now: datetime,
        candidates: list[_UnitCandidate],
        valuation_quotes: dict[Security, Quote],
        unit_positions: dict[str, list[Position]],
        perms: SubmissionPermissions,
    ) -> tuple[Plan, ...]:
        remaining_cash: dict[str, Decimal] = {}
        selected_new_slots: Counter[str] = Counter()
        plans: list[Plan] = []
        for cand in candidates:
            unit = cand.unit
            sec = cand.position.security
            fee = cand.fee_rule
            if unit.unit_id not in remaining_cash:
                remaining_cash[unit.unit_id] = unit.cash - unit.reserved_cash
            if cand.side == "buy":
                if (
                    cand.current_shares == 0
                    and selected_new_slots[unit.unit_id] >= unit.config.max_holdings - unit.occupied_holding_quota
                ):
                    self._invalidate_replaced_plan(
                        tx, cand.replacing_plan, "同来源目标变更但新目标未形成计划：交易单元剩余持股名额不足"
                    )
                    self._record_decision(tx, batch, cand.sources, "交易单元剩余持股名额不足")
                    continue
                affordable = buy_quantity(
                    remaining_cash[unit.unit_id],
                    cand.price,
                    sec,
                    lambda amt, rule=fee: self.ledger.cumulative_fee(rule, "buy", amt),
                )
                max_add = self._single_position_max_additional(
                    unit, sec, cand.current_shares, cand.price, unit_positions[unit.unit_id], valuation_quotes
                )
                shares, skip_reason = resolve_buy_shares(
                    cand.delta_shares, affordable, max_add, sec, cand.main.rule.shortage_policy
                )
                if not shares:
                    reason = skip_reason or "无合法可申报数量"
                    self._invalidate_replaced_plan(
                        tx, cand.replacing_plan, f"同来源目标变更但新目标未形成计划：{reason}"
                    )
                    self._record_decision(tx, batch, cand.sources, reason)
                    continue
                amount = cand.price * shares
                cost = self.ledger.cumulative_fee(fee, "buy", amount)
                remaining_cash[unit.unit_id] -= amount + cost
                if cand.current_shares == 0:
                    selected_new_slots[unit.unit_id] += 1
            else:
                shares = cand.order_shares
                amount = cand.price * shares
                cost = self.ledger.cumulative_fee(fee, "sell", amount)

            if perms.allows(unit.environment):
                plan_status: Literal["preview", "pending", "authorized"] = (
                    "pending" if cand.main.rule.confirmation == "manual" else "authorized"
                )
                plan_reason = None
            else:
                env_name = "实盘" if unit.environment == "live" else "模拟"
                plan_status = "preview"
                plan_reason = f"未获{env_name}提交授权，仅供预览"

            old_plan = cand.replacing_plan
            plan = Plan(
                uuid4().hex,
                batch.batch_id,
                tuple(i.intent_id for i in cand.sources),
                cand.main.node_id,
                cand.position,
                cand.side,
                cand.price,
                shares,
                cost,
                fee,
                cand.main.rule,
                cand.input_ids,
                now,
                cand.deadline,
                plan_status,
                plan_reason,
                cycle_id=unit.cycle_id,
                environment=unit.environment,
                deadline_reason=cand.deadline_reason,
                action=cand.main.action,
                current_shares=cand.current_shares,
                target_shares=cand.target_shares,
                delta_shares=cand.delta_shares,
                source_node_ids=tuple(dict.fromkeys(i.node_id for i in cand.sources)),
                source_actions=tuple(i.action for i in cand.sources),
                pricing_source_kind=cand.pricing_source_kind,
                pricing_observed_at=cand.pricing_observed_at,
                replaces_plan_id=old_plan.plan_id if old_plan is not None and plan_status != "preview" else None,
            )
            self.store.save_plan(tx, plan)
            if old_plan is not None:
                replacement_id = plan.plan_id if plan_status != "preview" else None
                replace_reason = (
                    f"已被同来源新计划替换（{_SIDE_LABEL[old_plan.side]} {old_plan.shares} 股 → {_SIDE_LABEL[plan.side]} {plan.shares} 股）"
                    if replacement_id is not None
                    else "同来源新目标已生成预览，原计划已失效"
                )
                self.store.save_plan(
                    tx,
                    replace(old_plan, status="invalid", reason=replace_reason, replaced_by_plan_id=replacement_id),
                )
            plans.append(plan)
            self._record_decision(tx, batch, cand.sources, PLANNED_REASON)
        return tuple(plans)

    @staticmethod
    def _single_position_max_additional(
        unit: Unit,
        security: Security,
        current_shares: int,
        price: Decimal,
        held_positions: list[Position],
        valuation_quotes: dict[Security, Quote],
    ) -> int | None:
        pct = unit.config.max_single_position_pct
        if pct is None:
            return None
        market_value = Decimal(0)
        for held in held_positions:
            q = valuation_quotes.get(held.position.security)
            val_price = (
                (q.last if q and q.last is not None else None)
                or (q.previous_close if q and q.previous_close is not None else None)
                or (price if held.position.security == security else held.cost_price)
            )
            market_value += val_price * held.shares
        total_assets = unit.cash + market_value
        max_value = total_assets * pct
        current_value = price * current_shares
        room = max(Decimal(0), max_value - current_value)
        return int(room // price)

    def _record_decision(
        self,
        tx: WriteTx,
        batch: Batch,
        sources: Iterable[Intent],
        reason: str,
        *,
        blocking_plan_id: str | None = None,
        blocking_order_id: str | None = None,
        conflicting_intent_ids: tuple[str, ...] = (),
        conflicting_node_ids: tuple[str, ...] = (),
    ) -> None:
        self.store.insert_decisions(
            tx,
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
                for intent in sources
            ),
        )

    def _expire(self, tx: WriteTx, now: datetime) -> None:
        for p in self.store.list_unsent_plans(tx):
            if p.deadline <= now:
                self.store.save_plan(tx, replace(p, status="invalid", reason=EXPIRED_REASON))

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
        for p in self.store.list_unsent_plans(tx):
            if environment is not None and p.environment != environment:
                continue
            batch = self.store.get_batch(tx, p.batch_id)
            if batch.workflow_id == workflow_id and (run_ids is None or batch.run_id in run_ids):
                self.store.save_plan(tx, replace(p, status="invalid", reason=reason))

    def end_simulation_cycle(self, tx: WriteTx, unit_id: str, cycle_id: str) -> None:
        """
        随单元重置失效本期计划、终结模拟余单，保留已成交部分和原工作流引用。
        """
        for plan in self.store.list_plans(tx, unit_id=unit_id):
            if plan.cycle_id != cycle_id:
                continue
            if plan.status in ("pending", "authorized"):
                self.store.save_plan(tx, replace(plan, status="invalid", reason="模拟周期已结束"))
            elif plan.status == "submitted":
                order = self.store.find_order_by_plan(tx, plan.plan_id)
                if order and order.reconciliation != "reconciled":
                    self.store.save_order(
                        tx,
                        replace(
                            order,
                            termination="remainder_cancelled",
                            cancel_state="confirmed",
                            reconciliation="reconciled",
                            remaining_shares=0,
                            waiting_reason=None,
                        ),
                    )

    def unit_references(self, tx: ReadTx, unit_id: str) -> tuple[str, ...]:
        """
        返回当前仍阻止归档该单元的计划或原单稳定身份。
        """
        refs = []
        for p in self.store.list_plans(tx, unit_id=unit_id):
            if p.status in ("pending", "authorized") and p.deadline > self.clock.now():
                refs.append(p.plan_id)
            order = self.store.find_order_by_plan(tx, p.plan_id)
            if order is not None and order.reconciliation != "reconciled":
                refs.append(order.order_id)
        return tuple(refs)
