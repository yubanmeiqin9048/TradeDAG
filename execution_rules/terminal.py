"""
工作台与终端插件之间的业务适配：保留账户绑定、原单关联及证据校验，不操作窗口。
"""

import re
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

from pydantic import TypeAdapter

from app.terminal_api.context import AccountIdentityError, BeforeSendError
from app.terminal_api.models import (
    Exchange,
    ExternalOrderReference,
    OrderStatus,
    SendEvidence,
    SendStatus,
    Side,
    TerminalCall,
)
from app.terminal_api.models import (
    OrderEvidence as TerminalOrderEvidence,
)
from app.terminal_api.models import (
    Security as TerminalSecurity,
)
from app.terminal_api.plugin import (
    AccountEvidence,
    ActivityEvidence,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
    TerminalSession,
)
from contracts.common import Clock, Problem, Rejected, Security
from contracts.execution import Fill, Order, OrderEvidence, Plan
from contracts.ledger import AccountFreeze, AccountHolding, AccountSnapshot
from contracts.runtime import UnitOfWork
from storage.account_state import resource_revision

from .evidence import validate_amounts
from .rules import BEIJING, cancellable, phase_end
from .store import ORDERS, PLANS

CENT = Decimal("0.01")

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
    同一数据库的终端适配；会话随启动固定，原生调用串行及等待期限由宿主公共会话负责。
    """

    def __init__(self, uow: UnitOfWork, clock: Clock, session: TerminalSession | None = None) -> None:
        self.uow, self.clock, self.session = uow, clock, session
        self.observation: tuple[datetime, bool] | None = None
        self.submission_permit: Callable[[str, Plan, Callable[[], None]], None] | None = None
        self.account_identity_failed: Callable[[], None] | None = None
        self._account_lock = Lock()
        self._account_future: Future[AccountSnapshot] | None = None
        self._latest: AccountSnapshot | None = None
        self._generation = 0
        # 会话随启动固定、不热替换，账户绑定核验通过一次后在进程内有效。
        self._bound = False

    def _session(self) -> TerminalSession:
        if self.session is None:
            raise Rejected(Problem("read_failed", "终端插件不可用，请检查插件设置并连接"))
        return self.session

    def _call(
        self,
        deadline: datetime,
        request_id: str = "",
        allowed: Callable[[], bool] | None = None,
        permit_send: Callable[[Callable[[], None]], None] | None = None,
    ) -> TerminalCall:
        budget = min(5.0, (deadline - self.clock.now()).total_seconds())
        return TerminalCall(
            self.clock.monotonic() + budget,
            CallStop(lambda: self.clock.now() < deadline and (allowed is None or allowed())),
            request_id,
            permit_send,
            self.account_identity_failed,
        )

    def _binding(self, *, establish: bool = False) -> None:
        """
        核验会话账户与本库绑定的账户一致；只有账户和活动读取可以在新库上建立绑定。
        """
        if self._bound:
            return
        account_id = self._session().account_id
        with self.uow.write() if establish else self.uow.read() as tx:
            if establish:
                tx.execute("INSERT OR IGNORE INTO ex_account VALUES (1,?)", (account_id,))
            if tx.execute("SELECT account_id FROM ex_account WHERE id=1").fetchone() != (account_id,):
                raise Rejected(Problem("blocked", "终端会话不属于本库已核验的账户"))
        self._bound = True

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
        合并在途采集并最多复用五秒；各读取者保留自己的截止期限。
        """
        budget = min(5.0, (deadline - self.clock.now()).total_seconds())
        if budget <= 0:
            raise Rejected(Problem("timeout", "账户读取期限已届满"))
        with self.uow.read() as tx:
            revision = resource_revision(tx)
        with self._account_lock:
            latest = self._latest
            now = self.clock.now()
            if latest is not None and latest.resource_revision == revision and latest.is_fresh(now):
                return latest
            if self._account_future is None:
                future: Future[AccountSnapshot] = Future()
                self._account_future = future
                generation = self._generation

                def collect() -> None:
                    try:
                        snapshot = self._read_account(now + timedelta(seconds=5), revision)
                        with self.uow.write() as tx, self._account_lock:
                            if resource_revision(tx) != revision or generation != self._generation:
                                raise Rejected(Problem("busy", "账户采集期间资源变化，请重新读取"))
                            tx.execute(
                                "INSERT INTO wb_account VALUES(?,?)",
                                (
                                    snapshot.account_snapshot_id,
                                    TypeAdapter(AccountSnapshot).dump_json(snapshot).decode(),
                                ),
                            )
                            self._latest = snapshot
                        future.set_result(snapshot)
                    except Exception as exc:  # noqa: BLE001 — 线程边界将原异常交回所有等待者。
                        future.set_exception(exc)
                    finally:
                        with self._account_lock:
                            self._account_future = None

                Thread(target=collect, name="account-collection", daemon=True).start()
            future = self._account_future
        try:
            return future.result(timeout=budget)
        except TimeoutError as exc:
            raise Rejected(Problem("timeout", "等待账户证据超时，原采集继续占用终端槽")) from exc

    def invalidate_account(self) -> None:
        """
        重连或明确资源变化后使当前及在途旧证据失效。
        """
        with self._account_lock:
            self._generation += 1
            self._latest = None

    def reconciliation(
        self,
        start: date,
        end: date,
        deadline: datetime,
        *,
        scope: ResourceScope | None = None,
        activity: ActivityEvidence | None = None,
    ) -> ReconciliationEvidence:
        """
        以一个终端调用取得完整或按需核对证据，身份或日期核验失败时拒绝整轮。
        """
        try:
            session, call = self._session(), self._call(deadline)
            if activity is not None:
                return session.reconciliation_from_activity(activity, call)
            if scope is not None:
                return session.resources(start, end, scope, call)
            return session.reconciliation(start, end, call)
        except AccountIdentityError as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("blocked", "终端原账户或日期核验失败")) from exc
        except Rejected:
            raise
        except (BeforeSendError, TimeoutError) as exc:
            raise Rejected(Problem("timeout", "账户核对在本次读取期限内未完成")) from exc
        except Exception as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("read_failed", "终端账户核对未取得证据，请检查登录和配置")) from exc

    def account_evidence(self, evidence: AccountEvidence, revision: int) -> AccountSnapshot:
        """
        核验本轮账户并转换实测资产；资产字段读取状态由核对者独立记录。
        """
        return self._account_evidence(evidence, revision, partial=True)

    def _read_account(self, deadline: datetime, revision: int) -> AccountSnapshot:
        try:
            evidence = self._session().account(self._call(deadline))
            return self._account_evidence(evidence, revision)
        except AccountIdentityError as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("blocked", "终端原账户或日期核验失败")) from exc
        except Rejected:
            self.observation = (self.clock.now(), False)
            raise
        except Exception as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("read_failed", "终端资金、持仓、冻结或原账户核验失败，请检查登录和配置")) from exc

    def _account_evidence(self, evidence: AccountEvidence, revision: int, *, partial: bool = False) -> AccountSnapshot:
        invalid = Rejected(Problem("insufficient_evidence", "账户证据时间、现金、持仓或冻结不一致"))
        session = self._session()
        if not evidence.account_id or evidence.account_id != session.account_id:
            raise Rejected(Problem("blocked", "终端账户身份不一致"))
        if not partial and (evidence.positions is None or evidence.freezes is None):
            raise Rejected(Problem("read_failed", "未取得持仓或冻结证据"))
        evidence_freezes = evidence.freezes or ()
        if (
            evidence.observed_at.utcoffset() is None
            or not 0 <= (self.clock.now() - evidence.observed_at).total_seconds() <= 5
            or evidence.observed_at.astimezone(BEIJING).date() != self.clock.now().astimezone(BEIJING).date()
            or (evidence.available_cash is None) != (evidence.frozen_cash is None)
            or any(
                n is not None and (not n.is_finite() or n < 0) for n in (evidence.available_cash, evidence.frozen_cash)
            )
            or any(f.order.reference.account_id != session.account_id for f in evidence_freezes)
        ):
            raise invalid
        holdings: dict[Security, AccountHolding] = {}
        for position in evidence.positions or ():
            market = position.security.exchange.value
            if market not in ("SH", "SZ"):
                raise invalid
            security = Security(market, position.security.code)
            if (
                security in holdings
                or re.fullmatch(r"[0-9]{6}", security.code) is None
                or not 0 <= position.sellable_quantity <= position.quantity
            ):
                raise invalid
            holdings[security] = AccountHolding(
                security,
                position.quantity,
                position.sellable_quantity,
                sum(
                    f.quantity
                    for f in evidence_freezes
                    if f.order.security == position.security and f.order.side == Side.SELL
                ),
            )
        origins = self._origins()
        freezes: dict[str, AccountFreeze] = {}
        frozen_shares: Counter[Security] = Counter()
        for frozen in evidence_freezes:
            ref = frozen.order.reference
            binding = origins.get((ref.order_date, ref.contract_number))
            if binding is None or not self._matches(frozen.order, binding[1]):
                continue
            order_id, plan = binding
            # 买单只冻结现金、卖单只冻结份额；同一原单只能有一条冻结。
            if (
                order_id in freezes
                or not frozen.cash.is_finite()
                or frozen.cash < 0
                or frozen.quantity < 0
                or (frozen.quantity if plan.side == "buy" else frozen.cash)
            ):
                raise invalid
            freezes[order_id] = AccountFreeze(order_id, frozen.cash, frozen.quantity)
            frozen_shares[plan.position.security] += frozen.quantity
        if (
            evidence.frozen_cash is not None
            and sum((f.cash for f in freezes.values()), Decimal(0)) > evidence.frozen_cash
        ) or (
            evidence.positions is not None
            and any(
                q > (holdings[s].shares - holdings[s].sellable_shares if s in holdings else 0)
                for s, q in frozen_shares.items()
            )
        ):
            raise invalid
        self._binding(establish=True)
        self.observation = (self.clock.now(), True)
        snapshot = AccountSnapshot(
            uuid4().hex,
            evidence.observed_at,
            evidence.available_cash,
            tuple(holdings.values()),
            evidence.frozen_cash,
            revision,
            tuple(freezes.values()),
        )
        return snapshot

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
        if fact == "rejected" and ref is None:
            return self._e(oid, day, None, "unknown", "拒单回报缺少可核对的原单身份")
        evidence = self._e(oid, day, ref.contract_number if ref else None, fact, proof.reason)
        return replace(evidence, resource_rejected=fact == "rejected" and proof.resource_rejected)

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

            def permit(dispatch: Callable[[], None]) -> None:
                if self.submission_permit is not None:
                    self.submission_permit(order_id, plan, dispatch)
                else:
                    dispatch()

            proof = self._session().send(self._request(plan, day), self._call(end, order_id, permit_send=permit))
            if proof.status == SendStatus.REJECTED:
                self.invalidate_account()
            return self._send_evidence(order_id, day, proof)
        except Exception:  # noqa: BLE001 — 插件异常不能证明未发送。
            return self._e(order_id, day, None, "unknown", "未确认终端发送结果")

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        本地原单关联只由工作台管理；成交去重与金额核对保持原语义。
        """
        _plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderReference(self._session().account_id, day, ext) if ext else None
        try:
            result = self._session().query(ref, self._call(deadline, order.order_id))
            return self.order_evidence(order, result)
        except Exception:  # noqa: BLE001 — 查询失败不足以证明原单终结。
            return self._e(order.order_id, day, ext, "unknown", "原单或成交未取得一致证据")

    def activity(self, start: date, end: date, deadline: datetime) -> ActivityEvidence:
        """
        获取完整覆盖范围并核验账户、日期和逐笔身份、方向、数量、金额（到分）与市场。
        这是人工成交归属唯一的证据校验边界，下游账本只做分摊计算。
        """
        session = self._session()
        try:
            result = session.activity(start, end, self._call(deadline))
        except AccountIdentityError as exc:
            raise Rejected(Problem("blocked", "终端原账户或日期核验失败")) from exc
        return self.activity_evidence(result, start, end)

    def activity_evidence(self, result: ActivityEvidence, start: date, end: date) -> ActivityEvidence:
        """
        核验联合或独立采集的同账户活动证据，完整覆盖才允许推进水位。
        """
        session = self._session()
        if result.account_id != session.account_id or any(
            evidence.reference.account_id != session.account_id for evidence in (*result.orders, *result.fills)
        ):
            raise Rejected(Problem("blocked", "终端活动账户身份不一致"))
        if (
            result.start_date != start
            or result.end_date != end
            or not result.complete
            or result.observed_at.utcoffset() is None
            or not 0 <= (self.clock.now() - result.observed_at).total_seconds() <= 5
            or any(not start <= o.reference.order_date <= end for o in result.orders)
            or any(
                not start <= f.fill_date <= end
                or f.reference.order_date > f.fill_date
                or not f.fill_id
                or not f.reference.contract_number
                or f.occurred_at is None
                or f.occurred_at.utcoffset() is None
                or f.occurred_at.astimezone(BEIJING).date() != f.fill_date
                or f.occurred_at > result.observed_at
                or f.side is None
                or f.quantity <= 0
                or not f.amount.is_finite()
                or f.amount <= 0
                or f.amount % CENT
                or f.security.exchange == Exchange.BJ
                for f in result.fills
            )
            or len({o.reference for o in result.orders}) != len(result.orders)
            or len({(f.reference, f.fill_date, f.fill_id) for f in result.fills}) != len(result.fills)
        ):
            raise Rejected(Problem("insufficient_evidence", result.reason or "账户活动覆盖不完整或身份不一致"))
        self._binding(establish=True)
        return result

    def order_evidence(self, order: Order, result: QueryEvidence) -> OrderEvidence:
        """
        将共享整表中精确匹配的事实转换为原单证据，不再次读取终端。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderReference(self._session().account_id, day, ext) if ext else None
        try:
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
                fact == "rejected" and original.resource_rejected,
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
        self.invalidate_account()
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
