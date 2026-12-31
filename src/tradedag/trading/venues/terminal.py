"""
实盘终端场所：受管会话 TerminalSession、迟到回报缓存与工作台终端适配 WorkbenchTerminal。
所有发送许可、发送点记录与账户身份阻断回调均通过不可变 TerminalDispatchHooks 显式注入或按调用传入。
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from threading import Condition, Event, Lock, RLock, Thread
from time import monotonic
from typing import Literal, Protocol, cast
from uuid import uuid4

from tradedag_sdk.terminal import (
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    OrderFreeze,
    OrderRequest,
    OrderStatus,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    SendStatus,
    StopSignal,
    TerminalCapability,
    TerminalSecurity,
)
from tradedag_sdk.terminal import (
    FillEvidence as TerminalFillEvidence,
)
from tradedag_sdk.terminal import (
    OrderEvidence as SdkOrderEvidence,
)
from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected, Security
from tradedag_sdk.types import Side as HostSide

from tradedag.kernel.errors import UntrustedBoundary, UntrustedFailure, capture_untrusted
from tradedag.kernel.rules import CENT, cancellable
from tradedag.kernel.tx import ReadTx, UnitOfWork, WriteTx
from tradedag.platform.logging import logger
from tradedag.trading.execution.evidence import validate_amounts
from tradedag.trading.models import (
    AccountFreeze,
    AccountHolding,
    AccountSnapshot,
    BoundOrigin,
    ExternalFill,
    Fill,
    Order,
    OrderOrigin,
    Plan,
    TerminalOrderEvidence,
)
from tradedag.trading.rules import phase_end
from tradedag.trading.venues import TerminalDispatchHooks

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


class TerminalOriginStore(Protocol):
    """
    实盘终端场所所需的账户绑定与原单查询最小存储协议，隔离执行域私有 SQL 模块。
    """

    def bind_account_id(self, tx: WriteTx, account_id: str) -> str: ...

    def get_bound_account_id(self, tx: ReadTx) -> str | None: ...

    def list_bound_origins(self, tx: ReadTx) -> tuple[BoundOrigin, ...]: ...

    def get_order_origin(self, tx: ReadTx, order_id: str) -> OrderOrigin: ...

    def list_evidence(self, tx: ReadTx, *, order_id: str | None = None) -> tuple[TerminalOrderEvidence, ...]: ...


class _PermitDenied(RuntimeError):
    pass


class _CombinedStop:
    def __init__(self, first: StopSignal, second: StopSignal | None, is_closed: Callable[[], bool]) -> None:
        self._first = first
        self._second = second
        self._is_closed = is_closed

    def is_set(self) -> bool:
        return self._is_closed() or self._first.is_set() or (self._second is not None and self._second.is_set())


@dataclass(frozen=True)
class TerminalCall:
    """
    单次终端调用的宿主运行参数，不向插件暴露内部回调或请求关联键。
    """

    deadline: datetime
    budget_seconds: float
    stop: StopSignal | None = None
    request_id: str = ""
    permit_send: Callable[[], None] | None = None
    identity_failed: Callable[[], None] | None = None
    on_dispatch: Callable[[], None] | None = None


class LateReplyStore:
    """
    跨终端会话切换保留的迟到发送与撤单回报缓存；按原请求键至多消费一次，避免丢失或重复关联。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._sends: dict[str, SendEvidence] = {}
        self._cancels: dict[str, SendEvidence] = {}

    def record_send(self, request_id: str, evidence: SendEvidence) -> None:
        """
        记录一次超时期满后返回的迟到下单回报。
        """
        if not request_id:
            return
        with self._lock:
            self._sends[request_id] = evidence

    def pop_send(self, request_id: str) -> SendEvidence | None:
        """
        消费并移除指定请求的迟到下单回报。
        """
        if not request_id:
            return None
        with self._lock:
            return self._sends.pop(request_id, None)

    def record_cancel(self, request_id: str, evidence: SendEvidence) -> None:
        """
        记录一次跨发送点后超时返回的迟到撤单回报。
        """
        if not request_id:
            return
        with self._lock:
            self._cancels[request_id] = evidence

    def pop_cancel(self, request_id: str) -> SendEvidence | None:
        """
        消费并移除指定请求的迟到撤单回报。
        """
        if not request_id:
            return None
        with self._lock:
            return self._cancels.pop(request_id, None)

    def merge_from(self, other: LateReplyStore) -> None:
        """
        将另一缓存中尚未消费的迟到回报迁移至当前缓存。
        """
        if other is self:
            return
        with other._lock:
            sends = dict(other._sends)
            cancels = dict(other._cancels)
            other._sends.clear()
            other._cancels.clear()
        with self._lock:
            for key, value in sends.items():
                self._sends.setdefault(key, value)
            for key, value in cancels.items():
                self._cancels.setdefault(key, value)


@dataclass(frozen=True)
class TerminalQueryResult:
    """
    宿主终端查询结果：合并插件单笔查询证据与宿主保留的迟到发送或撤单回报。
    """

    query: QueryEvidence = field(default_factory=QueryEvidence)
    late_send: SendEvidence | None = None
    late_cancel: SendEvidence | None = None


class _SendGate:
    def __init__(
        self,
        *,
        deadline_monotonic: float,
        clock: Clock,
        stop: StopSignal,
        permit_send: Callable[[], None] | None,
        on_dispatch: Callable[[], None] | None,
    ) -> None:
        self._deadline = deadline_monotonic
        self._clock = clock
        self._stop = stop
        self._permit_send = permit_send
        self._on_dispatch = on_dispatch
        self._lock = Lock()
        self._dispatched = False
        self._expired = False

    @property
    def dispatched(self) -> bool:
        with self._lock:
            return self._dispatched

    def remaining(self) -> float:
        return max(0.0, self._deadline - self._clock.monotonic())

    def check(self) -> None:
        if self.remaining() <= 0 or self._stop.is_set():
            raise Rejected(Problem("timeout", "截止时间已到或已停止，尚未发送。"))

    def _check_permit(self) -> None:
        if self._permit_send is None:
            return
        try:
            self._permit_send()
        except Rejected as exc:
            raise _PermitDenied(exc.problem.message) from exc

    def dispatch[T](self, action: Callable[[], T], *, verify_identity: Callable[[], None] | None = None) -> T:
        with self._lock:
            if self._dispatched:
                raise RuntimeError("同一次调用不能再次申请发送许可。")
            if self._expired:
                raise Rejected(Problem("timeout", "等待期限已到，尚未发送。"))
        self.check()
        self._check_permit()
        if verify_identity is not None:
            verify_identity()
            self.check()
            self._check_permit()
        with self._lock:
            if self._expired:
                raise Rejected(Problem("timeout", "等待期限已到，尚未发送。"))
            if self._dispatched:
                raise RuntimeError("同一次调用不能再次申请发送许可。")
            self.check()
            self._dispatched = True
        if self._on_dispatch is not None:
            self._on_dispatch()
        return action()

    def expire(self) -> bool:
        with self._lock:
            self._expired = True
            return self._dispatched


def _identity_record_failure(call: TerminalCall) -> UntrustedFailure | None:
    if call.identity_failed is None:
        return None
    outcome = capture_untrusted(
        call.identity_failed,
        on_failure=lambda _: logger.exception("terminal.identity_record_failed", request_id=call.request_id),
    )
    return outcome.failure


def _identity_exception(failure: UntrustedFailure) -> Exception:
    return RuntimeError("终端核验失败记录异常退出") if isinstance(failure, SystemExit) else failure


def _driver_exception(failure: UntrustedFailure) -> Exception:
    return RuntimeError("终端驱动异常退出") if isinstance(failure, SystemExit) else failure


class TerminalSession:
    """
    包装一个终端能力对象：管理总期限、超时不中断原生驱动、迟到发送回报缓存与排空关闭。
    """

    def __init__(
        self,
        adapter: TerminalCapability,
        clock: Clock,
        *,
        late_replies: LateReplyStore | None = None,
    ) -> None:
        self.adapter = adapter
        self.clock = clock
        self.account_id = adapter.account_id
        self._cond = Condition()
        self._in_flight = 0
        self._in_flight_trades = 0
        self._paused = False
        self._closed = False
        self._stop = Event()
        self._late_lock = Lock()
        self._late_replies = late_replies if late_replies is not None else LateReplyStore()

    def attach_late_replies(self, store: LateReplyStore) -> None:
        """
        将本会话的迟到回报接收器切换到宿主共享缓存，并迁移尚未消费的回报。
        """
        with self._late_lock:
            previous = self._late_replies
            if previous is store:
                return
            store.merge_from(previous)
            self._late_replies = store

    def _call_read[T](self, call: TerminalCall, work: Callable[[StopSignal], T]) -> T:
        budget = call.budget_seconds
        if budget <= 0:
            raise Rejected(Problem("timeout", "终端读取期限已到"))
        with self._cond:
            if self._closed:
                raise Rejected(Problem("read_failed", "终端会话已关闭"))
            if self._paused:
                raise Rejected(Problem("busy", "终端正在切换，请稍后重试"))
            self._in_flight += 1
        call_stop = Event()
        combined = _CombinedStop(call_stop, call.stop, lambda: self._closed or self._stop.is_set())
        deadline_monotonic = self.clock.monotonic() + budget
        result: Future[T] = Future()

        def run() -> None:
            def record_failure(failure: UntrustedFailure) -> None:
                if not isinstance(failure, Rejected):
                    logger.exception("terminal.read_failed", request_id=call.request_id)

            try:
                with UntrustedBoundary(on_failure=record_failure) as boundary:
                    if combined.is_set():
                        raise Rejected(Problem("timeout", "终端读取已停止"))
                    result.set_result(work(combined))
                if boundary.failure is not None:
                    failure = boundary.failure
                    if isinstance(failure, Rejected):
                        if failure.problem.code == "blocked" and call.identity_failed is not None:
                            identity_failure = _identity_record_failure(call)
                            if identity_failure is not None:
                                result.set_exception(_identity_exception(identity_failure))
                            else:
                                result.set_exception(failure)
                        else:
                            result.set_exception(failure)
                    else:
                        result.set_exception(_driver_exception(failure))
            finally:
                if not result.done():
                    result.set_exception(RuntimeError("终端驱动未返回结果"))
                with self._cond:
                    self._in_flight -= 1
                    if self._in_flight == 0:
                        self._cond.notify_all()

        Thread(target=logger.wrap(run), name="terminal-call", daemon=True).start()
        try:
            remaining = max(0.0, deadline_monotonic - self.clock.monotonic())
            return result.result(timeout=remaining)
        except TimeoutError:
            call_stop.set()
            logger.warning("terminal.read_timeout", request_id=call.request_id)
            raise Rejected(Problem("timeout", "终端读取在期限内未完成")) from None

    def _call_action(
        self,
        call: TerminalCall,
        work: Callable[[_SendGate], SendEvidence],
        reference: ExternalOrderRef | None = None,
        *,
        late_kind: Literal["send", "cancel"] | None = None,
    ) -> SendEvidence:
        budget = call.budget_seconds
        if budget <= 0:
            return SendEvidence("not_sent", reference, "在发送点之前已到期，未发送")
        with self._cond:
            if self._closed:
                return SendEvidence("not_sent", reference, "终端会话已关闭，未发送")
            if self._paused:
                return SendEvidence("not_sent", reference, "终端正在切换，尚未发送")
            self._in_flight += 1
            self._in_flight_trades += 1
        call_stop = Event()
        combined = _CombinedStop(call_stop, call.stop, lambda: self._closed or self._stop.is_set())
        gate = _SendGate(
            deadline_monotonic=self.clock.monotonic() + budget,
            clock=self.clock,
            stop=combined,
            permit_send=call.permit_send,
            on_dispatch=call.on_dispatch,
        )
        result: Future[SendEvidence] = Future()

        def run() -> None:
            def record_failure(failure: UntrustedFailure) -> None:
                if isinstance(failure, (_PermitDenied, Rejected)):
                    return
                logger.exception(
                    "terminal.failed",
                    request_id=call.request_id,
                    phase="after_dispatch" if gate.dispatched else "before_dispatch",
                )

            def resolve_rejected(failure: Rejected) -> None:
                if failure.problem.code == "blocked" and call.identity_failed is not None:
                    identity_failure = _identity_record_failure(call)
                    if identity_failure is not None:
                        result.set_exception(_identity_exception(identity_failure))
                        return
                if gate.dispatched:
                    result.set_result(SendEvidence("unknown", reference, "跨发送点后不能证明未发送"))
                elif failure.problem.code == "blocked":
                    result.set_result(SendEvidence("not_sent", reference, "终端原账户或日期核验失败，未发送"))
                else:
                    result.set_result(SendEvidence("not_sent", reference, "在发送点之前停止，未发送"))

            try:
                with UntrustedBoundary(on_failure=record_failure) as boundary:
                    gate.check()
                    proof = work(gate)
                    if not gate.dispatched and proof.status != "not_sent":
                        proof = SendEvidence("unknown", reference, "驱动未提供发送点证据")
                    elif gate.dispatched and proof.status == "not_sent":
                        proof = SendEvidence("unknown", reference, "跨发送点后不能证明未发送")
                    result.set_result(proof)
                if boundary.failure is not None:
                    failure = boundary.failure
                    if isinstance(failure, _PermitDenied):
                        logger.warning(
                            "terminal.stopped",
                            request_id=call.request_id,
                            status="possibly_sent" if gate.dispatched else "not_sent",
                        )
                        if gate.dispatched:
                            result.set_result(SendEvidence("unknown", reference, "跨发送点后不能证明未发送"))
                        else:
                            result.set_result(
                                SendEvidence("not_sent", reference, str(failure) or "在发送点之前停止，未发送")
                            )
                    elif isinstance(failure, Rejected):
                        logger.warning(
                            "terminal.stopped",
                            request_id=call.request_id,
                            status="possibly_sent" if gate.dispatched else "not_sent",
                        )
                        resolve_rejected(failure)
                    else:
                        result.set_exception(_driver_exception(failure))
            finally:
                if not result.done():
                    result.set_exception(RuntimeError("终端驱动未返回结果"))
                with self._cond:
                    self._in_flight -= 1
                    self._in_flight_trades -= 1
                    if self._in_flight == 0 or self._in_flight_trades == 0:
                        self._cond.notify_all()

        def collect(done: Future[SendEvidence]) -> None:
            if done.exception() is not None or not call.request_id:
                return
            with self._late_lock:
                store = self._late_replies
            if late_kind == "send":
                store.record_send(call.request_id, done.result())
            elif late_kind == "cancel":
                store.record_cancel(call.request_id, done.result())

        Thread(target=logger.wrap(run), name="terminal-call", daemon=True).start()
        outcome = capture_untrusted(
            lambda: result.result(timeout=gate.remaining()),
            catch_system_exit=False,
        )
        if outcome.failure is None:
            assert outcome.value is not None
            return outcome.value
        if isinstance(outcome.failure, TimeoutError):
            call_stop.set()
            dispatched = gate.expire()
            if late_kind == "send" or (late_kind == "cancel" and dispatched):
                result.add_done_callback(collect)
            logger.warning(
                "terminal.timeout",
                request_id=call.request_id,
                phase="after_dispatch" if dispatched else "before_dispatch",
            )
            if not dispatched:
                return SendEvidence("not_sent", reference, "已收回发送许可，确定未跨发送点")
            return SendEvidence("unknown", reference, "未确认终端动作结果")
        return SendEvidence("unknown", reference, "未确认终端动作结果")

    def account(self, call: TerminalCall) -> AccountEvidence:
        """
        读取账户可用资金、冻结资金、持仓及逐单冻结证据。
        """
        return self._call_read(call, lambda stop: self.adapter.account(call.deadline, stop=stop))

    def activity(self, start_date: date, end_date: date, call: TerminalCall) -> ActivityEvidence:
        """
        采集区间账户委托与成交活动；历史不可证实时可保留当日独立证据与缺口原因。
        """
        return self._call_read(call, lambda stop: self.adapter.activity(start_date, end_date, call.deadline, stop=stop))

    def reconciliation(self, start_date: date, end_date: date, call: TerminalCall) -> ReconciliationEvidence:
        """
        联合采集活动与资产证据；未覆盖默认实现的插件自动按序读取活动与资产。
        """
        return self._call_read(
            call, lambda stop: self.adapter.reconciliation(start_date, end_date, call.deadline, stop=stop)
        )

    def send(self, request: OrderRequest, call: TerminalCall) -> SendEvidence:
        """
        单次下单；迟到回报仅按原 request_id 提供给查询者。
        """
        return self._call_action(call, lambda gate: self.adapter.send(request, gate), late_kind="send")

    def query(self, reference: ExternalOrderRef | None, call: TerminalCall) -> TerminalQueryResult:
        """
        优先返回同一请求的迟到发送证据，缺少外部身份时不调用驱动猜配；同时附带至多一次迟到撤单回报。
        """
        with self._late_lock:
            store = self._late_replies
        late = store.pop_send(call.request_id)
        if late is not None:
            return TerminalQueryResult(late_send=late)
        if reference is None:
            return TerminalQueryResult(late_cancel=store.pop_cancel(call.request_id))
        evidence = self._call_read(call, lambda stop: self.adapter.query(reference, call.deadline, stop=stop))
        return TerminalQueryResult(query=evidence, late_cancel=store.pop_cancel(call.request_id))

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, call: TerminalCall) -> SendEvidence:
        """
        单次撤单；超时后由原单查询核对，不自动补发，已过发送点的迟到回报保留于共享缓存。
        """
        return self._call_action(
            call,
            lambda gate: self.adapter.cancel(request, reference, gate),
            reference,
            late_kind="cancel",
        )

    @property
    def has_in_flight(self) -> bool:
        """
        返回当前是否存在尚未退出的在途终端调用。
        """
        with self._cond:
            return self._in_flight > 0

    @property
    def has_in_flight_trade(self) -> bool:
        """
        返回当前是否存在尚未退出的下单或撤单调用。
        """
        with self._cond:
            return self._in_flight_trades > 0

    def pause_new_calls(self) -> None:
        """
        暂停接收新的终端调用；已进入执行的在途调用继续完成。
        """
        with self._cond:
            self._paused = True

    def resume_new_calls(self) -> None:
        """
        恢复接收新的终端调用；已关闭会话不会重新打开。
        """
        with self._cond:
            self._paused = False
            self._cond.notify_all()

    def begin_switch(self, timeout_seconds: float) -> bool:
        """
        暂停新调用并在宿主内部期限内等待在途原生调用结束；仍有未完成下单或撤单调用时恢复接单并返回 False。
        """
        deadline = monotonic() + max(0.0, timeout_seconds)
        with self._cond:
            self._paused = True
            while self._in_flight > 0:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            if self._in_flight_trades > 0:
                self._paused = False
                self._cond.notify_all()
                return False
            return True

    def revoke(self) -> None:
        """
        立即撤销新调用许可并置位协作停止信号，不阻塞等待在途调用退出。
        """
        with self._cond:
            self._closed = True
            self._stop.set()

    def close(self) -> None:
        """
        撤销新发送许可并等待在途调用退出；不调用插件容器的 close()，可重复调用。
        """
        with self._cond:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._cond.wait()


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


def _to_captured_order(order: SdkOrderEvidence) -> CapturedOrder:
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
    所有发送许可、发送点通知与身份阻断回调均通过不可变 TerminalDispatchHooks 传入，不依赖可变属性回填。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        clock: Clock,
        session: TerminalSession | TerminalCapability | None,
        *,
        origin_store: TerminalOriginStore,
        default_hooks: TerminalDispatchHooks | None = None,
    ) -> None:
        self.uow = uow
        self.clock = clock
        self._late_replies = LateReplyStore()
        initial_session = (
            session if isinstance(session, TerminalSession) or session is None else TerminalSession(session, clock)
        )
        if initial_session is not None:
            initial_session.attach_late_replies(self._late_replies)
        self._session_instance: TerminalSession | None = initial_session
        self._origin_store = origin_store
        self._default_hooks = default_hooks or TerminalDispatchHooks()
        self.observation: tuple[datetime, bool] | None = None
        self._lock = RLock()
        self._account_bound = False

    def _resolve_hooks(self, hooks: TerminalDispatchHooks | None) -> TerminalDispatchHooks:
        if hooks is None:
            return self._default_hooks
        return TerminalDispatchHooks(
            permit_send=hooks.permit_send if hooks.permit_send is not None else self._default_hooks.permit_send,
            on_dispatch=hooks.on_dispatch if hooks.on_dispatch is not None else self._default_hooks.on_dispatch,
            on_identity_failed=(
                hooks.on_identity_failed
                if hooks.on_identity_failed is not None
                else self._default_hooks.on_identity_failed
            ),
        )

    @property
    def late_replies(self) -> LateReplyStore:
        """
        返回跨会话共享的迟到回报缓存。
        """
        return self._late_replies

    @property
    def session(self) -> TerminalSession | None:
        """
        返回当前挂载的受管终端会话。
        """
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
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalCall:
        effective = self._resolve_hooks(hooks)
        budget = self._call_budget(deadline, read_only=read_only)
        on_dispatch = effective.on_dispatch
        return TerminalCall(
            deadline=deadline,
            budget_seconds=budget,
            stop=CallStop(lambda: self.clock.now() < deadline and (allowed is None or allowed())),
            request_id=request_id,
            permit_send=permit_send,
            identity_failed=effective.on_identity_failed,
            on_dispatch=(lambda: on_dispatch(request_id)) if request_id and on_dispatch is not None else None,
        )

    def _call_budget(self, deadline: datetime, *, read_only: bool) -> float:
        cap = _READ_BUDGET_SECONDS if read_only else _ACTION_BUDGET_SECONDS
        return min(cap, (deadline - self.clock.now()).total_seconds())

    def _binding(self, *, establish: bool = False) -> None:
        with self._lock:
            if self._account_bound:
                return
            session = self._session()
            account_id = session.account_id
        if establish:
            with self.uow.write() as tx:
                if self._origin_store.bind_account_id(tx, account_id) != account_id:
                    raise Rejected(Problem("blocked", "终端会话不属于本库已核验的账户"))
        else:
            with self.uow.read() as tx:
                if self._origin_store.get_bound_account_id(tx) != account_id:
                    raise Rejected(Problem("blocked", "终端会话不属于本库已核验的账户"))
        with self._lock:
            if self._session_instance is session:
                self._account_bound = True

    def _origins(self) -> dict[tuple[date, str], tuple[str, Plan]]:
        with self.uow.read() as tx:
            return {
                (item.trading_date, item.external_order_id): (item.order_id, item.plan)
                for item in self._origin_store.list_bound_origins(tx)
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
        self,
        start: date,
        end: date,
        deadline: datetime,
        revision: int,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> ReconciliationCapture:
        """
        以一个终端调用完成联合核对采集，并在终端边界完成脱敏、校验及宿主模型转换。
        """
        raw = self.reconciliation(start, end, deadline, hooks=hooks)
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

    def reconciliation(
        self,
        start: date,
        end: date,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> ReconciliationEvidence:
        """
        以一个终端调用取得完整核对证据，身份或日期核验失败时拒绝整轮。
        """
        try:
            session = self._session()
            call = self._call(deadline, read_only=True, hooks=hooks)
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
        return AccountSnapshot(
            uuid4().hex,
            evidence.observed_at,
            evidence.available_cash,
            tuple(holdings.values()),
            evidence.frozen_cash,
            revision,
            tuple(freezes.values()),
        )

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
    def _matches(order: SdkOrderEvidence | CapturedOrder, plan: Plan) -> bool:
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
            record = self._origin_store.get_order_origin(tx, order.order_id)
            return record.plan, record.trading_date

    def _validate_amounts(self, plan: Plan, proof: TerminalOrderEvidence, order: Order) -> None:
        history = ()
        if order.filled_shares and proof.cumulative_amount is not None:
            with self.uow.read() as tx:
                history = self._origin_store.list_evidence(tx, order_id=order.order_id)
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

    def _e(self, oid: str, day: date, ext: str | None, fact: Fact, source: str) -> TerminalOrderEvidence:
        return TerminalOrderEvidence(uuid4().hex, oid, ext, self.clock.now(), day, source, fact, None, None, ())

    def _send_evidence(self, oid: str, day: date, proof: SendEvidence) -> TerminalOrderEvidence:
        ref = proof.reference
        if ref is not None and (ref.account_id != self._session().account_id or ref.order_date != day):
            return self._e(oid, day, None, "unknown", "插件回报账户或原委托日不一致")
        fact = _SEND_STATUS_FACT[proof.status]
        if fact == "rejected" and ref is None:
            return self._e(oid, day, None, "unknown", "拒单回报缺少可核对的原单身份")
        evidence = self._e(oid, day, ref.contract_number if ref else None, fact, proof.reason)
        return replace(evidence, resource_rejected=fact == "rejected" and proof.resource_rejected)

    def send(
        self,
        order_id: str,
        plan: Plan,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        """
        将固定计划转为一次终端请求；发送异常不重试，发送许可与发送点通知通过不可变 hooks 传入。
        """
        day = plan.deadline.astimezone(BEIJING).date()
        effective = self._resolve_hooks(hooks)
        try:
            self._binding()
            end = min(deadline, plan.deadline, phase_end(self.clock.now(), plan.rule))
        except Rejected:
            return self._e(order_id, day, None, "not_sent", "原账户绑定或发送时段未通过，未发送")

        def send_order() -> TerminalOrderEvidence:
            def permit() -> None:
                if effective.permit_send is not None:
                    effective.permit_send(order_id, plan)

            proof = self._session().send(
                self._request(plan, day),
                self._call(end, order_id, permit_send=permit, hooks=effective),
            )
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

    def query(
        self,
        order: Order,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        """
        按本地绑定的原单身份查询；仅返回可关联的终端证据，未能核实则报告原因。
        """
        _plan, day = self._origin(order)
        ext = order.external_order_id
        ref = ExternalOrderRef(self._session().account_id, day, ext) if ext else None
        try:
            result = self._session().query(ref, self._call(deadline, order.order_id, hooks=hooks))
        except Exception as exc:
            raise Rejected(Problem("read_failed", "本次未能核实原单委托与成交")) from exc
        return self.order_evidence(order, result, require_match=True)

    def capture_activity(
        self,
        start: date,
        end: date,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> ActivityCapture:
        """
        读取并校验账户活动，全部输出转换为宿主领域模型；存在历史缺口时保留原因及可选的当日独立活动。
        """
        session = self._session()
        try:
            raw = session.activity(start, end, self._call(deadline, read_only=True, hooks=hooks))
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

    def order_evidence_from_activity(self, order: Order, activity: CapturedActivity) -> TerminalOrderEvidence:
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
            proof = TerminalOrderEvidence(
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
    ) -> TerminalOrderEvidence:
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
    ) -> TerminalOrderEvidence:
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
            proof = TerminalOrderEvidence(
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

    def cancel(
        self,
        order: Order,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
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
            self._call(deadline, order.order_id, allowed=lambda: cancellable(self.clock.now()), hooks=hooks),
        )
        if proof.status == "not_sent":
            raise Rejected(Problem("unsupported", "撤单在发送点之前停止"))
        if proof.status == "rejected":
            raise Rejected(Problem("blocked", "终端明确拒绝本次撤单"))
        if proof.reference != ref or proof.status not in ("accepted", "echo"):
            raise TimeoutError("未确认终端撤单结果")
        return self._e(order.order_id, day, ext, "accepted", "撤单请求回报不代表已撤余量")


__all__ = [
    "ActivityCapture",
    "CallStop",
    "CapturedAccount",
    "CapturedActivity",
    "CapturedOrder",
    "Fact",
    "LateReplyStore",
    "ReconciliationCapture",
    "TerminalCall",
    "TerminalOriginStore",
    "TerminalQueryResult",
    "TerminalSession",
    "WorkbenchTerminal",
]
