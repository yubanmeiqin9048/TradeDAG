"""
eltdx 数据边界：证券范围、十进制单位、采集身份及槽内按需淘汰的缓存。
"""

from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from threading import Lock
from typing import Any
from uuid import uuid4

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import Stamp

from .source_service import BEIJING


class Cache[K, V]:
    """
    线程安全的按需淘汰缓存；淘汰引用，不改变已交付的冻结数据。
    """

    def __init__(
        self, capacity: int = 128, *, max_weight: int | None = None, weight: Callable[[V], int] | None = None
    ) -> None:
        self._lock = Lock()
        self._values: OrderedDict[K, V] = OrderedDict()
        self._capacity = capacity
        self._max_weight = max_weight
        self._weight = weight or (lambda value: 1)
        self._total_weight = 0

    def get(self, key: K) -> V | None:
        """
        命中则提升使用次序，不更新采集时点。
        """
        with self._lock:
            if key in self._values:
                self._values.move_to_end(key)
                return self._values[key]
            return None

    def put(self, key: K, value: V) -> None:
        """
        按条目数及调用方提供的内存估计淘汰最久未用项；超出预算的单项不保留。
        """
        with self._lock:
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
    核对单证券响应的市场与代码；不符时由请求槽统一转换为脱敏的 read_failed。
    """
    if Security(raw.exchange.upper(), raw.code) != security:
        raise ValueError("证券身份不匹配。")


def number(value: Any, *, price: bool = False) -> Decimal | None:
    """
    转为十进制；价格零是缺失，量额零是实际零。
    """
    if value is None:
        return None
    result = Decimal(str(value))
    return None if price and not result else result


def stamp(clock: Clock, source_time: datetime | None = None, *, source: str = "eltdx") -> Stamp:
    """
    为独立成功响应记录采集身份，不解码含义未定的原始时刻。

    :param clock: 注入时钟，用于记录成功接收时点与北京交易自然日。
    :param source_time: 可选的来源原始时刻，缺失时保持 None。
    :param source: 记录在 Stamp.source 中的数据来源或插件标识。
    :return: 新生成的采集依据。
    """
    now = clock.now()
    return Stamp(uuid4().hex, now, source_time, now.astimezone(BEIJING).date(), source)


def fresh(clock: Clock, evidence: Stamp) -> bool:
    """
    同一北京自然日成功接收至消费最多五秒，含等号。
    """
    now = clock.now()
    return (
        evidence.trading_date == now.astimezone(BEIJING).date()
        and 0 <= (now - evidence.received_at).total_seconds() <= 5
    )
