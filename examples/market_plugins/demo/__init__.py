from datetime import date, datetime

from tradedag_sdk import (
    CapitalChanges,
    ConfigField,
    ConfigValue,
    HistoricalDailyBars,
    HistoricalIntraday,
    History,
    InputSpec,
    PluginContext,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    StopSignal,
)
from tradedag_sdk import Plugin as BasePlugin
from tradedag_sdk.market import MarketCapability


class _DemoMarket(MarketCapability):
    def __init__(self, server: str, timeout_seconds: int) -> None:
        self._server = server
        self._timeout_seconds = timeout_seconds

    def _check_stop(self, stop: StopSignal | None) -> None:
        if stop is not None and stop.is_set():
            raise Rejected(Problem("read_failed", "行情读取已停止"))

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del securities, deadline, fields
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量报价读取"))

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        del securities, deadline, fields
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量辅助事实读取"))

    def histories(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        del securities, spec, as_of, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量历史 K 线读取"))

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        del securities, trading_date, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量历史分时读取"))

    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        del securities, start_date, end_date, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量不复权历史日线区间读取"))

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        del securities, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量除权除息与股本变动读取"))


class Plugin(BasePlugin):
    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._market: _DemoMarket | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField(
                "server",
                "行情服务地址",
                "text",
                "上游行情节点地址（示例不连接外部行情）",
                default="127.0.0.1:7709",
            ),
            ConfigField(
                "timeout_seconds",
                "单次超时（秒）",
                "integer",
                "单次上游读取超时秒数，须为正整数",
                default=5,
            ),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        server = str(config["server"]).strip()
        if not server:
            raise ValueError("行情服务地址不能为空")
        timeout_seconds = config["timeout_seconds"]
        if type(timeout_seconds) is not int or timeout_seconds <= 0:
            raise ValueError("单次超时秒数须为正整数")
        return {"server": server, "timeout_seconds": timeout_seconds}

    def start(self) -> None:
        self._market = _DemoMarket(str(self.config["server"]), int(self.config["timeout_seconds"]))

    def capability(self, capability_id: str) -> object | None:
        if capability_id == "market":
            return self._market
        return None

    def close(self) -> None:
        self._market = None
