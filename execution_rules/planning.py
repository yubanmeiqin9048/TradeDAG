"""
单账户同轮收拢与规划。行情读取在事务外，规划读取同一事务中的最新单元资源。
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from threading import Lock
from typing import Literal
from uuid import uuid4

from contracts.common import BEIJING, Clock, PositionKey, Problem, Rejected, Security, Side, deadline_after
from contracts.data import MarketData, Quote, SecurityFacts
from contracts.execution import Batch, Intent, Plan, TradingTerminal
from contracts.ledger import Ledger, Position, TradingEnvironment
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workflows import SubmissionPermissions, WorkflowGate
from storage.execution import ExecutionStore, PlanningDecision

from .rules import buy_quantity, phase_end, price_at, sell_quantity

EXPIRED_REASON = "固定计划已过期"
PLANNED_REASON = "已规划"
type ConflictScope = tuple[Literal["live"]] | tuple[Literal["simulated"], str]


def _opposite_side(side: Side) -> Side:
    return "buy" if side == "sell" else "sell"


def _conflict_scope(unit_id: str, environment: TradingEnvironment | None) -> ConflictScope:
    return ("live",) if environment == "live" else ("simulated", unit_id)


class Planner:
    """
    计算固定计划，不预占资产。每实例绑定一个账户工作队列，不跨图比较节点优先级。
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
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem] = {}
        for sec, end in deadlines.items():
            try:
                inputs[sec] = self._market_inputs(sec, end)
            except Rejected as exc:
                inputs[sec] = exc.problem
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
            return self._allocate(tx, batch, inputs, perms)

    def _allocate(
        self,
        tx: WriteTx,
        batch: Batch,
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
        perms: SubmissionPermissions,
    ) -> tuple[Plan, ...]:
        now = self.clock.now()
        groups: dict[tuple[PositionKey, Side], list[Intent]] = defaultdict(list)
        for item in sorted(batch.intents, key=lambda i: (i.rule.priority, i.node_id, i.sequence, i.intent_id)):
            if now < item.deadline:
                groups[item.position, item.side].append(item)
            else:
                self._record_decision(tx, batch, (item,), "交易意图已到期")
        self._expire(tx, now)
        units = {u.unit_id: u for u in self.ledger.units(tx, ())}
        positions = {p.position: p for p in self.ledger.positions(tx, ())}

        def scope_of(unit_id: str, environment: TradingEnvironment | None = None) -> ConflictScope:
            u = units.get(unit_id)
            env = u.environment if u is not None else (environment or "live")
            return _conflict_scope(unit_id, env)

        same_side_blockers: dict[tuple[PositionKey, Side], tuple[str | None, str | None]] = {}
        scope_side_blockers: dict[tuple[ConflictScope, Security, Side], tuple[str | None, str | None]] = {}
        for p in self.store.list_unsent_plans(tx):
            same_side_blockers[p.position, p.side] = p.plan_id, None
            scope_side_blockers.setdefault(
                (scope_of(p.position.unit_id, p.environment), p.position.security, p.side), (p.plan_id, None)
            )
        for order in self.store.list_unreconciled_orders(tx):
            p = self.store.get_plan(tx, order.plan_id)
            same_side_blockers[p.position, p.side] = None, order.order_id
            scope_side_blockers.setdefault(
                (scope_of(p.position.unit_id, p.environment), p.position.security, p.side), (None, order.order_id)
            )
        scope_holdings: Counter[tuple[ConflictScope, Security]] = Counter()
        for p in positions.values():
            scope_holdings[scope_of(p.position.unit_id), p.position.security] += p.shares
        sells_by_scope = {(scope_of(pos.unit_id), pos.security) for pos, side in groups if side == "sell"}
        selected: Counter[str] = Counter()
        chosen: list[list[Intent]] = []
        for (pos, side), sources in groups.items():
            u = units.get(pos.unit_id)
            scope = scope_of(pos.unit_id, sources[0].environment)
            if side == "buy" and (scope, pos.security) in sells_by_scope:
                self._record_decision(tx, batch, sources, "本批含同证券卖出意图")
                continue
            same = same_side_blockers.get((pos, side))
            blocker = same or scope_side_blockers.get((scope, pos.security, _opposite_side(side)))
            if blocker:
                plan_id, order_id = blocker
                direction = "同向" if same else "反向"
                reason = f"已有{direction}{'未决原单' if order_id else '计划'}"
                self._record_decision(tx, batch, sources, reason, blocking_plan_id=plan_id, blocking_order_id=order_id)
                continue
            if not u or u.archived:
                self._record_decision(tx, batch, sources, "交易单元不存在或已归档")
                continue
            if side == "buy":
                if pos in positions and positions[pos].shares > 0:
                    self._record_decision(tx, batch, sources, "交易单元已持有该证券")
                    continue
                if selected[u.unit_id] >= u.config.max_holdings - u.occupied_holding_quota:
                    self._record_decision(tx, batch, sources, "交易单元剩余持股名额不足")
                    continue
                selected[u.unit_id] += 1
            chosen.append(sources)
        plans = []
        for sources in chosen:
            main = sources[0]
            pos, side = main.position, main.side
            u = units[pos.unit_id]
            sec = pos.security
            scope = scope_of(pos.unit_id, u.environment)
            reason = PLANNED_REASON
            try:
                fee = u.fee_rule or self.ledger.fee_rule(tx)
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
                price, ids = price_at(sec, main.rule, *data, now)
                if side == "buy":
                    divisor = (
                        selected[u.unit_id]
                        if u.config.allocation == "equal_batch"
                        else u.config.max_holdings - u.occupied_holding_quota
                    )
                    budget = (u.cash - u.reserved_cash) / divisor
                    shares = buy_quantity(
                        budget, price, sec, lambda amt, rule=fee: self.ledger.cumulative_fee(rule, "buy", amt)
                    )
                else:
                    shares = self._scope_limited_sell_shares(pos, positions, scope_holdings, scope, sec)
                if not shares:
                    raise Rejected(Problem("insufficient_assets", "无合法可申报数量"))
                amount = price * shares
                cost = self.ledger.cumulative_fee(fee, side, amount)
                if perms.allows(u.environment):
                    plan_status = "pending" if main.rule.confirmation == "manual" else "authorized"
                    plan_reason = None
                else:
                    env_name = "实盘" if u.environment == "live" else "模拟"
                    plan_status = "preview"
                    plan_reason = f"未获{env_name}提交授权，仅供预览"
                plan = Plan(
                    uuid4().hex,
                    batch.batch_id,
                    tuple(i.intent_id for i in sources),
                    main.node_id,
                    pos,
                    side,
                    price,
                    shares,
                    cost,
                    fee,
                    main.rule,
                    ids,
                    now,
                    end,
                    plan_status,
                    plan_reason,
                    cycle_id=u.cycle_id,
                    environment=u.environment,
                    deadline_reason=deadline_reason,
                )
                self.store.save_plan(tx, plan)
                plans.append(plan)
            except Rejected as exc:
                reason = exc.problem.message
            self._record_decision(tx, batch, sources, reason)
        return tuple(plans)

    @staticmethod
    def _scope_limited_sell_shares(
        pos: PositionKey,
        positions: dict[PositionKey, Position],
        scope_holdings: Counter[tuple[ConflictScope, Security]],
        scope: ConflictScope,
        security: Security,
    ) -> int:
        shares = positions[pos].sellable_shares if pos in positions else 0
        return shares if sell_quantity(shares, scope_holdings[scope, security], security) else 0

    def _record_decision(
        self,
        tx: WriteTx,
        batch: Batch,
        sources: Iterable[Intent],
        reason: str,
        *,
        blocking_plan_id: str | None = None,
        blocking_order_id: str | None = None,
    ) -> None:
        self.store.insert_decisions(
            tx,
            batch.batch_id,
            tuple(
                PlanningDecision(intent.intent_id, reason, blocking_plan_id, blocking_order_id) for intent in sources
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
