"""
公共会话的发送许可、期限和排空关闭契约；阻塞替身代表不可中断的外部调用。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event

import pytest

from app.plugin_api import SystemClock
from app.plugin_api.terminal import (
    AccountIdentityError,
    BeforeSendError,
    CommandContext,
    Exchange,
    ExternalOrderReference,
    ManagedSession,
    OrderRequest,
    ReconciliationEvidence,
    Security,
    SendEvidence,
    SendStatus,
    Side,
    TerminalCall,
)
from tests.terminal_fake import OfflineTerminal


class BlockingAdapter(OfflineTerminal):
    def __init__(self, after_send: bool) -> None:
        super().__init__({"account_id": "test"}, SystemClock())
        self.after_send = after_send
        self.entered, self.release, self.finished = Event(), Event(), Event()
        self.sent = 0

    def send(self, request, context):
        if self.after_send:
            context.before_send(self.dispatch)
        self.entered.set()
        try:
            assert self.release.wait(10)
            if not self.after_send:
                context.before_send(self.dispatch)
            return SendEvidence(SendStatus.ECHO, ExternalOrderReference("test", request.order_date, "0008"), "终端回显")
        finally:
            self.finished.set()

    def dispatch(self) -> None:
        self.sent += 1


def request(clock: SystemClock) -> OrderRequest:
    return OrderRequest("test", clock.now().date(), Security(Exchange.SH, "600001"), Side.BUY, Decimal(10), 100)


def test_timeout_after_send_holds_slot_and_returns_late_reference_once() -> None:
    clock, adapter = SystemClock(), BlockingAdapter(True)
    session = ManagedSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.send, request(clock), TerminalCall(clock.monotonic() + 2, request_id="first"))
        try:
            assert adapter.entered.wait(1)
            proof = pending.result(timeout=3)
            assert proof.status == SendStatus.UNKNOWN and not adapter.finished.is_set()
            blocked = session.send(request(clock), TerminalCall(clock.monotonic() + 0.02, request_id="second"))
            assert blocked.status == SendStatus.NOT_SENT and adapter.sent == 1
        finally:
            adapter.release.set()
            session.close()
    late = session.query(None, TerminalCall(clock.monotonic() + 1, request_id="first"))
    assert late.late_send is not None and late.late_send.status == SendStatus.ECHO
    assert late.late_send.reference is not None and late.late_send.reference.contract_number == "0008"
    assert session.query(None, TerminalCall(clock.monotonic() + 1, request_id="first")).late_send is None
    session.close()
    assert adapter.finished.is_set()


def test_timeout_before_send_revokes_permission_for_native_call() -> None:
    clock, adapter = SystemClock(), BlockingAdapter(False)
    session = ManagedSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.send, request(clock), TerminalCall(clock.monotonic() + 2))
        try:
            assert adapter.entered.wait(1)
            proof = pending.result(timeout=3)
            assert proof.status == SendStatus.NOT_SENT and not adapter.finished.is_set()
        finally:
            adapter.release.set()
            session.close()
    assert adapter.finished.is_set() and adapter.sent == 0


def test_repeated_send_permission_cannot_dispatch_twice() -> None:
    class RepeatedAdapter(BlockingAdapter):
        def send(self, request, context):
            context.before_send(self.dispatch)
            context.before_send(self.dispatch)
            raise RuntimeError("发送异常")

    clock, adapter = SystemClock(), RepeatedAdapter(False)
    session = ManagedSession(adapter, clock)
    try:
        assert session.send(request(clock), TerminalCall(clock.monotonic() + 1)).status == SendStatus.UNKNOWN
        assert adapter.sent == 1
    finally:
        session.close()


def test_close_waits_for_native_call_and_revokes_pending_send() -> None:
    clock, adapter = SystemClock(), BlockingAdapter(False)
    session = ManagedSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent = pool.submit(session.send, request(clock), TerminalCall(clock.monotonic() + 2))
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
        assert sent.result().status == SendStatus.NOT_SENT
        closed.result(timeout=1)
    assert adapter.sent == 0 and adapter.finished.is_set()
    assert session.send(request(clock), TerminalCall(clock.monotonic() + 1)).status == SendStatus.NOT_SENT


def test_stop_signal_is_checked_at_send_point() -> None:
    clock, adapter, stop = SystemClock(), BlockingAdapter(False), Event()
    session = ManagedSession(adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(session.send, request(clock), TerminalCall(clock.monotonic() + 2, stop))
        try:
            assert adapter.entered.wait(1)
            stop.set()
        finally:
            adapter.release.set()
        assert result.result().status == SendStatus.NOT_SENT
    session.close()
    assert adapter.sent == 0


@pytest.mark.parametrize("after_send", [False, True])
def test_cancel_timeout_keeps_original_identity_and_never_resends(after_send: bool) -> None:
    class CancelAdapter(BlockingAdapter):
        def cancel(self, request, reference, context):
            return self.send(request, context)

    clock, adapter = SystemClock(), CancelAdapter(after_send)
    session = ManagedSession(adapter, clock)
    original = request(clock)
    reference = ExternalOrderReference("test", original.order_date, "0008")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session.cancel, original, reference, TerminalCall(clock.monotonic() + 2))
        try:
            assert adapter.entered.wait(1)
            result = pending.result(timeout=3)
            assert not adapter.finished.is_set()
            assert result.reference == reference
            assert result.status == (SendStatus.UNKNOWN if after_send else SendStatus.NOT_SENT)
        finally:
            adapter.release.set()
            session.close()
    assert adapter.sent == int(after_send)


def test_before_send_skips_identity_when_initial_permit_fails() -> None:
    events: list[str] = []

    class IdentityAdapter(BlockingAdapter):
        def send(self, request, context):
            context.before_send(
                lambda: events.append("dispatch"),
                verify_identity=lambda: events.append("verify"),
            )
            return SendEvidence(SendStatus.ECHO, ExternalOrderReference("test", request.order_date, "0008"), "回显")

    def deny() -> None:
        events.append("permit")
        raise BeforeSendError("许可已失效")

    clock, adapter = SystemClock(), IdentityAdapter(False)
    session = ManagedSession(adapter, clock)
    try:
        proof = session.send(request(clock), TerminalCall(clock.monotonic() + 1, permit_send=deny))
        assert proof.status == SendStatus.NOT_SENT
    finally:
        session.close()
    assert events == ["permit"]


def test_before_send_rechecks_permit_after_identity_and_blocks_dispatch() -> None:
    events: list[str] = []
    checks = 0

    class IdentityAdapter(BlockingAdapter):
        def send(self, request, context):
            context.before_send(
                lambda: events.append("dispatch"),
                verify_identity=lambda: events.append("verify"),
            )
            return SendEvidence(SendStatus.ECHO, ExternalOrderReference("test", request.order_date, "0008"), "回显")

    def permit() -> None:
        nonlocal checks
        checks += 1
        events.append(f"permit-{checks}")
        if checks == 2:
            raise BeforeSendError("核验期间许可失效")

    clock, adapter = SystemClock(), IdentityAdapter(False)
    session = ManagedSession(adapter, clock)
    try:
        proof = session.send(request(clock), TerminalCall(clock.monotonic() + 1, permit_send=permit))
        assert proof.status == SendStatus.NOT_SENT
    finally:
        session.close()
    assert events == ["permit-1", "verify", "permit-2"]


def test_before_send_identity_mismatch_notifies_host_without_dispatch() -> None:
    events: list[str] = []

    class IdentityMismatchAdapter(BlockingAdapter):
        def send(self, request, context):
            def verify() -> None:
                events.append("verify")
                raise AccountIdentityError("账户变化")

            context.before_send(lambda: events.append("dispatch"), verify_identity=verify)
            return SendEvidence(SendStatus.ECHO, ExternalOrderReference("test", request.order_date, "0008"), "回显")

    clock, adapter = SystemClock(), IdentityMismatchAdapter(False)
    session = ManagedSession(adapter, clock)
    try:
        proof = session.send(
            request(clock),
            TerminalCall(
                clock.monotonic() + 1,
                permit_send=lambda: events.append("permit"),
                identity_failed=lambda: events.append("identity_failed"),
            ),
        )
        assert proof.status == SendStatus.NOT_SENT
    finally:
        session.close()
    assert events == ["permit", "verify", "identity_failed"]


def test_terminal_adapter_system_exit_does_not_hang_session_or_leak_message() -> None:
    clock = SystemClock()

    class ExitingAdapter(OfflineTerminal):
        def __init__(self) -> None:
            super().__init__({"account_id": "test"}, clock)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            raise SystemExit("CANARY_TERMINAL_EXIT")

        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            raise SystemExit("CANARY_TERMINAL_SEND_EXIT")

    session = ManagedSession(ExitingAdapter(), clock)
    try:
        with pytest.raises(RuntimeError) as acc_err:
            session.reconciliation(date(2026, 5, 6), date(2026, 5, 6), TerminalCall(clock.monotonic() + 0.5))
        assert "CANARY_TERMINAL_EXIT" not in str(acc_err.value)

        proof = session.send(request(clock), TerminalCall(clock.monotonic() + 0.5))
        assert proof.status == SendStatus.UNKNOWN
        assert "CANARY_TERMINAL_SEND_EXIT" not in proof.reason
    finally:
        session.close()
