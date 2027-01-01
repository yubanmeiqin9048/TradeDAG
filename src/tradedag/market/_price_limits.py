from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from tradedag_sdk.data import CorporateAction, HistoricalPriceLimits
from tradedag_sdk.types import Problem, Rejected, Security, is_etf_security, is_ordinary_stock, price_tick

_CHINEXT_LIMIT_REFORM_DATE = date(2020, 8, 24)
_MAIN_BOARD_IPO_REFORM_DATE = date(2023, 4, 10)
_RISK_WARNING_LIMIT_REFORM_DATE = date(2026, 7, 6)


@dataclass(frozen=True)
class GroupedAction:
    ex_date: date
    cash_per_10: Decimal
    bonus_per_10: Decimal
    rights_per_10: Decimal
    rights_cost_per_10: Decimal

    @property
    def has_price_effect(self) -> bool:
        return self.cash_per_10 != 0 or self.bonus_per_10 != 0 or self.rights_per_10 != 0


def group_corporate_actions(actions: tuple[CorporateAction, ...], *, through: date) -> tuple[GroupedAction, ...]:
    grouped: dict[date, GroupedAction] = {}
    for action in sorted(actions, key=lambda item: item.ex_date):
        if action.ex_date > through:
            break
        terms = (
            action.cash_dividend_per_10,
            action.bonus_shares_per_10,
            action.rights_shares_per_10,
            action.rights_price,
        )
        if any(not value.is_finite() or value < 0 for value in terms):
            raise Rejected(Problem("missing_input", "除权除息参数无效", field="previous_close"))
        existing = grouped.get(action.ex_date)
        rights_cost = action.rights_price * action.rights_shares_per_10
        if existing is None:
            grouped[action.ex_date] = GroupedAction(
                ex_date=action.ex_date,
                cash_per_10=action.cash_dividend_per_10,
                bonus_per_10=action.bonus_shares_per_10,
                rights_per_10=action.rights_shares_per_10,
                rights_cost_per_10=rights_cost,
            )
        else:
            grouped[action.ex_date] = GroupedAction(
                ex_date=action.ex_date,
                cash_per_10=existing.cash_per_10 + action.cash_dividend_per_10,
                bonus_per_10=existing.bonus_per_10 + action.bonus_shares_per_10,
                rights_per_10=existing.rights_per_10 + action.rights_shares_per_10,
                rights_cost_per_10=existing.rights_cost_per_10 + rights_cost,
            )
    return tuple(item for item in grouped.values() if item.has_price_effect)


def apply_ex_reference(previous_close: Decimal, action: GroupedAction, tick: Decimal) -> Decimal:
    denominator = Decimal(10) + action.bonus_per_10 + action.rights_per_10
    raw = (previous_close * Decimal(10) - action.cash_per_10 + action.rights_cost_per_10) / denominator
    reference = raw.quantize(tick, rounding=ROUND_HALF_UP)
    if reference <= 0:
        raise Rejected(Problem("missing_input", "除权除息后的参考价无效", field="previous_close"))
    return reference


@dataclass(frozen=True)
class PriceBand:
    ratio: Decimal
    upper: Decimal
    lower: Decimal


@dataclass(frozen=True)
class DailyPriceLimits:
    status: Literal["limited", "unrestricted", "unknown"]
    upper: Decimal | None = None
    lower: Decimal | None = None
    ratio: Decimal | None = None
    method: Literal["historical", "rule", "static", "unrestricted"] = "rule"
    reason: str = ""
    candidates: tuple[PriceBand, ...] = ()


def _boundaries(reference: Decimal, ratio: Decimal, tick: Decimal) -> PriceBand:
    upper = (reference * (1 + ratio)).quantize(tick, rounding=ROUND_HALF_UP)
    lower = (reference * (1 - ratio)).quantize(tick, rounding=ROUND_HALF_UP)
    return PriceBand(ratio, max(reference + tick, upper), max(tick, min(reference - tick, lower)))


def resolve_price_limits(
    security: Security,
    day: date,
    reference: Decimal | None,
    *,
    historical: HistoricalPriceLimits | Problem | None,
    listing_date: date | None,
    held_days: Callable[[date, date], int],
    static_st: bool | None = None,
    etf_ratio: Decimal | None = None,
) -> DailyPriceLimits:
    if isinstance(historical, Problem):
        return DailyPriceLimits("unknown", reason=historical.message)
    if historical is not None:
        if historical.unrestricted:
            return DailyPriceLimits("unrestricted", method="historical")
        if historical.upper_limit is not None or historical.lower_limit is not None:
            return DailyPriceLimits("limited", historical.upper_limit, historical.lower_limit, method="historical")
    tick = price_tick(security)
    method: Literal["rule", "static"] = "rule"
    if is_ordinary_stock(security):
        star = security.code.startswith("688")
        growth = security.code.startswith(("300", "301"))
        if listing_date is None:
            return DailyPriceLimits("unknown", reason="缺少有效上市日期")
        if day < listing_date:
            return DailyPriceLimits("unknown", reason="早于证券上市日期")
        reform = _CHINEXT_LIMIT_REFORM_DATE if growth else _MAIN_BOARD_IPO_REFORM_DATE
        if star or listing_date >= reform:
            try:
                if held_days(listing_date, day) < 5:
                    return DailyPriceLimits("unrestricted", method="unrestricted")
            except Rejected:
                return DailyPriceLimits("unknown", reason="交易日历无法核实上市交易日数")
        elif day == listing_date:
            return DailyPriceLimits("unknown", reason="缺少上市首日特殊价格限制")
        if star or (growth and day >= _CHINEXT_LIMIT_REFORM_DATE):
            ratio = Decimal("0.20")
        elif growth or day >= _RISK_WARNING_LIMIT_REFORM_DATE:
            ratio = Decimal("0.10")
        elif historical is not None and historical.st is not None:
            ratio = Decimal("0.05") if historical.st else Decimal("0.10")
        else:
            if reference is None or not reference.is_finite() or reference <= 0:
                return DailyPriceLimits("unknown", reason="缺少有效昨收参考价")
            warning = _boundaries(reference, Decimal("0.05"), tick)
            regular = _boundaries(reference, Decimal("0.10"), tick)
            candidates = (warning, regular)
            if static_st is None:
                return DailyPriceLimits(
                    "unknown", reason="缺少当日风险警示状态，无法确定涨停比例", candidates=candidates
                )
            band = warning if static_st else regular
            return DailyPriceLimits("limited", band.upper, band.lower, band.ratio, "static", candidates=candidates)
    elif is_etf_security(security) and etf_ratio is not None:
        ratio = etf_ratio
        method = "static"
    else:
        return DailyPriceLimits("unknown", reason="缺少当日适用价格限制")
    if reference is None or not reference.is_finite() or reference <= 0:
        return DailyPriceLimits("unknown", reason="缺少有效昨收参考价")
    band = _boundaries(reference, ratio, tick)
    return DailyPriceLimits("limited", band.upper, band.lower, ratio, method)
