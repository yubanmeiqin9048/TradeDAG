"""
经公开行情及 SQLite 入口验证服务重建后的缓存，不读取 ORM 或真实网络。
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from contracts.common import Deadline, Exchange, Security
from contracts.market import CalendarRequest, DailyField, HistoryRequest, ResultStatus
from contracts.portfolio import Ledger
from market.adapters.baostock import BaoStockAdapter
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import Scenario
from tests.modules.market.test_calendar import CalendarBao, EmptyTdx
from tests.modules.market.test_history import BaoSDK, Clock, Result


def test_calendar_survives_service_and_storage_rebuild_without_restamping(tmp_path: Path) -> None:
    clock = Clock()
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    sdk = CalendarBao()
    request = CalendarRequest(Exchange.SZ, date(2026, 11, 13), date(2026, 11, 15))
    market = MarketService(
        EltdxAdapter(EmptyTdx(), clock),
        BaoStockAdapter(sdk, clock),
        clock,
        cache_reader=storage,
        cache_writer=storage,
    )
    first = market.calendar(request, Deadline(110))
    storage.close()
    storage = SQLiteStorage.open(tmp_path)
    try:
        sdk.failed = True
        clock.current += timedelta(hours=24)
        clock.seconds = 1
        rebuilt = MarketService(
            EltdxAdapter(EmptyTdx(), clock),
            BaoStockAdapter(sdk, clock),
            clock,
            cache_reader=storage,
            cache_writer=storage,
        )
        fallback = rebuilt.calendar(request, Deadline(11))
        assert fallback.status == ResultStatus.AVAILABLE
        assert fallback.days == first.days
        assert fallback.coverage == first.coverage
        assert any(issue.code == "source_failure" for issue in fallback.issues)
        clock.current += timedelta(seconds=1)
        expired = rebuilt.calendar(request, Deadline(11))
        assert expired.status == ResultStatus.UNAVAILABLE
        assert expired.coverage == ()
    finally:
        storage.close()


def test_calendar_conflict_survives_rebuild_and_source_recovery_in_other_request(tmp_path: Path) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock, sdk = Clock(), CalendarBao()
    request = CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 13))
    market = MarketService(
        EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(sdk, clock), clock, cache_reader=storage, cache_writer=storage
    )
    first = market.calendar(request, Deadline(110))
    sdk.rows = [["2026-11-13", "0"]]
    conflict = market.calendar(request, Deadline(110), refresh=True)
    storage.close()
    storage = SQLiteStorage.open(tmp_path)
    try:
        sdk.rows = [["2026-11-13", "1"]]
        rebuilt = MarketService(
            EltdxAdapter(EmptyTdx(), clock),
            BaoStockAdapter(sdk, clock),
            clock,
            cache_reader=storage,
            cache_writer=storage,
        )
        recovered = rebuilt.calendar(replace(request, exchange=Exchange.BJ, end=date(2026, 11, 14)), Deadline(110))
        assert recovered.days[0] == conflict.days[0]
        assert recovered.days[0].is_trading_day is None
        assert any(issue.code == "conflict" for issue in recovered.issues)
        assert first.days[0].is_trading_day is True
    finally:
        storage.close()


def test_history_rebuild_reuses_original_evidence_and_refresh_publishes_new_version(tmp_path: Path) -> None:
    class RevisionBao(BaoSDK):
        close = "10.5"

        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            result = super().query_history_k_data_plus(code, fields, **kwargs)
            row = next(result.rows)
            row[5] = self.close
            return Result(fields.split(","), [row])

    class NoHistory(EmptyTdx):
        def get(self, code: str, **kwargs: object):
            raise AssertionError("重建后的完整缓存不得再次请求来源")

    class NoBao(BaoSDK):
        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            raise AssertionError("同北京日完整缓存不得重新请求日历")

        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            raise AssertionError("完整历史缓存不得重新请求来源")

    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock, sdk = Clock(), RevisionBao()
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    market = MarketService(
        EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(sdk, clock), clock, cache_reader=storage, cache_writer=storage
    )
    first = market.history(request, Deadline(110))
    storage.close()
    storage = SQLiteStorage.open(tmp_path)
    try:
        rebuilt = MarketService(
            EltdxAdapter(NoHistory(), clock),
            BaoStockAdapter(NoBao(), clock),
            clock,
            cache_reader=storage,
            cache_writer=storage,
        )
        cached = rebuilt.history(request, Deadline(110))
        assert cached == first
        sdk.close = "10.6"
        clock.current += timedelta(seconds=1)
        revised = MarketService(
            EltdxAdapter(EmptyTdx(), clock),
            BaoStockAdapter(sdk, clock),
            clock,
            cache_reader=storage,
            cache_writer=storage,
        ).history(request, Deadline(110), refresh=True)
        assert revised.bars[0].get(DailyField.CLOSE).value == Decimal("10.6")
        assert (
            revised.bars[0].get(DailyField.CLOSE).evidence[0].version
            != first.bars[0].get(DailyField.CLOSE).evidence[0].version
        )
        assert first.bars[0].get(DailyField.CLOSE).value == Decimal("10.5")
        assert storage.read_market_cache().histories == (revised,)
    finally:
        storage.close()


def test_history_field_conflict_survives_rebuild_for_other_demand(tmp_path: Path) -> None:
    from tests.modules.market.test_history import TdxSDK

    class ConflictingBao(BaoSDK):
        close = "10.6"

        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            result = super().query_history_k_data_plus(code, fields, **kwargs)
            row = next(result.rows)
            row[5] = self.close
            return Result(fields.split(","), [row])

    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path, scenario.snapshot, Ledger(scenario.snapshot.budget))
    clock, sdk = Clock(), ConflictingBao()
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    market = MarketService(
        EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(sdk, clock), clock, cache_reader=storage, cache_writer=storage
    )
    first = market.history(request, Deadline(110))
    storage.close()
    storage = SQLiteStorage.open(tmp_path)
    try:
        sdk.close = "10.5"
        rebuilt = MarketService(
            EltdxAdapter(TdxSDK(), clock),
            BaoStockAdapter(sdk, clock),
            clock,
            cache_reader=storage,
            cache_writer=storage,
        )
        demand = replace(request, fields=(DailyField.CLOSE, DailyField.PRECLOSE))
        result = rebuilt.history(demand, Deadline(110))
        assert result.bars[0].get(DailyField.CLOSE) == first.bars[0].get(DailyField.CLOSE)
        assert result.status == ResultStatus.UNAVAILABLE
        assert any(issue.code == "conflict" for issue in result.issues)
        other = rebuilt.history(replace(request, security=replace(request.security, code="000002")), Deadline(110))
        assert other.bars[0].get(DailyField.CLOSE).value == Decimal("10.5")
    finally:
        storage.close()
