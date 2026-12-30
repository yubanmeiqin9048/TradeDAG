"""
最小离线插件示例（仓位建议能力 v1）；不发起网络请求，可复制后替换为实际仓位建议来源接入。
"""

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
    """
    最小仓位建议插件容器示例；构造仅保存配置与上下文，在 start() 中创建仓位建议能力对象。
    """

    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._advice: _DemoAdvice | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        声明最小服务地址与可选敏感令牌字段。

        :return: 有序的配置字段定义元组。
        """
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
        """
        校验并归一化仓位建议插件配置；异常消息不得回显配置值或敏感凭据。

        :param config: 已通过宿主基础类型检查的配置字典。
        :return: 归一化后的配置字典。
        :raises ValueError: 服务地址为空或协议不受支持时抛出。
        """
        endpoint = str(config["endpoint"]).strip()
        if not endpoint or not endpoint.startswith(("http://", "https://")):
            raise ValueError("服务地址须以 http:// 或 https:// 开头")
        normalized: dict[str, ConfigValue] = {"endpoint": endpoint}
        if "api_token" in config:
            normalized["api_token"] = str(config["api_token"]).strip()
        return normalized

    def start(self) -> None:
        """
        准备仓位建议能力对象；真实插件可在此按需导入重型第三方依赖。
        """
        self._advice = _DemoAdvice(str(self.config["endpoint"]), self.context)

    def capability(self, capability_id: str) -> object | None:
        """
        返回仓位建议能力对象。

        :param capability_id: 宿主请求的能力标识。
        :return: 仓位建议能力对象或 None。
        """
        if capability_id == "advice":
            return self._advice
        return None

    def close(self) -> None:
        """
        释放插件资源。
        """
        self._advice = None
