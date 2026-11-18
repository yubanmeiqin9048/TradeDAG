"""
新格式恢复、人工证据、外部归属与独立自动授权合同。
"""

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from contracts.common import Security, Side
from contracts.core import QueryObservation, TaskProgress
from contracts.errors import RequestConflict
from contracts.market_rules import Board
from contracts.terminal import ExternalOrderReference, FillEvidence


class ReconciliationStatus(StrEnum):
    """
    核对成功不代表恢复交易授权；失败也须可靠保存审计。
    """

    PASSED = "passed"
    FAILED = "failed"


@dataclass(frozen=True)
class SideAuthorization:
    """
    每侧独立授权代次、确认股池与配置版本；重启关闭但保留原确认依据。
    """

    enabled: bool = False
    generation: int = 0
    confirmed_pools: tuple[tuple[str, int], ...] = ()
    scopes: tuple[tuple[str, str | None, int], ...] = ()

    def generation_for(self, pool_id: str, combination_id: str | None = None) -> int | None:
        """
        返回当前作用范围的授权代次；历史确认记录不授予权限。
        """
        if not self.enabled:
            return None
        return next(
            (generation for pool, combo, generation in self.scopes if (pool, combo) == (pool_id, combination_id)), None
        )


@dataclass(frozen=True)
class AutomaticAuthorization:
    """
    自动买入和卖出独立，人工核对及 resume 均不能启用。
    """

    buy: SideAuthorization = SideAuthorization()
    sell: SideAuthorization = SideAuthorization()


@dataclass(frozen=True)
class AccountQueryScope:
    """
    当前已确认证券及板块供独立账户查询验收，不从代码猜测市场。
    """

    security: Security
    board: Board


@dataclass(frozen=True)
class ReconciledFill:
    """
    保留人工核对 HTTP 的逐笔字段；trading_date 是实际成交日。
    """

    trade_id: str
    trading_date: date
    quantity: int
    amount_yuan: Decimal
    fee_yuan: Decimal


@dataclass(frozen=True)
class ManualReconciliation:
    """
    原单人工终态核对；日期为原委托日，金额为元，pool_quantity 为核后股池股数。
    """

    request_id: str
    order_id: str
    contract_no: str
    trading_date: date
    final_status: str
    filled_quantity: int
    filled_amount_yuan: Decimal
    filled_fee_yuan: Decimal
    pool_id: str
    pool_quantity: int
    source: str
    fills: tuple[ReconciledFill, ...]


@dataclass(frozen=True)
class ExternalFill:
    """
    人工外部归属声明，字段沿用 HTTP；只能声明 account_external，不形成股池份额。
    """

    stock_code: str
    original_order_date: date
    trading_date: date
    contract_no: str
    trade_id: str
    side: Side
    quantity: int
    amount_yuan: Decimal
    fee_yuan: Decimal
    ownership: str = "account_external"


@dataclass(frozen=True)
class ExternalReconciliation:
    """
    日常外部核对范围必须完整覆盖首次边界至当前北京日期。
    """

    request_id: str
    stock_code: str
    history_start: date
    history_end: date
    source: str
    external_fills: tuple[ExternalFill, ...]


@dataclass(frozen=True)
class ResumeRequest:
    """
    只解除明确 account、stock:代码或 sell:股池:代码范围，不发送且不开自动开关。
    """

    request_id: str
    scope: str


@dataclass(frozen=True)
class RecoveryDifference:
    """
    新格式可靠恢复副本的差异身份；文件保护与副本选择由维护层负责。
    original_task 仅供可靠副本中缺失原单的精确身份与计划核对，不作为重新发送授权。
    """

    table: str
    identity: tuple[str, ...]
    security: Security | None
    original_fills: tuple[FillEvidence, ...] = ()
    order_id: str | None = None
    reference: ExternalOrderReference | None = None
    original_task: TaskProgress | None = None


@dataclass(frozen=True)
class RecoverySource:
    """
    新格式可信副本元数据，不接受旧格式备份。
    preserved_id 是当前数据目录内私有现场副本的相对路径；账户身份不得由后来查询覆盖。
    """

    recovery_id: str
    instance_id: str
    database_version: int
    backup_created_at: datetime
    history_start: date
    differences: tuple[RecoveryDifference, ...]
    trusted: bool
    status: ReconciliationStatus = ReconciliationStatus.FAILED
    account_id: str = ""
    preserved_id: str = ""


@dataclass(frozen=True)
class RecoveryCatchUp:
    """
    新格式恢复补核请求；confirmed_differences 保持原 HTTP 身份数组的语义。
    """

    request_id: str
    recovery_id: str
    confirmed_differences: tuple[tuple[str, ...], ...]
    source: str
    external_fills: tuple[ExternalFill, ...] = ()


ReconciliationRequest = ManualReconciliation | ExternalReconciliation | ResumeRequest | RecoveryCatchUp


@dataclass(frozen=True)
class ReconciliationAudit:
    """
    同请求同规范化 payload 返回原成功或失败；同标识不同 payload 必须冲突。
    """

    request: ReconciliationRequest
    scope: str
    status: ReconciliationStatus
    message: str
    created_at: datetime
    observation: QueryObservation | None = None


@dataclass(frozen=True)
class ExternalBoundary:
    """
    首次观察固定的历史边界、可信性与已反映成交，后来的完整查询不能升级。
    """

    history_start: date
    captured_at: datetime
    trusted: bool
    reflected_fills: tuple[FillEvidence, ...]


@dataclass(frozen=True)
class AccountQuantity:
    """
    最新 observed、已证明 expected 和未归属股池 external 为整数股，互不替代。
    """

    security: Security
    observed_quantity: int
    expected_quantity: int
    external_quantity: int
    sellable_quantity: int
    observed_at: datetime
    initial_external_quantity: int


@dataclass(frozen=True)
class RecoveryState:
    """
    与交易账本共同提交的类型化恢复事实，unresolved 只能经逐笔核对显式清除。
    """

    account_id: str = ""
    authorization: AutomaticAuthorization = AutomaticAuthorization()
    boundary: ExternalBoundary | None = None
    quantities: tuple[AccountQuantity, ...] = ()
    system_fills: tuple[FillEvidence, ...] = ()
    external_fills: tuple[FillEvidence, ...] = ()
    unresolved_stocks: tuple[Security, ...] = ()
    observations: tuple[QueryObservation, ...] = ()
    audits: tuple[ReconciliationAudit, ...] = ()
    sources: tuple[RecoverySource, ...] = ()
    query_scopes: tuple[AccountQueryScope, ...] = ()


def validate_recovery_facts(state: RecoveryState, previous: RecoveryState) -> None:
    """
    持久边界、已核验成交及审计只可追加，不能通过直接写入删除可靠事实。
    """
    if (
        previous.account_id
        and state.account_id != previous.account_id
        or previous.boundary is not None
        and state.boundary != previous.boundary
        or state.system_fills[: len(previous.system_fills)] != previous.system_fills
        or state.external_fills[: len(previous.external_fills)] != previous.external_fills
        or state.observations[: len(previous.observations)] != previous.observations
        or state.audits[: len(previous.audits)] != previous.audits
        or len({item.request.request_id for item in state.audits}) != len(state.audits)
    ):
        raise RequestConflict("已保存账户、首次边界、核验成交或核对审计不可改写。")
    quantities = {item.security: item for item in state.quantities}
    if len(quantities) != len(state.quantities) or any(
        item.security not in quantities
        or quantities[item.security].initial_external_quantity != item.initial_external_quantity
        for item in previous.quantities
    ):
        raise RequestConflict("首次外部数量与证券记录不可抹除或改写。")
    sources = {item.recovery_id: item for item in state.sources}
    if any(
        item.recovery_id not in sources or replace(sources[item.recovery_id], status=item.status) != item
        for item in previous.sources
    ):
        raise RequestConflict("可信恢复来源及差异身份不可改写。")
