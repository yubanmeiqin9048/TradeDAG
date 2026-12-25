"""
工作台与终端插件之间的业务适配：保留账户绑定、原单关联及证据校验，不操作窗口。
"""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from threading import RLock
from typing import Literal, cast
from uuid import uuid4

from app.plugin_api.terminal import (
    AccountEvidence,
    ActivityEvidence,
    OrderFreeze,
    OrderRequest,
    OrderStatus,
    ReconciliationEvidence,
    SendEvidence,
    SendStatus,
    TerminalCapability,
    TerminalSecurity,
)
from app.plugin_api.terminal import (
    FillEvidence as TerminalFillEvidence,
)
from app.plugin_api.terminal import (
    OrderEvidence as TerminalOrderEvidence,
)
from contracts.boundaries import capture_untrusted
from contracts.common import BEIJING, Clock, Problem, Rejected, Security
from contracts.common import Side as HostSide
from contracts.execution import Fill, Order, OrderEvidence, Plan
from contracts.ledger import AccountFreeze, AccountHolding, AccountSnapshot, ExternalFill, ExternalOrderRef
from contracts.runtime import UnitOfWork
from diagnostics import logger
from storage.execution import ExecutionStore

from .evidence import validate_amounts
from .rules import cancellable, phase_end
from .session import LateReplyStore, TerminalCall, TerminalQueryResult, TerminalSession

CENT = Decimal("0.01")
_READ_BUDGET_SECONDS = 120.0
_ACTION_BUDGET_SECONDS = 5.0
_MAX_EVIDENCE_AGE_SECONDS = 5.0

type Fact = Literal["not_sent", "terminal_received", "accepted", "rejected", "filled", "remainder_cancelled", "unknown"]

_ORDER_STATUS_FACT: dict[OrderStatus, Fact] = {
    "unknown": "unknown",
    "accepted": "accepted",
    "partially_filled": "accepted",
    "rejected": "rejected",
    "filled": "filled",
    "cancelled": "remainder_cancelled",
}

_SEND_STATUS_FACT: dict[SendStatus, Fact] = {
    "not_sent": "not_sent",
    "unknown": "unknown",
    "echo": "terminal_received",
    "accepted": "accepted",
    "rejected": "rejected",
}


@dataclass(frozen=True)
class CapturedOrder:
    """
    经终端边界转换为宿主表示的外部原单事实；保留终端证券以核对原计划并表达非沪深标的。
    """

    reference: ExternalOrderRef
    security: TerminalSecurity
    side: HostSide
    quantity: int
    limit_price: Decimal
    filled_quantity: int
    filled_amount: Decimal | None
    fact: Fact
    cancelled_quantity: int = 0
    resource_rejected: bool = False


@dataclass(frozen=True)
class CapturedActivity:
    """
    经终端边界核验的连续活动切片；所有委托与成交均已转换为宿主领域模型。
    """

    account_id: str
    observed_at: datetime
    orders: tuple[CapturedOrder, ...]
    fills: tuple[ExternalFill, ...]


@dataclass(frozen=True)
class ActivityCapture:
    """
    单次终端活动采集的宿主结果；完整覆盖时提供 activity，否则保留失败原因与可选的当日独立活动。
    """

    activity: CapturedActivity | None
    error: Rejected | None = None
    identity_blocked: bool = False
    current: CapturedActivity | None = None
    current_error: Rejected | None = None


@dataclass(frozen=True)
class CapturedAccount:
    """
    经终端边界核验的账户资产快照与分项可用状态。
    """

    snapshot: AccountSnapshot
    has_cash: bool
    has_holdings: bool
    has_freezes: bool


@dataclass(frozen=True)
class ReconciliationCapture:
    """
    单次联合核对采集结果；活动与资产的脱敏、校验与模型转换均在终端边界完成。
    """

    activity: ActivityCapture
    account: CapturedAccount | None = None
    account_error: Rejected | None = None


def _to_captured_order(order: TerminalOrderEvidence) -> CapturedOrder:
    return CapturedOrder(
        reference=order.reference,
        security=order.security,
        side=order.side,
        quantity=order.quantity,
        limit_price=order.limit_price,
        filled_quantity=order.filled_quantity,
        filled_amount=order.filled_amount,
        fact=_ORDER_STATUS_FACT[order.status],
        cancelled_quantity=order.cancelled_quantity,
        resource_rejected=order.resource_rejected,
    )


def _to_external_fill(fill: TerminalFillEvidence) -> ExternalFill:
    assert fill.side is not None and fill.occurred_at is not None
    market = cast(Literal["SH", "SZ"], fill.security.market)
    return ExternalFill(
        reference=fill.reference,
        fill_date=fill.fill_date,
        fill_id=fill.fill_id,
        security=Security(market, fill.security.code, fill.security.name),
        side=fill.side,
        quantity=fill.quantity,
        amount=fill.amount,
        occurred_at=fill.occurred_at,
    )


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
    同一数据库的终端适配；会话随启动固定，调用期限、发送闸门与排空由宿主 TerminalSession 负责。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        clock: Clock,
        session: TerminalSession | TerminalCapability | None,
        *,
        store: ExecutionStore | None = None,
    ) -> None:
        self.uow, self.clock = uow, clock
        self._late_replies = LateReplyStore()
        initial_session = (
            session if isinstance(session, TerminalSession) or session is None else TerminalSession(session, clock)
        )
        if initial_session is not None:
            initial_session.attach_late_replies(self._late_replies)
        self._session_instance: TerminalSession | None = initial_session
        self.store = store or ExecutionStore()
        self.observation: tuple[datetime, bool] | None = None
        self.submission_permit: Callable[[str, Plan], None] | None = None
        self.on_dispatch: Callable[[str], None] | None = None
        self.account_identity_failed: Callable[[], None] | None = None
        self._lock = RLock()
        self._account_bound = False

    @property
    def late_replies(self) -> LateReplyStore:
        return self._late_replies

    @property
    def session(self) -> TerminalSession | None:
        with self._lock:
            return self._session_instance

    @property
    def available(self) -> bool:
        """
        返回当前是否已挂载可用终端会话。
        """
        with self._lock:
            return self._session_instance is not None

    def replace_session(
        self,
        session: TerminalSession | TerminalCapability | None,
        *,
        revoke_previous: bool = False,
    ) -> TerminalSession | None:
        """
        原子替换当前终端会话、共享迟到回报缓存并重置账户绑定核验标志；可选立即撤销旧会话新调用许可。
        """
        next_session = (
            session
            if isinstance(session, TerminalSession) or session is None
            else TerminalSession(session, self.clock, late_replies=self._late_replies)
        )
        if next_session is not None:
            next_session.attach_late_replies(self._late_replies)
        with self._lock:
            previous = self._session_instance
            self._session_instance = next_session
            self._account_bound = False
            self.observation = None
        if revoke_previous and previous is not None:
            previous.revoke()
        return previous

    def close(self) -> None:
        """
        撤销新调用许可并等待在途终端调用退出；不关闭插件容器。
        """
        with self._lock:
            session = self._session_instance
        if session is not None:
            session.close()

    def _session(self) -> TerminalSession:
        with self._lock:
            session = self._session_instance
        if session is None:
            raise Rejected(Problem("read_failed", "终端插件不可用，请检查插件设置并连接"))
        return session

    def _call(
        self,
        deadline: datetime,
        request_id: str = "",
        allowed: Callable[[], bool] | None = None,
        permit_send: Callable[[], None] | None = None,
        *,
        read_only: bool = False,
    ) -> TerminalCall:
        budget = self._call_budget(deadline, read_only=read_only)
        on_dispatch = self.on_dispatch
        return TerminalCall(
            deadline=deadline,
            budget_seconds=budget,
            stop=CallStop(lambda: self.clock.now() < deadline and (allowed is None or allowed())),
            request_id=request_id,
            permit_send=permit_send,
            identity_failed=self.account_identity_failed,
            on_dispatch=(lambda: on_dispatch(request_id)) if request_id and on_dispatch is not None else None,
        )

    def _call_budget(self, deadline: datetime, *, read_only: bool) -> float:
        cap = _READ_BUDGET_SECONDS if read_only else _ACTION_BUDGET_SECONDS
        return min(cap, (deadline - self.clock.now()).total_seconds())

    def _binding(self, *, establish: bool = False) -> None:
        """
        核验会话账户与本库绑定的账户一致；只有账户和活动读取可以在新库上建立绑定。
        """
        with self._lock:
            if self._account_bound:
                return
            session = self._session()
            account_id = session.account_id
        if establish:
            with self.uow.write() as tx:
                if self.store.bind_account_id(tx, account_id) != account_id:
                    raise Rejected(Problem("blocked", "终端会话不属于本库已核验的账户"))
        else:
            with self.uow.read() as tx:
                if self.store.get_bound_account_id(tx) != account_id:
                    raise Rejected(Problem("blocked", "终端会话不属于本库已核验的账户"))
        with self._lock:
            if self._session_instance is session:
                self._account_bound = True

    def _origins(self) -> dict[tuple[date, str], tuple[str, Plan]]:
        with self.uow.read() as tx:
            return {
                (item.trading_date, item.external_order_id): (item.order_id, item.plan)
                for item in self.store.list_bound_origins(tx)
            }

    def _sanitize_error(self, reason: str | None, evidence: ReconciliationEvidence) -> str | None:
        if not reason:
            return None
        account_ids = {
            *(
                part.account_id
                for part in (evidence.activity, evidence.account)
                if part is not None and part.account_id
            ),
            *((self.session.account_id,) if self.session is not None and self.session.account_id else ()),
        }
        for account_id in account_ids:
            reason = reason.replace(account_id, "***")
        return reason

    def capture_reconciliation(
        self, start: date, end: date, deadline: datetime, revision: int
    ) -> ReconciliationCapture:
        """
        以一个终端调用完成联合核对采集，并在终端边界完成脱敏、校验及宿主模型转换。
        """
        raw = self.reconciliation(start, end, deadline)
        activity_failure = self._sanitize_error(raw.activity_error, raw)
        activity_capture = self._validate_raw_activity(raw.activity, start, end, read_error=activity_failure)
        if activity_capture.identity_blocked:
            return ReconciliationCapture(activity=activity_capture)
        captured_account: CapturedAccount | None = None
        account_error: Rejected | None = None
        if raw.account is None:
            account_error = Rejected(Problem("read_failed", "未取得资产核对证据"))
        else:
            try:
                snapshot = self.account_evidence(raw.account, revision)
            except Rejected as exc:
                account_error = exc
            else:
                captured_account = CapturedAccount(
                    snapshot=snapshot,
                    has_cash=raw.account.available_cash is not None,
                    has_holdings=raw.account.positions is not None,
                    has_freezes=raw.account.freezes is not None,
                )
        if account_error is not None and account_error.problem.code == "blocked":
            return ReconciliationCapture(activity=activity_capture, account_error=account_error)
        if (
            activity_capture.error is not None
            and raw.activity is not None
            and raw.activity.current is not None
            and start < end
        ):
            activity_capture = self._attach_current_activity(activity_capture, raw.activity.current, end)
        return ReconciliationCapture(
            activity=activity_capture,
            account=captured_account,
            account_error=account_error,
        )

    def reconciliation(self, start: date, end: date, deadline: datetime) -> ReconciliationEvidence:
        """
        以一个终端调用取得完整核对证据，身份或日期核验失败时拒绝整轮。
        """
        try:
            session, call = self._session(), self._call(deadline, read_only=True)
            return session.reconciliation(start, end, call)
        except Rejected as exc:
            if exc.problem.code == "blocked":
                self.observation = (self.clock.now(), False)
                raise Rejected(Problem("blocked", "终端原账户或日期核验失败")) from exc
            if exc.problem.code == "timeout":
                raise Rejected(Problem("timeout", "账户核对在本次读取期限内未完成")) from exc
            if exc.problem.code == "read_failed":
                self.observation = (self.clock.now(), False)
            raise
        except TimeoutError as exc:
            raise Rejected(Problem("timeout", "账户核对在本次读取期限内未完成")) from exc
        except Exception as exc:
            self.observation = (self.clock.now(), False)
            raise Rejected(Problem("read_failed", "终端账户核对未取得证据，请检查终端状态和配置")) from exc

    def account_evidence(self, evidence: AccountEvidence, revision: int) -> AccountSnapshot:
        """
        核验本轮账户并转换实测资产；资产字段读取状态由核对者独立记录。
        """
        invalid = Rejected(Problem("insufficient_evidence", "账户证据时间、现金、持仓或冻结不一致"))
        session = self._session()
        if not evidence.account_id or evidence.account_id != session.account_id:
            raise Rejected(Problem("blocked", "终端账户身份不一致"))
        evidence_freezes = evidence.freezes or ()
        if (
            evidence.observed_at.utcoffset() is None
            or not 0 <= (self.clock.now() - evidence.observed_at).total_seconds() <= _MAX_EVIDENCE_AGE_SECONDS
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
            market = position.security.market
            if market not in ("SH", "SZ"):
                raise invalid
            security = Security(market, position.security.code, position.security.name)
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
                    if f.order.security == position.security and f.order.side == "sell"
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
            if not self._valid_new_freeze(freezes, order_id, frozen, plan):
                raise invalid
            freezes[order_id] = AccountFreeze(order_id, frozen.cash, frozen.quantity)
            frozen_shares[plan.position.security] += frozen.quantity
        if not self._freeze_totals_fit(evidence, holdings, freezes, frozen_shares):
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
    def _valid_new_freeze(freezes: dict[str, AccountFreeze], order_id: str, frozen: OrderFreeze, plan: Plan) -> bool:
        return (
            order_id not in freezes
            and frozen.cash.is_finite()
            and frozen.cash >= 0
            and frozen.quantity >= 0
            and (frozen.quantity == 0 if plan.side == "buy" else frozen.cash == 0)
        )

    @staticmethod
    def _freeze_totals_fit(
        evidence: AccountEvidence,
        holdings: dict[Security, AccountHolding],
        freezes: dict[str, AccountFreeze],
        frozen_shares: Counter[Security],
    ) -> bool:
        frozen_cash_exceeds = (
            evidence.frozen_cash is not None
            and sum((f.cash for f in freezes.values()), Decimal(0)) > evidence.frozen_cash
        )
        frozen_shares_exceed = evidence.positions is not None and any(
            quantity > (holdings[security].shares - holdings[security].sellable_shares if security in holdings else 0)
            for security, quantity in frozen_shares.items()
        )
        return not (frozen_cash_exceeds or frozen_shares_exceed)

    @staticmethod
    def _matches(order: TerminalOrderEvidence | CapturedOrder, plan: Plan) -> bool:
        return (
            order.security.market,
            order.security.code,
            order.side,
            order.quantity,
            order.limit_price,
        ) == (plan.position.security.market, plan.position.security.code, plan.side, plan.shares, plan.limit_price)

    def _origin(self, order: Order) -> tuple[Plan, date]:
        self._binding()
        with self.uow.read() as tx:
            record = self.store.get_order_origin(tx, order.order_id)
            return record.plan, record.trading_date

    def _validate_amounts(self, plan: Plan, proof: OrderEvidence, order: Order) -> None:
        history = ()
        if order.filled_shares and proof.cumulative_amount is not None:
            with self.uow.read() as tx:
                history = self.store.list_evidence(tx, order_id=order.order_id)
        validate_amounts(plan, proof, history)

    def _request(self, plan: Plan, day: date) -> OrderRequest:
        security = plan.position.security
        return OrderRequest(
            self._session().account_id,
            day,
            TerminalSecurity(security.market, security.code, security.name),
            plan.side,
            plan.limit_price,
            plan.shares,
        )

    def _e(self, oid: str, day: date, ext: str | None, fact: Fact, source: str) -> OrderEvidence:
        return OrderEvidence(uuid4().hex, oid, ext, self.clock.now(), day, source, fact, None, None, ())

    def _send_evidence(self, oid: str, day: date, proof: SendEvidence) -> OrderEvidence:
        ref = proof.reference
        if ref is not None and (ref.account_id != self._session().account_id or ref.order_date != day):
            return self._e(oid, day, None, "unknown", "插件回报账户或原委托日不一致")
        fact = _SEND_STATUS_FACT[proof.status]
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

        def send_order() -> OrderEvidence:
            def permit() -> None:
                if self.submission_permit is not None:
                    self.submission_permit(order_id, plan)

            proof = self._session().send(self._request(plan, day), self._call(end, order_id, permit_send=permit))
            return self._send_evidence(order_id, day, proof)

        outcome = capture_untrusted(
            send_order,
            on_failure=lambda _: logger.exception("terminal.send_unknown", order_id=order_id, plan_id=plan.plan_id),
            catch_system_exit=False,
        )
        if outcome.failure is not None:
            return self._e(order_id, day, None, "unknown", "未确认终端发送结果")
        assert outcome.value is not None
        return outcome.value

    def query(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        按本地绑定的原单身份查询；仅返回可关联的终端证据，未能核实则报告原因。
        """
        _plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderRef(self._session().account_id, day, ext) if ext else None
        try:
            result = self._session().query(ref, self._call(deadline, order.order_id))
        except Exception as exc:
            raise Rejected(Problem("read_failed", "本次未能核实原单委托与成交")) from exc
        return self.order_evidence(order, result, require_match=True)

    def capture_activity(self, start: date, end: date, deadline: datetime) -> ActivityCapture:
        """
        读取并校验账户活动，全部输出转换为宿主领域模型；存在历史缺口时保留原因及可选的当日独立活动。
        """
        session = self._session()
        try:
            raw = session.activity(start, end, self._call(deadline, read_only=True))
        except Rejected as exc:
            if exc.problem.code == "blocked":
                raise Rejected(Problem("blocked", "终端原账户或日期核验失败")) from exc
            raise
        capture = self._validate_raw_activity(raw, start, end)
        if capture.error is not None and not capture.identity_blocked and raw.current is not None and start < end:
            capture = self._attach_current_activity(capture, raw.current, end)
        return capture

    def _validate_raw_activity(
        self,
        raw: ActivityEvidence | None,
        start: date,
        end: date,
        *,
        read_error: str | None = None,
    ) -> ActivityCapture:
        if raw is None:
            return ActivityCapture(
                None, error=Rejected(Problem("read_failed", read_error or "未取得完整委托和成交证据"))
            )
        if read_error is not None and not raw.complete:
            if self.session is not None and raw.account_id != self.session.account_id:
                return ActivityCapture(
                    None,
                    error=Rejected(Problem("blocked", "终端活动账户身份不一致")),
                    identity_blocked=True,
                )
            return ActivityCapture(None, error=Rejected(Problem("read_failed", read_error)))
        try:
            validated = self._validate_activity_evidence(raw, start, end)
        except Rejected as exc:
            return ActivityCapture(None, error=exc, identity_blocked=exc.problem.code == "blocked")
        return ActivityCapture(activity=validated)

    def _attach_current_activity(
        self, capture: ActivityCapture, current: ActivityEvidence, day: date
    ) -> ActivityCapture:
        try:
            validated = self._validate_activity_evidence(current, day, day)
        except Rejected as exc:
            return replace(capture, current_error=exc)
        return replace(capture, current=validated)

    def _validate_activity_evidence(self, result: ActivityEvidence, start: date, end: date) -> CapturedActivity:
        """
        核验联合或独立采集的同账户活动证据，并转换为宿主领域的 CapturedActivity。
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
                or f.security.market == "BJ"
                for f in result.fills
            )
            or len({o.reference for o in result.orders}) != len(result.orders)
            or len({(f.reference, f.fill_date, f.fill_id) for f in result.fills}) != len(result.fills)
        ):
            raise Rejected(Problem("insufficient_evidence", result.reason or "账户活动覆盖不完整或身份不一致"))
        self._binding(establish=True)
        return CapturedActivity(
            account_id=result.account_id,
            observed_at=result.observed_at,
            orders=tuple(_to_captured_order(o) for o in result.orders),
            fills=tuple(_to_external_fill(f) for f in result.fills),
        )

    def order_evidence_from_activity(self, order: Order, activity: CapturedActivity) -> OrderEvidence:
        """
        从已核验的宿主活动切片中提取精确原单证据，不再次读取终端。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderRef(self._session().account_id, day, ext) if ext else None
        original = next((o for o in activity.orders if o.reference == ref), None) if ref is not None else None
        if original is None or not self._matches(original, plan):
            return self._e(order.order_id, day, ext, "unknown", "未取得与原单完全一致的终端证据")
        try:
            details: list[Fill] = []
            for fill in activity.fills:
                if fill.reference != ref:
                    continue
                if fill.security != plan.position.security or fill.side != original.side:
                    raise ValueError("成交与原单身份不一致")
                details.append(
                    Fill(
                        fill.fill_id,
                        order.order_id,
                        original.reference.contract_number,
                        fill.fill_date,
                        fill.quantity,
                        fill.amount,
                        occurred_at=fill.occurred_at,
                    )
                )
            proof = OrderEvidence(
                uuid4().hex,
                order.order_id,
                ext,
                self.clock.now(),
                day,
                "终端委托及逐笔成交",
                original.fact,
                original.filled_quantity,
                original.cancelled_quantity,
                tuple(details),
                original.filled_amount,
                original.fact == "rejected" and original.resource_rejected,
            )
            self._validate_amounts(plan, proof, order)
            return proof
        except Rejected, ValueError:
            return self._e(order.order_id, day, ext, "unknown", "原单或成交未取得一致证据")

    def _late_cancel_note(
        self,
        ref: ExternalOrderRef | None,
        late_cancel: SendEvidence,
        *,
        terminal_fact: bool,
    ) -> str:
        if ref is None or late_cancel.reference != ref:
            return "（迟到撤单回报与原单身份不一致，保留原单与预占）"
        if late_cancel.status in ("accepted", "echo"):
            return "（已收到迟到撤单回报）" if terminal_fact else "（已收到迟到撤单回报，不代表已撤余量）"
        if late_cancel.status == "rejected":
            return "（迟到撤单回报显示拒绝）"
        return "（迟到撤单结果仍未确认）"

    def _late_cancel_evidence(
        self,
        order_id: str,
        day: date,
        ext: str | None,
        ref: ExternalOrderRef | None,
        late_cancel: SendEvidence,
        *,
        require_match: bool,
    ) -> OrderEvidence:
        if ref is None or late_cancel.reference != ref:
            if require_match:
                raise Rejected(Problem("insufficient_evidence", "迟到撤单回报与原单身份不一致，保留原单与预占"))
            return self._e(order_id, day, ext, "unknown", "迟到撤单回报与原单身份不一致，保留原单与预占")
        if late_cancel.status in ("accepted", "echo"):
            return self._e(order_id, day, ext, "accepted", "已收到迟到撤单回报，不代表已撤余量")
        if late_cancel.status == "rejected":
            if require_match:
                raise Rejected(Problem("insufficient_evidence", "迟到撤单回报显示终端拒绝撤单，仍需核对原单"))
            return self._e(order_id, day, ext, "unknown", "迟到撤单回报显示终端拒绝撤单，仍需核对原单")
        if require_match:
            raise Rejected(Problem("insufficient_evidence", "迟到撤单结果仍未确认，保留原单与预占"))
        return self._e(order_id, day, ext, "unknown", "迟到撤单结果仍未确认，保留原单与预占")

    def order_evidence(
        self, order: Order, result: TerminalQueryResult, *, require_match: bool = False
    ) -> OrderEvidence:
        """
        将精确匹配的事实转换为原单证据，不再次读取终端；直接查询时报告未匹配或无法核实的原因。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderRef(self._session().account_id, day, ext) if ext else None
        try:
            if result.late_send is not None:
                evidence = self._send_evidence(order.order_id, day, result.late_send)
                if require_match and evidence.fact == "unknown" and evidence.external_order_id is None:
                    raise Rejected(Problem("insufficient_evidence", "迟到的发送回报仍不足以核实原单"))
                return evidence
            query_ev = result.query
            original = query_ev.order
            if original is None or original.reference != ref or not self._matches(original, plan):
                if result.late_cancel is not None:
                    return self._late_cancel_evidence(
                        order.order_id,
                        day,
                        ext,
                        ref,
                        result.late_cancel,
                        require_match=require_match,
                    )
                if require_match:
                    if ref is None:
                        message = "原单缺少券商编号，且未取得可核实的迟到发送回报"
                    elif original is None and query_ev.not_found and not query_ev.fills:
                        message = "原委托日的历史表未找到匹配委托"
                    elif original is not None:
                        message = "终端返回的委托与原单身份或原计划不一致"
                    else:
                        message = "本次未能核实原单委托与成交"
                    raise Rejected(Problem("insufficient_evidence", message))
                return self._e(order.order_id, day, ext, "unknown", "未取得与原单完全一致的终端证据")
            details = []
            for fill in query_ev.fills:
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
                        occurred_at=fill.occurred_at,
                    )
                )
            fact = _ORDER_STATUS_FACT[original.status]
            source_reference = "终端委托及逐笔成交"
            if result.late_cancel is not None:
                source_reference += self._late_cancel_note(
                    ref,
                    result.late_cancel,
                    terminal_fact=fact in ("filled", "remainder_cancelled", "rejected"),
                )
            proof = OrderEvidence(
                uuid4().hex,
                order.order_id,
                ext,
                self.clock.now(),
                day,
                source_reference,
                fact,
                original.filled_quantity,
                original.cancelled_quantity,
                tuple(details),
                original.filled_amount,
                fact == "rejected" and original.resource_rejected,
            )
            self._validate_amounts(plan, proof, order)
            return proof
        except Rejected:
            if require_match:
                raise
        except Exception as exc:
            if require_match:
                raise Rejected(Problem("insufficient_evidence", "原单或成交证据不一致")) from exc
        return self._e(order.order_id, day, ext, "unknown", "原单或成交未取得一致证据")

    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence:
        """
        原单与交易时段核验后单次撤单，未知结果保留原委托及预占。
        """
        plan, day = self._origin(order)
        ext = order.external_order_id
        if not ext or not cancellable(self.clock.now()):
            raise Rejected(Problem("unsupported", "缺合同号或不在允许撤单时段"))
        ref = ExternalOrderRef(self._session().account_id, day, ext)
        proof = self._session().cancel(
            self._request(plan, day),
            ref,
            self._call(deadline, order.order_id, allowed=lambda: cancellable(self.clock.now())),
        )
        if proof.status == "not_sent":
            raise Rejected(Problem("unsupported", "撤单在发送点之前停止"))
        if proof.status == "rejected":
            raise Rejected(Problem("blocked", "终端明确拒绝本次撤单"))
        if proof.reference != ref or proof.status not in ("accepted", "echo"):
            raise TimeoutError("未确认终端撤单结果")
        return self._e(order.order_id, day, ext, "accepted", "撤单请求回报不代表已撤余量")
