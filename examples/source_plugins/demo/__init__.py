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
    _STRATEGIES: ClassVar[tuple[SourceStrategy, ...]] = (
        SourceStrategy("demo_strategy", "示例策略", point_in_time=True),
    )

    def __init__(self, endpoint: str, context: PluginContext) -> None:
        self._endpoint = endpoint
        self._context = context

    def strategies(self) -> tuple[SourceStrategy, ...]:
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
    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._sources: _DemoSources | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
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
        endpoint = str(config["endpoint"]).strip()
        if not endpoint or not endpoint.startswith(("http://", "https://")):
            raise ValueError("来源地址须以 http:// 或 https:// 开头")
        normalized: dict[str, ConfigValue] = {"endpoint": endpoint}
        if "api_token" in config:
            normalized["api_token"] = str(config["api_token"]).strip()
        return normalized

    def start(self) -> None:
        self._sources = _DemoSources(str(self.config["endpoint"]), self.context)

    def capability(self, capability_id: str) -> object | None:
        if capability_id == "sources":
            return self._sources
        return None

    def close(self) -> None:
        self._sources = None
