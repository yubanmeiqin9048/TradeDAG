"""
宿主终端受管会话的发送闸门、期限、迟到回报和排空关闭契约；阻塞替身代表不可中断的外部调用。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from threading import Event

import pytest

from app.plugin_api import Problem, Rejected, SystemClock
from app.plugin_api.terminal import (
    ExternalOrderRef,
    OrderRequest,
    ReconciliationEvidence,
    SendEvidence,
    SendGate,
    StopSignal,
    TerminalSecurity,
)
from execution_rules.session import TerminalCall, TerminalSession
from tests.terminal_fake import OfflineTerminal


class BlockingAdapter(OfflineTerminal):
    def __init__(self, after_send: bool) -> None:
        super().__init__({"account_id": "test"}, SystemClock())
        self.after_send = after_send
        self.entered, self.release, self.finished = Event(), Event(), Event()
        self.sent = 0

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        if self.after_send:
            gate.dispatch(self.dispatch)
        self.entered.set()
        try:
            assert self.release.wait(10)
            if not self.after_send:
                gate.dispatch(self.dispatch)
            return SendEvidence("echo", ExternalOrderRef("test", request.order_date, "0008"), "终端回显")
        finally:
            self.finished.set()

    def dispatch(self) -> None:
        self.sent += 1


def request(clock: SystemClock) -> OrderRequest:
    return OrderRequest("test", clock.now().date(), TerminalSecurity("SH", "600001"), "buy", Decimal(10), 100)


def _call(
    clock: SystemClock,
    budget: float,
    *,
    stop: StopSignal | None = None,
    request_id: str = "",
    permit_send=None,
    identity_failed=None,
) -> TerminalCall:
    return TerminalCall(
        deadline=clock.now() + timedelta(seconds=budget),
        budget_seconds=budget,
        stop=stop,
        request_id=request_id,
        permit_send=permit_send,
        identity_failed=identity_failed,
    )


def test_timeout_after_send_returns_late_reference_once() -> None:
    clock, adapter = SystemClock(), BlockingAdapter(True)
    session = TerminalSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.send, request(clock), _call(clock, 0.08, request_id="first"))
        try:
            assert adapter.entered.wait(1)
            proof = pending.result(timeout=3)
            assert proof.status == "unknown" and not adapter.finished.is_set()
        finally:
            adapter.release.set()
            session.close()
    late = session.query(None, _call(clock, 1, request_id="first"))
    assert late.late_send is not None and late.late_send.status == "echo"
    assert late.late_send.reference is not None and late.late_send.reference.contract_number == "0008"
    assert session.query(None, _call(clock, 1, request_id="first")).late_send is None
    session.close()
    assert adapter.finished.is_set()


def test_timeout_before_send_revokes_permission_for_native_call() -> None:
    clock, adapter = SystemClock(), BlockingAdapter(False)
    session = TerminalSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.send, request(clock), _call(clock, 0.08))
        try:
            assert adapter.entered.wait(1)
            proof = pending.result(timeout=3)
            assert proof.status == "not_sent" and not adapter.finished.is_set()
        finally:
            adapter.release.set()
            session.close()
    assert adapter.finished.is_set() and adapter.sent == 0


def test_repeated_send_permission_cannot_dispatch_twice() -> None:
    class RepeatedAdapter(BlockingAdapter):
        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            gate.dispatch(self.dispatch)
            gate.dispatch(self.dispatch)
            raise RuntimeError("发送异常")

    clock, adapter = SystemClock(), RepeatedAdapter(False)
    session = TerminalSession(adapter, clock)
    try:
        assert session.send(request(clock), _call(clock, 1)).status == "unknown"
        assert adapter.sent == 1
    finally:
        session.close()


def test_close_waits_for_native_call_and_revokes_pending_send() -> None:
    clock, adapter = SystemClock(), BlockingAdapter(False)
    session = TerminalSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent = pool.submit(session.send, request(clock), _call(clock, 2))
        assert adapter.entered.wait(1)
        started = Event()

        def close() -> None:
            started.set()
            session.close()

        closed = pool.submit(close)
        try:
            assert started.wait(1)
            with pytest.raises(TimeoutError):
                closed.result(timeout=0.03)
            assert not adapter.finished.is_set()
        finally:
            adapter.release.set()
        assert sent.result().status == "not_sent"
        closed.result(timeout=1)
    assert adapter.sent == 0 and adapter.finished.is_set()
    assert session.send(request(clock), _call(clock, 1)).status == "not_sent"


def test_stop_signal_is_checked_at_send_point() -> None:
    clock, adapter, stop = SystemClock(), BlockingAdapter(False), Event()
    session = TerminalSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(session.send, request(clock), _call(clock, 2, stop=stop))
        try:
            assert adapter.entered.wait(1)
            stop.set()
        finally:
            adapter.release.set()
        assert result.result().status == "not_sent"
    session.close()
    assert adapter.sent == 0


@pytest.mark.parametrize("after_send", [False, True])
def test_cancel_timeout_keeps_original_identity_and_never_resends(after_send: bool) -> None:
    class CancelAdapter(BlockingAdapter):
        def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
            return self.send(request, gate)

    clock, adapter = SystemClock(), CancelAdapter(after_send)
    session = TerminalSession(adapter, clock)
    original = request(clock)
    reference = ExternalOrderRef("test", original.order_date, "0008")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.cancel, original, reference, _call(clock, 0.08))
        try:
            assert adapter.entered.wait(1)
            result = pending.result(timeout=3)
            assert not adapter.finished.is_set()
            assert result.reference == reference
            assert result.status == ("unknown" if after_send else "not_sent")
        finally:
            adapter.release.set()
            session.close()
    assert adapter.sent == int(after_send)


def test_dispatch_skips_identity_when_initial_permit_fails_and_does_not_mark_identity_failed() -> None:
    events: list[str] = []

    class IdentityAdapter(BlockingAdapter):
        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            gate.dispatch(
                lambda: events.append("dispatch"),
                verify_identity=lambda: events.append("verify"),
            )
            return SendEvidence("echo", ExternalOrderRef("test", request.order_date, "0008"), "回显")

    def deny() -> None:
        events.append("permit")
        raise Rejected(Problem("blocked", "许可已失效"))

    clock, adapter = SystemClock(), IdentityAdapter(False)
    session = TerminalSession(adapter, clock)
    try:
        proof = session.send(
            request(clock),
            _call(clock, 1, permit_send=deny, identity_failed=lambda: events.append("identity_failed")),
        )
        assert proof.status == "not_sent"
    finally:
        session.close()
    assert events == ["permit"]


def test_dispatch_rechecks_permit_after_identity_and_blocks_dispatch() -> None:
    events: list[str] = []
    checks = 0

    class IdentityAdapter(BlockingAdapter):
        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            gate.dispatch(
                lambda: events.append("dispatch"),
                verify_identity=lambda: events.append("verify"),
            )
            return SendEvidence("echo", ExternalOrderRef("test", request.order_date, "0008"), "回显")

    def permit() -> None:
        nonlocal checks
        checks += 1
        events.append(f"permit-{checks}")
        if checks == 2:
            raise Rejected(Problem("blocked", "核验期间许可失效"))

    clock, adapter = SystemClock(), IdentityAdapter(False)
    session = TerminalSession(adapter, clock)
    try:
        proof = session.send(request(clock), _call(clock, 1, permit_send=permit))
        assert proof.status == "not_sent"
    finally:
        session.close()
    assert events == ["permit-1", "verify", "permit-2"]


def test_dispatch_identity_mismatch_notifies_host_without_dispatch() -> None:
    events: list[str] = []

    class IdentityMismatchAdapter(BlockingAdapter):
        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            def verify() -> None:
                events.append("verify")
                raise Rejected(Problem("blocked", "账户变化"))

            gate.dispatch(lambda: events.append("dispatch"), verify_identity=verify)
            return SendEvidence("echo", ExternalOrderRef("test", request.order_date, "0008"), "回显")

    clock, adapter = SystemClock(), IdentityMismatchAdapter(False)
    session = TerminalSession(adapter, clock)
    try:
        proof = session.send(
            request(clock),
            _call(
                clock,
                1,
                permit_send=lambda: events.append("permit"),
                identity_failed=lambda: events.append("identity_failed"),
            ),
        )
        assert proof.status == "not_sent"
    finally:
        session.close()
    assert events == ["permit", "verify", "identity_failed"]


def test_terminal_adapter_system_exit_does_not_hang_session_or_leak_message() -> None:
    clock = SystemClock()

    class ExitingAdapter(OfflineTerminal):
        def __init__(self) -> None:
            super().__init__({"account_id": "test"}, clock)

        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            del start_date, end_date, deadline, stop
            raise SystemExit("CANARY_TERMINAL_EXIT")

        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            del request, gate
            raise SystemExit("CANARY_TERMINAL_SEND_EXIT")

    session = TerminalSession(ExitingAdapter(), clock)
    try:
        with pytest.raises(RuntimeError) as acc_err:
            session.reconciliation(date(2026, 5, 6), date(2026, 5, 6), _call(clock, 0.5))
        assert "CANARY_TERMINAL_EXIT" not in str(acc_err.value)

        proof = session.send(request(clock), _call(clock, 0.5))
        assert proof.status == "unknown"
        assert "CANARY_TERMINAL_SEND_EXIT" not in proof.reason
    finally:
        session.close()
