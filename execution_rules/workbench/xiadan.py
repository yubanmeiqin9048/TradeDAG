"""
新工作台 xiadan 适配器。仅复用窗口读写和表格协议，不复用旧交易生命周期。
"""

import json
import re
from collections.abc import Callable
from concurrent.futures import Future
from datetime import date, datetime
from decimal import Decimal
from threading import Lock, Thread
from typing import Literal, Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from contracts.common import Clock
from contracts.terminal import ExternalOrderReference, OrderStatus, SendStatus, TerminalCall
from contracts.workbench.common import Problem, Rejected, Security
from contracts.workbench.execution import Fill, Order, OrderEvidence, Plan
from contracts.workbench.ledger import AccountFreeze, AccountHolding, AccountSnapshot
from contracts.workbench.runtime import UnitOfWork
from terminal.xiadan import queries
from terminal.xiadan.commands import BeforeSendError, CommandContext, response_evidence
from terminal.xiadan.win32 import QueryIdentity, WindowControl, XiadanWindows

from .rules import BEIJING, cancellable, phase_end
from .store import ORDERS, PLANS


class FundsControl(WindowControl, Protocol):
    """
    在既有窗口控制上显式读取账户冻结金额（元）；缺字段报错，不取零。
    """

    def frozen_cash(self, context: CommandContext) -> str: ...


class WorkbenchWindows(XiadanWindows):
    """
    只识别带标签的冻结金额，未知窗口布局须提供经核验的控制适配器。
    """

    def frozen_cash(self, context: CommandContext) -> str:
        """
        从资金股票页取得明确且唯一的冻结金额文本。
        """
        page = self.navigate("资金股票", context)
        matches = [
            m[1]
            for item in page.descendants()
            if item.is_visible() and (m := re.fullmatch(r"冻结(?:金额|资金)[:：]\s*([\d.,]+)", item.window_text()))
        ]
        if len(matches) != 1:
            raise queries.QueryError("未取得明确唯一的账户冻结金额")
        return matches[0]


type Fact = Literal["not_sent", "terminal_received", "accepted", "rejected", "filled", "remainder_cancelled", "unknown"]


class WorkbenchXiadanTerminal:
    """
    单账户单飞终端；原单身份来自数据库，不按证券、价格或数量猜配。构造不接触窗口。
    """

    def __init__(self, uow: UnitOfWork, account_id: str, clock: Clock, *, control: FundsControl) -> None:
        self.uow, self.account_id, self.clock, self.control = uow, account_id, clock, control
        self._slot = Lock()
        self.observation: tuple[datetime, bool] | None = None
        self._late_lock = Lock()
        self._late: dict[str, OrderEvidence] = {}

    def _call[T](
        self, deadline: datetime, work: Callable[[CommandContext], T], *, late: Callable[[T], None] | None = None
    ) -> T:
        budget = min(5.0, (deadline - self.clock.now()).total_seconds())
        ctx = CommandContext(
            TerminalCall(self.clock.monotonic() + budget), self.clock, lambda: self.clock.now() < deadline
        )
        if budget <= 0 or not self._slot.acquire(timeout=budget):
            raise BeforeSendError("终端等待已到期，未跨发送点")
        result: Future[T] = Future()

        def run() -> None:
            try:
                result.set_result(work(ctx))
            except BeforeSendError as exc:
                result.set_exception(TimeoutError("跨过发送点后不能证明未发") if ctx.dispatched else exc)
            # 窗口线程的任意驱动异常都交回调用者，不能丢失发送点认知。
            except Exception as exc:  # noqa: BLE001
                result.set_exception(exc)
            finally:
                self._slot.release()

        Thread(target=run, name="workbench-xiadan", daemon=True).start()
        try:
            return result.result(timeout=ctx.remaining())
        except TimeoutError:
            if late is not None:

                def collect(done: Future[T]) -> None:
                    if done.exception() is None:
                        late(done.result())

                result.add_done_callback(collect)
            if not ctx.expire():
                raise BeforeSendError("已收回发送许可，确定未跨发送点") from None
            raise

    def _identity(self, day: date, ctx: CommandContext) -> None:
        ctx.check()
        if (
            self.control.identity(ctx) != QueryIdentity(self.account_id, day)
            or self.clock.now().astimezone(BEIJING).date() != day
        ):
            raise BeforeSendError("会话账户或交易日未确认")

    def _binding(self, *, establish: bool = False) -> None:
        # 单账户库不能因重配终端而使用另一账户的同日同号委托。
        fingerprint = uuid5(NAMESPACE_URL, "xiadan-account/" + self.account_id).hex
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
        返回同一会话资金和持仓快照。明细冻结仅按已绑定原单与同日同证券方向价量匹配。
        """
        if not self.account_id:
            raise Rejected(Problem("read_failed", "未配置终端账户，未读取窗口"))
        origins = self._origins()
        day = self.clock.now().astimezone(BEIJING).date()

        def read(ctx: CommandContext) -> AccountSnapshot:
            self._identity(day, ctx)
            cash = queries.number(self.control.balance(ctx))
            self._identity(day, ctx)
            frozen = queries.number(self.control.frozen_cash(ctx))
            self._identity(day, ctx)
            positions = queries.positions(self.control.table("资金股票", ctx))
            holdings = []
            for p in positions:
                market = p.security.exchange.value
                if market not in ("SH", "SZ"):
                    raise queries.QueryError("当前账户含不支持的市场")
                holdings.append(AccountHolding(Security(market, p.security.code), p.quantity, p.sellable_quantity))
            self._identity(day, ctx)
            raw = self.control.table("当日委托", ctx)
            orders = queries.orders(raw, self.account_id, day)
            freezes = []
            for row, o in zip(queries.parse_table(raw, ("合同编号",)), orders, strict=True):
                binding = origins.get((day, o.reference.contract_number))
                if binding and self._matches(o, binding[1]):
                    cash_part = (
                        queries.number(row["冻结金额"]) if row.get("冻结金额") and o.side.value == "buy" else Decimal(0)
                    )
                    share_part = (
                        queries.shares(row["冻结数量"]) if row.get("冻结数量") and o.side.value == "sell" else 0
                    )
                    if cash_part or share_part:
                        freezes.append(AccountFreeze(binding[0], cash_part, share_part))
            self._identity(day, ctx)
            if sum(f.cash for f in freezes) > frozen:
                raise queries.QueryError("逐单冻结超出账户汇总")
            return AccountSnapshot(uuid4().hex, self.clock.now(), cash, tuple(holdings), frozen, tuple(freezes))

        try:
            snapshot = self._call(deadline, read)
            self._binding(establish=True)
            self.observation = (self.clock.now(), True)
            return snapshot
        except Exception as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("read_failed", "终端资金、持仓、冻结或会话证据不完整")) from exc

    @staticmethod
    def _matches(o: queries.OrderEvidence, p: Plan) -> bool:
        return (o.security.exchange.value, o.security.code, o.side.value, o.quantity, o.limit_price) == (
            p.position.security.market,
            p.position.security.code,
            p.side,
            p.shares,
            p.limit_price,
        )

    def _origin(self, order: Order) -> tuple[Plan, date]:
        self._binding()
        with self.uow.read() as tx:
            p = PLANS.get(tx, ORDERS.get(tx, order.order_id).plan_id)
            (day,) = tx.execute("SELECT day FROM ex_origin WHERE id=?", (order.order_id,)).fetchone()
            return p, date.fromisoformat(day)

    def _e(self, oid: str, day: date, ext: str | None, fact: Fact, source: str) -> OrderEvidence:
        return OrderEvidence(uuid4().hex, oid, ext, self.clock.now(), day, source, fact, None, None, ())

    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence:
        """
        按固定限价生成一次命令。回显仅证明终端接收；异常不重试。
        """
        day = plan.deadline.astimezone(BEIJING).date()
        try:
            self._binding()
        except Rejected:
            return self._e(order_id, day, None, "not_sent", "原账户绑定未通过，未发送")

        def send_once(ctx: CommandContext) -> OrderEvidence:
            self._identity(day, ctx)
            phase_end(self.clock.now(), plan.rule)
            raw = self.control.send(
                f"{plan.side} {plan.position.security.code} {plan.limit_price:.2f} {plan.shares} -notip", ctx
            )
            proof = response_evidence(raw, self.account_id, day)
            if not ctx.dispatched:
                return self._e(order_id, day, None, "unknown", "窗口没有发送点证据")
            ext = proof.reference.contract_number if proof.reference else None
            fact: Fact = (
                "accepted"
                if proof.status == SendStatus.ACCEPTED
                else "rejected"
                if proof.status == SendStatus.REJECTED
                else "terminal_received"
                if proof.status == SendStatus.ECHO
                else "unknown"
            )
            return self._e(order_id, day, ext, fact, proof.reason)

        def late(e: OrderEvidence) -> None:
            with self._late_lock:
                self._late[order_id] = e

        try:
            return self._call(min(deadline, plan.deadline), send_once, late=late)
        except BeforeSendError:
            return self._e(order_id, day, None, "not_sent", "窗口在发送点之前停止")
        # 系统控件和第三方驱动没有统一异常类型，不据异常推测未发。
        except Exception:  # noqa: BLE001
            return self._e(order_id, day, None, "unknown", "未确认终端发送结果")

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        只按原交易日与已知合同号关联，不能以当日空表证明跨日原单终结。
        """
        plan, day = self._origin(order)
        with self._late_lock:
            late = self._late.pop(order.order_id, None)
        if late is not None:
            return late
        ext = order.external_order_id
        if not ext or day != self.clock.now().astimezone(BEIJING).date():
            return self._e(order.order_id, day, ext, "unknown", "缺少合同号或当前终端不支持该原单历史范围")

        def read(ctx: CommandContext) -> OrderEvidence:
            self._identity(day, ctx)
            rows = queries.orders(self.control.table("当日委托", ctx), self.account_id, day)
            self._identity(day, ctx)
            fills = queries.fills(self.control.table("当日成交", ctx), self.account_id, day)
            self._identity(day, ctx)
            original = next((o for o in rows if o.reference.contract_number == ext), None)
            if not original or not self._matches(original, plan):
                return self._e(order.order_id, day, ext, "unknown", "未取得与原单完全一致的当日委托")
            details = []
            for f in fills:
                if f.reference != original.reference:
                    continue
                if f.security != original.security or f.side != original.side:
                    raise queries.QueryError("成交与原单证券方向不一致")
                identity = uuid5(NAMESPACE_URL, json.dumps([order.order_id, f.fill_date.isoformat(), f.fill_id])).hex
                details.append(Fill(identity, order.order_id, ext, f.fill_date, f.quantity, f.amount))
            total = sum(f.shares for f in details)
            if total > original.filled_quantity or (
                total == original.filled_quantity and sum(f.amount for f in details) != original.filled_amount
            ):
                raise queries.QueryError("成交明细与原单累计不一致")
            fact: Fact = "unknown"
            if original.status in (OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED):
                fact = "accepted"
            elif original.status == OrderStatus.REJECTED:
                fact = "rejected"
            elif original.status == OrderStatus.FILLED:
                fact = "filled"
            elif original.status == OrderStatus.CANCELLED:
                fact = "remainder_cancelled"
            return OrderEvidence(
                uuid4().hex,
                order.order_id,
                ext,
                self.clock.now(),
                day,
                "xiadan 当日委托及逐笔成交",
                fact,
                original.filled_quantity,
                original.cancelled_quantity,
                tuple(details),
            )

        try:
            return self._call(deadline, read)
        # 窗口表格解析与驱动异常均不足以证明原单终结。
        except Exception:  # noqa: BLE001
            return self._e(order.order_id, day, ext, "unknown", "当日原单或成交表未取得一致证据")

    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        核对同账户、同日、合同号及原计划后单次撤单。撤单的拒绝不是原单拒绝。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        if not ext or not re.fullmatch(r"[a-zA-Z0-9_-]+", ext):
            raise Rejected(Problem("unsupported", "缺有效合同号，不能撤单"))

        def once(ctx: CommandContext) -> OrderEvidence:
            self._identity(day, ctx)
            rows = queries.orders(self.control.table("当日委托", ctx), self.account_id, day)
            if not any(
                o.reference.contract_number == ext
                and self._matches(o, plan)
                and o.status in (OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED)
                for o in rows
            ):
                raise BeforeSendError("无法核验可撤的原单")
            self._identity(day, ctx)
            if not cancellable(self.clock.now()):
                raise BeforeSendError("当前时段不允许撤单")
            raw = self.control.send(f"cancel -h {ext}", ctx)
            proof = response_evidence(raw, self.account_id, day, ExternalOrderReference(self.account_id, day, ext))
            if ctx.dispatched and proof.status == SendStatus.REJECTED:
                raise Rejected(Problem("blocked", "终端明确拒绝本次撤单"))
            if not ctx.dispatched or proof.status not in (SendStatus.ACCEPTED, SendStatus.ECHO):
                raise TimeoutError
            return self._e(order.order_id, day, ext, "accepted", "已核对原单，撤单请求回显不代表已撤余量")

        try:
            return self._call(deadline, once)
        except BeforeSendError as exc:
            raise Rejected(Problem("unsupported", "撤单在发送点之前停止")) from exc

    def close(self) -> None:
        """
        等候所有已跨入窗口线程的工作退出再释放控件引用；不退出用户终端。
        """
        with self._slot:
            self.control.close()
