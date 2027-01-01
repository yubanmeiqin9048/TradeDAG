from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from tradedag_sdk.data import (
    CapitalChanges,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalPriceLimits,
    LimitBasis,
    LimitEvent,
    LimitEvents,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.types import Problem, Rejected, Security, is_ordinary_stock, price_tick

from tradedag.kernel.rules import is_valid_price

from ._price_limits import apply_ex_reference, group_corporate_actions, resolve_price_limits


@dataclass(frozen=True)
class ClosingLimitStatus:
    day: date
    stamp: Stamp
    sealed: bool | None = None
    basis: LimitBasis | None = None
    problem: Problem | None = None

    def event(self) -> LimitEvent:
        assert self.basis is not None and self.sealed is not None
        return LimitEvent(self.basis.security, self.day, "sealed" if self.sealed else "unsealed")


def _valid_daily_bar(bar: HistoricalDailyBar, tick: Decimal) -> bool:
    prices = (bar.open, bar.high, bar.low, bar.close)
    return (
        all(is_valid_price(p, tick) for p in prices)
        and bar.volume_shares is not None
        and bar.volume_shares.is_finite()
        and bar.volume_shares > 0
        and bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
    )


def _unknown(sec: Security, day: date, stamp: Stamp, reason: str) -> ClosingLimitStatus:
    problem = Problem("missing_input", f"收盘封板无法确定，{reason}", subject=sec, field="sealed")
    return ClosingLimitStatus(day, stamp, problem=problem)


def _closing_status(
    sec: Security,
    current: HistoricalDailyBar,
    previous: HistoricalDailyBar | None,
    stamp: Stamp,
    facts: SecurityFacts | Problem | None,
    capital: CapitalChanges | Problem | None,
    historical: HistoricalPriceLimits | Problem | None,
    held_days: Callable[[date, date], int],
    allow_static: bool,
) -> ClosingLimitStatus:
    day = current.trading_date
    tick = price_tick(sec)
    listing_date = None
    static_st = None
    if isinstance(facts, SecurityFacts):
        sec = facts.security
        listing_date = facts.listing_date
        if allow_static and not any(p.field in (None, "st") for p in facts.problems):
            static_st = facts.st
    if isinstance(historical, Problem):
        return _unknown(sec, day, stamp, historical.message)
    direct = historical is not None and historical.has_price_rule
    if not direct and isinstance(facts, Problem):
        return _unknown(sec, day, stamp, facts.message)
    reference = None
    adjusted = False
    if not direct and previous is not None and _valid_daily_bar(previous, tick) and isinstance(capital, CapitalChanges):
        reference = previous.close
        relevant = tuple(action for action in capital.actions if previous.trading_date < action.ex_date <= day)
        try:
            for action in group_corporate_actions(relevant, through=day):
                reference = apply_ex_reference(reference, action, tick)
                adjusted = True
        except Rejected as exc:
            return _unknown(sec, day, stamp, exc.problem.message)
    limits = resolve_price_limits(
        sec, day, reference, historical=historical, listing_date=listing_date, held_days=held_days, static_st=static_st
    )
    if limits.status == "unknown" and reference is None and isinstance(capital, Problem):
        return _unknown(sec, day, stamp, capital.message)
    basis = LimitBasis(
        sec,
        day,
        previous.trading_date if previous and reference is not None else None,
        reference,
        limits.ratio,
        limits.upper,
        current.close,
        adjusted,
        limits.method,
    )
    if limits.status == "unrestricted":
        return ClosingLimitStatus(day, stamp, False, basis)
    if limits.candidates:
        viable = [band for band in limits.candidates if band.lower <= current.low and current.high <= band.upper]
        if not viable:
            return _unknown(sec, day, stamp, "当日行情超出适用涨跌停价格范围")
        basis = replace(basis, high=current.high, low=current.low)
        upper_prices = {band.upper for band in viable}
        if current.close not in upper_prices:
            basis = replace(basis, method="excluded", upper_limit=None, ratio=None)
            return ClosingLimitStatus(day, stamp, False, basis)
        if len(upper_prices) == 1:
            ratio = viable[0].ratio if len(viable) == 1 else None
            basis = replace(basis, method="rule", upper_limit=current.close, ratio=ratio)
            return ClosingLimitStatus(day, stamp, True, basis)
    if (limits.upper is not None and current.high > limits.upper) or (
        limits.lower is not None and current.low < limits.lower
    ):
        return _unknown(sec, day, stamp, "当日行情超出适用涨跌停价格范围")
    if limits.upper is None:
        return _unknown(sec, day, stamp, limits.reason or "缺少当日涨停价")
    return ClosingLimitStatus(day, stamp, current.close == limits.upper, basis)


def derive_closing_limits(
    requests: Mapping[Security, Sequence[date]],
    previous_dates: Mapping[date, date],
    *,
    held_days: Callable[[date, date], int],
    read_limits: Callable[[tuple[Security, ...], date], Mapping[Security, HistoricalPriceLimits | Problem]],
    read_bars: Callable[[tuple[Security, ...], date, date], Mapping[Security, HistoricalDailyBars | Problem]],
    read_facts: Callable[[tuple[Security, ...]], Mapping[Security, SecurityFacts | Problem]],
    read_capital: Callable[[tuple[Security, ...], date], Mapping[Security, CapitalChanges | Problem]],
    stamp: Stamp,
    allow_static: bool = False,
) -> dict[Security, dict[date, ClosingLimitStatus]]:
    results: dict[Security, dict[date, ClosingLimitStatus]] = {sec: {} for sec in requests}
    by_day: dict[date, list[Security]] = {}
    for sec, days in requests.items():
        for day in days:
            by_day.setdefault(day, []).append(sec)
    if not by_day:
        return results
    raw = {day: read_limits(tuple(secs), day) for day, secs in by_day.items()}
    eligible = tuple(
        sec for sec, days in requests.items() if is_ordinary_stock(sec) or any(sec in raw[d] for d in days)
    )
    if not eligible:
        return results
    bars = read_bars(eligible, previous_dates[min(by_day)], max(by_day))
    pending: dict[Security, list[HistoricalDailyBar]] = {}
    by_security: dict[Security, dict[date, HistoricalDailyBar]] = {}
    need_rules: set[Security] = set()
    for sec in eligible:
        entry = bars.get(sec)
        series = {bar.trading_date: bar for bar in entry.bars} if isinstance(entry, HistoricalDailyBars) else {}
        by_security[sec] = series
        for day in requests[sec]:
            current = series.get(day)
            historical = raw[day].get(sec)
            if current is None or not _valid_daily_bar(current, price_tick(sec)):
                reason = entry.message if isinstance(entry, Problem) else "缺少有效不复权日线"
                results[sec][day] = _unknown(sec, day, stamp, reason)
                continue
            assert isinstance(entry, HistoricalDailyBars)
            direct = isinstance(historical, HistoricalPriceLimits) and historical.has_price_rule
            if not direct and is_ordinary_stock(sec) and current.close < current.high:
                basis = LimitBasis(sec, day, None, None, None, None, current.close, False, "below_high", current.high)
                results[sec][day] = ClosingLimitStatus(day, entry.stamp, False, basis)
                continue
            pending.setdefault(sec, []).append(current)
            if not direct and not isinstance(historical, Problem):
                need_rules.add(sec)
    keys = tuple(sec for sec in pending if sec in need_rules)
    facts = read_facts(keys) if keys else {}
    capital = read_capital(keys, max(by_day)) if keys else {}
    for sec, current_bars in pending.items():
        entry = bars[sec]
        assert isinstance(entry, HistoricalDailyBars)
        for bar in current_bars:
            day = bar.trading_date
            historical = raw[day].get(sec)
            sources = [entry.stamp]
            sources.extend(
                item.stamp
                for item in (historical, facts.get(sec), capital.get(sec))
                if item is not None and not isinstance(item, Problem)
            )
            latest = max(sources, key=lambda item: item.received_at)
            results[sec][day] = _closing_status(
                sec,
                bar,
                by_security[sec].get(previous_dates[day]),
                latest,
                facts.get(sec),
                capital.get(sec),
                historical,
                held_days,
                allow_static,
            )
    return results


def merge_closing_statuses(
    events: LimitEvents, native: Sequence[LimitEvent], statuses: Sequence[ClosingLimitStatus]
) -> LimitEvents:
    if not statuses:
        return events
    latest = max((status.stamp for status in statuses), key=lambda item: item.received_at)
    bases = tuple(status.basis for status in statuses if status.basis is not None)
    return replace(
        events,
        stamp=replace(latest, limit_basis=bases),
        events=tuple(native) + tuple(status.event() for status in statuses if status.sealed is not None),
        closing_problems=tuple((status.day, status.problem) for status in statuses if status.problem is not None),
    )
