"""
最小离线插件示例（终端能力 v2）；不连接真实账户，不发送交易，可复制后替换为实际终端操作。
"""

from datetime import date, datetime
from typing import ClassVar

from app.plugin_api import ConfigField, ConfigValue, PluginContext, Problem, Rejected
from app.plugin_api import Plugin as BasePlugin
from app.plugin_api.terminal import (
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    OrderRequest,
    QueryEvidence,
    SendEvidence,
    SendGate,
    StopSignal,
    TerminalCapability,
)


class _DemoTerminal(TerminalCapability):
    """
    只演示终端能力 v2 契约；未实现的读取明确拒绝，避免把未实现能力误当成空账户。
    """

    def __init__(self, account_id: str) -> None:
        self._account_id = account_id

    @property
    def account_id(self) -> str:
        """
        返回配置的核验身份；真实驱动还须从终端读取并核对身份。
        """
        return self._account_id

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        """
        未实现的账户资产读取必须报错，不能返回零余额或空持仓。
        """
        del deadline, stop
        raise Rejected(Problem("unsupported", "示例尚未实现账户资产读取"))

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        """
        未实现的区间读取必须报错，不能返回完整空集。
        """
        del start_date, end_date, deadline, stop
        raise Rejected(Problem("unsupported", "示例尚未实现完整账户活动采集"))

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        """
        示例永不发送；真实驱动须在 `gate.dispatch()` 内同步提交原生命令。
        """
        del request, gate
        return SendEvidence("not_sent", None, "开发示例不会发送任何真实委托")

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        """
        离线示例没有在途原单证据。
        """
        del reference, deadline, stop
        return QueryEvidence()

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        """
        示例永不撤单；真实驱动须在 `gate.dispatch()` 内同步提交原生撤单。
        """
        del request, gate
        return SendEvidence("not_sent", reference, "开发示例不会发送任何真实撤单")


class Plugin(BasePlugin):
    """
    最小终端插件容器示例；构造仅保存配置与上下文，在 start() 中创建终端能力对象。
    """

    plugin_id = "demo"
    name = "终端开发示例（离线）"
    version = "2.0.0"
    framework_version = 1
    capabilities: ClassVar[dict[str, int]] = {"terminal": 2}

    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._terminal: _DemoTerminal | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        声明最小核验账号配置字段。

        :return: 有序的配置字段定义元组。
        """
        return (ConfigField("account_id", "资金账号", "text", "用于示例核验的资金账号"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        校验资金账号非空；异常消息不得回显配置值。

        :param config: 已通过基础类型检查的配置字典。
        :return: 归一化后的配置字典。
        :raises ValueError: 资金账号为空时抛出。
        """
        account_id = str(config["account_id"]).strip()
        if not account_id:
            raise ValueError("资金账号不能为空")
        return {"account_id": account_id}

    def start(self) -> None:
        """
        准备终端能力对象；真实插件可在此按需导入重型依赖或建立连接。
        """
        self._terminal = _DemoTerminal(str(self.config["account_id"]))

    def capability(self, capability_id: str) -> object | None:
        """
        返回终端能力对象。

        :param capability_id: 宿主请求的能力标识。
        :return: 终端能力对象或 None。
        """
        if capability_id == "terminal":
            return self._terminal
        return None

    def close(self) -> None:
        """
        释放插件资源。
        """
        self._terminal = None
