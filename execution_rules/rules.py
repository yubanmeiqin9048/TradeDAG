"""
沪深普通股票与场内 ETF 限价单的适用阶段、限价和单笔数量。缺证据不估价，不拆单。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from decimal import ROUND_HALF_UP, Decimal

from contracts.common import (
    BEIJING,
    Problem,
    Rejected,
    Security,
    Side,
    is_etf_security,
    is_ordinary_stock,
    price_tick,
)
from contracts.data import Quote, SecurityFacts, Stamp, continuous_session_start
from contracts.execution import Plan
from contracts.workflows import BOOK_PRICING_MODES, PricingOffsetMode, PricingSourceKind, ShortagePolicy, TradeRule

CENT = Decimal("0.01")


@dataclass(frozen=True)
class PriceResolution:
    """
    委托限价解析结果；携带最终限价、输入依据身份、实时或固定口径及实时采集时点。
    """

    price: Decimal
    input_ids: tuple[str, ...]
    source_kind: PricingSourceKind
    observed_at: datetime | None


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


def cancellable(now: datetime) -> bool:
    """
    只在当前允许撤单的交易时段执行，收盘、午休和竞价禁撤段不延后排队。
    """
    t = now.astimezone(BEIJING).time()
    return time(9, 15) <= t < time(9, 20) or time(9, 30) <= t < time(11, 30) or time(13) <= t < time(14, 57)


def tracks_stable_orders(now: datetime) -> bool:
    """
    返回市场是否处于可报单阶段，包含竞价及预提交，不含午休与收盘边界。
    """
    t = now.astimezone(BEIJING).time()
    return time(9, 15) <= t < time(11, 30) or time(13) <= t < time(15)


def is_continuous_trading(now: datetime) -> bool:
    """
    返回北京时间是否处于连续竞价撮合时段（09:30–11:30 或 13:00–14:57，左闭右开）。
    """
    return continuous_session_start(now) is not None


def initial_waiting_reason(now: datetime) -> str:
    """
    按模拟委托提交生效时的北京时间交易时段返回面向用户的初始等待说明。
    """
    t = now.astimezone(BEIJING).time()
    if t < time(9, 25):
        return "等待 09:25 开盘集合竞价最终结果"
    if t < time(9, 30):
        return "预提交已生效，等待 09:30 开市后的新有效行情"
    if time(14, 57) <= t < time(15):
        return "等待 15:00 收盘集合竞价最终结果"
    return "等待生效后的新有效行情"


def cancel_rejection_reason(now: datetime) -> str:
    """
    返回当前不可撤单北京时间时段的明确拒绝说明，用于立即拒绝且不排队。
    """
    t = now.astimezone(BEIJING).time()
    if time(9, 20) <= t < time(9, 25):
        return "09:20–09:25 为开盘集合竞价不可撤单时段，拒绝撤单且不排队"
    if time(9, 25) <= t < time(9, 30):
        return "09:25–09:30 为开市前等待时段，不支持撤单且不排队"
    if time(11, 30) <= t < time(13):
        return "11:30–13:00 为午间休市时段，不支持撤单且不排队"
    if time(14, 57) <= t < time(15):
        return "14:57–15:00 为收盘集合竞价不可撤单时段，拒绝撤单且不排队"
    return "当前非可撤单交易时段，拒绝撤单且不排队"


def quantity_rule(security: Security) -> tuple[int, int, int]:
    """
    返回标的范围证券限价单的最低申报数量、递增步长及含端点单笔上限。
    全部场内 ETF（含 588/589 科创板 ETF）统一执行 100 份起、100 份步长、单笔上限 1,000,000 份。
    """
    if is_etf_security(security):
        return 100, 100, 1_000_000
    if is_ordinary_stock(security):
        code = security.code
        if code.startswith("688"):
            return 200, 1, 100_000
        if code.startswith(("300", "301")):
            return 100, 100, 300_000
        return 100, 100, 1_000_000
    raise Rejected(Problem("unsupported", "证券不属于支持的沪深普通股票或场内 ETF"))


def buy_quantity(budget: Decimal, price: Decimal, security: Security, fee: Callable[[Decimal], Decimal]) -> int:
    """
    二分求含费预算内最大整步数量；若超过单笔上限返回零，不截断拆单。
    """
    minimum, step, maximum = quantity_rule(security)
    low, high = 0, int(max(Decimal(0), budget) // (price * step))
    while low < high:
        mid = (low + high + 1) // 2
        amount = mid * step * price
        if amount + fee(amount) <= budget:
            low = mid
        else:
            high = mid - 1
    n = low * step
    return n if minimum <= n <= maximum else 0


def max_affordable_buy_shares(
    budget: Decimal, price: Decimal, security: Security, fee: Callable[[Decimal], Decimal]
) -> int:
    """
    在单笔申报上限内求含费可用资金可买入的最大整步数量，供资源上限校验（不因账户余额大于单笔上限而归零）。
    """
    minimum, step, maximum = quantity_rule(security)
    low = 0
    high = min(maximum // step, int(max(Decimal(0), budget) // (price * step)))
    while low < high:
        mid = (low + high + 1) // 2
        amount = mid * step * price
        if amount + fee(amount) <= budget:
            low = mid
        else:
            high = mid - 1
    n = low * step
    return n if minimum <= n <= maximum else 0


def sell_quantity(shares: int, account_balance: int, security: Security) -> bool:
    """
    全部可卖份额须合法，仅清空账户全部零股时可例外最低量和步长。
    """
    minimum, step, maximum = quantity_rule(security)
    return 0 < shares <= maximum and (shares >= minimum and shares % step == 0 or shares == account_balance)


def legal_buy_shares(desired: int, security: Security) -> int:
    """
    将期望买入股数按证券申报起点与步长向下取整；超过单笔上限或低于起点返回零（不拆单）。
    """
    minimum, step, maximum = quantity_rule(security)
    if desired < minimum or desired > maximum:
        return 0
    floored = (desired // step) * step
    return floored if floored >= minimum else 0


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
    minimum, _step, maximum = quantity_rule(security)
    if desired > maximum:
        return 0, "超过单笔申报上限，不拆单", None
    target = legal_buy_shares(desired, security)
    if target == 0:
        return 0, "无合法可申报数量", None
    notes: list[str] = []
    if max_additional is not None:
        capped_add = legal_buy_shares(min(max_additional, maximum), security) if max_additional >= minimum else 0
        if capped_add < target:
            if shortage_policy == "skip":
                return 0, "超过单元单股最大仓位上限，按策略跳过", None
            target = capped_add
            if target == 0:
                return 0, "已达或超过单元单股最大仓位上限", None
            notes.append(f"受单元单股最大仓位上限约束缩减至 {target} 股")
    if affordable < target:
        if shortage_policy == "skip":
            return 0, "可用资金不足，按策略跳过", None
        target = min(target, affordable)
        if target == 0:
            return 0, "可用资金不足以买入最低申报数量", None
        notes.append(f"可用资金不足，已尽量缩减至 {target} 股")
    return target, None, "；".join(notes) if notes else None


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
    minimum, step, maximum = quantity_rule(security)
    if sellable <= 0:
        return 0, "当前无可卖股数（受 T+1 或在途冻结约束）", None
    if desired > maximum:
        return 0, "超过单笔申报上限，不拆单", None
    desired_legal = (
        desired
        if desired == scope_balance and sell_quantity(desired, scope_balance, security)
        else (desired // step) * step
    )
    if desired_legal <= 0 and not (desired == scope_balance and sell_quantity(desired, scope_balance, security)):
        return 0, "无合法可申报数量", None
    if shortage_policy == "skip" and sellable < desired_legal:
        return 0, "可卖数量不足，按策略跳过", None
    cap = min(desired, sellable, maximum)
    shortage_note: str | None = None
    if cap == scope_balance and sell_quantity(cap, scope_balance, security):
        if cap < desired_legal:
            shortage_note = f"可卖数量不足，已尽量缩减至 {cap} 股"
        return cap, None, shortage_note
    floored = (cap // step) * step
    if floored >= minimum and sell_quantity(floored, scope_balance, security):
        if floored < desired_legal:
            shortage_note = f"可卖数量不足，已尽量缩减至 {floored} 股"
        return floored, None, shortage_note
    return 0, "无合法可申报数量", None


def allows_same_day_sale(security: Security, facts: SecurityFacts) -> bool:
    """
    场内 ETF 仅在行情明确确认支持当日回转时允许当日卖出。
    """
    return is_etf_security(security) and facts.t_plus_zero is True


def fill_amount_in_yuan(price: Decimal, shares: int) -> Decimal:
    """
    单笔成交按价格乘以成交数量后四舍五入至分。
    """
    return (price * shares).quantize(CENT, ROUND_HALF_UP)


def _valid(value: Decimal | None, tick: Decimal) -> bool:
    return value is not None and value.is_finite() and value > 0 and value % tick == 0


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


def _apply_offset(
    base: Decimal | None,
    offset_mode: PricingOffsetMode,
    offset_value: Decimal,
    *,
    tick: Decimal,
    require_exact_tick: bool,
) -> Decimal | None:
    if base is None or not base.is_finite() or base <= 0 or not offset_value.is_finite():
        return None
    if offset_mode == "none":
        if offset_value != 0:
            return None
        if _valid(base, tick):
            return base
        return None if require_exact_tick else base.quantize(tick, ROUND_HALF_UP)
    if offset_mode == "amount":
        return (base + offset_value).quantize(tick, ROUND_HALF_UP)
    if offset_value <= Decimal(-1):
        return None
    return (base * (Decimal(1) + offset_value)).quantize(tick, ROUND_HALF_UP)


def _check_limit_bounds(
    price: Decimal | None,
    quote: Quote,
    *,
    tick: Decimal,
    message: str,
    clamp: bool = False,
) -> Decimal:
    lo, hi = quote.lower_limit, quote.upper_limit
    if (
        price is None
        or not price.is_finite()
        or price % tick != 0
        or lo is None
        or hi is None
        or not _valid(lo, tick)
        or not _valid(hi, tick)
        or lo > hi
    ):
        raise Rejected(Problem("invalid", message))
    if clamp:
        return min(hi, max(lo, price))
    if not _valid(price, tick) or not lo <= price <= hi:
        raise Rejected(Problem("invalid", message))
    return price


def _clamp_known_limits(price: Decimal | None, quote: Quote, *, tick: Decimal, message: str) -> Decimal:
    if price is None or not price.is_finite() or price % tick != 0:
        raise Rejected(Problem("invalid", message))
    lo, hi = quote.lower_limit, quote.upper_limit
    if lo is not None and not _valid(lo, tick):
        raise Rejected(Problem("invalid", message))
    if hi is not None and not _valid(hi, tick):
        raise Rejected(Problem("invalid", message))
    if lo is not None and hi is not None and lo > hi:
        raise Rejected(Problem("invalid", message))
    clamped = price
    if lo is not None:
        clamped = max(lo, clamped)
    if hi is not None:
        clamped = min(hi, clamped)
    if not _valid(clamped, tick):
        raise Rejected(Problem("invalid", message))
    return clamped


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
        historical_limits=allow_optional_limits and quote.upper_limit is not None and quote.lower_limit is not None,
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
                or not _valid(quote.last, tick)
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
    else:
        base = getattr(quote, pricing.mode)

    price = _apply_offset(
        base,
        pricing.offset_mode,
        pricing.offset_value,
        tick=tick,
        require_exact_tick=require_exact_tick,
    )
    msg = "无有效的当日价格依据、价格步长或涨跌停边界"
    if used_book_approximation:
        checked = _clamp_known_limits(price, quote, tick=tick, message=msg)
        if on_book_approximation is not None:
            on_book_approximation()
    elif allow_optional_limits and quote.lower_limit is None and quote.upper_limit is None:
        if price is None or not _valid(price, tick):
            raise Rejected(Problem("invalid", msg))
        checked = price
    else:
        checked = _check_limit_bounds(
            price,
            quote,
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
    _check_limit_bounds(
        plan.limit_price, quote, tick=price_tick(security), message="原计划限价超出当日涨跌停或价格单位无效"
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
