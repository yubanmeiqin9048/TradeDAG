"""
BaoStock 请求额度在隔离 SQLite 和 SDK 替身边界验证，无真实服务访问。
"""

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from contracts.common import Deadline
from contracts.portfolio import Ledger
from market.adapters.baostock import BaoStockAdapter
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario
from tests.modules.market.test_history import BaoSDK, Clock, Result


def test_failed_last_request_is_durable_and_beijing_midnight_resets_quota(tmp_path: Path) -> None:
    class SDK(BaoSDK):
        failed = True
        requests = 0

        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            self.requests += 1
            if self.failed:
                raise RuntimeError("token=secret")
            return super().query_trade_dates(start_date, end_date)

    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock, sdk = Clock(), SDK()
    clock.current = datetime(2026, 11, 16, 15, 59, 59, tzinfo=UTC)
    assert storage.consume_baostock_quota(date(2026, 11, 16), requests=49999)
    adapter = BaoStockAdapter(sdk, clock, quota=storage)
    failed = adapter.calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(110))
    assert failed.issues[0].code == "source_failure"
    assert sdk.requests == 1
    storage.close()
    storage = SQLiteStorage.open(tmp_path)
    try:
        rebuilt = BaoStockAdapter(sdk, clock, quota=storage)
        exhausted = rebuilt.calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(110))
        assert exhausted.issues[0].code == "quota_exhausted"
        assert sdk.requests == 1
        clock.current = datetime(2026, 11, 16, 16, tzinfo=UTC)
        sdk.failed = False
        next_day = rebuilt.calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(110))
        assert len(next_day.days) == 3
        assert not next_day.issues
        assert sdk.requests == 2
        assert "secret" not in repr(failed) + repr(exhausted)
    finally:
        storage.close()


def test_login_consumes_one_request_before_initial_query(tmp_path: Path) -> None:
    class SDK(BaoSDK):
        def login(self) -> SimpleNamespace:
            return SimpleNamespace(error_code="0")

    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock = Clock()
    try:
        assert storage.consume_baostock_quota(date(2026, 11, 16), requests=49999)
        adapter = BaoStockAdapter(SDK(), clock, quota=storage)
        adapter.start(Deadline(110))
        result = adapter.calendar(date(2026, 11, 13), date(2026, 11, 15), Deadline(110))
        assert result.issues[0].code == "quota_exhausted"
    finally:
        storage.close()


def test_real_full_page_failure_also_consumes_persistent_quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    from datetime import timedelta

    from baostock.data import resultset
    from baostock.data.resultset import ResultData

    start = date(2020, 1, 1)
    end = start + timedelta(days=1999)

    class SDK:
        def query_trade_dates(self, start_date: str, end_date: str) -> ResultData:
            result = ResultData()
            result.error_code = "0"
            result.cur_page_num = "1"
            result.msg_type = "33"  # ty: ignore[invalid-assignment] — SDK 整数初始占位在真实协议中被字符串覆盖。
            result.msg_body = "query_trade_dates\x01anonymous\x011\x012000"
            result.setFields("calendar_date,is_trading_day")
            result.setData(
                json.dumps({"record": [[(start + timedelta(days=i)).isoformat(), "1"] for i in range(2000)]})
            )
            return result

    monkeypatch.setattr(resultset.sock, "send_msg", lambda message: None)
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock = Clock()
    try:
        assert storage.consume_baostock_quota(date(2026, 11, 16), requests=49998)
        result = BaoStockAdapter(SDK(), clock, quota=storage).calendar(start, end, Deadline(110))
        assert result.days == ()
        assert result.issues[0].code == "source_failure"
        assert not storage.consume_baostock_quota(date(2026, 11, 16))
    finally:
        storage.close()


def test_failed_login_keeps_quota_used(tmp_path: Path) -> None:
    class SDK(BaoSDK):
        def login(self) -> SimpleNamespace:
            return SimpleNamespace(error_code="1001")

    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock = Clock()
    try:
        assert storage.consume_baostock_quota(date(2026, 11, 16), requests=49999)
        with pytest.raises(RuntimeError, match="登录失败"):
            BaoStockAdapter(SDK(), clock, quota=storage).start(Deadline(110))
        assert not storage.consume_baostock_quota(date(2026, 11, 16))
    finally:
        storage.close()


def test_formal_sdk_can_bind_before_quota_injection_but_cannot_request_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import baostock

    def forbidden_login() -> None:
        raise AssertionError("缺持久额度不能放行正式 SDK 登录")

    monkeypatch.setattr(baostock, "login", forbidden_login)
    adapter = BaoStockAdapter.from_sdk(Clock())
    with pytest.raises(RuntimeError, match="持久额度"):
        adapter.start(Deadline(110))
