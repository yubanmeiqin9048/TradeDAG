from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass
class DrawdownTracker:
    """
    按观察顺序跟踪总资产或累计已实现盈亏的峰值。初始峰值在首个观察点之前，日期为空。
    """

    peak: Decimal
    peak_date: date | None = field(default=None, init=False)
    underwater_days: int = field(default=0, init=False)

    def observe(self, day: date, value: Decimal) -> Decimal:
        """
        返回相对峰值的非负回撤金额。每个低于峰值的观察点计一天，回到峰值即修复并重置峰值日期。
        """
        if value >= self.peak:
            self.peak = value
            self.peak_date = day
            self.underwater_days = 0
            return Decimal(0)
        self.underwater_days += 1
        return self.peak - value
