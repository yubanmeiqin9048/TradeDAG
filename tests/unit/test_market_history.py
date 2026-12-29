from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

import pytest
from tradedag_sdk.data import Bar, History, InputSpec
from tradedag_sdk.market import StopSignal

from tests.unit.test_market_service import FakeReader, _bar, _stamp
from tests.unit.test_strategy_catalog import START, STOCK, Clock
from tradedag.kernel.types import Problem, Security
from tradedag.market.service import MarketService


def _setup(
    period: Literal["day", "1m", "5m", "15m", "30m", "60m"],
    adjustment: Literal["none", "forward", "backward"] = "none",
    in_progress: bool = False,
    count: int = 2,
) -> tuple[Clock, FakeReader, list[Bar], list[tuple[int, str]], MarketService, InputSpec]:
    clock = Clock()
    clock.at = START.replace(hour=10, minute=0)
    reader = FakeReader(clock)
    bars: list[Bar] = []
    calls: list[tuple[int, str]] = []

    def read_histories(
        secs: tuple[Security, ...], spec: InputSpec, as_of: datetime, dl: datetime, *, stop: StopSignal | None = None
    ) -> dict[Security, History | Problem]:
        del dl, stop
        calls.append((spec.window, spec.adjustment))
        selected = [
            replace(item, complete=item.end <= as_of)
            for item in bars
            if item.end <= as_of or (spec.include_in_progress and item.start <= as_of < item.end)
        ]
        out: dict[Security, History | Problem] = {}
        for sec in secs:
            if len(selected) < spec.window:
                out[sec] = Problem("history_short", "实际 K 线根数不足。", subject=sec)
            else:
                out[sec] = History(sec, spec, _stamp(clock), tuple(selected[-spec.window :]))
        return out

    reader.histories_fn = read_histories
    market = MarketService(clock, reader, source="offline_market")
    spec = InputSpec(period, adjustment, in_progress, count)
    return clock, reader, bars, calls, market, spec


def test_daily_history_caches_actual_rows_only() -> None:
    clock, _, bars, calls, market, spec = _setup("day")
    bars.extend(_bar(clock.at - timedelta(days=n)) for n in [9, 2, 0])
    history = market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1))
    assert [b.start.day for b in history.bars] == [11, 18]
    assert all(b.complete and b.end.hour == 15 for b in history.bars)
    assert history.stamp.source == "offline_market"
    assert market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1)) == history
    assert len(calls) == 1


@pytest.mark.parametrize("adjust", ["none", "forward", "backward"])
def test_new_completed_minute_increment_or_replace_entire_adjusted_window(
    adjust: Literal["none", "forward", "backward"],
) -> None:
    clock, _, bars, calls, market, spec = _setup("5m", adjust, count=3)
    bars.extend(_bar(clock.at - timedelta(minutes=n), 5) for n in [15, 10, 5])
    original = market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1))
    clock.at += timedelta(seconds=8)
    assert market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1)) == original and len(calls) == 1

    bars[-1] = replace(bars[-1], close=Decimal(14))
    bars.append(_bar(clock.at.replace(second=0), 5, close=Decimal(12)))
    clock.at += timedelta(minutes=5)
    new = market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1))
    assert [b.close for b in new.bars] == [Decimal(10), Decimal(10 if adjust == "none" else 14), Decimal(12)]
    assert calls[1:] == [(1 if adjust == "none" else 3, adjust)]
    assert original.bars[-1].close == Decimal(10)

    refreshed = market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1), refresh=True)
    assert refreshed.bars[-2].close == Decimal(14) and refreshed.stamp != new.stamp


def test_in_progress_cache_ttl_and_completion_boundary() -> None:
    clock, _, bars, calls, market, spec = _setup("1m", "forward", True, count=1)
    bars.append(_bar(clock.at, 1, complete=False))
    current = market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1))
    assert not current.bars[-1].complete
    bars[0] = replace(bars[0], close=Decimal(12))
    clock.at += timedelta(seconds=5)
    assert market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1)) == current and len(calls) == 1
    clock.at += timedelta(microseconds=1)
    assert market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1)).bars[-1].close == Decimal(12)
    assert len(calls) == 2
    clock.at += timedelta(seconds=55)
    assert market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1)).bars[-1].complete


@pytest.mark.parametrize(("period", "minutes"), [("1m", 1), ("5m", 5), ("15m", 15), ("30m", 30), ("60m", 60)])
def test_session_end_is_inclusive_and_no_calendar_gate(
    period: Literal["1m", "5m", "15m", "30m", "60m"], minutes: int
) -> None:
    clock, _, bars, _, market, spec = _setup(period, "backward", count=1)
    clock.at = clock.at.replace(year=2027, hour=11, minute=30)
    bars.append(_bar(clock.at - timedelta(minutes=minutes), minutes))
    item = market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1)).bars[-1]
    assert item.complete and item.end == clock.at


def test_fixed_historical_cutoff_refreshes_next_day_without_mutating_prior_or_truncating() -> None:
    clock, _, bars, calls, market, spec = _setup("day", "forward", count=1)
    bars.append(_bar(clock.at - timedelta(days=2)))
    cutoff = clock.at
    old = market.history(STOCK, spec, cutoff, clock.at + timedelta(seconds=10))
    bars[0] = replace(bars[0], close=Decimal(12))
    clock.at += timedelta(days=3)
    current = market.history(STOCK, spec, cutoff, clock.at + timedelta(seconds=10))
    assert old.bars[0].close == Decimal(10) and current.bars[0].close == Decimal(12) and len(calls) == 2
