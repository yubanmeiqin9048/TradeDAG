"""
SDK 分页总预算、串行等待和真实在途关闭的离线协议测试。
"""

import socket
import time
from datetime import UTC, date, datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import pytest

from contracts.common import Deadline, Exchange, Security
from contracts.market import HistoryRequest, ResultStatus
from market.adapters.baostock import BaoStockAdapter
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from tests.modules.market.test_history import BaoSDK, Clock, Result, TdxSDK


def test_pagination_and_supplement_use_same_total_budget() -> None:
    clock = Clock()

    class SlowPages(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            if code == "sh000001":
                return super().get(code, **kwargs)
            clock.seconds += 3
            result = super().get(code, **kwargs)
            if not kwargs["start"]:
                result.bars[0].time = datetime(2026, 11, 14)
            return result

    class UnexpectedSupplement(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            raise AssertionError("总预算耗尽后不能发起补源")

    market = MarketService(EltdxAdapter(SlowPages(), clock), BaoStockAdapter(UnexpectedSupplement(), clock), clock)
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    result = market.history(request, Deadline(105))
    assert result.status == ResultStatus.UNAVAILABLE
    assert {issue.source_id for issue in result.issues if issue.code == "timeout"} == {"eltdx", "baostock"}
    assert clock.seconds == 106


def test_timeout_holds_resource_and_close_reports_inflight_until_actual_exit() -> None:
    class RealClock:
        def now(self) -> datetime:
            return datetime.now(timezone(timedelta(hours=8)))

        def monotonic(self) -> float:
            return time.monotonic()

    entered, release, exited, closed = Event(), Event(), Event(), Event()

    class BlockedSDK(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            entered.set()
            try:
                assert release.wait(5)
                return super().get(code, **kwargs)
            finally:
                exited.set()

        def close(self) -> None:
            closed.set()

    clock = RealClock()
    adapter = EltdxAdapter(BlockedSDK(), clock)
    security = Security(Exchange.SZ, "000001", True)
    try:
        first = adapter.history(security, date(2026, 11, 13), date(2026, 11, 13), Deadline(clock.monotonic() + 0.05))
        assert entered.is_set()
        assert first.issues[0].code == "timeout"
        second = adapter.history(security, date(2026, 11, 13), date(2026, 11, 13), Deadline(clock.monotonic() + 0.02))
        assert second.issues[0].code == "timeout"
        assert adapter.close(Deadline(clock.monotonic() + 0.02)) is False
        assert not closed.is_set()
    finally:
        release.set()
    assert exited.wait(2)
    assert adapter.close(Deadline(clock.monotonic() + 2)) is True
    assert closed.is_set()
    assert adapter.close(Deadline(clock.monotonic() + 2)) is True


def test_baostock_paging_error_is_failure_not_complete_empty_or_partial_success() -> None:
    class FailedPage(Result):
        def next(self) -> bool:
            self.error_code = "1001"
            return False

    class BrokenBao(BaoSDK):
        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            return FailedPage(["calendar_date", "is_trading_day"], [])

    clock = Clock()
    result = BaoStockAdapter(BrokenBao(), clock).calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(110))
    assert result.days == ()
    assert result.issues[0].code == "source_failure"


def test_global_baostock_session_is_serial_across_adapter_instances() -> None:
    class RealClock:
        def now(self) -> datetime:
            return datetime.now(UTC)

        def monotonic(self) -> float:
            return time.monotonic()

    entered, release, exited = Event(), Event(), Event()

    class BlockingBao(BaoSDK):
        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            entered.set()
            try:
                assert release.wait(5)
                return super().query_trade_dates(start_date, end_date)
            finally:
                exited.set()

    class ForbiddenBao(BaoSDK):
        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            raise AssertionError("另一实例在途时不得重用全局 socket")

    clock = RealClock()
    first, second = BaoStockAdapter(BlockingBao(), clock), BaoStockAdapter(ForbiddenBao(), clock)
    try:
        assert (
            first.calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(clock.monotonic() + 0.05)).issues[0].code
            == "timeout"
        )
        assert entered.is_set()
        assert (
            second.calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(clock.monotonic() + 0.02)).issues[0].code
            == "timeout"
        )
    finally:
        release.set()
    assert exited.wait(2)
    assert first.close(Deadline(clock.monotonic() + 2))


def test_completed_primary_page_survives_later_page_failure() -> None:
    clock = Clock()

    class BrokenSecondPage(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            if code == "sh000001":
                return super().get(code, **kwargs)
            if kwargs["start"]:
                raise RuntimeError("password=secret")
            result = super().get(code, **kwargs)
            result.bars[0].time = datetime(2026, 11, 14)
            return result

    result = EltdxAdapter(BrokenSecondPage(), clock).history(
        Security(Exchange.SZ, "000001", True), date(2026, 11, 13), date(2026, 11, 15), Deadline(110)
    )
    assert len(result.bars) == 1
    assert result.bars[0].trading_date == date(2026, 11, 14)
    assert any(issue.code == "source_failure" for issue in result.issues)
    assert "secret" not in repr(result)


def test_formal_baostock_socket_uses_remaining_budget_and_restores_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    import baostock
    from baostock.common import context
    from baostock.util import socketutil

    class Quota:
        def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool:
            return True

    clock = Clock()
    original = socketutil.socket
    timeouts = []

    def connect(connection, address):
        timeouts.append(connection.gettimeout())
        clock.seconds += 1

    def send(connection, data, flags=0):
        timeouts.append(connection.gettimeout())
        clock.seconds += 1
        return len(data)

    def recv(connection, size, flags=0):
        timeouts.append(connection.gettimeout())
        return b"response"

    def login():
        connection = socketutil.socket.socket(socketutil.socket.AF_INET, socketutil.socket.SOCK_STREAM)
        monkeypatch.setattr(context, "default_socket", connection, raising=False)
        connection.connect(("offline", 10030))
        connection.send(b"request")
        assert connection.recv(32) == b"response"
        return SimpleNamespace(error_code="0")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "send", send)
    monkeypatch.setattr(socket.socket, "recv", recv)
    monkeypatch.setattr(baostock, "login", login)
    monkeypatch.setattr(context, "default_socket", None, raising=False)
    adapter = BaoStockAdapter.from_sdk(clock, quota=Quota())
    try:
        adapter.start(Deadline(105))
        assert timeouts == [5, 4, 3]
        assert socketutil.socket is original
        connection = getattr(context, "default_socket", None)
        assert connection is not None
        clock.seconds = 105
        with pytest.raises(TimeoutError):
            connection.recv(32)
        assert timeouts == [5, 4, 3]
        clock.seconds = 104
        monkeypatch.setattr(socket.socket, "recv", lambda *args: b"")
        with pytest.raises(ConnectionError, match="响应未完整"):
            connection.recv(32)
    finally:
        connection = getattr(context, "default_socket", None)
        if connection is not None:
            connection.close()


def test_formal_baostock_failure_restores_socket_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    import baostock
    from baostock.util import socketutil

    class Quota:
        def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool:
            return True

    def login():
        raise OSError("private-connection-detail")

    original = socketutil.socket
    monkeypatch.setattr(baostock, "login", login)
    adapter = BaoStockAdapter.from_sdk(Clock(), quota=Quota())
    with pytest.raises(RuntimeError, match="登录失败") as failure:
        adapter.start(Deadline(110))
    assert "private-connection-detail" not in str(failure.value)
    assert socketutil.socket is original


def test_formal_baostock_retries_failed_startup_login_on_next_read(monkeypatch: pytest.MonkeyPatch) -> None:
    import baostock

    requests = []

    class Quota:
        def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool:
            return True

    def login():
        requests.append("login")
        return SimpleNamespace(error_code="1001" if len(requests) == 1 else "0")

    def calendar(**kwargs):
        requests.append("calendar")
        return Result(["calendar_date", "is_trading_day"], [["2026-11-13", "1"]])

    monkeypatch.setattr(baostock, "login", login)
    monkeypatch.setattr(baostock, "query_trade_dates", calendar)
    adapter = BaoStockAdapter.from_sdk(Clock(), quota=Quota())
    with pytest.raises(RuntimeError, match="登录失败"):
        adapter.start(Deadline(110))
    result = adapter.calendar(date(2026, 11, 13), date(2026, 11, 13), Deadline(110))
    assert result.days[0].is_trading_day is True
    assert requests == ["login", "login", "calendar"]
