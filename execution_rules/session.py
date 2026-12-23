"""
宿主终端受管会话：统一处理调用期限、发送点闸门、迟到回报缓存与在途排空关闭，不强制全局串行锁。
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import date, datetime
from threading import Condition, Event, Lock, Thread
from time import monotonic
from typing import Literal

from app.plugin_api.terminal import (
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    StopSignal,
    TerminalCapability,
)
from contracts.boundaries import UntrustedBoundary, UntrustedFailure, capture_untrusted
from contracts.common import Clock, Problem, Rejected
from diagnostics import logger


class _PermitDenied(RuntimeError):
    """
    宿主只读许可复查主动拒绝发送；与终端账户身份不符区分，不触发账户身份阻断回调。
    """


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

    :param deadline: 本次调用的绝对墙钟截止时刻，透传给插件只读接口。
    :param budget_seconds: 单调时钟总预算秒数；超过后调用方停止等待。
    :param stop: 可选宿主停止或时段信号。
    :param request_id: 用来关联同一次发送的迟到回报；空值不保存迟到回报。
    :param permit_send: 发送前由宿主在只读事务内复核提交许可，拒绝时抛出 `Rejected`。
    :param identity_failed: 终端核验发现原账户身份失配后调用，保存阻断原因。
    :param on_dispatch: 标记可能发送后、调用原生发送前记录时点；只允许本地短操作。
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
        if not request_id:
            return
        with self._lock:
            self._sends[request_id] = evidence

    def pop_send(self, request_id: str) -> SendEvidence | None:
        if not request_id:
            return None
        with self._lock:
            return self._sends.pop(request_id, None)

    def record_cancel(self, request_id: str, evidence: SendEvidence) -> None:
        if not request_id:
            return
        with self._lock:
            self._cancels[request_id] = evidence

    def pop_cancel(self, request_id: str) -> SendEvidence | None:
        if not request_id:
            return None
        with self._lock:
            return self._cancels.pop(request_id, None)

    def merge_from(self, other: LateReplyStore) -> None:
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
    """
    宿主实现的 `SendGate`：贯穿单次发单或撤单的截止预算、发送前二次许可复查与原子发送点标记。
    """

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
        """
        调用方超时放弃等待时回收发送许可；返回超时瞬间是否已跨过发送点。
        """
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

    不强制全局单槽串行锁；需要串行访问窗口或连接的插件应在内部自行维护串行锁。
    `close()` 仅撤销新许可并排空在途调用，底层插件实例的关闭由插件管理器统一调用一次。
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
        with self._cond:
            return self._in_flight > 0

    @property
    def has_in_flight_trade(self) -> bool:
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
