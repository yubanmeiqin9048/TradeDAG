from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from tradedag_sdk.data import (
    CapitalChanges,
    CorporateAction,
    HistoricalDailyBar,
    LimitBasis,
    LimitEvent,
    SecurityFacts,
)
from tradedag_sdk.types import Security, is_ordinary_stock, price_tick

_STAR_MARKET_CODE_PREFIX = "688"
_CHINEXT_CODE_PREFIXES = ("300", "301")
_CHINEXT_LIMIT_REFORM_DATE = date(2020, 8, 24)
_RISK_WARNING_LIMIT_REFORM_DATE = date(2026, 7, 6)
_RISK_WARNING_NAME_PREFIXES = ("ST", "*ST")
_UNPRICED_NAME_PREFIXES = ("N", "C", "S")
CLOSING_LIMIT_FACTS_FIELDS = ("name", "ordinary_a_share", "listing_date")
_CLOSING_LIMIT_FACTS_FIELD_SET = frozenset(CLOSING_LIMIT_FACTS_FIELDS)


@dataclass(frozen=True)
class ClosingLimitOutcome:
    trading_date: date
    event: LimitEvent | None = None
    basis: LimitBasis | None = None

    @property
    def resolvable(self) -> bool:
        return self.event is not None and self.basis is not None


def facts_usable_for_closing_limits(facts: SecurityFacts) -> bool:
    return not any(p.field is None or p.field in _CLOSING_LIMIT_FACTS_FIELD_SET for p in facts.problems)


def closing_limit_ratio(security: Security, name: str | None, ordinary: bool | None, day: date) -> int | None:
    if not is_ordinary_stock(security):
        return None
    label = (name or "").strip().upper()
    risk = label.startswith(_RISK_WARNING_NAME_PREFIXES)
    if ordinary is not True or not label or "退" in label or (not risk and label.startswith(_UNPRICED_NAME_PREFIXES)):
        return None
    if security.code.startswith(_STAR_MARKET_CODE_PREFIX):
        return 20
    if security.code.startswith(_CHINEXT_CODE_PREFIXES):
        return 20 if day >= _CHINEXT_LIMIT_REFORM_DATE else None
    if day < _RISK_WARNING_LIMIT_REFORM_DATE:
        return None
    return 10


def split_eligible_days(
    security: Security,
    days: tuple[date, ...],
    sessions: tuple[date, ...],
    facts: SecurityFacts,
) -> tuple[tuple[date, ...], tuple[date, ...]]:
    session_index = {day: idx for idx, day in enumerate(sessions)}
    name = facts.security.name
    ordinary = facts.ordinary_a_share
    listing_date = facts.listing_date
    eligible: list[date] = []
    ineligible: list[date] = []
    for day in days:
        idx = session_index.get(day)
        if (
            idx is None
            or idx < 5
            or listing_date is None
            or listing_date > sessions[idx - 5]
            or closing_limit_ratio(security, name, ordinary, day) is None
        ):
            ineligible.append(day)
        else:
            eligible.append(day)
    return tuple(eligible), tuple(ineligible)


def _quantize(value: Decimal, tick: Decimal) -> Decimal:
    return value.quantize(tick, rounding=ROUND_HALF_UP)


def _valid_daily_bar(bar: HistoricalDailyBar, *, tick: Decimal) -> bool:
    prices = (bar.open, bar.high, bar.low, bar.close)
    if any(not p.is_finite() or p <= 0 or p != _quantize(p, tick) for p in prices):
        return False
    return (
        bar.volume_shares is not None
        and bar.volume_shares.is_finite()
        and bar.volume_shares > 0
        and bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
    )


def _price_effect_actions(actions: tuple[CorporateAction, ...], day: date) -> tuple[CorporateAction, ...]:
    return tuple(
        action
        for action in actions
        if action.ex_date == day
        and (action.cash_dividend_per_10 != 0 or action.bonus_shares_per_10 != 0 or action.rights_shares_per_10 != 0)
    )


def _reference_price(
    previous_close: Decimal,
    actions: tuple[CorporateAction, ...],
    *,
    tick: Decimal,
) -> Decimal | None:
    previous = previous_close
    for action in actions:
        values = (
            action.cash_dividend_per_10,
            action.rights_price,
            action.bonus_shares_per_10,
            action.rights_shares_per_10,
        )
        if any(not value.is_finite() or value < 0 for value in values):
            return None
        cash, rights_price, bonus, rights = values
        denominator = Decimal(10) + bonus + rights
        if denominator <= 0:
            return None
        previous = (previous * Decimal(10) - cash + rights_price * rights) / denominator
    if not previous.is_finite() or previous <= 0:
        return None
    ref = _quantize(previous, tick)
    return ref if ref.is_finite() and ref > 0 else None


def _derived_limits(
    reference: Decimal | None,
    ratio: int | None,
    *,
    tick: Decimal,
) -> tuple[Decimal | None, Decimal | None]:
    if ratio is None or reference is None or not reference.is_finite() or reference <= 0:
        return None, None
    upper = max(reference + tick, _quantize(reference * Decimal(100 + ratio) / Decimal(100), tick))
    lower = max(tick, min(reference - tick, _quantize(reference * Decimal(100 - ratio) / Decimal(100), tick)))
    return upper, lower


def derive_closing_limits(
    security: Security,
    days: tuple[date, ...],
    sessions: tuple[date, ...],
    *,
    facts: SecurityFacts,
    daily_bars: Mapping[date, HistoricalDailyBar],
    capital_changes: CapitalChanges,
) -> dict[date, ClosingLimitOutcome]:
    session_index = {day: idx for idx, day in enumerate(sessions)}
    tick = price_tick(security)
    observed = Security(security.market, security.code, facts.security.name)
    outcomes: dict[date, ClosingLimitOutcome] = {}
    for day in days:
        idx = session_index.get(day)
        ratio = closing_limit_ratio(security, facts.security.name, facts.ordinary_a_share, day)
        if (
            idx is None
            or idx < 5
            or facts.listing_date is None
            or facts.listing_date > sessions[idx - 5]
            or ratio is None
        ):
            outcomes[day] = ClosingLimitOutcome(day)
            continue
        prev_day = sessions[idx - 1]
        before = daily_bars.get(prev_day)
        current = daily_bars.get(day)
        if (
            before is None
            or current is None
            or not _valid_daily_bar(before, tick=tick)
            or not _valid_daily_bar(current, tick=tick)
        ):
            outcomes[day] = ClosingLimitOutcome(day)
            continue
        daily_actions = _price_effect_actions(capital_changes.actions, day)
        reference = _reference_price(before.close, daily_actions, tick=tick)
        upper, lower = _derived_limits(reference, ratio, tick=tick)
        if reference is None or upper is None or lower is None or current.high > upper or current.low < lower:
            outcomes[day] = ClosingLimitOutcome(day)
            continue
        status: Literal["sealed", "unsealed"] = "sealed" if current.close == upper else "unsealed"
        event = LimitEvent(observed, day, status)
        basis = LimitBasis(
            observed,
            day,
            prev_day,
            reference,
            Decimal(ratio) / Decimal(100),
            upper,
            current.close,
            bool(daily_actions),
        )
        outcomes[day] = ClosingLimitOutcome(day, event=event, basis=basis)
    return outcomes
