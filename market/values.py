"""
eltdx 数据边界：证券范围、十进制单位、采集身份及槽内按需淘汰的缓存。
"""

from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import Stamp

from .sources import BEIJING


class Cache[K, V]:
    """
    仅在所属串行槽内访问；淘汰引用，不改变已交付的冻结数据。
    """

    def __init__(
        self, capacity: int = 128, *, max_weight: int | None = None, weight: Callable[[V], int] | None = None
    ) -> None:
        self._values: OrderedDict[K, V] = OrderedDict()
        self._capacity = capacity
        self._max_weight = max_weight
        self._weight = weight or (lambda value: 1)
        self._total_weight = 0

    def get(self, key: K) -> V | None:
        """
        命中则提升使用次序，不更新采集时点。
        """
        if key in self._values:
            self._values.move_to_end(key)
            return self._values[key]
        return None

    def put(self, key: K, value: V) -> None:
        """
        按条目数及调用方提供的内存估计淘汰最久未用项；超出预算的单项不保留。
        """
        if key in self._values:
            self._total_weight -= self._weight(self._values.pop(key))
        size = self._weight(value)
        if self._max_weight is not None and size > self._max_weight:
            return
        self._values[key] = value
        self._total_weight += size
        self._values.move_to_end(key)
        while len(self._values) > self._capacity or (
            self._max_weight is not None and self._total_weight > self._max_weight
        ):
            _, removed = self._values.popitem(last=False)
            self._total_weight -= self._weight(removed)


def symbol(security: Security) -> str:
    """
    按合同验证证券身份后生成 SDK 专用代码。
    """
    if market_for(security.code) != security.market:
        raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))
    return f"{security.market.lower()}{security.code}"


def check_identity(raw: Any, security: Security) -> None:
    """
    逐项核对返回的市场名称、编号与代码。
    """
    if (raw.exchange, raw.market_id, raw.code) != (
        security.market.lower(),
        int(security.market == "SH"),
        security.code,
    ):
        raise ValueError("证券身份不匹配。")


def number(value: Any, *, price: bool = False) -> Decimal | None:
    """
    非负有限数值；价格零是缺失，量额零是实际零。
    """
    if value is None:
        return None
    if not isinstance(value, (int, float, Decimal)) or isinstance(value, bool):
        raise TypeError("字段不是数值。")
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError("数值超出范围。")
    return None if price and not result else result


def stamp(clock: Clock, source_time: datetime | None = None) -> Stamp:
    """
    为独立成功响应记录采集身份，不解码含义未定的原始时刻。
    """
    now = clock.now()
    if source_time is not None and (not isinstance(source_time, datetime) or source_time.utcoffset() is None):
        raise ValueError("来源时点缺少时区。")
    return Stamp(uuid4().hex, now, source_time, now.astimezone(BEIJING).date(), "eltdx")


def fresh(clock: Clock, evidence: Stamp) -> bool:
    """
    同一北京自然日成功接收至消费最多五秒，含等号。
    """
    now = clock.now()
    return (
        evidence.trading_date == now.astimezone(BEIJING).date()
        and 0 <= (now - evidence.received_at).total_seconds() <= 5
    )
