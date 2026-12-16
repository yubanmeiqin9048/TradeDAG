"""
行情原始读取协议；插件自行处理分批、分页、涨跌停推算、串行与重试，返回标准数据模型。
"""

from datetime import date, datetime
from typing import Protocol

from app.plugin_api.market import MarketCapability, StopSignal
from contracts.common import Problem, Security
from contracts.data import (
    AuctionResult,
    AuctionSession,
    DragonBoard,
    History,
    InputSpec,
    LimitEvents,
    Quote,
    SecurityFacts,
)


class MarketReader(Protocol):
    """
    行情能力原生读取契约；不包含交易日历、缓存或宿主新鲜度策略。
    """

    def auction(
        self,
        security: Security,
        day: date,
        session: AuctionSession,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> AuctionResult: ...

    def dragon_board(
        self, day: date, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> DragonBoard: ...

    def limit_events(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> LimitEvents: ...

    def closing_limits(
        self,
        security: Security,
        days: tuple[date, ...],
        sessions: tuple[date, ...],
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> LimitEvents | None: ...

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        """
        读取单只证券的实时报价与盘口，价格单位元、数量单位股，缺失不补零。

        :param security: 目标沪深普通 A 股身份。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 保留独立报价与盘口采集依据的 Quote。
        :raises Rejected: 读取超时、证券缺失或上游失败时抛出。
        """
        ...

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        """
        按因子字段批量读取快照，不读取盘口；单个成员缺失逐项返回 Problem，公共失败整体抛 Rejected。

        :param securities: 去重后的证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 因子依赖的报价字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 Quote 或 Problem。
        :raises Rejected: 公共读取失败或超时时抛出。
        """
        ...

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        """
        读取单只证券的辅助事实，按需附带股本财务事实与独立采集依据。

        :param security: 目标沪深普通 A 股身份。
        :param deadline: 本次读取的绝对截止时点。
        :param financial: 为真时附带总股本与流通股本（单位股）。
        :param stop: 可选协作停止信号。
        :return: 辅助事实对象，未知字段保持 None。
        :raises Rejected: 读取超时、证券缺失或上游失败时抛出。
        """
        ...

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按所需字段批量读取名称或股本事实；单个成员缺失逐项返回 Problem，公共失败整体抛 Rejected。

        :param securities: 去重后的证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的辅助事实字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 SecurityFacts 或 Problem。
        :raises Rejected: 公共读取失败或超时时抛出。
        """
        ...

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        """
        按请求窗口与截止时刻读取实际 K 线，升序返回，缺根数抛 history_short。

        :param security: 目标沪深普通 A 股身份。
        :param spec: 周期、复权、是否含进行中 K 线及窗口根数。
        :param as_of: 历史窗口截止时刻。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 按时间升序排列的 History。
        :raises Rejected: 根数不足、超时或上游失败时抛出。
        """
        ...


__all__ = ["MarketCapability", "MarketReader", "StopSignal"]
