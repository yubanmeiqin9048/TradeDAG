"""
固定规则纯计费，不查询券商实际费用，不处理成交去重或账本写入。
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from contracts.trading_units import FeeAmounts, FeeRule


def calculate_fees(
    rule: FeeRule, cumulative_amount: Decimal, market: Literal["SH", "SZ"], side: Literal["buy", "sell"]
) -> FeeAmounts:
    """
    按同一原单累计成交金额计费，各项四舍五入到分；零成交费用为零。

    :param cumulative_amount: 已去重累计成交金额，元，非负且有限。
    :return: 累计费用；调用方只入账相对于上次累计费用的差额。
    :raises ValueError: 金额、市场或方向不合法。
    """
    if (
        not cumulative_amount.is_finite()
        or cumulative_amount < 0
        or market not in {"SH", "SZ"}
        or side not in {"buy", "sell"}
    ):
        raise ValueError("计费金额、市场或方向无效。")
    cent = Decimal("0.01")
    commission = (
        max(cumulative_amount * rule.commission_rate, rule.minimum_commission) if cumulative_amount else Decimal(0)
    )
    commission = commission.quantize(cent, rounding=ROUND_HALF_UP)
    transfer_rate = rule.transfer_rate_sh if market == "SH" else rule.transfer_rate_sz
    tax_rate = rule.buy_tax_rate if side == "buy" else rule.sell_tax_rate
    transfer = (cumulative_amount * transfer_rate).quantize(cent, rounding=ROUND_HALF_UP)
    tax = (cumulative_amount * tax_rate).quantize(cent, rounding=ROUND_HALF_UP)
    return FeeAmounts(commission=commission, transfer_fee=transfer, tax=tax, total=commission + transfer + tax)
