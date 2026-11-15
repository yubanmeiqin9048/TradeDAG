"""
最小发送准入合同，独立验收不能由行情成功或终端实现类型推定。
"""

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from contracts.common import Security


@dataclass(frozen=True)
class AcceptanceDecision:
    """
    某账户、证券和日期的适用准入结果；模拟证据不得转换为实机验收。
    """

    account_id: str
    security: Security
    trading_date: date
    allowed: bool
    reason: str = ""


class Acceptance(Protocol):
    """
    注入独立准入能力，后续实现承接版本、能力及实际适用范围。
    """

    def check(self, account_id: str, security: Security, trading_date: date) -> AcceptanceDecision:
        """
        分别确认所需能力已满足，缺证据时拒绝。
        """
        ...
