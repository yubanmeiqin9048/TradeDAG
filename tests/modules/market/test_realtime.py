"""
实时及开盘合同的离线 SDK 边界验证；夹具墙钟仅用于年龄运算，不代表现场验收。
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from contracts.common import Deadline, Exchange, Security
from contracts.market import OpeningRequest, QuoteField, QuoteRequest, ResultStatus
from market.adapters.baostock import BaoStockAdapter
from market.adapters.base import SourceMoment
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from tests.modules.market.test_history import BaoSDK, Clock, Result, TdxSDK


class Quotes(TdxSDK):
    def __init__(self) -> None:
        super().__init__()
        self.quotes = self

    def get_snapshots(self, codes: list[str]) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                exchange="sz",
                code="000001",
                market_id=0,
                last_price=10.5,
                open_price=10.2,
                pre_close_price=10,
                high_price=11,
                low_price=10,
                total_hand=1.255,
                amount=1300.5,
                time_raw=100000,
                buy_levels=(SimpleNamespace(price=10.4, volume=1.25),),
                sell_levels=(SimpleNamespace(price=10.5, volume=2),),
            )
        ]

    def get_depth(self, codes: list[str]) -> SimpleNamespace:
        return SimpleNamespace(records=())

    def legacy(self, codes: list[str]) -> list[SimpleNamespace]:
        return []


SECURITY = Security(Exchange.SZ, "000001", True)
TODAY = date(2026, 11, 16)


class FixtureMoments:
    """
    仅为合同分支提供显式时刻，禁止当作真实 SDK raw 时刻的已验证解码路径。
    """

    def __init__(self, clock: Clock) -> None:
        self.at = clock.current
        self.day: date | None = TODAY
        self.formed = True
        self.source_time: datetime | None = self.at

    def __call__(self, endpoint: str, security: Security, raw: Any) -> SourceMoment:
        return SourceMoment(self.day, self.source_time, "离线合同夹具，非真实推导验收", "continuous", self.formed)


class Phases:
    current: str | None = "continuous"

    def phase(self, security: Security, at: datetime) -> str | None:
        return self.current


def fixture_market(clock: Clock, sdk: Quotes | None = None) -> tuple[MarketService, FixtureMoments, Phases]:
    moments, phases = FixtureMoments(clock), Phases()
    market = MarketService(
        EltdxAdapter(sdk or Quotes(), clock, moments), BaoStockAdapter(BaoSDK(), clock), clock, phases
    )
    return market, moments, phases


def test_unverified_snapshot_keeps_values_and_one_level_without_faking_date_or_depth() -> None:
    clock = Clock()
    market = MarketService(EltdxAdapter(Quotes(), clock), BaoStockAdapter(BaoSDK(), clock), clock)
    result = market.quote(QuoteRequest(SECURITY, TODAY, depth=5), Deadline(110))
    last = result.get(QuoteField.LAST)
    assert result.status == ResultStatus.UNAVAILABLE
    assert last.value == Decimal("10.5") and not last.usable
    assert last.evidence[0].trading_date is None
    assert last.evidence[0].source_time is None
    assert result.book is not None
    assert len(result.book.asks) == len(result.book.bids) == 1
    assert result.book.asks[0].quantity == Decimal(200)
    assert result.book.bids[0].quantity == Decimal(125)
    assert result.book.missing_asks == (2, 3, 4, 5)
    assert result.get(QuoteField.VOLUME).value == Decimal("125.500")
    assert not market.snapshot(SECURITY, TODAY).valid


@pytest.mark.parametrize("seconds,expected", [(0, True), (5, True), (5.001, False), (-0.001, False)])
def test_three_ages_are_closed_interval_and_cache_keeps_original_fetch(seconds: float, expected: bool) -> None:
    clock = Clock()
    market, _, _ = fixture_market(clock)
    request = QuoteRequest(SECURITY, TODAY, depth=1)
    first = market.quote(request, Deadline(110))
    clock.current += timedelta(seconds=seconds)
    clock.seconds += seconds
    cached = market.quote(request, Deadline(110))
    assert (cached.status == ResultStatus.AVAILABLE) is expected
    assert cached.get(QuoteField.LAST).evidence == first.get(QuoteField.LAST).evidence
    assert cached.book is not None and first.book is not None
    assert cached.book.evidence == first.book.evidence


@pytest.mark.parametrize("channel", ["source", "wall", "monotonic", "phase", "missing_source", "date"])
def test_each_age_date_and_phase_independently_blocks_trading(channel: str) -> None:
    clock = Clock()
    market, moments, phases = fixture_market(clock)
    if channel == "source":
        moments.source_time = clock.current - timedelta(seconds=5.001)
    if channel == "missing_source":
        moments.source_time = None
    if channel == "date":
        moments.day = date(2026, 11, 13)
    request = QuoteRequest(SECURITY, TODAY)
    market.quote(request, Deadline(110))
    if channel == "wall":
        clock.current += timedelta(seconds=5.001)
    if channel == "monotonic":
        clock.seconds += 5.001
    if channel == "phase":
        phases.current = "closing"
    result = market.quote(request, Deadline(120))
    assert result.status == ResultStatus.UNAVAILABLE
    assert result.get(QuoteField.LAST).reason


def test_fixed_opening_uses_percentage_and_shared_immutable_version_past_five_seconds() -> None:
    clock = Clock()
    market, _, _ = fixture_market(clock)
    request = OpeningRequest(SECURITY, TODAY)
    first = market.opening(request, Deadline(110))
    assert first.status == ResultStatus.AVAILABLE
    assert first.percent == Decimal(2)
    clock.current += timedelta(hours=1)
    clock.seconds += 3600
    cached = market.opening(request, Deadline(3710))
    assert cached is first
    assert {e.source_id for e in cached.evidence} == {"eltdx"}
    assert cached.version == first.version
    assert market.quote(QuoteRequest(SECURITY, TODAY), Deadline(3710)).status == ResultStatus.UNAVAILABLE


def test_auction_price_and_yesterday_supplement_do_not_become_actual_opening() -> None:
    clock = Clock()
    market, moments, _ = fixture_market(clock)
    moments.formed = False
    result = market.opening(OpeningRequest(SECURITY, TODAY), Deadline(110))
    assert result.percent is None
    assert not result.opening.usable
    assert result.preclose.usable
    assert any(item.code == "invalid_record" for item in result.issues)


def test_published_same_day_supplement_fills_reference_without_becoming_realtime() -> None:
    class MissingReference(Quotes):
        def get_snapshots(self, codes: list[str]) -> list[SimpleNamespace]:
            raw = super().get_snapshots(codes)
            raw[0].pre_close_price = 0
            return raw

    class PublishedBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            return Result(
                fields.split(","),
                [["2026-11-16", code, "10.2", "11", "10", "10.5", "10", "125", "1300", "3", "1", "5", "0"]],
            )

    clock = Clock()
    market = MarketService(
        EltdxAdapter(MissingReference(), clock, FixtureMoments(clock)),
        BaoStockAdapter(PublishedBao(), clock),
        clock,
        Phases(),
    )
    result = market.opening(OpeningRequest(SECURITY, TODAY), Deadline(110))
    assert result.status == ResultStatus.AVAILABLE and result.percent == Decimal(2)
    assert result.opening.evidence[0].source_id == "eltdx"
    assert result.preclose.evidence[0].source_id == "baostock"
    realtime = market.quote(QuoteRequest(SECURITY, TODAY, (QuoteField.PRECLOSE,)), Deadline(110))
    assert realtime.status == ResultStatus.UNAVAILABLE
    assert realtime.get(QuoteField.PRECLOSE).value is None


def test_new_primary_opening_revision_is_seen_by_all_subsequent_consumers() -> None:
    class Revised(Quotes):
        opening = 10.2

        def get_snapshots(self, codes: list[str]) -> list[SimpleNamespace]:
            rows = super().get_snapshots(codes)
            rows[0].open_price = self.opening
            return rows

    clock, sdk = Clock(), Revised()
    market, _, _ = fixture_market(clock, sdk)
    request = OpeningRequest(SECURITY, TODAY)
    first = market.opening(request, Deadline(110))
    sdk.opening = 10.3
    market.quote(QuoteRequest(SECURITY, TODAY), Deadline(110), refresh=True)
    revised = market.opening(request, Deadline(110))
    assert revised.percent == Decimal(3) and revised.version != first.version
    assert first.percent == Decimal(2)
    assert market.opening(request, Deadline(110)) is revised


def test_known_overlap_conflict_survives_cached_opening_and_later_primary_refresh() -> None:
    class ConflictingBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            return Result(
                fields.split(","),
                [["2026-11-16", code, "10.4", "11", "10", "10.5", "10", "125", "1300", "3", "1", "5", "0"]],
            )

    clock = Clock()
    market = MarketService(
        EltdxAdapter(Quotes(), clock, FixtureMoments(clock)), BaoStockAdapter(ConflictingBao(), clock), clock, Phases()
    )
    request = OpeningRequest(SECURITY, TODAY)
    first = market.opening(request, Deadline(110))
    conflicted = market.opening(request, Deadline(110), refresh=True)
    assert conflicted.opening.value is None and conflicted.percent is None
    assert conflicted.opening.observations == (Decimal("10.2"), Decimal("10.4"))
    assert {e.source_id for e in conflicted.opening.evidence} == {"eltdx", "baostock"}
    assert conflicted.version != first.version and first.percent == Decimal(2)
    market.quote(QuoteRequest(SECURITY, TODAY), Deadline(110), refresh=True)
    cached = market.opening(request, Deadline(110))
    assert cached.percent is None and cached.opening.observations == conflicted.opening.observations


def test_both_sources_fail_without_leaking_errors_or_dropping_local_reasons() -> None:
    class Failed(Quotes):
        def get_snapshots(self, codes: list[str]) -> list[SimpleNamespace]:
            raise RuntimeError("password=secret server.example")

    class FailedBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            raise RuntimeError("token=secret")

    clock = Clock()
    market = MarketService(EltdxAdapter(Failed(), clock), BaoStockAdapter(FailedBao(), clock), clock)
    result = market.opening(OpeningRequest(SECURITY, TODAY), Deadline(110))
    assert result.status == ResultStatus.UNAVAILABLE and result.percent is None
    assert {item.source_id for item in result.issues if item.code == "source_failure"} == {"eltdx", "baostock"}
    assert "secret" not in repr(result)


def test_snapshot_depth_and_status_have_independent_evidence_and_missing_depth_is_partial() -> None:
    class Independent(Quotes):
        def get_depth(self, codes: list[str]) -> SimpleNamespace:
            raw = self.get_snapshots(codes)[0]
            raw.buy_levels = (SimpleNamespace(price=0, volume=0),)
            raw.sell_levels = tuple(SimpleNamespace(price=10.5 + n / 10, volume=2) for n in range(5))
            return SimpleNamespace(records=(raw,))

        def legacy(self, codes: list[str]) -> list[SimpleNamespace]:
            return [SimpleNamespace(exchange="sz", code="000001", market_id=0, trading_status_raw=0x20)]

    clock = Clock()
    market, _, _ = fixture_market(clock, Independent())
    result = market.quote(QuoteRequest(SECURITY, TODAY, (QuoteField.LAST, QuoteField.TRADING), 5), Deadline(110))
    assert result.status == ResultStatus.PARTIAL
    assert result.get(QuoteField.TRADING).value is False and result.get(QuoteField.TRADING).usable
    assert result.book is not None
    assert result.book.bids[0].no_order and result.book.bids[0].price is None
    assert result.book.missing_bids == (2, 3, 4, 5) and result.book.missing_asks == ()
    versions = {
        result.get(QuoteField.LAST).evidence[0].version,
        result.get(QuoteField.TRADING).evidence[0].version,
        result.book.evidence[0].version,
    }
    assert len(versions) == 3


def test_shared_budget_keeps_completed_snapshot_but_cannot_restart_for_depth_status_or_supplement() -> None:
    class SlowSnapshot(Quotes):
        def get_snapshots(self, codes: list[str]) -> list[SimpleNamespace]:
            clock.seconds += 4
            return super().get_snapshots(codes)

        def get_depth(self, codes: list[str]) -> SimpleNamespace:
            clock.seconds += 2
            return super().get_depth(codes)

        def legacy(self, codes: list[str]) -> list[SimpleNamespace]:
            raise AssertionError("预算耗尽后不能开始状态查询")

    class UnreachableBao(BaoSDK):
        def query_history_k_data_plus(self, code: str, fields: str, **kwargs: str) -> Result:
            raise AssertionError("预算耗尽后不能重置补源预算")

    clock = Clock()
    market = MarketService(EltdxAdapter(SlowSnapshot(), clock), BaoStockAdapter(UnreachableBao(), clock), clock)
    result = market.quote(QuoteRequest(SECURITY, TODAY, (QuoteField.LAST, QuoteField.TRADING), 5), Deadline(105))
    assert result.get(QuoteField.LAST).value == Decimal("10.5")
    assert any(item.code == "timeout" for item in result.issues)
    opening = market.opening(OpeningRequest(SECURITY, TODAY), Deadline(105))
    assert opening.status == ResultStatus.UNAVAILABLE
    assert any(item.code == "timeout" and item.source_id == "baostock" for item in opening.issues)
    assert clock.seconds == 106


def test_invalid_book_does_not_discard_independent_price_fields() -> None:
    class InvalidBook(Quotes):
        def get_snapshots(self, codes: list[str]) -> list[SimpleNamespace]:
            raw = super().get_snapshots(codes)
            raw[0].sell_levels[0].volume = -1
            return raw

    clock = Clock()
    market, _, _ = fixture_market(clock, InvalidBook())
    result = market.quote(QuoteRequest(SECURITY, TODAY, depth=1), Deadline(110))
    assert result.status == ResultStatus.PARTIAL
    assert result.get(QuoteField.LAST).usable and result.book is None
    assert any(item.code == "invalid_record" for item in result.issues)


def test_cross_day_rejects_fixed_opening_without_rewriting_original_result() -> None:
    clock = Clock()
    market, _, _ = fixture_market(clock)
    request = OpeningRequest(SECURITY, TODAY)
    old = market.opening(request, Deadline(110))
    clock.current += timedelta(days=1)
    clock.seconds += 86400
    result = market.opening(request, Deadline(clock.seconds + 10))
    assert result.status == ResultStatus.UNAVAILABLE and result.percent is None
    assert old.percent == Decimal(2) and old.status == ResultStatus.AVAILABLE


def test_minimal_snapshot_fetches_current_evidence_after_previous_quote_expires() -> None:
    class TradingQuotes(Quotes):
        def legacy(self, codes: list[str]) -> list[SimpleNamespace]:
            return [SimpleNamespace(exchange="sz", code="000001", market_id=0, trading_status_raw=0)]

    clock = Clock()
    market, moments, _ = fixture_market(clock, TradingQuotes())
    first = market.snapshot(SECURITY, TODAY)
    clock.current += timedelta(seconds=10)
    clock.seconds += 10
    moments.source_time = clock.current
    current = market.snapshot(SECURITY, TODAY)
    assert first.valid and current.valid
    assert first.evidence[0].fetched_monotonic == 100
    assert current.evidence[0].fetched_monotonic == 110
