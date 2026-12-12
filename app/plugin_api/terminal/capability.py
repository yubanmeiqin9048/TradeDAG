"""
终端接入能力 v1 契约：插件容器与终端能力对象分离，资源释放由插件容器的 close() 统一承担。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date

from .context import CommandContext
from .models import (
    ActivityEvidence,
    ExternalOrderReference,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
)

TERMINAL_CAPABILITY_ID = "terminal"
TERMINAL_API_VERSION = 1


class TerminalCapability(ABC):
    """
    由插件 `Plugin.capability("terminal")` 返回的终端能力对象契约（v1）。

    每次调用接收一个单调时钟截止时间的 `CommandContext`，禁止内部重试发送；
    不承担插件级资源关闭，释放由宿主排空受管会话后调用 `Plugin.close()` 完成。
    """

    @property
    @abstractmethod
    def account_id(self) -> str:
        """
        返回用于绑定与核验的完整账户身份。
        """
        ...

    @abstractmethod
    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        """
        读取账户连续活动；未实现历史或全表采集时必须明确报能力不足。
        """
        ...

    @abstractmethod
    def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
        """
        在同一账户和期限内采集活动与资产，复用当日委托表；部分失败保留已核验的独立证据。
        """
        ...

    @abstractmethod
    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        """
        单次下单；必须通过 `context.before_send(dispatch, verify_identity=verify)` 同步提交原生命令，在发送窗口身份核验与宿主二次许可复查通过后再执行发送，禁止内部重试。
        """
        ...

    @abstractmethod
    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        """
        仅查询精确原单及成交事实；未知结果不猜配，不补发。
        """
        ...

    @abstractmethod
    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        """
        核对原单后单次撤单；必须通过 `context.before_send(dispatch, verify_identity=verify)` 同步提交原生命令，在发送窗口身份核验与宿主二次许可复查通过后再执行撤单。
        """
        ...
