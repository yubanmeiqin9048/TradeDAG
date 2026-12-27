"""
选股来源能力 v2 公开契约；插件仅提供策略目录与单次原始观测读取，不持有数据库或共享发布进度。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from .plugin import StopSignal
from .types import Problem, Security

SOURCES_CAPABILITY_ID = "sources"
SOURCES_API_VERSION = 2


@dataclass(frozen=True)
class ObservedMember:
    """
    来源累计的一只证券及其最初成功观测时刻；更新证券名称不改写首次时间。
    """

    security: Security
    first_seen_at: datetime


@dataclass(frozen=True)
class SourceStrategy:
    """
    单个选股来源插件声明的一条策略条目；`plugin_id` 由宿主按已校验插件身份统一附加。

    `point_in_time` 表示该策略是否支持按 `trading_date` 与 `as_of` 还原历史当日候选；
    仅反映当前最新证券目录或板块成分的策略须显式声明 `point_in_time = False`。
    """

    strategy_id: str
    name: str
    point_in_time: bool = True


@dataclass(frozen=True)
class SourceObservation:
    """
    单个外部策略与交易日的一次原始观测结果。

    status 明确区分三种情形，不把等待或失败合并成空名单：
    - complete：本次观测已构成完整发布，允许 members 为空以表达合法空名单；
    - pending：发布尚未完整，由宿主保留累计观测并按 next_check_at 推进下次检查；
    - failed：本次读取失败，由宿主保留既有观测并记录脱敏后的 problem，按 next_check_at 重试。

    members 中的证券通过 Security.name 携带可选名称；累计观测按市场和代码去重，保留最近的非空名称。
    cutoff 为来源自身声明的发布截止时刻；为空时沿用当日自然日截止。
    replace 为真时，宿主以本次观测成员替换先前未完成的累计成员，而非合并。
    """

    status: Literal["complete", "pending", "failed"]
    members: tuple[Security, ...] = ()
    received_at: datetime | None = None
    next_check_at: datetime | None = None
    cutoff: datetime | None = None
    problem: Problem | None = None
    replace: bool = False


class SourcesCapability(ABC):
    """
    由插件 `Plugin.capability("sources")` 返回的选股来源能力对象契约（v2）。

    不负责共享在途读取、快照持久化或插件级资源关闭；资源释放由宿主排空受管包装后调用 `Plugin.close()` 完成。
    """

    @abstractmethod
    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回本来源插件支持的外部策略目录；调用不应发起网络请求。

        :return: 本插件的策略条目元组。
        """
        ...

    def read_historical(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        stop: StopSignal | None = None,
    ) -> SourceObservation:
        """
        历史回测和画布回放专用读取入口，含同日回放。默认沿用 read，分批来源可覆写发布门控。
        """
        return self.read(strategy_id, trading_date, as_of, deadline, observed=observed, stop=stop)

    @abstractmethod
    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        stop: StopSignal | None = None,
    ) -> SourceObservation:
        """
        按策略、交易日与业务评估时点执行一次外部观测读取，返回当前观测、完整状态与建议下次检查时刻。

        :param strategy_id: 本插件内的策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param as_of: 业务评估时点（带时区北京时间）；用于判断当日发布窗口、截止时刻与下次检查时刻，与真实墙钟超时 `deadline` 解耦。
        :param deadline: 宿主允许本次读取的最晚墙钟截止时刻。
        :param observed: 宿主已持久化的先前累计观测成员，供插件判断分批发布是否完整。
        :param stop: 可选协作停止信号。
        :return: 明确区分 complete、pending 与 failed 的单次观测结果。
        """
        ...


__all__ = [
    "SOURCES_API_VERSION",
    "SOURCES_CAPABILITY_ID",
    "ObservedMember",
    "SourceObservation",
    "SourceStrategy",
    "SourcesCapability",
    "StopSignal",
]
