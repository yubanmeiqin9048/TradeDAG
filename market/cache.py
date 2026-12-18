"""
行情与历史窗口使用的按需淘汰缓存及采集新鲜度判断。
"""

from collections import OrderedDict
from collections.abc import Callable
from threading import Lock

from contracts.common import BEIJING, Clock
from contracts.data import Stamp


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


def fresh(clock: Clock, evidence: Stamp) -> bool:
    """
    同一北京自然日成功接收至消费最多五秒，含等号。
    """
    now = clock.now()
    return (
        evidence.trading_date == now.astimezone(BEIJING).date()
        and 0 <= (now - evidence.received_at).total_seconds() <= 5
    )
