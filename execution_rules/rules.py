"""
沪深普通股票限价单的适用阶段、限价和单笔数量。缺证据不估价，不拆单。
"""

from collections.abc import Callable
from datetime import datetime, time
from decimal import ROUND_HALF_UP, Decimal

from contracts.common import BEIJING, Problem, Rejected, Security, market_for
from contracts.data import Quote, SecurityFacts, Stamp, continuous_session_start
from contracts.workflows import ShortagePolicy, TradeRule

CENT = Decimal("0.01")


def phase_end(now: datetime, rule: TradeRule) -> datetime:
    """
    返回本次允许提交的北京时间阶段结束时点（不含）；竞价与预提交仅限非盘口价。
    """
    local = now.astimezone(BEIJING)
    fixed = rule.pricing.mode not in ("bid", "ask")
    for start, end, allowed in (
        (time(9, 15), time(9, 25), fixed and rule.opening_auction),
        (time(9, 25), time(9, 30), fixed and rule.pre_submit),
        (time(9, 30), time(11, 30), True),
        (time(13), time(14, 57), True),
        (time(14, 57), time(15), fixed and rule.closing_auction),
    ):
        if allowed and start <= local.time() < end:
            return datetime.combine(local.date(), end, BEIJING)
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
    返回普通股限价单的最低股数、增量及含端点单笔上限。
    """
    code = security.code
    if market_for(code) == security.market:
        if code.startswith("688"):
            return 200, 1, 100_000
        if code.startswith(("300", "301")):
            return 100, 100, 300_000
        return 100, 100, 1_000_000
    raise Rejected(Problem("unsupported", "证券不属于支持的沪深普通股票"))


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


def _valid(value: Decimal | None) -> bool:
    return value is not None and value.is_finite() and value > 0 and value % CENT == 0


def _offset_reference_price(reference: Decimal | None, offset_pct: Decimal) -> Decimal | None:
    if reference is None or not _valid(reference) or not offset_pct.is_finite():
        return None
    return (reference * (1 + offset_pct / 100)).quantize(CENT, ROUND_HALF_UP)


def price_at(
    security: Security, rule: TradeRule, quote: Quote, facts: SecurityFacts, now: datetime
) -> tuple[Decimal, tuple[str, ...]]:
    """
    定价前核验身份、时效、状态和当日适用边界；不以昨收冒充实际开盘；涨跌停边界只用行情层给出的值，本层不另行推算。
    """

    def current(stamp: Stamp, realtime: bool) -> bool:
        age = (now - stamp.received_at).total_seconds()
        return stamp.trading_date == now.astimezone(BEIJING).date() and age >= 0 and (not realtime or age <= 5)

    if quote.security != security or facts.security != security:
        raise Rejected(Problem("missing_input", "行情或证券状态与目标证券不一致"))
    if not current(facts.stamp, True):
        raise Rejected(Problem("expired", "证券状态依据已过期或非当日数据"))
    if not current(quote.stamp, False):
        raise Rejected(Problem("expired", "当日行情依据非当日数据或时点无效"))
    if facts.ordinary_a_share is False:
        raise Rejected(Problem("unsupported", "证券不属于支持的沪深普通股票"))
    if facts.ordinary_a_share is None:
        raise Rejected(Problem("missing_input", "缺少证券分类依据，无法确认普通 A 股身份"))
    if facts.suspended is True:
        raise Rejected(Problem("blocked", "证券处于停牌状态"))
    if facts.suspended is None:
        raise Rejected(Problem("missing_input", "缺少证券停牌状态依据"))
    if facts.st is None:
        raise Rejected(Problem("missing_input", "缺少证券风险警示（ST）状态依据"))
    pricing = rule.pricing
    ids = [facts.stamp.input_id, quote.stamp.input_id]
    if pricing.mode in ("ask", "bid"):
        book = quote.asks if pricing.mode == "ask" else quote.bids
        rank = pricing.rank if pricing.rank is not None else 1
        matches = [item for item in book if item.rank == rank and item.shares > 0]
        if (
            rank not in range(1, 6)
            or len(matches) != 1
            or quote.book_stamp is None
            or not current(quote.book_stamp, True)
        ):
            raise Rejected(Problem("missing_input", "指定盘口档位不存在或已过期"))
        ids.append(quote.book_stamp.input_id)
        price = matches[0].price
    elif pricing.mode == "fixed":
        price = pricing.price
    else:
        price = _offset_reference_price(getattr(quote, pricing.mode), pricing.offset_pct)
    lo, hi = quote.lower_limit, quote.upper_limit
    if (
        price is None
        or not _valid(price)
        or lo is None
        or hi is None
        or not _valid(lo)
        or not _valid(hi)
        or not lo <= price <= hi
    ):
        raise Rejected(Problem("invalid", "无有效的当日价格依据、价格步长或涨跌停边界"))
    return price, tuple(ids)
