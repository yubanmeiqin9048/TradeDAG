"""
最小离线插件示例（行情来源能力 v5）；不连接外部行情节点，可复制后替换为实际行情接入。
"""

from datetime import date, datetime

from app.plugin_api import (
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
from app.plugin_api import Plugin as BasePlugin
from app.plugin_api.market import MarketCapability


class _DemoMarket(MarketCapability):
    """
    只演示行情来源能力 v5 契约；未实现的读取明确抛出 Rejected，避免返回伪造或补零数据。
    """

    def __init__(self, server: str, timeout_seconds: int) -> None:
        self._server = server
        self._timeout_seconds = timeout_seconds

    def _check_stop(self, stop: StopSignal | None) -> None:
        if stop is not None and stop.is_set():
            raise Rejected(Problem("read_failed", "行情读取已停止"))

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        """
        读取单只证券实时报价与盘口；价格单位元、数量单位股，缺失保持 None 不补零。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 实时报价对象。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del security, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现单只实时报价读取"))

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        """
        批量读取快照；真实实现中单成员缺失逐项返回 Problem，公共读取失败整体抛出 Rejected。

        :param securities: 去重后的证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 因子依赖的报价字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 Quote 或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del securities, deadline, fields
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量报价读取"))

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        """
        读取单只证券辅助事实；按需附带总股本与流通股本（单位股），未知字段保持 None。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param deadline: 本次读取的绝对截止时点。
        :param financial: 为真时附带股本财务事实。
        :param stop: 可选协作停止信号。
        :return: 辅助事实对象。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del security, deadline, financial
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现辅助事实读取"))

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        批量读取辅助事实；单成员缺失逐项返回 Problem，公共读取失败整体抛出 Rejected。

        :param securities: 去重后的证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的辅助事实字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 SecurityFacts 或 Problem。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del securities, deadline, fields
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现批量辅助事实读取"))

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
        读取历史 K 线并按时间升序返回；真实实现在根数不足时须抛出 `Rejected(Problem("history_short", ...))`。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param spec: 周期、复权、是否含进行中 K 线及窗口根数。
        :param as_of: 历史窗口截止时刻。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 历史 K 线对象。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del security, spec, as_of, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现历史 K 线读取"))

    def intraday_bars(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalIntraday:
        """
        读取单日 1 分钟历史分时或 K 线序列；停牌无交易日返回合法空序列。

        :param security: 目标标的范围证券或参考指数身份。
        :param trading_date: 目标历史交易日（北京时间自然日）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 单日历史 1 分钟序列对象。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del security, trading_date, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现单日历史分时读取"))

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalDailyBars:
        """
        读取指定日期区间内的不复权历史日线，升序返回。

        :param security: 目标标的范围证券或参考指数身份。
        :param start_date: 区间起始交易日（含）。
        :param end_date: 区间结束交易日（含）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 不复权历史日线区间对象。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del security, start_date, end_date, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现不复权历史日线区间读取"))

    def capital_changes(
        self,
        security: Security,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> CapitalChanges:
        """
        读取证券的除权除息与股本变动记录，按生效除权日升序返回。

        :param security: 目标标的范围证券或参考指数身份。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 除权除息与股本变动记录集合。
        :raises Rejected: 示例尚未接入外部行情，固定抛出 Rejected。
        """
        del security, deadline
        self._check_stop(stop)
        raise Rejected(Problem("unsupported", "开发示例尚未实现除权除息与股本变动读取"))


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
