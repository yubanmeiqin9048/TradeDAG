from datetime import date, datetime

from tradedag_sdk import ConfigField, ConfigValue, PluginContext, Problem, StopSignal
from tradedag_sdk import Plugin as BasePlugin
from tradedag_sdk.advice import AdviceCapability, AdviceReadMode, PositionAdviceObservation


class _DemoAdvice(AdviceCapability):
    def __init__(self, endpoint: str, context: PluginContext) -> None:
        self._endpoint = endpoint
        self._context = context

    @property
    def point_in_time(self) -> bool:
        return True

    def read(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        mode: AdviceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> PositionAdviceObservation:
        del trading_date, as_of, deadline, mode
        if stop is not None and stop.is_set():
            return PositionAdviceObservation(
                status="failed",
                received_at=self._context.clock.now(),
                problem=Problem("read_failed", "仓位建议读取已停止"),
            )
        return PositionAdviceObservation(
            status="failed",
            received_at=self._context.clock.now(),
            problem=Problem("unsupported", "开发示例尚未实现外部仓位建议读取"),
        )


class Plugin(BasePlugin):
    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._advice: _DemoAdvice | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField(
                "endpoint",
                "服务地址",
                "text",
                "外部仓位建议服务地址（示例不发起网络请求）",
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
            raise ValueError("服务地址须以 http:// 或 https:// 开头")
        normalized: dict[str, ConfigValue] = {"endpoint": endpoint}
        if "api_token" in config:
            normalized["api_token"] = str(config["api_token"]).strip()
        return normalized

    def start(self) -> None:
        self._advice = _DemoAdvice(str(self.config["endpoint"]), self.context)

    def capability(self, capability_id: str) -> object | None:
        if capability_id == "advice":
            return self._advice
        return None

    def close(self) -> None:
        self._advice = None
