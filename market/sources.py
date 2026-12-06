"""
选股来源兼容装配：将宿主发布服务与 Gushi 原始读取组装为 GushiSources，供 #214 拆分前协议测试使用。
"""

import json
from datetime import date, datetime
from hashlib import sha256

import httpx2

from contracts.common import Clock
from contracts.data import SourceResult, Strategy, StrategyGroup
from contracts.runtime import UnitOfWork

from .gushi_source import BATCHED_STRATEGIES, POLL_SECONDS, READ_SECONDS, STRATEGIES, GushiSourceReader
from .source_reader import ObservedMember, SourceObservation, SourceReader, SourceStrategy
from .source_service import BEIJING, MultiSourceService, SourcePluginEntry, SourcePublicationService

__all__ = [
    "BEIJING",
    "STRATEGIES",
    "GushiSourceReader",
    "GushiSources",
    "MultiSourceService",
    "ObservedMember",
    "SourceObservation",
    "SourcePluginEntry",
    "SourcePublicationService",
    "SourceReader",
    "SourceStrategy",
]


class GushiSources:
    """
    组合宿主发布服务与 Gushi 原始读取的临时入口；对外实现 Sources 协议与观测状态。
    """

    def __init__(
        self,
        clock: Clock,
        uow: UnitOfWork,
        *,
        token: str,
        endpoint: str = "https://www.gushi.in/quant_api/v1/",
        transport: httpx2.BaseTransport | None = None,
        plugin_id: str = "gushi",
    ) -> None:
        """
        装配 Gushi 原始读取器与宿主来源发布服务，构造不联网。

        :param clock: 墙钟与单调时钟。
        :param uow: 工作台事务工作单元。
        :param token: Gushi 访问凭据。
        :param endpoint: Gushi 接口根地址。
        :param transport: 可选自定义 httpx2 传输层。
        :param plugin_id: 来源插件标识，默认 `"gushi"`。
        """
        self.clock = clock
        self.plugin_id = plugin_id
        normalized = endpoint.rstrip("/") + "/pools"
        context = sha256(
            json.dumps(
                [normalized, token, "publication/1", sorted(BATCHED_STRATEGIES), POLL_SECONDS, READ_SECONDS]
            ).encode()
        ).hexdigest()
        self._reader = GushiSourceReader(clock, token=token, endpoint=endpoint, transport=transport)
        self._service = SourcePublicationService(
            clock,
            uow,
            self._reader,
            plugin_id=plugin_id,
            plugin_name="Gushi",
            context=context,
            wait_seconds=float(READ_SECONDS),
            default_retry_seconds=float(POLL_SECONDS),
        )

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回 Gushi 支持的外部策略目录。

        :return: 外部策略目录元组。
        """
        return self._service.strategies()

    def strategy_groups(self) -> tuple[StrategyGroup, ...]:
        """
        返回按 Gushi 分组的外部策略目录。

        :return: 分组策略目录元组。
        """
        return self._service.strategy_groups()

    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        推进指定策略在当日的发布检查，返回等待状态或完整共享快照。

        :param plugin_id: 来源插件标识。
        :param strategy_id: 外部策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 本次等待的绝对截止时刻。
        :return: 候选结果。
        """
        return self._service.candidates(plugin_id, strategy_id, trading_date, deadline)

    def close(self) -> None:
        """
        先排空宿主发布服务中的在途读取，再关闭 Gushi 底层传输。
        """
        try:
            self._service.close()
        finally:
            self._reader.close()

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近一次完成外部读取的时间与结果，未读取时为 None。
        """
        return self._service.observation
