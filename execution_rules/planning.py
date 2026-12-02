"""
单账户同轮收拢与规划。行情读取在事务外，规划读取同一事务中的最新单元资源。
"""

import json
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from sqlite3 import Connection
from threading import Condition
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import Clock, PositionKey, Problem, Rejected, Security, Side
from contracts.data import MarketData, Quote, SecurityFacts
from contracts.execution import Batch, Intent, Plan, PlanBlocker, PlanDecision, TradingTerminal
from contracts.ledger import AccountSnapshot, Ledger, Unit, submission_blockers
from contracts.runtime import UnitOfWork
from contracts.workflows import WorkflowGate

from .rules import BEIJING, buy_quantity, phase_end, price_at, sell_quantity
from .store import BATCHES, ORDERS, PLANS

# 超期失效的统一原因；列表筛选与界面展示复用，避免各处文案不一致。
EXPIRED_REASON = "固定计划已过期"
# 用户取消与工作流失效分开记录，保留可核对的计划历史。
CANCELLED_REASON = "用户已取消计划"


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
    ) -> None:
        self.uow, self.gate, self.ledger, self.market, self.terminal, self.clock = (
            uow,
            gate,
            ledger,
            market,
            terminal,
            clock,
        )
        self._queue = Condition()
        self._waiting: list[tuple[float, str, int]] = []
        self._active = False
        self._arrival = 0

    @contextmanager
    def _turn(self, batch: Batch):
        with self._queue:
            self._arrival += 1
            token = (self.clock.monotonic(), batch.batch_id, self._arrival)
            self._waiting.append(token)
            self._queue.wait_for(lambda: not self._active and min(self._waiting) == token)
            self._waiting.remove(token)
            self._active = True
        try:
            yield
        finally:
            with self._queue:
                self._active = False
                self._queue.notify_all()

    def _existing(self, tx: Connection, batch: Batch) -> tuple[Plan, ...] | None:
        old = BATCHES.select(tx, run_id=batch.run_id)
        if old:
            if old[0] != batch:
                raise Rejected(Problem("blocked", "本轮已固定了另一批意图"))
            return PLANS.select(tx, batch_id=batch.batch_id)
        if BATCHES.find(tx, batch.batch_id):
            raise Rejected(Problem("blocked", "批次身份已用于其他轮次"))
        return None

    def decisions(self, batch_id: str) -> tuple[PlanDecision, ...]:
        """
        按批次原意图顺序返回计划接纳结果，并解析已保存的阻挡对象。

        :param batch_id: 固定交易批次身份。
        :return: 每个交易意图对应一条决策；尚无决策的旧记录不会伪造结果。
        """
        with self.uow.read() as tx:
            batch = BATCHES.get(tx, batch_id)
            plans = PLANS.select(tx, batch_id=batch_id)
            plan_by_intent = {intent_id: plan.plan_id for plan in plans for intent_id in plan.intent_ids}
            rows = tx.execute(
                "SELECT intent_id,reason,basis FROM ex_decision WHERE batch_id=? ORDER BY rowid",
                (batch_id,),
            ).fetchall()
        result = []
        parsed = {intent_id: (reason, basis) for intent_id, reason, basis in rows}
        for intent in batch.intents:
            found = parsed.get(intent.intent_id)
            if found is None:
                continue
            reason, basis = found
            detail = json.loads(basis)
            blocker_data = detail.get("blocker")
            blocker = None
            if isinstance(blocker_data, dict):
                blocker = PlanBlocker(blocker_data["kind"], blocker_data["id"])
            result.append(
                PlanDecision(
                    batch_id,
                    intent.intent_id,
                    intent.node_id,
                    intent.position,
                    intent.side,
                    reason,
                    detail.get("problem_code"),
                    blocker,
                    plan_by_intent.get(intent.intent_id),
                )
            )
        return tuple(result)

    def _existing_blocker(self, tx: Connection, intent: Intent, now: datetime) -> tuple[PlanBlocker | None, str | None]:
        """
        在计划写事务内判断同向重复或同账户同股反向阻挡；原计划内容保持只读。
        """
        self._expire(tx, now)
        for plan in (*PLANS.select(tx, status="pending"), *PLANS.select(tx, status="authorized")):
            if plan.deadline <= now or plan.position.security != intent.position.security:
                continue
            if plan.position.unit_id == intent.position.unit_id and plan.side == intent.side:
                return PlanBlocker("plan", plan.plan_id), "已有同向计划"
            if plan.side != intent.side:
                return PlanBlocker("plan", plan.plan_id), "已有反向计划"
        for order in ORDERS.select(tx):
            if order.reconciliation == "reconciled":
                continue
            plan = PLANS.get(tx, order.plan_id)
            if plan.position.security != intent.position.security:
                continue
            if plan.position.unit_id == intent.position.unit_id and plan.side == intent.side:
                return PlanBlocker("order", order.order_id), "已有未决原单"
            if plan.side != intent.side:
                return PlanBlocker("order", order.order_id), "已有反向未决原单"
        return None, None

    def _decide(
        self,
        tx: Connection,
        batch: Batch,
        intent: Intent,
        reason: str,
        basis: str,
        *,
        problem_code: str | None = None,
        blocker: PlanBlocker | None = None,
    ) -> None:
        """
        在同一规划事务中保存单个意图的决定与阻挡身份。
        """
        detail = {
            "resource": json.loads(basis),
            "problem_code": problem_code,
            "blocker": None if blocker is None else {"kind": blocker.kind, "id": blocker.id},
        }
        tx.execute(
            "INSERT INTO ex_decision VALUES (?,?,?,?)",
            (batch.batch_id, intent.intent_id, reason, json.dumps(detail, ensure_ascii=False)),
        )

    def _market_inputs(self, security: Security, deadline: datetime) -> tuple[Quote, SecurityFacts]:
        if self.market.trading_day(self.clock.now().astimezone(BEIJING).date()) != "open":
            raise Rejected(Problem("blocked", "未确认当前为交易日"))
        return self.market.quote(security, deadline), self.market.facts(security, deadline)

    def _plan(self, batch: Batch) -> tuple[tuple[Plan, ...], bool]:
        with self.uow.read() as tx:
            existing = self._existing(tx, batch)
            if existing is not None:
                return existing, False
        now = self.clock.now()
        deadlines: dict[Security, datetime] = {}
        for intent in batch.intents:
            if intent.deadline > now:
                sec = intent.position.security
                deadlines[sec] = max(deadlines.get(sec, intent.deadline), intent.deadline)
        account = self.terminal.account(max(deadlines.values())) if deadlines else None
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem] = {}
        for sec, end in deadlines.items():
            try:
                inputs[sec] = self._market_inputs(sec, end)
            except Rejected as exc:
                inputs[sec] = exc.problem
        with self.uow.write() as tx:
            existing = self._existing(tx, batch)
            if existing is not None:
                return existing, False
            BATCHES.put(tx, batch.batch_id, batch)
            if not account:
                for intent in batch.intents:
                    self._decide(
                        tx,
                        batch,
                        intent,
                        "意图已过期",
                        json.dumps({"unit_id": intent.position.unit_id}, ensure_ascii=False),
                        problem_code="expired",
                    )
                return (), True
            return self._allocate(tx, batch, account, inputs), True

    def _allocate(
        self,
        tx: Connection,
        batch: Batch,
        account: AccountSnapshot,
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
    ) -> tuple[Plan, ...]:
        now = self.clock.now()
        groups: dict[tuple[PositionKey, Side], list[Intent]] = defaultdict(list)
        for item in sorted(batch.intents, key=lambda i: (i.rule.priority, i.node_id, i.sequence, i.intent_id)):
            if now < item.deadline:
                groups[item.position, item.side].append(item)
            else:
                self._decide(
                    tx,
                    batch,
                    item,
                    "意图已过期",
                    json.dumps({"unit_id": item.position.unit_id}, ensure_ascii=False),
                    problem_code="expired",
                )
        units = {u.unit_id: u for u in self.ledger.units(tx, ())}
        positions = {p.position: p for p in self.ledger.positions(tx, ())}
        sells = {position.security for position, side in groups if side == "sell"}
        disputed = {row[0] for row in tx.execute("SELECT DISTINCT unit_id FROM ex_dispute")}
        prepared: list[tuple[list[Intent], Unit]] = []
        for (pos, side), sources in groups.items():
            basis = json.dumps({"unit_id": pos.unit_id, "security": pos.security.__dict__}, ensure_ascii=False)
            if side == "buy" and pos.security in sells:
                for intent in sources:
                    self._decide(
                        tx,
                        batch,
                        intent,
                        "本批同证券卖出优先",
                        basis,
                        problem_code="blocked",
                    )
                continue
            blocker, conflict = self._existing_blocker(tx, sources[0], now)
            if blocker is not None and conflict is not None:
                for intent in sources:
                    self._decide(
                        tx,
                        batch,
                        intent,
                        conflict,
                        basis,
                        problem_code="blocked",
                        blocker=blocker,
                    )
                continue
            u = units.get(pos.unit_id)
            blockers = () if u is None else submission_blockers(u.blockers, side)
            if not u or u.archived or blockers or pos.unit_id in disputed:
                reason = "交易单元不可提交"
                for intent in sources:
                    self._decide(tx, batch, intent, reason, basis, problem_code="blocked")
                continue
            if side == "buy" and pos in positions and positions[pos].shares > 0:
                for intent in sources:
                    self._decide(tx, batch, intent, "本单元已有该证券持仓", basis, problem_code="blocked")
                continue
            prepared.append((sources, u))

        selected: Counter[str] = Counter()
        chosen: list[list[Intent]] = []
        for sources, u in prepared:
            main = sources[0]
            basis = TypeAdapter(type(u)).dump_json(u).decode()
            if main.side == "buy" and selected[u.unit_id] >= u.config.max_holdings - u.occupied_slots:
                for intent in sources:
                    self._decide(tx, batch, intent, "本单元持股名额不足", basis, problem_code="blocked")
                continue
            if main.side == "buy":
                selected[u.unit_id] += 1
            chosen.append(sources)

        fee = self.ledger.fee_rule(tx)
        account_cash = self.ledger.available_cash(tx, account) if account.available_cash is not None else None
        sold: Counter[Security] = Counter()
        plans = []
        try:
            self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now)
        except Rejected as exc:
            gate_reason = exc.problem.message
        else:
            gate_reason = None
        for sources in chosen:
            main = sources[0]
            pos, side = main.position, main.side
            u = units[pos.unit_id]
            sec = pos.security
            basis = TypeAdapter(type(u)).dump_json(u).decode()
            reason = "已规划"
            problem_code = None
            plan = None
            try:
                if not 0 <= (now - account.received_at).total_seconds() <= 5:
                    raise Rejected(Problem("expired", "账户证据已过期"))
                end = min(
                    phase_end(now, main.rule),
                    min(i.deadline for i in sources),
                    now + timedelta(seconds=batch.plan_seconds),
                )
                data = inputs[sec]
                if isinstance(data, Problem):
                    raise Rejected(data)
                price, ids = price_at(sec, main.rule, *data, now)
                if side == "buy":
                    divisor = (
                        selected[u.unit_id]
                        if u.config.allocation == "equal_batch"
                        else u.config.max_holdings - u.occupied_slots
                    )
                    budget = (u.cash - u.reserved_cash) / divisor
                    shares = buy_quantity(budget, price, sec, lambda amt: self.ledger.cumulative_fee(fee, "buy", amt))
                else:
                    shares = positions[pos].sellable_shares if pos in positions else 0
                    balance = next((h.shares for h in account.holdings if h.security == sec), 0)
                    if shares > self.ledger.available_shares(tx, account, sec) - sold[sec] or not sell_quantity(
                        shares, balance, sec
                    ):
                        shares = 0
                if not shares:
                    raise Rejected(Problem("insufficient_assets", "无合法可申报数量"))
                amount = price * shares
                cost = self.ledger.cumulative_fee(fee, side, amount)
                if side == "buy":
                    if account_cash is None:
                        raise Rejected(Problem("read_failed", "买入等待有效现金证据"))
                    if amount + cost > account_cash:
                        raise Rejected(Problem("insufficient_assets", "账户可用资金不足"))
                    account_cash -= amount + cost
                else:
                    sold[sec] += shares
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
                    (*ids, account.account_snapshot_id),
                    end,
                    "invalid" if gate_reason else "pending" if main.rule.confirmation == "manual" else "authorized",
                    gate_reason,
                )
                PLANS.put(tx, plan.plan_id, plan)
                plans.append(plan)
            except Rejected as exc:
                reason = exc.problem.message
                problem_code = exc.problem.code
                plan = None
            for intent in sources:
                self._decide(
                    tx,
                    batch,
                    intent,
                    reason,
                    basis,
                    problem_code=problem_code,
                )
        return tuple(plans)

    def _expire(self, tx: Connection, now: datetime) -> None:
        for status in ("pending", "authorized"):
            for p in PLANS.select(tx, status=status):
                if p.deadline <= now:
                    PLANS.put(tx, p.plan_id, replace(p, status="invalid", reason=EXPIRED_REASON))

    def invalidate_unsent(self, tx: Connection, workflow_id: str, reason: str) -> None:
        """
        与暂停、关闭授权同事务失效；不影响已经持久化的原单。
        """
        for batch in BATCHES.select(tx, workflow_id=workflow_id):
            for p in PLANS.select(tx, batch_id=batch.batch_id):
                if p.status in ("pending", "authorized"):
                    PLANS.put(tx, p.plan_id, replace(p, status="invalid", reason=reason))

    def unit_references(self, tx: Connection, unit_id: str) -> tuple[str, ...]:
        """
        返回当前仍阻止归档该单元的计划或原单稳定身份。
        """
        refs = []
        for p in PLANS.select(tx, **{"position.unit_id": unit_id}):
            if p.status in ("pending", "authorized") and p.deadline > self.clock.now():
                refs.append(p.plan_id)
            refs.extend(o.order_id for o in ORDERS.select(tx, plan_id=p.plan_id) if o.reconciliation != "reconciled")
        return tuple(refs)
