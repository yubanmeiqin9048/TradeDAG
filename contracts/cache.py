"""
宿主共享的内存缓存与并发合并原语：提供线程安全按需淘汰缓存、单飞加载与无死锁按键在途合并。
"""

from collections import OrderedDict
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import datetime
from threading import TIMEOUT_MAX, Condition, Event, Lock
from time import monotonic

from .common import Clock, Problem, Rejected


class LruCache[K, V]:
    """
    线程安全的按需淘汰缓存；支持条目上限与可选权重上限，淘汰引用不改写已交付数据。
    """

    def __init__(
        self,
        capacity: int = 128,
        *,
        max_weight: int | None = None,
        weight: Callable[[V], int] | None = None,
    ) -> None:
        self._lock = Lock()
        self._values: OrderedDict[K, V] = OrderedDict()
        self._capacity = capacity
        self._max_weight = max_weight
        self._weight = weight or (lambda value: 1)
        self._total_weight = 0

    def get(self, key: K) -> V | None:
        """
        命中时提升使用次序并返回缓存值，未命中返回 None。
        """
        with self._lock:
            if key in self._values:
                self._values.move_to_end(key)
                return self._values[key]
            return None

    def put(self, key: K, value: V) -> None:
        """
        写入缓存并按条目数与权重上限淘汰最久未用项；超过总权重上限的单项不保留。
        """
        with self._lock:
            self._put_locked(key, value)

    def update(self, key: K, merge: Callable[[V | None], V | None]) -> V | None:
        """
        在锁内原子读取当前值并写入合并结果；回调返回 None 时移除原键。
        """
        with self._lock:
            current = self._values.get(key)
            updated = merge(current)
            if updated is None:
                if key in self._values:
                    self._total_weight -= self._weight(self._values.pop(key))
                return None
            self._put_locked(key, updated)
            return updated

    def pop(self, key: K) -> V | None:
        """
        移除并返回指定键的缓存值，不存在时返回 None。
        """
        with self._lock:
            if key not in self._values:
                return None
            removed = self._values.pop(key)
            self._total_weight -= self._weight(removed)
            return removed

    def clear(self) -> None:
        """
        清空全部缓存条目与权重计数。
        """
        with self._lock:
            self._values.clear()
            self._total_weight = 0

    def _put_locked(self, key: K, value: V) -> None:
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


class SingleFlight[K, V]:
    """
    同键并发请求单飞合并器；首个调用执行加载，其余并发调用共享本次结果或异常。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._in_flight: dict[K, Future[V]] = {}

    def run(self, key: K, loader: Callable[[], V]) -> V:
        """
        同键并发到达时只执行一次 loader；失败不缓存，后续请求重新尝试。
        """
        with self._lock:
            existing = self._in_flight.get(key)
            if existing is None:
                future: Future[V] = Future()
                self._in_flight[key] = future
                leader = True
            else:
                future = existing
                leader = False
        if not leader:
            return future.result()
        try:
            value = loader()
        except BaseException as exc:
            with self._lock:
                self._in_flight.pop(key, None)
            future.set_exception(exc)
            raise
        with self._lock:
            self._in_flight.pop(key, None)
        future.set_result(value)
        return value


class KeyedCoalescer[K]:
    """
    带独立截止约束的按键在途合并器；支持单键互斥填充与多键无死锁分片认领。
    """

    def __init__(self, *, timeout_message: str = "等待相同请求已截止。") -> None:
        self._condition = Condition()
        self._pending: dict[K, Event] = {}
        self._timeout_message = timeout_message

    def _remaining(self, clock: Clock, deadline: datetime) -> float:
        left = (deadline - clock.now()).total_seconds()
        if left <= 0:
            raise Rejected(Problem("timeout", "数据读取已截止。"))
        return left

    @contextmanager
    def acquire(self, key: K, clock: Clock, deadline: datetime) -> Generator[None]:
        """
        同一键只允许一个读取者填充缓存；等待者按各自截止时刻复查缓存，不继承前次失败。
        """
        end = monotonic() + self._remaining(clock, deadline)
        while True:
            with self._condition:
                pending = self._pending.get(key)
                if pending is None:
                    self._pending[key] = Event()
                    break
            wait_for = min(TIMEOUT_MAX, self._remaining(clock, deadline), end - monotonic())
            if wait_for <= 0 or not pending.wait(wait_for):
                raise Rejected(Problem("timeout", self._timeout_message))
        try:
            self._remaining(clock, deadline)
            yield
        finally:
            with self._condition:
                self._pending.pop(key).set()

    def claim_available(self, keys: Sequence[K]) -> tuple[tuple[K, ...], list[Event], Event | None]:
        """
        原子认领当前空闲的全部键并返回已在途键的等待事件；调用方应在释放已认领键后再等待。
        """
        claimed: list[K] = []
        waiting_events: list[Event] = []
        seen_events: set[int] = set()
        batch_event = Event()
        with self._condition:
            for key in keys:
                pending = self._pending.get(key)
                if pending is None:
                    self._pending[key] = batch_event
                    claimed.append(key)
                elif id(pending) not in seen_events:
                    seen_events.add(id(pending))
                    waiting_events.append(pending)
        return tuple(claimed), waiting_events, (batch_event if claimed else None)

    def release(self, keys: Sequence[K], batch_event: Event | None) -> None:
        """
        释放本次分片认领的全部键并唤醒等待者。
        """
        if not keys or batch_event is None:
            return
        with self._condition:
            for key in keys:
                if self._pending.get(key) is batch_event:
                    self._pending.pop(key, None)
            batch_event.set()

    def wait_all(self, events: Sequence[Event], clock: Clock, deadline: datetime) -> None:
        """
        在未持有任何在途键的前提下等待目标事件结束，独立受调用方截止时刻约束。
        """
        if not events:
            return
        end = monotonic() + self._remaining(clock, deadline)
        for pending in events:
            wait_for = min(TIMEOUT_MAX, self._remaining(clock, deadline), end - monotonic())
            if wait_for <= 0 or not pending.wait(wait_for):
                raise Rejected(Problem("timeout", self._timeout_message))
