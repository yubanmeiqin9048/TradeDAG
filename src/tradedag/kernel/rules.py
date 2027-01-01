from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, Protocol

from tradedag_sdk.data import SecurityFacts

from .types import (
    BEIJING,
    Problem,
    Rejected,
    SecurityIdentity,
    Side,
    is_etf_security,
    is_ordinary_stock,
)

ZERO = Decimal(0)
CENT = Decimal("0.01")
AUCTION_COLLECT_DELAY = timedelta(seconds=15)

type AuctionSession = Literal["open", "close"]
type ShortagePolicy = Literal["best_effort", "skip"]
type PricingOffsetMode = Literal["none", "amount", "ratio"]


class FeeRuleLike(Protocol):
    """
    A 股普通股票与场内 ETF 累计交易费用计算所需的只读费率协议。
    """

    @property
    def commission_rate(self) -> Decimal: ...

    @property
    def minimum_commission(self) -> Decimal: ...

    @property
    def transfer_fee_rate(self) -> Decimal: ...

    @property
    def stamp_tax_rate(self) -> Decimal: ...

    @property
    def etf_commission_rate(self) -> Decimal: ...

    @property
    def etf_minimum_commission(self) -> Decimal: ...


def continuous_session_start(now: datetime) -> datetime | None:
    """
    返回当前北京时间连续竞价时段起点，午休及其他非连续竞价时段返回空值。
    """
    local = now.astimezone(BEIJING)
    for start, end in ((time(9, 30), time(11, 30)), (time(13), time(14, 57))):
        if start <= local.time() < end:
            return datetime.combine(local.date(), start, local.tzinfo)
    return None


def auction_at(day: date, session: AuctionSession) -> datetime:
    """
    返回指定场次的北京时间撮合截止点，用于逐笔委托资格与来源时刻核对。
    """
    return datetime.combine(day, time(9, 25) if session == "open" else time(15), BEIJING)


def auction_collect_at(day: date, session: AuctionSession) -> datetime:
    """
    返回指定场次开始采集最终竞价结果的北京时间时点，延后 15 秒等待行情落盘。
    """
    return auction_at(day, session) + AUCTION_COLLECT_DELAY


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


def quantity_rule(security: SecurityIdentity) -> tuple[int, int, int]:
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


def buy_quantity(budget: Decimal, price: Decimal, security: SecurityIdentity, fee: Callable[[Decimal], Decimal]) -> int:
    """
    二分求含费预算内最大整步数量；若超过单笔上限返回零，不截断拆单。
    """
    minimum, step, maximum = quantity_rule(security)
    low, high = 0, int(max(ZERO, budget) // (price * step))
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
    budget: Decimal, price: Decimal, security: SecurityIdentity, fee: Callable[[Decimal], Decimal]
) -> int:
    """
    在单笔申报上限内求含费可用资金可买入的最大整步数量，供资源上限校验（不因账户余额大于单笔上限而归零）。
    """
    minimum, step, maximum = quantity_rule(security)
    low = 0
    high = min(maximum // step, int(max(ZERO, budget) // (price * step)))
    while low < high:
        mid = (low + high + 1) // 2
        amount = mid * step * price
        if amount + fee(amount) <= budget:
            low = mid
        else:
            high = mid - 1
    n = low * step
    return n if minimum <= n <= maximum else 0


def sell_quantity(shares: int, account_balance: int, security: SecurityIdentity) -> bool:
    """
    全部可卖份额须合法，仅清空账户全部零股时可例外最低量和步长。
    """
    minimum, step, maximum = quantity_rule(security)
    return 0 < shares <= maximum and (shares >= minimum and shares % step == 0 or shares == account_balance)


def legal_buy_shares(desired: int, security: SecurityIdentity) -> int:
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
    security: SecurityIdentity,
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
    security: SecurityIdentity,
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


def is_valid_price(value: Decimal | None, tick: Decimal) -> bool:
    """
    判断价格是否为有限正数且精确落在最小报价步长上。
    """
    return value is not None and value.is_finite() and value > 0 and value % tick == 0


def apply_price_offset(
    base: Decimal | None,
    offset_mode: PricingOffsetMode,
    offset_value: Decimal,
    *,
    tick: Decimal,
    require_exact_tick: bool = False,
) -> Decimal | None:
    """
    对基准价施加绝对或比例偏移并按证券最小报价步长修约；无效输入返回空值。
    """
    if base is None or not base.is_finite() or base <= 0 or not offset_value.is_finite():
        return None
    if offset_mode == "none":
        if offset_value != 0:
            return None
        if is_valid_price(base, tick):
            return base
        return None if require_exact_tick else base.quantize(tick, ROUND_HALF_UP)
    if offset_mode == "amount":
        return (base + offset_value).quantize(tick, ROUND_HALF_UP)
    if offset_value <= Decimal(-1):
        return None
    return (base * (Decimal(1) + offset_value)).quantize(tick, ROUND_HALF_UP)


def check_limit_bounds(
    price: Decimal | None,
    lower_limit: Decimal | None,
    upper_limit: Decimal | None,
    *,
    tick: Decimal,
    message: str,
    clamp: bool = False,
) -> Decimal:
    """
    核验价格与当日完整涨跌停边界；允许钳制时将价格约束在涨跌停区间内，否则越界即拒绝。
    """
    if (
        price is None
        or not price.is_finite()
        or price % tick != 0
        or lower_limit is None
        or upper_limit is None
        or not is_valid_price(lower_limit, tick)
        or not is_valid_price(upper_limit, tick)
        or lower_limit > upper_limit
    ):
        raise Rejected(Problem("invalid", message))
    if clamp:
        return min(upper_limit, max(lower_limit, price))
    if not is_valid_price(price, tick) or not lower_limit <= price <= upper_limit:
        raise Rejected(Problem("invalid", message))
    return price


def clamp_known_limits(
    price: Decimal | None,
    lower_limit: Decimal | None,
    upper_limit: Decimal | None,
    *,
    tick: Decimal,
    message: str,
) -> Decimal:
    """
    仅在已知的涨跌停边界内钳制价格；允许单侧或双侧边界未知。
    """
    if price is None or not price.is_finite() or price % tick != 0:
        raise Rejected(Problem("invalid", message))
    if lower_limit is not None and not is_valid_price(lower_limit, tick):
        raise Rejected(Problem("invalid", message))
    if upper_limit is not None and not is_valid_price(upper_limit, tick):
        raise Rejected(Problem("invalid", message))
    if lower_limit is not None and upper_limit is not None and lower_limit > upper_limit:
        raise Rejected(Problem("invalid", message))
    clamped = price
    if lower_limit is not None:
        clamped = max(lower_limit, clamped)
    if upper_limit is not None:
        clamped = min(upper_limit, clamped)
    if not is_valid_price(clamped, tick):
        raise Rejected(Problem("invalid", message))
    return clamped


def fill_amount_in_yuan(price: Decimal, shares: int) -> Decimal:
    """
    单笔成交按价格乘以成交数量后四舍五入至分。
    """
    return (price * shares).quantize(CENT, ROUND_HALF_UP)


def cumulative_fee(rule: FeeRuleLike, side: Side, amount: Decimal, security: SecurityIdentity) -> Decimal:
    """
    返回单张原单按累计成交金额计算的费用合计。
    """
    return sum(fee_components(rule, side, amount, security), ZERO)


def fee_components(
    rule: FeeRuleLike, side: Side, amount: Decimal, security: SecurityIdentity
) -> tuple[Decimal, Decimal, Decimal]:
    """
    依次返回佣金、过户费和印花税。零成交不收费；按原单累计成交金额计算，佣金取最低值，各费用项分别四舍五入到分。
    场内 ETF 固定免征印花税与过户费并采用独立 ETF 佣金费率与最低佣金；普通股票维持四项计费。
    """
    if not amount:
        return ZERO, ZERO, ZERO
    if is_etf_security(security):
        commission = max(rule.etf_minimum_commission, amount * rule.etf_commission_rate)
        return commission.quantize(CENT, rounding=ROUND_HALF_UP), ZERO, ZERO
    commission = max(rule.minimum_commission, amount * rule.commission_rate)
    transfer_fee = amount * rule.transfer_fee_rate
    stamp_tax = amount * rule.stamp_tax_rate if side == "sell" else ZERO
    return (
        commission.quantize(CENT, rounding=ROUND_HALF_UP),
        transfer_fee.quantize(CENT, rounding=ROUND_HALF_UP),
        stamp_tax.quantize(CENT, rounding=ROUND_HALF_UP),
    )


def proportional_lot_cost(total: Decimal, take: int, shares: int, remaining: int) -> Decimal:
    """
    按卖出占比分摊批次剩余成本或费用并四舍五入到分；整批清零时直接取全部剩余金额避免尾差残留。
    """
    if remaining == 0:
        return total
    return (total * take / shares).quantize(CENT, rounding=ROUND_HALF_UP)


def lot_is_sellable(security: SecurityIdentity, bought: date, as_of: date, same_day_sellable: bool) -> bool:
    """
    判断批次在目标交易日是否可卖：早于判定日的历史批次可卖，买入当日仅限确认支持 T+0 回转的场内 ETF。
    """
    return bought < as_of or (bought == as_of and same_day_sellable and is_etf_security(security))


def allows_same_day_sale(security: SecurityIdentity, facts: SecurityFacts) -> bool:
    """
    场内 ETF 仅在行情明确确认支持当日回转时允许当日卖出。
    """
    return is_etf_security(security) and facts.t_plus_zero is True


__all__ = [
    "AUCTION_COLLECT_DELAY",
    "CENT",
    "ZERO",
    "AuctionSession",
    "FeeRuleLike",
    "PricingOffsetMode",
    "ShortagePolicy",
    "allows_same_day_sale",
    "apply_price_offset",
    "auction_at",
    "auction_collect_at",
    "buy_quantity",
    "cancel_rejection_reason",
    "cancellable",
    "check_limit_bounds",
    "clamp_known_limits",
    "continuous_session_start",
    "cumulative_fee",
    "fee_components",
    "fill_amount_in_yuan",
    "initial_waiting_reason",
    "is_continuous_trading",
    "is_valid_price",
    "legal_buy_shares",
    "lot_is_sellable",
    "max_affordable_buy_shares",
    "proportional_lot_cost",
    "quantity_rule",
    "resolve_buy_shares",
    "resolve_sell_shares",
    "sell_quantity",
    "tracks_stable_orders",
]
