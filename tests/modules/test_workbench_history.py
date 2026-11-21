"""
以 SDK 单页起点及返回字段核对实际 K 线窗口；不以缺日、上一根收盘或复权拼接造数。
"""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace as Row
from unittest.mock import Mock

import pytest

from contracts.workbench.common import Rejected
from contracts.workbench.data import InputSpec
from market.workbench.market import EltdxMarket
from tests.modules.test_workbench_data import START, STOCK, Clock
from tests.modules.test_workbench_market import record


def setup(period, adjustment="none", in_progress=False, count=2):
    clock = Clock()
    clock.at = START.replace(hour=10, minute=0)
    client = Mock()
    bars = []
    calls = []
    raw_period = {"day": 4, "1m": 7, "5m": 0, "15m": 1, "30m": 2, "60m": 3}[period]

    def page(code, *, period, adjust, start, count, all_pages, bar_time):
        assert (code, all_pages, bar_time) == ("sz000001", False, "start")
        calls.append((start, count, adjust))
        selected = list(reversed(bars))[start : start + count][::-1]
        return record(
            start=start,
            request_count=count,
            bars=selected,
            count=len(selected),
            period_raw=raw_period,
            period_param_raw=1,
            adjust_mode=adjust,
        )

    client.bars.get.side_effect = page
    client.trades.history.side_effect = lambda code, day, **kw: record(trading_date=day, price_base_raw_f32=7.9879999)
    client.quotes.get_snapshots.return_value = [record(pre_close_price=8)]
    market = EltdxMarket(clock, client=client)
    spec = InputSpec(period, adjustment, in_progress, count)

    def read(**kw):
        return market.history(STOCK, spec, clock.at, clock.at + timedelta(minutes=1), **kw)

    return clock, client, bars, calls, read


def bar(at, close=10):
    return Row(
        time=at, open=10, high=15, low=6, close=close, volume_lots=0.1234, amount=520.01, last_close_price_milli=99000
    )


def test_daily_history_uses_actual_rows_only_and_dates_source_reference():
    clock, client, bars, calls, read = setup("day")
    bars.extend(bar(clock.at - timedelta(days=n)) for n in [9, 2, 0])
    pure = read()
    assert not client.trades.history.called and not client.quotes.get_snapshots.called
    assert pure.bars[0].previous_close is None
    history = read(previous_close=True)
    assert [b.start.day for b in history.bars] == [11, 18]
    assert all(b.complete and b.end.hour == 15 for b in history.bars)
    assert history.bars[0].volume_shares == Decimal("12.34") and history.bars[0].amount == Decimal("520.01")
    assert history.bars[0].previous_close == Decimal("7.988")
    assert len(calls) == 2
    assert read(previous_close=True) == history and len(calls) == 2
    client.trades.history.assert_any_call("sz000001", history.bars[0].start.date(), start=0, count=1)


@pytest.mark.parametrize("adjust,wire", [("none", "none"), ("forward", "qfq"), ("backward", "hfq")])
def test_new_completed_minute_increment_or_replace_entire_adjusted_window(adjust, wire):
    clock, _, bars, calls, read = setup("5m", adjust, count=3)
    bars.extend(bar(clock.at - timedelta(minutes=n)) for n in [15, 10, 5])
    original = read()
    clock.at += timedelta(seconds=8)
    assert read() == original and len(calls) == 1
    bars[-1].close = 14
    bars.append(bar(clock.at.replace(second=0), close=12))
    clock.at += timedelta(minutes=5)
    new = read()
    assert [b.close for b in new.bars] == [10, 10 if adjust == "none" else 14, 12]
    assert calls[1:] == [(0, 1 if adjust == "none" else 3, wire)]
    assert original.bars[-1].close == 10
    refreshed = read(refresh=True)
    assert refreshed.bars[-2].close == 14 and refreshed.stamp != new.stamp


def test_in_progress_cache_ttl_and_completion_boundary():
    clock, _, bars, calls, read = setup("1m", "forward", True, count=1)
    bars.append(bar(clock.at))
    current = read()
    assert not current.bars[-1].complete
    bars[0].close = 12
    clock.at += timedelta(seconds=5)
    assert read() == current and len(calls) == 1
    clock.at += timedelta(microseconds=1)
    assert read().bars[-1].close == 12 and len(calls) == 2
    clock.at += timedelta(seconds=55)
    assert read().bars[-1].complete


@pytest.mark.parametrize("period,minutes", [("1m", 1), ("5m", 5), ("15m", 15), ("30m", 30), ("60m", 60)])
def test_session_end_is_inclusive_and_no_calendar_gate(period, minutes):
    clock, _, bars, _, read = setup(period, "backward", count=1)
    clock.at = clock.at.replace(year=2027, hour=11, minute=30)
    bars.append(bar(clock.at - timedelta(minutes=minutes)))
    b = read().bars[-1]
    assert b.complete and b.end == clock.at and b.previous_close is None


def test_history_short_differs_from_incomplete_or_inconsistent_page():
    clock, client, bars, _, read = setup("day", "forward")
    bars.append(bar(clock.at - timedelta(days=1)))
    with pytest.raises(Rejected) as short:
        read()
    assert short.value.problem.code == "history_short"
    original = client.bars.get.side_effect

    def broken(*args, **kwargs):
        if kwargs["start"]:
            raise ConnectionError("private")
        return original(*args, **kwargs)

    client.bars.get.side_effect = broken
    with pytest.raises(Rejected) as incomplete:
        read()
    assert incomplete.value.problem.code == "read_failed"
    page = original("sz000001", period="day", adjust="none", count=2, start=0, all_pages=False, bar_time="start")
    client.bars.get.side_effect = None
    client.bars.get.return_value = page
    with pytest.raises(Rejected) as inconsistent:
        read()
    assert inconsistent.value.problem.code == "read_failed"


def test_slow_second_page_cannot_renew_live_bar_receipt():
    clock, client, bars, _, read = setup("1m", "none", True, count=2)
    bars.extend([bar(clock.at - timedelta(minutes=1)), bar(clock.at)])
    original = client.bars.get.side_effect

    def short_pages(*args, **kwargs):
        page = original(*args, **kwargs)
        if not kwargs["start"]:
            page.bars = page.bars[-1:]
            page.count = 1
        else:
            clock.at += timedelta(seconds=6)
        return page

    client.bars.get.side_effect = short_pages
    with pytest.raises(Rejected) as exc:
        read()
    assert exc.value.problem.code == "expired"


def test_fixed_historical_cutoff_refreshes_next_day_without_mutating_prior_or_truncating():
    clock, client, bars, calls, _ = setup("day", "forward", count=1)
    market = EltdxMarket(clock, client=client)
    bars.append(bar(clock.at - timedelta(days=2)))
    cutoff = clock.at
    spec = InputSpec("day", "forward", False, 1)
    old = market.history(STOCK, spec, cutoff, clock.at + timedelta(seconds=10))
    bars[0].close = 12
    clock.at += timedelta(days=3)
    current = market.history(STOCK, spec, cutoff, clock.at + timedelta(seconds=10))
    assert old.bars[0].close == 10 and current.bars[0].close == 12 and len(calls) == 2


def test_bounded_cache_eviction_never_mutates_previously_delivered_bars():
    clock, client, bars, calls, _ = setup("day", "none", count=1)
    market = EltdxMarket(clock, client=client)
    spec = InputSpec("day", "none", False, 1)
    first_cutoff = clock.at - timedelta(days=100)
    bars.append(bar(first_cutoff - timedelta(days=1)))
    deadline = clock.at + timedelta(minutes=1)
    original = market.history(STOCK, spec, first_cutoff, deadline)
    for n in range(1, 65):
        market.history(STOCK, spec, first_cutoff + timedelta(days=n), deadline)
    bars[0].close = 12
    reloaded = market.history(STOCK, spec, first_cutoff, deadline)
    assert reloaded.bars[0].close == 12 and original.bars[0].close == 10 and len(calls) == 66
