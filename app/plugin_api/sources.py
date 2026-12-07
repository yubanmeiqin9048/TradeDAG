"""
选股来源能力 v1 公开契约；插件仅提供策略目录与单次原始观测读取，不持有数据库或共享发布进度。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from threading import Condition, Event
from typing import Literal, Protocol

from contracts.common import Problem, Rejected, Security

SOURCES_CAPABILITY_ID = "sources"
SOURCES_API_VERSION = 1


class StopSignal(Protocol):
    """
    只读协作停止信号；插件在网络等待或分页前检查宿主是否已停止或本次排空。
    """

    def is_set(self) -> bool:
        """
        返回是否应尽早停止当前外部读取。
        """
        ...


@dataclass(frozen=True)
class SourceStrategy:
    """
    单个选股来源插件声明的一条策略条目；`plugin_id` 由宿主按已校验插件身份统一附加。
    """

    strategy_id: str
    name: str


@dataclass(frozen=True)
class ObservedMember:
    """
    来源累计的一只证券及其最初成功观测时刻；重复读取不改写首次时间。
    """

    security: Security
    first_seen_at: datetime
    name: str | None = None


@dataclass(frozen=True)
class SourceObservation:
    """
    单个外部策略与交易日的一次原始观测结果。

    status 明确区分三种情形，不把等待或失败合并成空名单：
    - complete：本次观测已构成完整发布，允许 members 为空以表达合法空名单；
    - pending：发布尚未完整，由宿主保留累计观测并按 next_check_at 推进下次检查；
    - failed：本次读取失败，由宿主保留既有观测并记录脱敏后的 problem，按 next_check_at 重试。

    cutoff 为来源自身声明的发布截止时刻；为空时沿用当日自然日截止。
    replace 为真时，宿主以本次观测成员替换先前未完成的累计成员，而非合并。
    """

    status: Literal["complete", "pending", "failed"]
    members: tuple[Security, ...] = ()
    names: dict[Security, str] = field(default_factory=dict)
    received_at: datetime | None = None
    next_check_at: datetime | None = None
    cutoff: datetime | None = None
    problem: Problem | None = None
    replace: bool = False


class SourcesCapability(ABC):
    """
    由插件 `Plugin.capability("sources")` 返回的选股来源能力对象契约（v1）。

    不负责共享在途读取、快照持久化或插件级资源关闭；资源释放由宿主排空受管包装后调用 `Plugin.close()` 完成。
    """

    @abstractmethod
    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回本来源插件支持的外部策略目录；调用不应发起网络请求。

        :return: 本插件的策略条目元组。
        """
        ...

    @abstractmethod
    def read(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        stop: StopSignal | None = None,
    ) -> SourceObservation:
        """
        按策略与交易日执行一次外部观测读取，返回当前观测、完整状态与建议下次检查时刻。

        :param strategy_id: 本插件内的策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 宿主允许本次读取的最晚截止时刻。
        :param observed: 宿主已持久化的先前累计观测成员，供插件判断分批发布是否完整。
        :param stop: 可选协作停止信号。
        :return: 明确区分 complete、pending 与 failed 的单次观测结果。
        """
        ...


class ManagedSourceReader:
    """
    选股来源能力受管包装：登记在途外部读取并在关闭阶段协作通知并等待排空，不关闭插件容器。
    """

    def __init__(self, capability: SourcesCapability) -> None:
        self._capability = capability
        self._cond = Condition()
        self._in_flight = 0
        self._closed = False
        self._stop = Event()

    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回受管来源能力声明的策略目录。

        :return: 策略条目元组。
        """
        return self._capability.strategies()

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        """
        在受管计数保护下转发一次原始观测读取；已排空关闭时立即拒绝。

        :param strategy_id: 策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 宿主允许本次读取的最晚截止时刻。
        :param observed: 先前累计观测成员。
        :return: 单次原始观测结果。
        :raises Rejected: 受管包装已关闭时抛出。
        """
        with self._cond:
            if self._closed:
                raise Rejected(Problem("read_failed", "选股来源插件已关闭。"))
            self._in_flight += 1
        try:
            return self._capability.read(
                strategy_id,
                trading_date,
                deadline,
                observed=observed,
                stop=self._stop,
            )
        finally:
            with self._cond:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._cond.notify_all()

    def request_stop(self) -> None:
        """
        阻止新读取并置位协作停止信号，不阻塞等待在途调用结束。
        """
        with self._cond:
            self._closed = True
            self._stop.set()

    def drain(self) -> None:
        """
        阻止新读取、置位协作停止信号并等待全部在途读取结束；不调用插件容器的 `close()`。
        """
        with self._cond:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._cond.wait()


__all__ = [
    "SOURCES_API_VERSION",
    "SOURCES_CAPABILITY_ID",
    "ManagedSourceReader",
    "ObservedMember",
    "SourceObservation",
    "SourceStrategy",
    "SourcesCapability",
    "StopSignal",
]
