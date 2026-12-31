"""
交易执行场所接缝：统一实盘终端、实时模拟撮合与历史回测撮合的协议与不可变调用钩子契约。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from tradedag.trading.models import Order, Plan, TerminalOrderEvidence


@dataclass(frozen=True)
class TerminalDispatchHooks:
    """
    不可变终端调用钩子集合；通过构造参数或单次调用参数显式传入，禁止对终端实例进行可变属性回填。

    :param permit_send: 发送前由宿主在只读事务内复核提交许可的回调，拒绝时抛出 Rejected。
    :param on_dispatch: 跨过发送点标记时触发的本地短回调，接收原单或请求标识。
    :param on_identity_failed: 终端核验发现绑定账户身份失配时触发的阻断记录回调。
    """

    permit_send: Callable[[str, Plan], None] | None = None
    on_dispatch: Callable[[str], None] | None = None
    on_identity_failed: Callable[[], None] | None = None


@dataclass(frozen=True)
class DispatchOutcome:
    """
    单次场所发单或撤单执行后的结构化返回结果。
    """

    evidence: TerminalOrderEvidence
    dispatched: bool = True


class ExecutionVenue(Protocol):
    """
    统一交易执行场所协议：抽象实盘终端与模拟撮合场所的下单、查询与撤单动作。
    """

    def send(
        self,
        order_id: str,
        plan: Plan,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        """
        向执行场所提交固定计划并返回结构化原单证据。
        """
        ...

    def query(
        self,
        order: Order,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        """
        按原单身份向执行场所查询最新委托及成交证据。
        """
        ...

    def cancel(
        self,
        order: Order,
        deadline: datetime,
        *,
        hooks: TerminalDispatchHooks | None = None,
    ) -> TerminalOrderEvidence:
        """
        向执行场所发起单次撤单请求并返回结构化证据。
        """
        ...


__all__ = [
    "DispatchOutcome",
    "ExecutionVenue",
    "TerminalDispatchHooks",
]
