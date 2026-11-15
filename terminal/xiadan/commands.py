"""
xiadan 单次委托和撤单协议及发送点证据，不重试或解释本地归属。
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from threading import Lock
from typing import Protocol

from contracts.common import Clock, Security, Side
from contracts.terminal import (
    CancelRequest,
    ExternalOrderReference,
    SendEvidence,
    SendStatus,
    SubmitRequest,
    TerminalCall,
)
from terminal.xiadan.queries import QueryError
from terminal.xiadan.queries import security as table_security


class BeforeSendError(RuntimeError):
    """
    有发送点前的可靠证据，可确定本次尚未发送。
    """


class CommandContext:
    """
    底层在 Enter 前调用 before_send；同一截止时间贯穿所有窗口操作。
    """

    def __init__(self, call: TerminalCall, clock: Clock, guard: Callable[[], bool]) -> None:
        self.call, self.clock, self.guard = call, clock, guard
        self._lock = Lock()
        self._dispatched = False
        self._expired = False

    @property
    def dispatched(self) -> bool:
        """
        仅当底层已获准跨发送点时为真。
        """
        with self._lock:
            return self._dispatched

    def remaining(self) -> float:
        """
        返回同一总预算剩余秒数，不延长底层分段等待。
        """
        return max(0.0, self.call.deadline - self.clock.monotonic())

    def check(self) -> None:
        """
        发送前检查截止时间、核心停止信号及终端关闭状态。
        """
        if self.remaining() <= 0 or (self.call.stop is not None and self.call.stop.is_set()) or not self.guard():
            raise BeforeSendError("截止时间已到或已停止，尚未发送。")

    def before_send(self) -> None:
        """
        底层即将发 Enter 时调用；此后异常不能宣称未发。
        """
        with self._lock:
            self.check()
            if self._expired:
                raise BeforeSendError("等待期限已到，尚未发送。")
            self._dispatched = True

    def expire(self) -> bool:
        """
        取消尚未跨过发送点的许可，原子返回此前是否已经可能发送。
        """
        with self._lock:
            self._expired = True
            return self._dispatched


@dataclass(frozen=True)
class CommandResponse:
    """
    系统边界独立取得的券商事实；未经独立核验不能把文本提升为受理或拒绝。
    """

    status: SendStatus
    reference: ExternalOrderReference | None
    verified: bool


class CommandControl(Protocol):
    """
    唯一底层发送边界，必须在实际发送前标记 context.before_send。
    """

    def send(self, command: str, context: CommandContext, /) -> str | CommandResponse:
        """
        单次发送并返回本次回显或独立证据，禁止内部重试。
        """
        ...


def validate_order(security: Security, side: Side, quantity: int, price: Decimal) -> None:
    """
    只接受确认的普通股票身份、整数股数及有限正元限价。
    """
    if (
        not security.confirmed
        or not re.fullmatch(r"[0-9]{6}", security.code)
        or side not in (Side.BUY, Side.SELL)
        or type(quantity) is not int
        or quantity <= 0
        or not isinstance(price, Decimal)
        or not price.is_finite()
        or price <= 0
        or price % Decimal("0.01")
    ):
        raise BeforeSendError("委托证券、方向、整数股数或元限价无效。")
    try:
        table_security({"证券代码": security.code, "市场": security.exchange.value})
    except QueryError:
        raise BeforeSendError("委托证券代码与普通股票市场不一致。") from None


def submit_command(request: SubmitRequest, account_id: str, day: date) -> str:
    """
    按原请求精确生成命令，不改变数量、价格或证券代码。
    """
    validate_order(request.security, request.side, request.quantity, request.limit_price)
    if request.account_id != account_id or request.order_date != day:
        raise BeforeSendError("提交账户或原委托日与当前会话不一致。")
    return f"{request.side.value} {request.security.code} {request.limit_price:.2f} {request.quantity} -notip"


def cancel_command(request: CancelRequest, account_id: str, day: date) -> str:
    """
    当前 xiadan cancel -h 仅能精确处理当前原委托日，跨日禁止发送。
    """
    validate_order(request.security, request.side, request.quantity, request.limit_price)
    ref = request.reference
    if (
        ref.account_id != account_id
        or ref.order_date != day
        or not re.fullmatch(r"[a-zA-Z0-9_-]+", ref.contract_number)
    ):
        raise BeforeSendError("撤单需要当前原委托日、绑定账户及完整原文合同号。")
    return f"cancel -h {ref.contract_number}"


def response_evidence(
    raw: str | CommandResponse, account_id: str, day: date, expected: ExternalOrderReference | None = None
) -> SendEvidence:
    """
    只将明确回显视为线索；异常原文和可能含秘密的消息不对外回传。
    """
    if isinstance(raw, CommandResponse):
        ref = raw.reference
        valid = ref is not None and ref.account_id == account_id and ref.order_date == day
        valid = valid and bool(ref and re.fullmatch(r"[a-zA-Z0-9_-]+", ref.contract_number))
        if (
            raw.verified
            and valid
            and raw.status in (SendStatus.ACCEPTED, SendStatus.REJECTED)
            and (expected is None or ref == expected)
        ):
            return SendEvidence(raw.status, ref, "取得独立核验的券商动作证据，受理不等于成交或余量已撤。")
        return SendEvidence(SendStatus.UNKNOWN, None, "未取得可靠且身份一致的券商结果。")
    contracts = set(re.findall(r"(?:合同编号|合同号|委托编号|委托号)\s*[:：=]?\s*([a-zA-Z0-9_-]+)", raw))
    ref = ExternalOrderReference(account_id, day, next(iter(contracts))) if len(contracts) == 1 else None
    if expected is not None and ref is not None and ref != expected:
        return SendEvidence(SendStatus.UNKNOWN, None, "撤单回显合同号不一致，须独立查询核对。")
    if ref is not None and not re.search(r"失败|不足|不允许|未知命令|超时|拒绝", raw):
        return SendEvidence(SendStatus.ECHO, ref, "回显合同号仅为关联线索，等待独立查询。")
    return SendEvidence(SendStatus.UNKNOWN, ref, "命令可能已发送，结果尚未确认；须查询核对，不能自动重发。")
