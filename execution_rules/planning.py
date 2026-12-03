"""
单账户同轮收拢与规划。行情读取在事务外，规划读取同一事务中的最新单元资源。
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from json import dumps
from sqlite3 import Connection
from threading import Condition
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import Clock, PositionKey, Problem, Rejected, Security, Side, deadline_after
from contracts.data import MarketData, Quote, SecurityFacts
from contracts.execution import Batch, Intent, Plan, TradingTerminal
from contracts.ledger import AccountSnapshot, Ledger, submission_blockers
from contracts.runtime import UnitOfWork
from contracts.workflows import WorkflowGate

from .rules import BEIJING, buy_quantity, phase_end, price_at, sell_quantity
from .store import BATCHES, ORDERS, PLANS

# 超期失效的统一原因；列表筛选与界面展示复用，避免各处文案不一致。
EXPIRED_REASON = "固定计划已过期"
PLANNED_REASON = "已规划"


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
        account: AccountSnapshot | Problem | None = None
        if deadlines:
            try:
                account = self.terminal.account(max(deadlines.values()))
            except Rejected as exc:
                account = exc.problem
            except OSError:
                account = Problem("read_failed", "规划时账户读取失败")
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem] = {}
        for sec, end in deadlines.items():
            if isinstance(account, Problem):
                break
            try:
                inputs[sec] = self._market_inputs(sec, end)
            except Rejected as exc:
                inputs[sec] = exc.problem
        with self.uow.write() as tx:
            existing = self._existing(tx, batch)
            if existing is not None:
                return existing, False
            self.gate.require_submission(tx, batch.workflow_id, batch.run_id, self.clock.now())
            BATCHES.put(tx, batch.batch_id, batch)
            if account is None:
                self._record_decision(tx, batch, batch.intents, "交易意图已到期")
                return (), True
            return self._allocate(tx, batch, account, inputs), True

    def _allocate(
        self,
        tx: Connection,
        batch: Batch,
        account: AccountSnapshot | Problem,
        inputs: dict[Security, tuple[Quote, SecurityFacts] | Problem],
    ) -> tuple[Plan, ...]:
        now = self.clock.now()
        groups: dict[tuple[PositionKey, Side], list[Intent]] = defaultdict(list)
        for item in sorted(batch.intents, key=lambda i: (i.rule.priority, i.node_id, i.sequence, i.intent_id)):
            if now < item.deadline:
                groups[item.position, item.side].append(item)
            else:
                self._record_decision(tx, batch, (item,), "交易意图已到期")
        self._expire(tx, now)
        # 同向按交易单元定位，反向按整个账户定位；保存本次裁决看到的具体身份。
        by_position: dict[tuple[PositionKey, Side], tuple[str | None, str | None]] = {}
        by_security: dict[tuple[Security, Side], tuple[str | None, str | None]] = {}
        for p in PLANS.select(tx, status="pending") + PLANS.select(tx, status="authorized"):
            by_position[p.position, p.side] = p.plan_id, None
            by_security.setdefault((p.position.security, p.side), (p.plan_id, None))
        for order in ORDERS.select(tx):
            if order.reconciliation != "reconciled":
                p = PLANS.get(tx, order.plan_id)
                by_position[p.position, p.side] = None, order.order_id
                by_security.setdefault((p.position.security, p.side), (None, order.order_id))
        units = {u.unit_id: u for u in self.ledger.units(tx, ())}
        positions = {p.position: p for p in self.ledger.positions(tx, ())}
        sells = {p.security for p, side in groups if side == "sell"}
        selected: Counter[str] = Counter()
        chosen: list[list[Intent]] = []
        disputed = {row[0] for row in tx.execute("SELECT DISTINCT unit_id FROM ex_dispute")}
        for (pos, side), sources in groups.items():
            u = units.get(pos.unit_id)
            if side == "buy" and pos.security in sells:
                self._record_decision(tx, batch, sources, "本批含同证券卖出意图")
                continue
            same = by_position.get((pos, side))
            blocker = same or by_security.get((pos.security, "buy" if side == "sell" else "sell"))
            if blocker:
                plan_id, order_id = blocker
                direction = "同向" if same else "反向"
                reason = f"已有{direction}{'未决原单' if order_id else '计划'}"
                basis = dumps({"blocking_plan_id": plan_id, "blocking_order_id": order_id})
                self._record_decision(tx, batch, sources, reason, basis)
                continue
            if not u or u.archived:
                self._record_decision(tx, batch, sources, "交易单元不存在或已归档")
                continue
            blockers = submission_blockers(u.blockers, side)
            if blockers or pos.unit_id in disputed:
                self._record_decision(tx, batch, sources, "；".join(blockers) or "单元存在待核对的原单证据")
                continue
            if side == "buy":
                if pos in positions and positions[pos].shares > 0:
                    self._record_decision(tx, batch, sources, "交易单元已持有该证券")
                    continue
                if selected[u.unit_id] >= u.config.max_holdings - u.occupied_slots:
                    self._record_decision(tx, batch, sources, "交易单元剩余持股名额不足")
                    continue
                selected[u.unit_id] += 1
            chosen.append(sources)
        if isinstance(account, Problem):
            for sources in chosen:
                self._record_decision(tx, batch, sources, account.message)
            return ()
        fee = self.ledger.fee_rule(tx)
        account_cash = self.ledger.available_cash(tx, account) if account.available_cash is not None else None
        sold: Counter[Security] = Counter()
        plans = []
        for sources in chosen:
            main = sources[0]
            pos, side = main.position, main.side
            u = units[pos.unit_id]
            sec = pos.security
            basis = TypeAdapter(type(u)).dump_json(u).decode()
            reason = PLANNED_REASON
            try:
                if not account.is_fresh(now):
                    raise Rejected(Problem("expired", "账户证据已过期"))
                end = min(
                    phase_end(now, main.rule),
                    min(i.deadline for i in sources),
                    deadline_after(now, batch.plan_seconds),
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
                    "pending" if main.rule.confirmation == "manual" else "authorized",
                    None,
                )
                PLANS.put(tx, plan.plan_id, plan)
                plans.append(plan)
            except Rejected as exc:
                reason = exc.problem.message
            self._record_decision(tx, batch, sources, reason, basis)
        return tuple(plans)

    def _record_decision(
        self, tx: Connection, batch: Batch, sources: Iterable[Intent], reason: str, basis: str = "{}"
    ) -> None:
        tx.executemany(
            "INSERT INTO ex_decision(batch_id,intent_id,reason,basis) VALUES (?,?,?,?)",
            ((batch.batch_id, intent.intent_id, reason, basis) for intent in sources),
        )

    def _expire(self, tx: Connection, now: datetime) -> None:
        for status in ("pending", "authorized"):
            for p in PLANS.select(tx, status=status):
                if p.deadline <= now:
                    PLANS.put(tx, p.plan_id, replace(p, status="invalid", reason=EXPIRED_REASON))

    def invalidate_unsent(
        self, tx: Connection, workflow_id: str, reason: str, *, run_ids: frozenset[str] | None = None
    ) -> None:
        """
        与暂停、关闭授权同事务失效；不影响已经持久化的原单。
        """
        for p in PLANS.select(tx, status="pending") + PLANS.select(tx, status="authorized"):
            batch = BATCHES.get(tx, p.batch_id)
            if batch.workflow_id == workflow_id and (run_ids is None or batch.run_id in run_ids):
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
