"""
最小离线插件示例（选股来源能力 v3）；不发起网络请求，可复制后替换为实际选股来源接入。
"""

from datetime import date, datetime
from typing import ClassVar

from tradedag_sdk import ConfigField, ConfigValue, PluginContext, Problem, StopSignal
from tradedag_sdk import Plugin as BasePlugin
from tradedag_sdk.sources import (
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)


class _DemoSources(SourcesCapability):
    """
    只演示选股来源能力 v3 契约；未实现的读取明确返回 failed，避免把失败或等待误当成合法空名单。
    """

    _STRATEGIES: ClassVar[tuple[SourceStrategy, ...]] = (
        SourceStrategy("demo_strategy", "示例策略", point_in_time=True),
    )

    def __init__(self, endpoint: str, context: PluginContext) -> None:
        self._endpoint = endpoint
        self._context = context

    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回常量策略目录；此方法不应发起网络请求。

        :return: 本插件支持的策略条目元组。
        """
        return self._STRATEGIES

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        mode: SourceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> SourceObservation:
        """
        执行一次外部观测读取；真实实现须依据 `as_of` 判断发布窗口、在网络等待前检查 `stop.is_set()`，
        并明确区分 complete、pending 与 failed。

        :param strategy_id: 本插件内的策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param as_of: 业务评估时点（带时区北京时间），与真实墙钟截止时间 `deadline` 解耦。
        :param deadline: 宿主允许本次读取的最晚墙钟截止时刻。
        :param observed: 宿主已累计的先前观测成员，供分批发布判断完整性。
        :param mode: 读取模式，`"live"` 为实时/试运行，`"replay"` 为回测/画布回放。
        :param stop: 可选协作停止信号。
        :return: 单次观测结果；示例尚未接入外部服务，固定返回 failed。
        """
        del trading_date, as_of, deadline, observed, mode
        if stop is not None and stop.is_set():
            return SourceObservation(
                status="failed",
                received_at=self._context.clock.now(),
                problem=Problem("read_failed", "选股来源读取已停止"),
            )
        if not any(item.strategy_id == strategy_id for item in self._STRATEGIES):
            return SourceObservation(
                status="failed",
                received_at=self._context.clock.now(),
                problem=Problem("not_found", "未找到对应的选股策略"),
            )
        return SourceObservation(
            status="failed",
            received_at=self._context.clock.now(),
            problem=Problem("unsupported", "开发示例尚未实现外部选股来源读取"),
        )


class Plugin(BasePlugin):
    """
    最小选股来源插件容器示例；构造仅保存配置与上下文，在 start() 中创建选股来源能力对象。
    """

    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._sources: _DemoSources | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        声明最小来源地址与可选敏感令牌字段。

        :return: 有序的配置字段定义元组。
        """
        return (
            ConfigField(
                "endpoint",
                "来源地址",
                "text",
                "外部选股服务地址（示例不发起网络请求）",
                default="https://example.invalid",
            ),
            ConfigField(
                "api_token",
                "访问令牌",
                "secret",
                "可选访问令牌；secret 字段不得设置非空默认值",
                required=False,
            ),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        校验并归一化来源配置；异常消息不得回显配置值或敏感凭据。

        :param config: 已通过宿主基础类型检查的配置字典。
        :return: 归一化后的配置字典。
        :raises ValueError: 来源地址为空或协议不受支持时抛出。
        """
        endpoint = str(config["endpoint"]).strip()
        if not endpoint or not endpoint.startswith(("http://", "https://")):
            raise ValueError("来源地址须以 http:// 或 https:// 开头")
        normalized: dict[str, ConfigValue] = {"endpoint": endpoint}
        if "api_token" in config:
            normalized["api_token"] = str(config["api_token"]).strip()
        return normalized

    def start(self) -> None:
        """
        准备选股来源能力对象；真实插件可在此按需导入重型第三方依赖。
        """
        self._sources = _DemoSources(str(self.config["endpoint"]), self.context)

    def capability(self, capability_id: str) -> object | None:
        """
        返回选股来源能力对象。

        :param capability_id: 宿主请求的能力标识。
        :return: 选股来源能力对象或 None。
        """
        if capability_id == "sources":
            return self._sources
        return None

    def close(self) -> None:
        """
        释放插件资源。
        """
        self._sources = None
