"""
共享参数形状校验；所有业务参数必须显式提供有限 Decimal。
"""

from collections.abc import Mapping
from decimal import Decimal

from contracts.errors import ContractViolation


def validate_parameters(parameters: Mapping[str, Decimal]) -> None:
    """
    仅检查参数基础类型，具体键及边界由因子定义校验。
    """
    if any(
        not isinstance(key, str) or not key or not isinstance(value, Decimal) or not value.is_finite()
        for key, value in parameters.items()
    ):
        raise ContractViolation("因子参数必须是具名的有限 Decimal。")
