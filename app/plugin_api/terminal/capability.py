"""
终端接入能力 v8 契约：插件容器与终端能力对象分离，资源释放由插件容器的 close() 统一承担。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import Protocol

from .context import CommandContext
from .models import (
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderReference,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
    SendEvidence,
    TerminalCall,
)

TERMINAL_CAPABILITY_ID = "terminal"
TERMINAL_API_VERSION = 8
API_VERSION = TERMINAL_API_VERSION


class TerminalCapability(ABC):
    """
    由插件 `Plugin.capability("terminal")` 返回的终端能力对象契约（v8）。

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

    def reconciliation_from_activity(
        self, activity: ActivityEvidence, context: CommandContext
    ) -> ReconciliationEvidence:
        """
        使用本轮已有活动证据补读资产；若账户查询依赖委托表，应覆盖本方法复用冻结证据。
        """
        return ReconciliationEvidence(activity, self.account(context))

    @abstractmethod
    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
    ) -> ReconciliationEvidence:
        """
        取得连续活动和指定范围资产；未请求字段留空，已请求的零值和空表表示已核实。
        """
        ...

    @abstractmethod
    def account(self, context: CommandContext) -> AccountEvidence:
        """
        连接人工登录的终端并核验账户；读取失败抛异常，不返回空账户。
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


class TerminalSession(Protocol):
    """
    业务层使用的受管终端会话协议；close 仅排空在途调用，不退出用户终端也不关闭插件容器。
    """

    account_id: str

    def activity(self, start_date: date, end_date: date, call: TerminalCall) -> ActivityEvidence:
        """
        读取账户活动；超出历史能力时报告覆盖缺口，并可提供独立当日证据。
        """
        ...

    def reconciliation(self, start_date: date, end_date: date, call: TerminalCall) -> ReconciliationEvidence:
        """
        在同一终端串行槽内取得完整核对所需证据。
        """
        ...

    def reconciliation_from_activity(self, activity: ActivityEvidence, call: TerminalCall) -> ReconciliationEvidence:
        """
        使用本轮已有的活动证据，只补读资产。
        """
        ...

    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, call: TerminalCall
    ) -> ReconciliationEvidence:
        """
        在同一串行槽读取活动和现金或指定证券的证据。
        """
        ...

    def account(self, call: TerminalCall) -> AccountEvidence:
        """
        连接已登录终端，核验账户并读取完整资金持仓快照。
        """
        ...

    def send(self, request: OrderRequest, call: TerminalCall) -> SendEvidence:
        """
        单次发送；不能证明未发送时必须返回 unknown，禁止自动补发。
        """
        ...

    def query(self, reference: ExternalOrderReference | None, call: TerminalCall) -> QueryEvidence:
        """
        只按精确身份查询；缺引用时只能取同 request_id 的迟到回报，不能猜配。
        """
        ...

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, call: TerminalCall) -> SendEvidence:
        """
        核验原单后单次撤单；受理撤单不代表原单余量已撤。
        """
        ...

    def close(self) -> None:
        """
        撤销后续发送许可并等待在途调用结束，不退出用户终端。
        """
        ...
