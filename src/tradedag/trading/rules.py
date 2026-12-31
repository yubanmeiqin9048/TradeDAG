"""
交易时段、限价解析、提交前价格复核与数量策略适配；底层纯规则委托至 `tradedag.kernel.rules`。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from typing import Literal

from tradedag_sdk import (
    BEIJING,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
    is_etf_security,
    is_ordinary_stock,
    price_tick,
)
from tradedag_sdk.types import Side

from tradedag.kernel.rules import (
    CENT,
    ZERO,
    allows_same_day_sale,
    apply_price_offset,
    buy_quantity,
    cancel_rejection_reason,
    cancellable,
    check_limit_bounds,
    clamp_known_limits,
    cumulative_fee,
    fill_amount_in_yuan,
    initial_waiting_reason,
    is_continuous_trading,
    is_valid_price,
    legal_buy_shares,
    lot_is_sellable,
    max_affordable_buy_shares,
    proportional_lot_cost,
    quantity_rule,
    sell_quantity,
    tracks_stable_orders,
)
from tradedag.kernel.rules import (
    resolve_buy_shares as _kernel_resolve_buy_shares,
)
from tradedag.kernel.rules import (
    resolve_sell_shares as _kernel_resolve_sell_shares,
)
from tradedag.trading.models import (
    BOOK_PRICING_MODES,
    Plan,
    PricingOffsetMode,
    PricingSourceKind,
    ShortagePolicy,
    TradeRule,
)


@dataclass(frozen=True)
class PriceResolution:
    """
    委托限价解析结果；携带最终限价、输入依据身份、实时或固定口径及实时采集时点。
    """

    price: Decimal
    input_ids: tuple[str, ...]
    source_kind: PricingSourceKind
    observed_at: datetime | None


def _kernel_shortage(policy: ShortagePolicy) -> Literal["shrink", "skip"]:
    return "skip" if policy == "skip" else "shrink"


def _kernel_offset(mode: PricingOffsetMode) -> Literal["none", "amount", "ratio"]:
    if mode == "pct":
        return "ratio"
    return mode


def resolve_buy_shares(
    desired: int,
    affordable: int,
    max_additional: int | None,
    security: Security,
    shortage_policy: ShortagePolicy,
) -> tuple[int, str | None, str | None]:
    """
    结合合法步长、含费可买股数、单股仓位上限与不足处理策略计算最终买入股数，并返回跳过原因或缩量说明。
    """
    return _kernel_resolve_buy_shares(desired, affordable, max_additional, security, _kernel_shortage(shortage_policy))


def resolve_sell_shares(
    desired: int,
    sellable: int,
    scope_balance: int,
    security: Security,
    shortage_policy: ShortagePolicy,
) -> tuple[int, str | None, str | None]:
    """
    结合 T+1 可卖股数、申报步长、清仓零股例外与不足处理策略计算最终卖出股数，并返回跳过原因或缩量说明。
    """
    return _kernel_resolve_sell_shares(desired, sellable, scope_balance, security, _kernel_shortage(shortage_policy))


def phase_end(now: datetime, rule: TradeRule, *, discrete_backtest: bool = False) -> datetime:
    """
    返回本次允许提交的北京时间阶段结束时点（不含）；竞价与预提交仅限非盘口价。
    `discrete_backtest=True` 仅在 1 分钟离散回测沙箱中将 `11:30:00` 与 `14:57:00` 连续竞价整分钟完成检查点视为连续竞价可提单时点。
    """
    local = now.astimezone(BEIJING)
    t = local.time()
    fixed = rule.pricing.mode not in BOOK_PRICING_MODES
    for start, end, allowed in (
        (time(9, 15), time(9, 25), fixed and rule.opening_auction),
        (time(9, 25), time(9, 30), fixed and rule.pre_submit),
        (time(9, 30), time(11, 30), True),
        (time(13), time(14, 57), True),
        (time(14, 57), time(15), fixed and rule.closing_auction),
    ):
        if allowed and start <= t < end:
            return datetime.combine(local.date(), end, BEIJING)
    if discrete_backtest:
        if t == time(11, 30):
            return datetime.combine(local.date(), time(14, 57), BEIJING)
        if t == time(14, 57):
            return datetime.combine(local.date(), time(15), BEIJING)
    raise Rejected(Problem("blocked", "不在本节点允许的新单提交时段"))


def _stamp_current(stamp: Stamp, now: datetime, *, realtime: bool) -> bool:
    age = (now - stamp.received_at).total_seconds()
    return stamp.trading_date == now.astimezone(BEIJING).date() and age >= 0 and (not realtime or age <= 5)


def _time_fresh(observed_at: datetime, now: datetime) -> bool:
    age = (now - observed_at).total_seconds()
    return observed_at.astimezone(BEIJING).date() == now.astimezone(BEIJING).date() and 0 <= age <= 5


def _require_market_status(
    security: Security, quote: Quote, facts: SecurityFacts, now: datetime, *, historical_limits: bool = False
) -> None:
    if quote.security != security or facts.security != security:
        raise Rejected(Problem("missing_input", "行情或证券状态与目标证券不一致"))
    if not _stamp_current(facts.stamp, now, realtime=True):
        raise Rejected(Problem("expired", "证券状态依据已过期或非当日数据"))
    if not _stamp_current(quote.stamp, now, realtime=False):
        raise Rejected(Problem("expired", "当日行情依据非当日数据或时点无效"))
    if is_etf_security(security):
        if facts.exchange_traded_etf is False or facts.ordinary_a_share is True:
            raise Rejected(Problem("unsupported", "证券不属于支持的沪深场内 ETF"))
        if facts.exchange_traded_etf is None:
            raise Rejected(Problem("missing_input", "缺少证券分类依据，无法确认场内 ETF 身份"))
    elif is_ordinary_stock(security):
        if facts.ordinary_a_share is False or facts.exchange_traded_etf is True:
            raise Rejected(Problem("unsupported", "证券不属于支持的沪深普通股票"))
        if facts.ordinary_a_share is None:
            raise Rejected(Problem("missing_input", "缺少证券分类依据，无法确认普通 A 股身份"))
    else:
        raise Rejected(Problem("unsupported", "证券不属于支持的沪深普通股票或场内 ETF"))
    if facts.suspended is True:
        raise Rejected(Problem("blocked", "证券处于停牌状态"))
    if facts.suspended is None:
        raise Rejected(Problem("missing_input", "缺少证券停牌状态依据"))
    if is_ordinary_stock(security) and facts.st is None and not historical_limits:
        raise Rejected(Problem("missing_input", "缺少证券风险警示（ST）状态依据"))


def price_at(
    security: Security,
    rule: TradeRule,
    quote: Quote,
    facts: SecurityFacts,
    now: datetime,
    *,
    side: Side = "buy",
    resolved_base_price: Decimal | None = None,
    resolved_input_ids: tuple[str, ...] = (),
    resolved_realtime: bool | None = None,
    resolved_observed_at: datetime | None = None,
    allow_book_approximation: bool = False,
    on_book_approximation: Callable[[], None] | None = None,
    allow_optional_limits: bool = False,
) -> PriceResolution:
    """
    定价前核验身份、时效、状态和当日适用边界；不以昨收冒充实际开盘；涨跌停边界只用行情层给出的值，本层不另行推算。
    支持对手方、同侧、买卖一至五档、最新价、固定价、有效昨收、开盘价、涨跌停价、字段及公式，并统一处理偏移与价格单位。
    当 `allow_book_approximation` 为真且行情无五档盘口时，按触发时点有效最新价结合档位步长折算限价并钳制在已知涨跌停边界内。
    """
    _require_market_status(
        security,
        quote,
        facts,
        now,
        historical_limits=allow_optional_limits,
    )
    pricing = rule.pricing
    tick = price_tick(security)
    ids = [facts.stamp.input_id, quote.stamp.input_id]
    source_kind: PricingSourceKind = "frozen"
    observed_at: datetime | None = None
    require_exact_tick = False
    used_book_approximation = False

    if pricing.mode in BOOK_PRICING_MODES:
        is_ask = (
            pricing.mode == "ask"
            or (pricing.mode == "counterparty" and side == "buy")
            or (pricing.mode == "same_side" and side == "sell")
        )
        book = quote.asks if is_ask else quote.bids
        rank = pricing.rank if pricing.rank is not None else 1
        matches = [item for item in book if item.rank == rank and item.shares > 0]
        if (
            rank in range(1, 6)
            and len(matches) == 1
            and quote.book_stamp is not None
            and _stamp_current(quote.book_stamp, now, realtime=True)
        ):
            ids.append(quote.book_stamp.input_id)
            base = matches[0].price
            source_kind = "realtime"
            observed_at = quote.book_stamp.received_at
        elif allow_book_approximation and rank in range(1, 6) and not quote.bids and not quote.asks:
            if (
                now.astimezone(BEIJING).time() < time(9, 25)
                or not _stamp_current(quote.stamp, now, realtime=True)
                or not is_valid_price(quote.last, tick)
            ):
                raise Rejected(Problem("missing_input", "触发时点缺少有效最新价，无法执行盘口档位定价近似"))
            assert quote.last is not None
            delta = Decimal(rank - 1) * tick
            base = quote.last + delta if is_ask else max(tick, quote.last - delta)
            source_kind = "realtime"
            observed_at = quote.stamp.received_at
            used_book_approximation = True
        else:
            raise Rejected(Problem("missing_input", "指定盘口档位不存在或已过期"))
    elif pricing.mode == "last":
        if not _stamp_current(quote.stamp, now, realtime=True):
            raise Rejected(Problem("expired", "最新价实时行情依据已过期"))
        base = quote.last
        source_kind = "realtime"
        observed_at = quote.stamp.received_at
    elif pricing.mode == "fixed":
        base = pricing.price
        require_exact_tick = True
    elif pricing.mode in ("field", "formula"):
        if resolved_base_price is None:
            raise Rejected(Problem("missing_input", "缺少字段或公式定价结果"))
        for input_id in resolved_input_ids:
            if input_id not in ids:
                ids.append(input_id)
        if resolved_realtime:
            if resolved_observed_at is None or not _time_fresh(resolved_observed_at, now):
                raise Rejected(Problem("expired", "实时字段或公式定价依据已过期"))
            source_kind = "realtime"
            observed_at = resolved_observed_at
        else:
            source_kind = "frozen"
            observed_at = None
        base = resolved_base_price
    elif pricing.mode in ("upper_limit", "lower_limit"):
        limit_problem = next((p for p in facts.problems if p.field == pricing.mode), None)
        if limit_problem is not None:
            raise Rejected(limit_problem)
        base = getattr(facts, pricing.mode)
    else:
        base = getattr(quote, pricing.mode)

    price = apply_price_offset(
        base,
        _kernel_offset(pricing.offset_mode),
        pricing.offset_value,
        tick=tick,
        require_exact_tick=require_exact_tick,
    )
    msg = "无有效的当日价格依据、价格步长或涨跌停边界"
    limit_problem = next((p for p in facts.problems if p.field in ("upper_limit", "lower_limit")), None)
    if limit_problem is not None and not used_book_approximation:
        raise Rejected(limit_problem)
    if used_book_approximation:
        checked = clamp_known_limits(price, facts.lower_limit, facts.upper_limit, tick=tick, message=msg)
        if on_book_approximation is not None:
            on_book_approximation()
    elif allow_optional_limits and facts.lower_limit is None and facts.upper_limit is None:
        if price is None or not is_valid_price(price, tick):
            raise Rejected(Problem("invalid", msg))
        checked = price
    else:
        checked = check_limit_bounds(
            price,
            facts.lower_limit,
            facts.upper_limit,
            tick=tick,
            message=msg,
            clamp=pricing.clamp_to_limits,
        )
    return PriceResolution(checked, tuple(ids), source_kind, observed_at)


def verify_plan_submission_price(
    security: Security,
    plan: Plan,
    quote: Quote,
    facts: SecurityFacts,
    now: datetime,
) -> None:
    """
    提交前复核固定计划限价合法性；人工确认保留固定限价不因盘口波动失效，自动提交额外核验实时定价依据时效。
    """
    _require_market_status(security, quote, facts, now)
    limit_problem = next((p for p in facts.problems if p.field in ("upper_limit", "lower_limit")), None)
    if limit_problem is not None:
        raise Rejected(limit_problem)
    check_limit_bounds(
        plan.limit_price,
        facts.lower_limit,
        facts.upper_limit,
        tick=price_tick(security),
        message="原计划限价超出当日涨跌停或价格单位无效",
    )
    if plan.rule.confirmation != "auto" or plan.pricing_source_kind != "realtime":
        return
    basis_at = plan.pricing_observed_at or plan.generated_at
    if not _time_fresh(basis_at, now):
        raise Rejected(Problem("expired", "自动提交定价依据已过期，放弃本次计划"))
    if plan.rule.pricing.mode in BOOK_PRICING_MODES:
        if quote.book_stamp is None or not _stamp_current(quote.book_stamp, now, realtime=True):
            raise Rejected(Problem("expired", "自动提交实时盘口定价依据已过期，放弃本次计划"))
    elif not _stamp_current(quote.stamp, now, realtime=True):
        raise Rejected(Problem("expired", "自动提交实时行情定价依据已过期，放弃本次计划"))


__all__ = [
    "CENT",
    "ZERO",
    "PriceResolution",
    "allows_same_day_sale",
    "buy_quantity",
    "cancel_rejection_reason",
    "cancellable",
    "cumulative_fee",
    "fill_amount_in_yuan",
    "initial_waiting_reason",
    "is_continuous_trading",
    "legal_buy_shares",
    "lot_is_sellable",
    "max_affordable_buy_shares",
    "phase_end",
    "price_at",
    "proportional_lot_cost",
    "quantity_rule",
    "resolve_buy_shares",
    "resolve_sell_shares",
    "sell_quantity",
    "tracks_stable_orders",
    "verify_plan_submission_price",
]
