"""
P06 同轮收拢、固定计划、可靠发送及结构化原单核对的输入输出，不定义撮合行为。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Annotated, Literal, Protocol

from pydantic import Field

from .common import PositionKey, Side
from .ledger import AccountSnapshot, FeeRule
from .workflows import TradeRule


@dataclass(frozen=True)
class Intent:
    """
    同轮成功路径的有序意图；源节点、原结果与最早期限随意图传递。
    """

    intent_id: str
    result_id: str
    node_id: str
    sequence: int
    position: PositionKey
    side: Side
    rule: TradeRule
    deadline: datetime


@dataclass(frozen=True)
class Batch:
    """
    一图一轮的全部成功交易路径，在收拢完成后一次进入账户规划。
    plan_seconds 从计划生成时起算，不能延长意图传入的绝对截止时点。
    """

    batch_id: str
    workflow_id: str
    run_id: str
    intents: tuple[Intent, ...]
    plan_seconds: int = 60


@dataclass(frozen=True)
class Plan:
    """
    确认对象为固定计划，不接受确认时改价、缩量或改主节点。
    """

    plan_id: str
    batch_id: str
    intent_ids: tuple[str, ...]
    main_node_id: str
    position: PositionKey
    side: Side
    limit_price: Decimal
    shares: int
    estimated_fee: Decimal
    fee_rule: FeeRule
    rule: TradeRule
    input_ids: tuple[str, ...]
    deadline: datetime
    status: Literal["pending", "authorized", "invalid", "submitted"]
    reason: str | None


@dataclass(frozen=True)
class PlanBlocker:
    """
    阻止固定计划生成的具体有效计划或未决原单，供查询与页面跳转。
    """

    kind: Literal["plan", "order"]
    id: Annotated[str, Field(description="阻挡计划或原单的稳定身份")]


@dataclass(frozen=True)
class PlanDecision:
    """
    一轮交易意图是否生成计划的固定记录；失败原因与阻挡身份在接纳事务内保存。
    """

    batch_id: str
    intent_id: str
    node_id: str
    position: PositionKey
    side: Side
    reason: str
    problem_code: str | None
    blocker: PlanBlocker | None
    plan_id: str | None


@dataclass(frozen=True)
class PlanCancellation:
    """
    取消固定计划的稳定结果；可能已发送时必须定位已有原单，不能表达为撤销成功。
    """

    plan_id: Annotated[str, Field(description="被取消的固定计划身份")]
    outcome: Annotated[
        Literal["cancelled", "already_cancelled", "possibly_sent"],
        Field(description="本次取消事务的裁决结果"),
    ]
    order_id: Annotated[
        str | None,
        Field(description="计划已经固定原单时的原单身份；尚未生成原单时为空"),
    ]
    reason: Annotated[str, Field(description="结果原因；重复请求沿用首次取消或既有失效原因")]


@dataclass(frozen=True)
class Order:
    """
    本地原单身份在发送前固定；发送认知、受理、终结和撤单分别表达。
    """

    order_id: str
    plan_id: str
    external_order_id: str | None
    send_state: Literal["not_sent", "possibly_sent", "terminal_received"]
    acceptance: Literal["unknown", "accepted", "rejected"]
    termination: Literal["unknown", "open", "filled", "remainder_cancelled", "rejected", "not_sent"]
    cancel_state: Literal["none", "requested", "unknown", "confirmed", "rejected"]
    filled_shares: int
    filled_amount: Decimal
    calculated_fee: Decimal
    reconciliation: Literal["tracking", "needs_evidence", "reconciled"]


@dataclass(frozen=True)
class Fill:
    """
    成交证据的 fill_id 是凭证上的券商成交编号原文，保留前导零。
    """

    fill_id: Annotated[str, Field(description="券商成交编号原文，保留前导零")]
    order_id: str
    external_order_id: str
    trading_date: date
    shares: int
    amount: Decimal


@dataclass(frozen=True)
class BookedFill(Fill):
    """
    已入账成交：fill_id 为稳定本地身份；broker_fill_id 为原始券商编号，旧记录可能未保存。
    """

    fill_id: Annotated[str, Field(description="已入账成交的稳定本地身份")]
    broker_fill_id: Annotated[str | None, Field(description="券商凭证上的成交编号原文")] = None


@dataclass(frozen=True)
class OrderEvidence:
    """
    一次可追查的原单证据。只有已证实的状态/成交可用于释放或记账，不接受费用补证。
    """

    evidence_id: str
    order_id: str
    external_order_id: str | None
    observed_at: datetime
    trading_date: date
    source_reference: str
    fact: Literal["not_sent", "terminal_received", "accepted", "rejected", "filled", "remainder_cancelled", "unknown"]
    cumulative_shares: int | None
    cancelled_shares: int | None
    fills: tuple[Fill, ...]
    # 有券商累计金额时按元核验，不用委托限价反推。
    cumulative_amount: Annotated[
        Decimal | None, Field(description="与累计股数对应的券商累计成交金额（元）；未知留空")
    ] = None


class Execution(Protocol):
    """
    P04 将已收拢批次交 P06；暂停/关闭授权在工作流控制事务内使未发计划失效。
    """

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]: ...
    def decisions(self, batch_id: str) -> tuple[PlanDecision, ...]: ...
    def invalidate_unsent(self, tx: Connection, workflow_id: str, reason: str) -> None: ...


class TradingTerminal(Protocol):
    """
    注入的终端边界；不能假设终端幂等。所有调用均在数据库事务外，有限期限。
    """

    def account(self, deadline: datetime) -> AccountSnapshot: ...
    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence: ...
    def query(self, order: Order, deadline: datetime) -> OrderEvidence: ...
    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence: ...
