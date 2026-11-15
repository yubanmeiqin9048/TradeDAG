"""
市场规则实现的显式版本和适用日期，不把当前规则外推到未经确认的历史。
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class RulesConfig:
    """
    迁入版本的日期闭区间；本地规则存在不表示实际市场已验收。
    """

    version: str = "ordinary-a-2026-11-16"
    valid_from: date = date(2026, 11, 16)
    valid_until: date = date.max
    implementation_id: str = "ordinary-a"
