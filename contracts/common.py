"""
闭环共享的证券身份、执行关联和时钟合同。
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol


class Exchange(StrEnum):
    """
    证券所属交易所，代码本身不能证明市场身份。
    """

    SH = "SH"
    SZ = "SZ"
    BJ = "BJ"


class Side(StrEnum):
    """
    外部委托和成交使用的买卖方向。
    """

    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Security:
    """
    保留前导零的证券身份；confirmed 表示已确认普通股票及市场身份。
    """

    exchange: Exchange
    code: str
    confirmed: bool
    reason: str = ""


@dataclass(frozen=True)
class RunContext:
    """
    每阶段必须原样关联的请求、操作、股池、日期和配置身份。
    """

    request_id: str
    operation_id: str
    pool_id: str
    trading_date: date
    configuration_version: int
    snapshot_id: str
    batch_id: str | None = None


class Clock(Protocol):
    """
    注入带时区墙钟和单调时钟，构造及读取不启动后台工作。
    """

    def now(self) -> datetime:
        """
        返回带时区的当前时刻。
        """
        ...

    def monotonic(self) -> float:
        """
        返回用于总预算与年龄判断的单调秒数。
        """
        ...
