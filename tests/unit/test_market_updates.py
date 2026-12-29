from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock

from tradedag_sdk import Quote, Security
from tradedag_sdk.market import AuctionResult, MarketCapability

from tests.support.scenes import Clock
from tests.unit._helpers import _call, _http_client, _make_market_capability, _make_market_plugin, _trial_payload
from tradedag.market.models import MarketDemand, MarketUpdate
from tradedag.platform.db.cluster import Settings, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench

STOCK = Security("SZ", "000001")


class Feed:
    def __init__(self, directory: Path) -> None:
        self.directory = directory / "live"
        self.clock = Clock()
        self.wake = Event()
        self.base = _make_market_capability(self.clock, price=Decimal("10.00"))
        self.reader = Mock(spec=MarketCapability, wraps=self.base)
        self.reader.quotes.side_effect = self.quotes
        self.sequence: int | None = None
        self.source_time: datetime | None = None
        self.demand = [MarketDemand(STOCK, self.clock.now())]
        self.events: list[MarketUpdate] = []
        settings = Settings(
            replace(WorkbenchDatabase.initialize(self.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
        )
        settings.set_single_selection("market", "demo")

    def quotes(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: Any = None
    ) -> dict[Security, Any]:
        raw = self.base.quotes(securities, deadline, fields=fields, stop=stop)
        out: dict[Security, Any] = {}
        for security, quote in raw.items():
            if not isinstance(quote, Quote):
                out[security] = quote
                continue
            stamp = replace(quote.stamp, source_time=self.source_time, sequence=self.sequence)
            out[security] = replace(quote, book_stamp=stamp if "book" in fields else None)
        return out

    def quote(self, security: Security, deadline: datetime) -> Quote:
        entry = self.quotes((security,), deadline, fields=("book", "upper_limit", "lower_limit"))[security]
        assert isinstance(entry, Quote)
        return entry

    @contextmanager
    def open(self) -> Generator[None]:
        demo = _make_market_plugin("demo", price=Decimal(10), reader=self.reader)
        with (
            open_workbench(
                self.directory,
                clock=self.clock,
                port=9001,
                plugins=(demo,),
                synchronous="OFF",
                scheduler_wake=self.wake,
                scheduler_interval=3600,
            ) as app,
            _http_client(app) as http,
        ):
            self.http = http
            self.market = app.state.market
            app.state.market_updates.bind(lambda now: self.demand, lambda tx, update: self.events.append(update))
            yield

    def tick(self) -> dict[str, Any]:
        self.clock.at += timedelta(seconds=1)
        self.wake.set()
        end = monotonic() + 5
        while monotonic() < end:
            status = next(item for item in _call(self.http, "GET", "status") if item["service"] == "scheduler")
            assert status["state"] != "failed", status
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == self.clock.now():
                latest = _call(self.http, "GET", "market/updates/SZ/000001")
                if not self.demand or latest and datetime.fromisoformat(latest["observed_at"]) == self.clock.now():
                    return latest
            sleep(0.005)
        raise AssertionError(f"行情调度未完成：{self.clock.now()}，最后状态：{status}")


def test_unavailable_suspension_status_prevents_matching(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.reader.facts.side_effect = OSError("upstream")
    with feed.open():
        update = feed.tick()
        assert update["status"] == "unavailable" and update["problem"]["code"] == "read_failed"
        assert feed.events[-1].update_id is None
        feed.reader.facts.side_effect = feed.base.facts
        assert feed.tick()["status"] == "new"


def test_pending_orders_share_one_collection_with_formula_and_valuation_and_stop(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.demand *= 2
    with feed.open():
        update = feed.tick()
        assert update["status"] == "new" and update["update_id"] == feed.events[0].update_id
        assert update["stamp"]["source"] == "demo"
        assert update["asks"] == [{"rank": 1, "price": "10.00", "shares": "1000"}]
        payload = _trial_payload("DYNAINFO(7)", {"market": "SZ", "code": "000001"})
        trial = _call(feed.http, "POST", "formulas/trial-batch", payload)
        quote = feed.market.quote(STOCK, feed.clock.now() + timedelta(seconds=2))
        assert trial["stamps"][0]["input_id"] == quote.stamp.input_id == update["stamp"]["input_id"]
        feed.demand.clear()
        feed.clock.at += timedelta(seconds=8)
        assert feed.tick() == update
        assert feed.reader.quotes.call_count == len(feed.events) == 1


def test_repeated_collections_and_reopen_share_identity_until_a_proven_update(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.demand.append(MarketDemand(STOCK, feed.clock.now() - timedelta(seconds=2)))
    with feed.open():
        one, two, three = feed.tick(), feed.tick(), feed.tick()
        assert feed.reader.quotes.call_count == 3
        assert [row["status"] for row in (one, two, three)] == ["new", "duplicate", "duplicate"]
        assert one["update_id"] == two["update_id"] == three["update_id"]
        assert one["stamp"]["received_at"] != three["stamp"]["received_at"]
    with feed.open():
        assert feed.tick()["update_id"] == one["update_id"]
        feed.sequence = 7
        initial = feed.tick()
        assert initial["status"] == "duplicate"
        feed.sequence = 8
        newer = feed.tick()
        assert newer["status"] == "new" and newer["stamp"]["sequence"] == 8
        assert newer["update_id"] != one["update_id"]
        assert feed.tick()["status"] == "duplicate"
    with feed.open():
        assert feed.tick()["update_id"] == newer["update_id"]
        assert sum(event.status == "new" for event in feed.events) == 2


def test_continuous_book_must_belong_to_the_current_session(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.clock.at = feed.clock.at.replace(hour=9, minute=28)
    feed.demand = [MarketDemand(STOCK, feed.clock.now())]
    with feed.open():
        for hour, minute in ((9, 30), (13, 0)):
            feed.clock.at = feed.clock.at.replace(hour=hour, minute=minute, second=0)
            feed.source_time = feed.clock.at - timedelta(seconds=1)
            assert feed.tick()["status"] == "unavailable"
            feed.source_time += timedelta(seconds=1)
            assert feed.tick()["status"] == "new"


def test_rejects_invalid_books_and_preserves_watermarks_across_outages(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    with feed.open():
        feed.source_time = feed.clock.now() + timedelta(seconds=1)
        feed.sequence = 100
        assert feed.tick()["status"] == "new"
        feed.source_time += timedelta(seconds=1)
        feed.sequence = None
        latest = feed.tick()
        assert latest["status"] == "new"
        feed.source_time -= timedelta(seconds=1)
        assert feed.tick()["status"] == "unavailable"
        feed.source_time = None
        feed.sequence = 99
        assert feed.tick()["status"] == "unavailable"
        feed.sequence = 101
        feed.source_time = feed.clock.now() - timedelta(seconds=6)
        assert feed.tick()["problem"]["code"] == "expired"
        feed.source_time = feed.clock.now() - timedelta(days=1)
        assert feed.tick()["status"] == "unavailable"
        feed.source_time = feed.clock.now() + timedelta(seconds=2)
        assert feed.tick()["status"] == "unavailable"
        feed.source_time = None
        quote = feed.quote(STOCK, feed.clock.now() + timedelta(seconds=5))
        feed.reader.quotes.side_effect = None
        feed.reader.quotes.return_value = {STOCK: replace(quote, bids=(), asks=())}
        assert feed.tick()["problem"]["code"] == "missing_input"
        feed.reader.quotes.return_value = {
            STOCK: replace(quote, book_stamp=replace(quote.stamp, trading_date=date(2026, 11, 19)))
        }
        assert feed.tick()["status"] == "unavailable"
        feed.reader.quotes.side_effect = OSError("upstream")
        assert feed.tick()["problem"]["code"] == "read_failed"
        feed.reader.quotes.side_effect = feed.quotes
        feed.sequence = 100
        assert feed.tick()["update_id"] == latest["update_id"]
        feed.sequence = 101
        assert feed.tick()["status"] == "new"


def test_pre_submission_book_is_a_baseline_and_each_order_checks_its_own_time(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    with feed.open():
        feed.sequence = 3
        feed.market.quote(STOCK, feed.clock.now() + timedelta(seconds=5))
        feed.clock.at += timedelta(seconds=1)
        submitted = feed.clock.now()
        feed.demand = [MarketDemand(STOCK, submitted)]
        assert feed.tick()["status"] == "duplicate"
        feed.sequence = 4
        feed.source_time = submitted
        assert feed.tick()["status"] == "unavailable"
        feed.source_time += timedelta(seconds=1)
        feed.sequence = 5
        assert feed.tick()["status"] == "new"
        event = feed.events[-1]
        assert event.eligible_after(submitted)
        assert not event.eligible_after(feed.source_time)
        assert not event.eligible_after(feed.clock.now())


def test_late_older_collection_cannot_replace_the_current_book(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    with feed.open():
        feed.tick()
        late = feed.quote(STOCK, feed.clock.now() + timedelta(seconds=5))
        current = feed.tick()
        feed.reader.quotes.side_effect = None
        feed.reader.quotes.return_value = {STOCK: replace(late, asks=(replace(late.asks[0], shares=Decimal(800)),))}
        assert feed.tick()["status"] == "unavailable"
        feed.reader.quotes.side_effect = feed.quotes
        assert feed.tick()["update_id"] == current["update_id"]


def test_each_auction_is_final_once_even_if_missing_or_reopened(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.clock.at = feed.clock.at.replace(hour=9, minute=24, second=59)
    submitted_open = feed.clock.now()
    opening = submitted_open + timedelta(seconds=1)
    open_collect = opening + timedelta(seconds=15)
    feed.demand = [MarketDemand(STOCK, submitted_open, "open")]
    stamp = replace(feed.quote(STOCK, opening).stamp, received_at=open_collect, source_time=opening)
    feed.reader.auction.return_value = AuctionResult(STOCK, stamp, "open", Decimal("10.03"), 0)
    with feed.open():
        feed.clock.at = opening
        feed.wake.set()
        end = monotonic() + 5
        while monotonic() < end:
            status = next(item for item in _call(feed.http, "GET", "status") if item["service"] == "scheduler")
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == opening:
                break
            sleep(0.005)
        feed.reader.auction.assert_not_called()

        feed.clock.at = open_collect - timedelta(seconds=1)
        result = feed.tick()
        assert result["status"] == "new" and result["auction"]["shares"] == 0
        assert result["auction"]["price"] == "10.03" and result["stamp"]["source"] == "demo"
        assert feed.events[-1].eligible_after(submitted_open)
    with feed.open():
        duplicate = feed.tick()
        assert duplicate["status"] == "duplicate" and duplicate["update_id"] == result["update_id"]
        submitted_close = opening.replace(hour=14, minute=59, second=59)
        closing = submitted_close + timedelta(seconds=1)
        close_collect = closing + timedelta(seconds=15)
        feed.clock.at = close_collect - timedelta(seconds=1)
        feed.demand = [MarketDemand(STOCK, submitted_close, "close")]
        stamp = replace(stamp, received_at=close_collect, source_time=closing)
        feed.reader.auction.return_value = AuctionResult(STOCK, stamp, "close", Decimal("10.05"), None)
        missing = feed.tick()
        assert missing["status"] == "unavailable" and missing["problem"]["code"] == "missing_input"
        assert missing["auction"]["session"] == "close" and missing["auction"]["shares"] is None
        feed.reader.auction.return_value = AuctionResult(STOCK, stamp, "close", Decimal("10.05"), 2500)
        assert feed.tick()["status"] == "duplicate"
        assert feed.reader.auction.call_count == 2
        feed.reader.quotes.assert_not_called()


def test_reopening_after_auction_does_not_read_or_replay_missed_final(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    submitted = feed.clock.at.replace(hour=9, minute=24)
    feed.demand = [MarketDemand(STOCK, submitted, "open")]
    with feed.open():
        missed = feed.tick()
        assert missed["status"] == "unavailable" and missed["problem"]["code"] == "expired"
        assert missed["session"] == "open" and missed["auction"] is None
        feed.reader.auction.assert_not_called()


def test_first_close_tick_tolerates_scheduler_jitter_but_never_retries(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.clock.at = feed.clock.at.replace(hour=14, minute=59, second=59)
    closing = feed.clock.at + timedelta(seconds=1)
    close_collect = closing + timedelta(seconds=15)
    feed.demand = [MarketDemand(STOCK, feed.clock.now(), "close")]
    stamp = replace(
        feed.quote(STOCK, closing).stamp, received_at=close_collect + timedelta(seconds=1), source_time=closing
    )
    feed.reader.auction.return_value = AuctionResult(STOCK, stamp, "close", Decimal("10.03"), 300)
    with feed.open():
        feed.clock.at = close_collect
        assert feed.tick()["status"] == "new"
        assert feed.tick()["status"] == "duplicate"
        feed.reader.auction.assert_called_once()


def test_same_scheduled_auction_batch_can_finish_after_the_trigger_second(tmp_path: Path) -> None:
    feed = Feed(tmp_path)
    feed.clock.at = feed.clock.at.replace(hour=14, minute=59, second=59)
    closing = feed.clock.at + timedelta(seconds=1)
    close_collect = closing + timedelta(seconds=15)
    feed.demand = [MarketDemand(stock, feed.clock.now(), "close") for stock in (Security("SH", "600000"), STOCK)]

    def read(security: Security, *args: Any, **kwargs: Any) -> AuctionResult:
        if security.market == "SH":
            feed.clock.at += timedelta(seconds=1)
        stamp = feed.quote(security, closing).stamp
        return AuctionResult(security, stamp, "close", Decimal("9.99"), 3000)

    feed.reader.auction.side_effect = read
    with feed.open():
        feed.clock.at = close_collect
        feed.wake.set()
        end = monotonic() + 5
        while monotonic() < end:
            result = _call(feed.http, "GET", "market/updates/SZ/000001")
            event = next((item for item in reversed(feed.events) if item.security == STOCK), None)
            if result and event:
                observed_at = datetime.fromisoformat(result["observed_at"])
                assert observed_at.tzinfo is not None, result
                if event.observed_at == observed_at and observed_at >= close_collect:
                    break
            sleep(0.005)
        else:
            raise AssertionError(f"收盘竞价未完成：{close_collect}，最后行情：{result}")
        assert result["status"] == "new" and result["auction"]["shares"] == 3000
        assert event.eligible_after(closing - timedelta(seconds=1))
        assert not event.eligible_after(closing)
