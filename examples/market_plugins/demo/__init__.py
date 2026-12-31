"""
最小离线插件示例（行情来源能力 v9 纯批量契约）；不连接外部行情节点，可复制后替换为实际行情接入。
"""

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
    """
    只演示行情来源能力 v9 纯批量契约；未实现的读取明确抛出 Rejected，避免返回伪造或补零数据。
    """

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
        """
        批量读取实时报价；包含 `"book"` 时读取五档盘口，缺失保持 None 不补零，成员级故障以 Problem 返回。

        :param securities: 去重后的目标证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的报价字段名集合（含可选 `"book"`）。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 Quote 或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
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
        """
        批量读取辅助事实；统一支持 `st`、`suspended`、`upper_limit`、`lower_limit`、品种分类、股本及板块信息，未知字段保持 None。

        :param securities: 去重后的目标证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的辅助事实字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 SecurityFacts 或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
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
        """
        按相同窗口与截止时刻批量读取升序实际 K 线；单只不足返回成员级 `Problem("history_short", ...)`。

        :param securities: 去重后的目标证券列表。
        :param spec: 周期、复权、是否含进行中 K 线及窗口根数。
        :param as_of: 历史窗口截止时刻。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 History 或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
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
        """
        批量读取单日 1 分钟历史分时或 K 线序列；停牌无交易日返回合法空序列，
        同一上游分页顺带取回的相邻完整历史交易日可通过 `extra_days` 无损附带返回。

        :param securities: 去重后的目标证券列表。
        :param trading_date: 目标历史交易日（北京时间自然日）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的单日历史 1 分钟序列对象或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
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
        """
        批量读取指定日期区间内的不复权历史日线，升序返回；可无损返回宽于请求区间的实际覆盖范围，
        触及最早可用历史时置 `exhausted_start=True`。

        :param securities: 去重后的目标证券列表。
        :param start_date: 区间起始交易日（含）。
        :param end_date: 区间结束交易日（含）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的不复权历史日线区间对象或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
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
        """
        批量读取证券的除权除息与股本变动记录，按生效除权日升序返回。

        :param securities: 去重后的目标证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的除权除息与股本变动记录集合或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del securities, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量除权除息与股本变动读取"))


class Plugin(BasePlugin):
    """
    最小行情来源插件容器示例；构造仅保存配置与上下文，在 start() 中创建行情能力对象。
    """

    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._market: _DemoMarket | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        声明最小行情节点地址与超时秒数字段。

        :return: 有序的配置字段定义元组。
        """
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
        """
        校验并归一化行情配置；异常消息不得回显配置值。

        :param config: 已通过宿主基础类型检查的配置字典。
        :return: 归一化后的配置字典。
        :raises ValueError: 服务地址为空或超时秒数非正整数时抛出。
        """
        server = str(config["server"]).strip()
        if not server:
            raise ValueError("行情服务地址不能为空")
        timeout_seconds = config["timeout_seconds"]
        if type(timeout_seconds) is not int or timeout_seconds <= 0:
            raise ValueError("单次超时秒数须为正整数")
        return {"server": server, "timeout_seconds": timeout_seconds}

    def start(self) -> None:
        """
        准备行情能力对象；真实插件可在此按需导入重型第三方依赖或建立连接池。
        """
        self._market = _DemoMarket(str(self.config["server"]), int(self.config["timeout_seconds"]))

    def capability(self, capability_id: str) -> object | None:
        """
        返回行情来源能力对象。

        :param capability_id: 宿主请求的能力标识。
        :return: 行情来源能力对象或 None。
        """
        if capability_id == "market":
            return self._market
        return None

    def close(self) -> None:
        """
        释放插件资源。
        """
        self._market = None
