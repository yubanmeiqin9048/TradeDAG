"""
选股来源原始读取协议与观测数据结构；复用 `app.plugin_api.sources` 公开契约并保留协议视图。
"""

from datetime import date, datetime
from typing import Protocol

from app.plugin_api.sources import (
    ObservedMember,
    SourceObservation,
    SourcesCapability,
    SourceStrategy,
    StopSignal,
)


class SourceReader(Protocol):
    """
    选股来源原始读取契约：只提供策略目录与单次原始观测读取，不持有数据库或共享发布进度。
    """

    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回来源支持的外部策略目录；调用不发起网络请求。

        :return: 外部策略目录元组。
        """
        ...

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        """
        按策略与交易日执行一次外部观测读取，返回当前观测、完整状态与建议下次检查时刻。

        :param strategy_id: 外部策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 宿主允许本次共享读取的最晚截止时刻。
        :param observed: 宿主已持久化的先前累计观测成员，供来源判断分批发布是否完整。
        :return: 本次原始观测结果。
        """
        ...


__all__ = [
    "ObservedMember",
    "SourceObservation",
    "SourceReader",
    "SourceStrategy",
    "SourcesCapability",
    "StopSignal",
]
