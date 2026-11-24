"""
工作台与终端插件之间的业务适配：保留账户绑定、原单关联及证据校验，不操作窗口。
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from trading_terminal_api.models import (
    Exchange,
    ExternalOrderReference,
    OrderStatus,
    SendEvidence,
    SendStatus,
    Side,
    TerminalCall,
)
from trading_terminal_api.models import (
    OrderEvidence as TerminalOrderEvidence,
)
from trading_terminal_api.models import (
    Security as TerminalSecurity,
)
from trading_terminal_api.plugin import OrderRequest, TerminalSession

from contracts.common import Clock, Problem, Rejected, Security
from contracts.execution import Fill, Order, OrderEvidence, Plan
from contracts.ledger import AccountFreeze, AccountHolding, AccountSnapshot
from contracts.runtime import UnitOfWork

from .evidence import validate_amounts
from .rules import BEIJING, cancellable, phase_end
from .store import ORDERS, PLANS

type Fact = Literal["not_sent", "terminal_received", "accepted", "rejected", "filled", "remainder_cancelled", "unknown"]


class CallStop:
    """
    将工作台交易时段约束转换为只读停止信号，供插件在实际发送点复查。
    """

    def __init__(self, allowed: Callable[[], bool]) -> None:
        self.allowed = allowed

    def is_set(self) -> bool:
        """
        返回当前是否禁止发送。
        """
        return not self.allowed()


class WorkbenchTerminal:
    """
    同一数据库的终端适配；会话随启动固定，原生调用串行及等待期限由插件负责。
    """

    def __init__(self, uow: UnitOfWork, clock: Clock, session: TerminalSession | None = None) -> None:
        self.uow, self.clock, self.session = uow, clock, session
        self.observation: tuple[datetime, bool] | None = None

    def _session(self) -> TerminalSession:
        if self.session is None:
            raise Rejected(Problem("read_failed", "终端插件不可用，请检查插件设置并连接"))
        return self.session

    def _call(
        self, deadline: datetime, request_id: str = "", allowed: Callable[[], bool] | None = None
    ) -> TerminalCall:
        budget = min(5.0, (deadline - self.clock.now()).total_seconds())
        return TerminalCall(
            self.clock.monotonic() + budget,
            CallStop(lambda: self.clock.now() < deadline and (allowed is None or allowed())),
            request_id,
        )

    def _binding(self, *, establish: bool = False) -> None:
        # 保留旧指纹算法，已有账户绑定不因接入包拆分而失效。
        fingerprint = uuid5(NAMESPACE_URL, "xiadan-account/" + self._session().account_id).hex
        with self.uow.write() if establish else self.uow.read() as tx:
            if establish:
                tx.execute("INSERT OR IGNORE INTO ex_account VALUES (1,?)", (fingerprint,))
            if tx.execute("SELECT fingerprint FROM ex_account WHERE id=1").fetchone() != (fingerprint,):
                raise Rejected(Problem("blocked", "终端会话不属于本库已核验的账户"))

    def _origins(self) -> dict[tuple[date, str], tuple[str, Plan]]:
        with self.uow.read() as tx:
            return {
                (date.fromisoformat(day), ext): (oid, PLANS.get(tx, ORDERS.get(tx, oid).plan_id))
                for day, ext, oid in tx.execute(
                    "SELECT day,external_id,id FROM ex_origin WHERE external_id IS NOT NULL"
                )
            }

    def account(self, deadline: datetime) -> AccountSnapshot:
        """
        读取外部账户事实并关联已知原单冻结，保留本地资产归属。
        """
        try:
            session = self._session()
            evidence = session.account(self._call(deadline))
            if not evidence.account_id or evidence.account_id != session.account_id:
                raise ValueError("账户身份不一致")
            holdings = []
            for position in evidence.positions:
                market = position.security.exchange.value
                if market not in ("SH", "SZ"):
                    raise ValueError("当前账户含不支持的市场")
                holdings.append(
                    AccountHolding(
                        Security(market, position.security.code), position.quantity, position.sellable_quantity
                    )
                )
            origins = self._origins()
            freezes = []
            for frozen in evidence.freezes:
                ref = frozen.order.reference
                binding = origins.get((ref.order_date, ref.contract_number))
                if (
                    ref.account_id == session.account_id
                    and binding is not None
                    and self._matches(frozen.order, binding[1])
                ):
                    freezes.append(AccountFreeze(binding[0], frozen.cash, frozen.quantity))
            self._binding(establish=True)
            self.observation = (self.clock.now(), True)
            return AccountSnapshot(
                uuid4().hex,
                evidence.observed_at,
                evidence.available_cash,
                tuple(holdings),
                evidence.frozen_cash,
                tuple(freezes),
            )
        except Exception as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("read_failed", "终端资金、持仓、冻结或原账户核验失败，请检查登录和配置")) from exc

    @staticmethod
    def _matches(order: TerminalOrderEvidence, plan: Plan) -> bool:
        return (
            order.security.exchange.value,
            order.security.code,
            order.side.value,
            order.quantity,
            order.limit_price,
        ) == (plan.position.security.market, plan.position.security.code, plan.side, plan.shares, plan.limit_price)

    def _origin(self, order: Order) -> tuple[Plan, date]:
        self._binding()
        with self.uow.read() as tx:
            plan = PLANS.get(tx, ORDERS.get(tx, order.order_id).plan_id)
            (day,) = tx.execute("SELECT day FROM ex_origin WHERE id=?", (order.order_id,)).fetchone()
            return plan, date.fromisoformat(day)

    def _request(self, plan: Plan, day: date) -> OrderRequest:
        return OrderRequest(
            self._session().account_id,
            day,
            TerminalSecurity(Exchange(plan.position.security.market), plan.position.security.code),
            Side(plan.side),
            plan.limit_price,
            plan.shares,
        )

    def _e(self, oid: str, day: date, ext: str | None, fact: Fact, source: str) -> OrderEvidence:
        return OrderEvidence(uuid4().hex, oid, ext, self.clock.now(), day, source, fact, None, None, ())

    def _send_evidence(self, oid: str, day: date, proof: SendEvidence) -> OrderEvidence:
        ref = proof.reference
        if ref is not None and (ref.account_id != self._session().account_id or ref.order_date != day):
            return self._e(oid, day, None, "unknown", "插件回报账户或原委托日不一致")
        fact: Fact = {
            SendStatus.NOT_SENT: "not_sent",
            SendStatus.UNKNOWN: "unknown",
            SendStatus.ECHO: "terminal_received",
            SendStatus.ACCEPTED: "accepted",
            SendStatus.REJECTED: "rejected",
        }[proof.status]
        return self._e(oid, day, ref.contract_number if ref else None, fact, proof.reason)

    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence:
        """
        将固定计划转为一次终端请求；发送异常不重试。
        """
        day = plan.deadline.astimezone(BEIJING).date()
        try:
            self._binding()
            end = min(deadline, plan.deadline, phase_end(self.clock.now(), plan.rule))
        except Rejected:
            return self._e(order_id, day, None, "not_sent", "原账户绑定或发送时段未通过，未发送")
        try:
            proof = self._session().send(self._request(plan, day), self._call(end, order_id))
            return self._send_evidence(order_id, day, proof)
        except Exception:  # noqa: BLE001 — 插件异常不能证明未发送。
            return self._e(order_id, day, None, "unknown", "未确认终端发送结果")

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        本地原单关联只由工作台管理；成交去重与金额核对保持原语义。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderReference(self._session().account_id, day, ext) if ext else None
        try:
            result = self._session().query(ref, self._call(deadline, order.order_id))
            if result.late_send is not None:
                return self._send_evidence(order.order_id, day, result.late_send)
            original = result.order
            if original is None or original.reference != ref or not self._matches(original, plan):
                return self._e(order.order_id, day, ext, "unknown", "未取得与原单完全一致的终端证据")
            details = []
            for fill in result.fills:
                if fill.reference != ref or fill.security != original.security or fill.side != original.side:
                    raise ValueError("成交与原单身份不一致")
                details.append(
                    Fill(
                        fill.fill_id,
                        order.order_id,
                        original.reference.contract_number,
                        fill.fill_date,
                        fill.quantity,
                        fill.amount,
                    )
                )
            fact: Fact = {
                OrderStatus.UNKNOWN: "unknown",
                OrderStatus.ACCEPTED: "accepted",
                OrderStatus.PARTIALLY_FILLED: "accepted",
                OrderStatus.REJECTED: "rejected",
                OrderStatus.FILLED: "filled",
                OrderStatus.CANCELLED: "remainder_cancelled",
            }[original.status]
            proof = OrderEvidence(
                uuid4().hex,
                order.order_id,
                ext,
                self.clock.now(),
                day,
                "终端委托及逐笔成交",
                fact,
                original.filled_quantity,
                original.cancelled_quantity,
                tuple(details),
                original.filled_amount,
            )
            validate_amounts(plan, proof)
            return proof
        except Exception:  # noqa: BLE001 — 查询失败不足以证明原单终结。
            return self._e(order.order_id, day, ext, "unknown", "原单或成交未取得一致证据")

    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        原单与交易时段核验后单次撤单，未知结果保留原委托及预占。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        if not ext or not cancellable(self.clock.now()):
            raise Rejected(Problem("unsupported", "缺合同号或不在允许撤单时段"))
        ref = ExternalOrderReference(self._session().account_id, day, ext)
        proof = self._session().cancel(
            self._request(plan, day), ref, self._call(deadline, allowed=lambda: cancellable(self.clock.now()))
        )
        if proof.status == SendStatus.NOT_SENT:
            raise Rejected(Problem("unsupported", "撤单在发送点之前停止"))
        if proof.status == SendStatus.REJECTED:
            raise Rejected(Problem("blocked", "终端明确拒绝本次撤单"))
        if proof.reference != ref or proof.status not in (SendStatus.ACCEPTED, SendStatus.ECHO):
            raise TimeoutError("未确认终端撤单结果")
        return self._e(order.order_id, day, ext, "accepted", "撤单请求回报不代表已撤余量")

    def close(self) -> None:
        """
        等待在途调用退出，不关闭用户终端。
        """
        if self.session is not None:
            self.session.close()
