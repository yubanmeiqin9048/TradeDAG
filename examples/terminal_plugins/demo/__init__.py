"""
最小离线插件示例（终端能力 v8）；不连接真实账户，不发送交易，可复制后替换为实际终端操作。
"""

from datetime import date
from typing import ClassVar

from app.plugin_api import ConfigField, ConfigValue, PluginContext
from app.plugin_api import Plugin as BasePlugin
from app.plugin_api.terminal import (
    AccountEvidence,
    ActivityEvidence,
    CommandContext,
    ExternalOrderReference,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
    SendEvidence,
    SendStatus,
    TerminalCapability,
)


class _DemoTerminal(TerminalCapability):
    """
    只演示终端能力 v8 契约；账户读取明确失败，避免把未实现的读取当成空账户。
    """

    def __init__(self, account_id: str) -> None:
        self._account_id = account_id

    @property
    def account_id(self) -> str:
        """
        返回配置的核验身份；真实驱动还须从终端读取并核对身份。
        """
        return self._account_id

    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        """
        未实现的区间读取必须报错，不能返回完整空集。
        """
        raise NotImplementedError("示例尚未实现完整账户活动采集")

    def account(self, context: CommandContext) -> AccountEvidence:
        """
        真实实现应在这里连接已登录终端，读取完整账户证据。
        """
        raise RuntimeError("示例尚未实现终端账户读取")

    def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
        """
        开发示例没有完整核对能力，新实现须共享委托表并分别表达资产证据的缺失。
        """
        raise NotImplementedError("示例尚未实现完整账户核对")

    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
    ) -> ReconciliationEvidence:
        """
        示例没有按范围核验资产的能力。
        """
        raise NotImplementedError("示例尚未实现按需账户核对")

    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        """
        此示例仅用于离线验证。真实驱动必须通过 `context.before_send(dispatch, verify_identity=verify)` 同步提交原生命令，在发送窗口身份核验与宿主二次许可复查通过后再执行发送，禁止内部重试。
        """
        return SendEvidence(SendStatus.NOT_SENT, None, "开发示例不发送委托")

    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        """
        示例没有原单证据；真实实现应核对原账户、日期、合同号与逐笔成交。
        """
        return QueryEvidence()

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        """
        示例不撤单；真实驱动同样必须通过 `context.before_send(dispatch, verify_identity=verify)` 完成发送窗口身份核验与宿主二次许可复查后再提交原生撤单。
        """
        return SendEvidence(SendStatus.NOT_SENT, reference, "开发示例不发送撤单")


class Plugin(BasePlugin):
    """
    最小终端插件容器示例；构造仅保存配置与上下文，在 start() 中创建终端能力对象。
    """

    plugin_id = "demo"
    name = "开发示例（不可交易）"
    version = "2.0.0"
    framework_version = 1
    capabilities: ClassVar[dict[str, int]] = {"terminal": 8}

    def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
        super().__init__(config, context)
        self._terminal: _DemoTerminal | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        声明最小核验账号字段。
        """
        return (ConfigField("account_id", "核验账号", "text", "用于核验终端身份的完整账号"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        去除账号首尾空白后返回归一化配置。
        """
        account_id = str(config["account_id"]).strip()
        if not account_id:
            raise ValueError("核验账号不能为空")
        return {"account_id": account_id}

    def start(self) -> None:
        """
        准备终端能力对象；真实插件可在此按需导入重型第三方依赖。
        """
        self._terminal = _DemoTerminal(str(self.config["account_id"]))

    def capability(self, capability_id: str) -> object | None:
        """
        返回终端能力对象。
        """
        if capability_id == "terminal":
            return self._terminal
        return None

    def close(self) -> None:
        """
        释放插件资源，不退出用户的终端程序。
        """
        self._terminal = None
