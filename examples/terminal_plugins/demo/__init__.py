"""
最小离线示例；不连接真实账户，不发送交易，可复制后替换为终端专属操作。
"""

from datetime import date

from app.terminal_api.context import CommandContext
from app.terminal_api.models import ExternalOrderReference, SendEvidence, SendStatus
from app.terminal_api.plugin import (
    AccountEvidence,
    ActivityEvidence,
    ConfigField,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
    TerminalPlugin,
)


class Plugin(TerminalPlugin):
    """
    只演示开发契约；账户读取明确失败，避免把未实现的读取当成空账户。
    """

    api_version = 7
    plugin_id = "demo"
    name = "开发示例（不可交易）"
    version = "1.0.0"
    fields = (ConfigField("account_id", "核验账号", "text", "用于核验终端身份的完整账号"),)

    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        """
        未实现的区间读取必须报错，不能返回完整空集。
        """
        raise NotImplementedError("示例尚未实现完整账户活动采集")

    @property
    def account_id(self) -> str:
        """
        返回配置的核验身份；真实驱动还须从终端读取并核对身份。
        """
        return str(self.config["account_id"])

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
        此示例仅用于离线验证。真实驱动通过 context.before_send(dispatch) 同步提交原生命令。
        """
        return SendEvidence(SendStatus.NOT_SENT, None, "开发示例不发送委托")

    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        """
        示例没有原单证据；真实实现应核对原账户、日期、合同号与逐笔成交。
        """
        return QueryEvidence()

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        """
        示例不撤单；真实驱动同样须在发送点申请许可。
        """
        return SendEvidence(SendStatus.NOT_SENT, reference, "开发示例不发送撤单")

    def close(self) -> None:
        """
        释放适配器资源，不能关闭用户的终端程序。
        """
