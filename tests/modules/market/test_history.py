"""
历史与日历合同的离线消费方测试，不访问行情服务。
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from contracts.common import Deadline, Exchange, Security
from contracts.market import DailyField, HistoryRequest, ResultStatus
from market.adapters.baostock import BaoStockAdapter
from market.adapters.base import SourceQuote
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 16, 10, tzinfo=timezone(timedelta(hours=8)))
        self.seconds = 100.0

    def now(self) -> datetime:
        return self.current

    def monotonic(self) -> float:
        return self.seconds


class Result:
    error_code = "0"

    def __init__(self, fields: list[str], rows: list[list[str]]) -> None:
        self.fields = fields
        self.rows = iter(rows)

    def next(self) -> bool:
        self.row = next(self.rows, None)
        return self.row is not None

    def get_row_data(self) -> list[str]:
        assert self.row is not None
        return self.row


class BaoSDK:
    def query_trade_dates(self, start_date: str, end_date: str) -> Result:
        return Result(
            ["calendar_date", "is_trading_day"], [["2026-11-13", "1"], ["2026-11-14", "0"], ["2026-11-15", "0"]]
        )

    def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
        return Result(
            fields.split(","),
            [["2026-11-13", code, "10", "11", "9", "10.5", "9.5", "125", "1300", "3", "1", "10.526316", "0"]],
        )

    def logout(self) -> None:
        pass


class TdxSDK:
    def __init__(self) -> None:
        self.bars = self

    def get(self, code: str, **kwargs: object) -> SimpleNamespace:
        bars = (
            ()
            if kwargs["start"]
            else (
                SimpleNamespace(
                    time=datetime(2026, 11, 13),
                    open=10.0,
                    high=11.0,
                    low=9.0,
                    close=10.5,
                    volume_lots=1.25,
                    amount=1300.0,
                    last_close_price_milli=8000,
                ),
            )
        )
        return SimpleNamespace(
            exchange=code[:2], code=code[2:], adjust_mode="none", period_name="day", bars=bars, count=len(bars)
        )

    def close(self) -> None:
        pass


def test_history_consumer_gets_unadjusted_units_and_independent_reference() -> None:
    clock = Clock()
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(BaoSDK(), clock), clock)
    security = Security(Exchange.SZ, "000001", True)
    request = HistoryRequest(security, date(2026, 11, 16), 1, date(2026, 11, 13))
    result = market.history(request, Deadline(110.0))
    assert result.status == ResultStatus.AVAILABLE
    assert result.cutoff == date(2026, 11, 15)
    assert result.expected_dates == (date(2026, 11, 13),)
    bar = result.bars[0]
    assert bar.get(DailyField.VOLUME).value == Decimal(125)
    assert bar.get(DailyField.PRECLOSE).value == Decimal("9.5")
    assert bar.get(DailyField.CLOSE).evidence[0].source_id == "eltdx"
    assert bar.get(DailyField.PRECLOSE).evidence[0].source_id == "baostock"
    assert bar.get(DailyField.PRECLOSE).evidence[0].source_time is None


def test_field_conflict_keeps_both_sources_and_does_not_choose_primary() -> None:
    class ConflictingBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            result = super().query_history_k_data_plus(code, fields, **kwargs)
            row = next(result.rows)
            row[5] = "10.6"
            return Result(fields.split(","), [row])

    clock = Clock()
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(ConflictingBao(), clock), clock)
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    result = market.history(request, Deadline(110))
    close = result.bars[0].get(DailyField.CLOSE)
    assert result.status == ResultStatus.UNAVAILABLE
    assert close.value is None
    assert close.observations == (Decimal("10.5"), Decimal("10.6"))
    assert {item.source_id for item in close.evidence} == {"eltdx", "baostock"}
    assert any(issue.code == "conflict" and issue.field == DailyField.CLOSE for issue in result.issues)
    assert result.bars[0].get(DailyField.OPEN).value == Decimal(10)


def test_illegal_primary_row_is_discarded_before_independent_supplement() -> None:
    class IllegalTdx(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            result = super().get(code, **kwargs)
            if code == "sz000001" and result.bars:
                result.bars[0].low = -1
            return result

    clock = Clock()
    market = MarketService(EltdxAdapter(IllegalTdx(), clock), BaoStockAdapter(BaoSDK(), clock), clock)
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    result = market.history(request, Deadline(110))
    assert result.status == ResultStatus.AVAILABLE
    assert all(item.evidence[0].source_id == "baostock" for item in result.bars[0].fields if item.value is not None)
    assert any(item.code == "invalid_record" and item.source_id == "eltdx" for item in result.issues)


def test_supplement_success_preserves_primary_failure_and_both_failures_are_unavailable() -> None:
    class FailedTdx(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            if code == "sz000001":
                raise RuntimeError("password=secret primary.example")
            return super().get(code, **kwargs)

    class FailedBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            raise RuntimeError("token=secret supplement.example")

    clock = Clock()
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    market = MarketService(EltdxAdapter(FailedTdx(), clock), BaoStockAdapter(BaoSDK(), clock), clock)
    result = market.history(request, Deadline(110))
    assert result.status == ResultStatus.AVAILABLE
    assert any(item.code == "source_failure" and item.source_id == "eltdx" for item in result.issues)
    failed = MarketService(EltdxAdapter(FailedTdx(), clock), BaoStockAdapter(FailedBao(), clock), clock).history(
        request, Deadline(110)
    )
    assert failed.status == ResultStatus.UNAVAILABLE
    assert {item.source_id for item in failed.issues if item.code == "source_failure"} == {"eltdx", "baostock"}
    assert "secret" not in repr(result) + repr(failed)


def test_daily_calendar_refresh_does_not_refetch_immutable_history() -> None:
    clock = Clock()
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(BaoSDK(), clock), clock)
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    first = market.history(request, Deadline(110))
    clock.current += timedelta(days=1)
    clock.seconds += 86400
    cached = market.history(request, Deadline(clock.seconds + 10))
    assert cached.bars == first.bars
    assert cached.bars[0].get(DailyField.CLOSE).evidence == first.bars[0].get(DailyField.CLOSE).evidence
    revised = market.history(request, Deadline(clock.seconds + 10), refresh=True)
    assert (
        revised.bars[0].get(DailyField.CLOSE).evidence[0].version
        != first.bars[0].get(DailyField.CLOSE).evidence[0].version
    )
    assert first.bars[0].get(DailyField.CLOSE).evidence[0].fetched_at == datetime(
        2026, 11, 16, 10, tzinfo=timezone(timedelta(hours=8))
    )


def test_history_window_keeps_suspension_missing_day_and_today_outside_window() -> None:
    class TwoDayBao(BaoSDK):
        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            return Result(
                ["calendar_date", "is_trading_day"],
                [["2026-11-12", "1"], ["2026-11-13", "1"], ["2026-11-14", "0"], ["2026-11-15", "0"]],
            )

        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            return Result(
                fields.split(","), [["2026-11-13", code, "10", "10", "10", "10", "10", "0", "0", "3", "0", "0", "0"]]
            )

    class EmptyTdx(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            result = super().get(code, **kwargs)
            result.bars, result.count = (), 0
            return result

    clock = Clock()
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 17), 2, date(2026, 11, 12))
    result = MarketService(EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(TwoDayBao(), clock), clock).history(
        request, Deadline(110)
    )
    assert result.cutoff == date(2026, 11, 15)
    assert result.expected_dates == (date(2026, 11, 12), date(2026, 11, 13))
    assert len(result.bars) == 1
    assert result.bars[0].get(DailyField.TRADING).value is False
    assert result.status == ResultStatus.UNAVAILABLE
    assert any(item.code == "missing_day" and item.trading_date == date(2026, 11, 12) for item in result.issues)
    assert any(item.code == "suspended" for item in result.issues)


def test_known_field_conflict_invalidates_other_history_request_cache() -> None:
    from dataclasses import replace

    class MutableBao(BaoSDK):
        close = "10.5"

        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            result = super().query_history_k_data_plus(code, fields, **kwargs)
            row = next(result.rows)
            row[5] = self.close
            return Result(fields.split(","), [row])

    clock = Clock()
    sdk = MutableBao()
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(sdk, clock), clock)
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    old = market.history(request, Deadline(110))
    sdk.close = "10.6"
    market.history(replace(request, fields=(*request.fields, DailyField.IS_ST)), Deadline(110))
    cached = market.history(request, Deadline(110))
    assert cached.bars[0].get(DailyField.CLOSE).value is None
    assert cached.status == ResultStatus.UNAVAILABLE
    assert old.bars[0].get(DailyField.CLOSE).value == Decimal("10.5")


def test_single_field_request_is_not_blocked_by_unrelated_overlap_conflict() -> None:
    class ConflictingBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            result = super().query_history_k_data_plus(code, fields, **kwargs)
            row = next(result.rows)
            row[5] = "10.6"
            return Result(fields.split(","), [row])

    from dataclasses import replace

    clock = Clock()
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(ConflictingBao(), clock), clock)
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 13))
    market.history(request, Deadline(110))
    result = market.history(replace(request, fields=(DailyField.VOLUME,)), Deadline(110))
    assert result.status == ResultStatus.AVAILABLE
    assert result.bars[0].get(DailyField.VOLUME).value == Decimal(125)
    assert result.bars[0].get(DailyField.CLOSE).value is None


def test_precision_must_be_declared_and_rounding_must_explain_the_difference() -> None:
    from dataclasses import replace
    from decimal import ROUND_HALF_UP

    from market.adapters.base import SourceHistory

    clock = Clock()
    security = Security(Exchange.SZ, "000001", True)
    tdx = EltdxAdapter(TdxSDK(), clock)
    primary = tdx.history(security, date(2026, 11, 13), date(2026, 11, 13), Deadline(110))
    close = primary.bars[0].get(DailyField.CLOSE)
    evidence = replace(close.evidence[0], quantum=Decimal("0.1"), rounding=ROUND_HALF_UP)
    fields = tuple(
        replace(item, evidence=(evidence,)) if item.field == DailyField.CLOSE else item
        for item in primary.bars[0].fields
    )
    declared = replace(primary.bars[0], fields=fields)

    class DeclaredSource:
        source_id = "declared"

        def quote(self, security: Security, depth: int, status: bool, deadline: Deadline) -> SourceQuote:
            return tdx.quote(security, depth, status, deadline)

        def history(self, security: Security, start: date, end: date, deadline: Deadline) -> SourceHistory:
            return SourceHistory((declared,))

        def calendar(self, start: date, end: date, deadline: Deadline):
            return tdx.calendar(start, end, deadline)

        def close(self, deadline: Deadline) -> bool:
            return True

    class FineBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            result = super().query_history_k_data_plus(code, fields, **kwargs)
            row = next(result.rows)
            row[5] = "10.54"
            return Result(fields.split(","), [row])

    request = HistoryRequest(security, date(2026, 11, 16), 1, date(2026, 11, 13))
    result = MarketService(DeclaredSource(), BaoStockAdapter(FineBao(), clock), clock).history(request, Deadline(110))
    assert result.status == ResultStatus.AVAILABLE
    assert result.bars[0].get(DailyField.CLOSE).value == Decimal("10.5")
    assert len(result.bars[0].get(DailyField.CLOSE).evidence) == 2
    undeclared = MarketService(tdx, BaoStockAdapter(FineBao(), clock), clock).history(request, Deadline(110))
    assert undeclared.bars[0].get(DailyField.CLOSE).value is None


def test_confirmed_dates_do_not_skip_unknown_market_day_to_fill_window() -> None:
    class GappedCalendar(BaoSDK):
        def query_trade_dates(self, start_date: str, end_date: str) -> Result:
            return Result(
                ["calendar_date", "is_trading_day"], [["2026-11-12", "1"], ["2026-11-14", "0"], ["2026-11-15", "0"]]
            )

    class OlderIndex(TdxSDK):
        def get(self, code: str, **kwargs: object) -> SimpleNamespace:
            result = super().get(code, **kwargs)
            if code == "sh000001" and result.bars:
                result.bars[0].time = datetime(2026, 11, 12)
            return result

    clock = Clock()
    request = HistoryRequest(Security(Exchange.SZ, "000001", True), date(2026, 11, 16), 1, date(2026, 11, 12))
    result = MarketService(EltdxAdapter(OlderIndex(), clock), BaoStockAdapter(GappedCalendar(), clock), clock).history(
        request, Deadline(110)
    )
    assert result.expected_dates == ()
    assert result.status == ResultStatus.UNAVAILABLE
    assert any(issue.code == "date_unconfirmed" for issue in result.issues)
