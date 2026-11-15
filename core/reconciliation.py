"""
精确关联外部委托、成交去重和核算编排；全部修改由调用方共同提交。
"""

from dataclasses import replace
from decimal import Decimal

from contracts.common import Side
from contracts.core import TaskProgress, TaskStatus
from contracts.errors import ContractViolation
from contracts.portfolio import Ledger, Portfolio
from contracts.terminal import FillEvidence, QueryResult


def reconcile_ledger(
    task: TaskProgress, result: QueryResult, ledger: Ledger, portfolio: Portfolio
) -> tuple[TaskProgress, Ledger]:
    """
    仅按原委托日和准确合同号关联，校验全体证据后计算新的账本与进度。
    """
    assert task.plan is not None and task.order_id is not None
    reference = task.send_evidence.reference if task.send_evidence is not None else None
    if reference is None or not result.complete:
        return replace(
            task, status=TaskStatus.REVIEW_REQUIRED, message="委托身份或查询覆盖不足，保留预占待核对。"
        ), ledger
    if result.account_id != reference.account_id or result.order_date != reference.order_date:
        raise ContractViolation("查询账户或原委托日与已保存身份不一致。")
    orders = tuple(item for item in result.orders if item.reference == reference)
    if not orders:
        return replace(
            task, status=TaskStatus.REVIEW_REQUIRED, message="查询无目标记录，不证明未发送，保留预占。"
        ), ledger
    order = orders[0]
    if any(item != order for item in orders) or (
        order.security != task.plan.security
        or order.side != Side.BUY
        or order.quantity != task.plan.quantity
        or order.limit_price != task.plan.limit_price
        or not order.filled_amount.is_finite()
        or order.filled_amount < 0
        or not 0 <= order.filled_quantity <= task.plan.quantity
        or (order.full_fill and order.filled_quantity != task.plan.quantity)
    ):
        raise ContractViolation("外部委托身份、原数量、限价或累计成交存在冲突。")
    # 成交编号在同一账户成交日内防重，合同号不能替代成交身份。
    known = {(item.reference.account_id, item.fill_date, item.fill_id): item for item in ledger.fills}
    fresh: list[FillEvidence] = []
    for fill in result.fills:
        if fill.reference != reference:
            continue
        if (
            fill.security != task.plan.security
            or fill.side != Side.BUY
            or not fill.fill_id
            or fill.fill_date < reference.order_date
            or type(fill.quantity) is not int
            or fill.quantity <= 0
            or not fill.amount.is_finite()
            or fill.amount <= 0
            or fill.fee is None
            or not fill.fee.is_finite()
            or fill.fee < 0
        ):
            raise ContractViolation("成交身份、数量、金额或实际费用无效，不能核算。")
        key = (reference.account_id, fill.fill_date, fill.fill_id)
        previous = known.get(key)
        if previous is not None:
            if previous != fill:
                raise ContractViolation("同一成交身份的重复证据冲突，禁止覆盖账本。")
        else:
            known[key] = fill
            fresh.append(fill)
    all_fills = tuple(item for item in known.values() if item.reference == reference)
    if (
        sum(item.quantity for item in all_fills) != order.filled_quantity
        or sum((item.amount for item in all_fills), Decimal(0)) != order.filled_amount
    ):
        raise ContractViolation("逐笔成交与原单累计数量或金额不一致，不能完成核算。")
    for fill in fresh:
        ledger = portfolio.account_fill(ledger, task.plan, task.order_id, fill)
        ledger = replace(ledger, fills=(*ledger.fills, fill))
    status = TaskStatus.COMPLETED if order.full_fill else TaskStatus.AWAITING_FILLS
    return replace(task, status=status, message=""), ledger
