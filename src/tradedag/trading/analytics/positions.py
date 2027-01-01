from collections.abc import Iterable
from decimal import Decimal

from tradedag_sdk.types import Security

from tradedag.kernel.rules import ZERO


def ranked_values(positions: Iterable[tuple[Security, Decimal]]) -> list[Decimal]:
    """
    按市场与证券代码合并跨单元市值，再按市值从大到小排序。
    """
    values: dict[Security, Decimal] = {}
    for security, value in positions:
        values[security] = values.get(security, ZERO) + value
    return sorted(values.values(), reverse=True)
