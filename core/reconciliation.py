"""
精确关联外部委托、校验累计与逐笔、推进原单事实；调用方共同提交核算。
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from contracts.common import Side
from contracts.core import OrderProgress, OrderState, TaskStatus
from contracts.errors import ContractViolation
from contracts.portfolio import Ledger
from contracts.terminal import EvidenceKind, FillEvidence, OrderStatus, QueryRequest, QueryResult

BEIJING = timezone(timedelta(hours=8))


def validate_query(result: QueryResult, request: QueryRequest, account_id: str, now: datetime) -> bool:
    """
    当前四类各自验证日期、五秒闭区间与集合完整性；历史另按原单范围判断。
    """

    def fresh(start: datetime, end: datetime) -> bool:
        return (
            start.utcoffset() is not None
            and end.utcoffset() is not None
            and start.astimezone(BEIJING).date() == request.trading_date
            and end.astimezone(BEIJING).date() == request.trading_date
            and 0 <= (now - start).total_seconds() <= 5
            and 0 <= (end - start).total_seconds() <= 5
            and end <= now
        )

    account = result.account
    return not (
        result.account_id != account_id
        or result.order_date != request.trading_date
        or not result.complete
        or account is None
        or not account.complete
        or account.account_id != account_id
        or account.trading_date != request.trading_date
        or account.available_cash is None
        or not account.available_cash.is_finite()
        or account.available_cash < 0
        or not fresh(account.started_at, account.completed_at)
        or len(result.coverage) != len(EvidenceKind)
        or {item.kind for item in result.coverage} != set(EvidenceKind)
        or any(
            not item.complete
            or item.trading_date != request.trading_date
            or not fresh(item.started_at, item.completed_at)
            for item in result.coverage
        )
        or len({item.security for item in result.positions}) != len(result.positions)
        or any(
            type(item.quantity) is not int
            or type(item.sellable_quantity) is not int
            or not 0 <= item.sellable_quantity <= item.quantity
            for item in result.positions
        )
    )


def _money(value: Decimal, *, positive: bool = False) -> bool:
    return value.is_finite() and (value > 0 if positive else value >= 0) and value % Decimal("0.01") == 0


def validate_fill_set(result: QueryResult, ledger: Ledger) -> None:
    """
    先验证本次所有成交身份碰撞，含跨原单碰撞；本次一致重复只保留一次。
    """
    known = {(item.reference.account_id, item.fill_date, item.fill_id): item for item in ledger.fills}
    for fill in result.fills:
        key = (fill.reference.account_id, fill.fill_date, fill.fill_id)
        previous = known.get(key)
        if previous is not None and previous != fill:
            raise ContractViolation("同一账户、实际成交日及成交编号的证据冲突，禁止覆盖。")
        known[key] = fill


def prepare_order(
    order: OrderProgress,
    result: QueryResult,
    ledger: Ledger,
    account_id: str,
    trading_date: date,
) -> tuple[OrderProgress, tuple[FillEvidence, ...]]:
    """
    按账户、原日及原文合同关联；方向校验和限价规则同时支持买卖。
    """
    reference = order.send_evidence.reference if order.send_evidence else None
    unknown = replace(order, status=TaskStatus.REVIEW_REQUIRED, message="原单身份、明细或历史覆盖不足，保留预占。")
    if (
        reference is None
        or not reference.contract_number
        or reference.account_id != account_id
        or (reference.order_date != order.plan.context.trading_date)
    ):
        return replace(unknown, state=OrderState.UNKNOWN), ()
    if reference.order_date < trading_date:
        history = result.history
        if (
            history is None
            or not history.complete
            or history.covered_start is None
            or history.covered_end is None
            or history.requested_start > reference.order_date
            or history.requested_end < trading_date
            or history.covered_start > reference.order_date
            or history.covered_end < trading_date
        ):
            return unknown, ()
    orders = tuple(item for item in result.orders if item.reference == reference)
    if not orders:
        return unknown, ()
    evidence = orders[0]
    if any(item != evidence for item in orders) or (
        evidence.security != order.plan.security
        or evidence.side != order.side
        or type(evidence.quantity) is not int
        or evidence.quantity != order.plan.quantity
        or evidence.limit_price != order.plan.limit_price
        or not _money(evidence.limit_price, positive=True)
        or type(evidence.filled_quantity) is not int
        or not 0 <= evidence.filled_quantity <= evidence.quantity
        or not _money(evidence.filled_amount)
        or type(evidence.cancelled_quantity) is not int
        or not 0 <= evidence.cancelled_quantity <= evidence.quantity - evidence.filled_quantity
        or evidence.full_fill
        and evidence.filled_quantity != evidence.quantity
        or evidence.full_fill
        and evidence.status in (OrderStatus.REJECTED, OrderStatus.CANCELLED)
        or evidence.status == OrderStatus.FILLED
        and evidence.filled_quantity != evidence.quantity
        or evidence.status == OrderStatus.REJECTED
        and (evidence.filled_quantity or evidence.cancelled_quantity)
        or evidence.status == OrderStatus.CANCELLED
        and evidence.cancelled_quantity != evidence.quantity - evidence.filled_quantity
        or evidence.status not in (OrderStatus.CANCELLED, OrderStatus.UNKNOWN)
        and evidence.cancelled_quantity
        or evidence.status == OrderStatus.PARTIALLY_FILLED
        and not 0 < evidence.filled_quantity < evidence.quantity
        or evidence.status == OrderStatus.ACCEPTED
        and evidence.filled_quantity
    ):
        raise ContractViolation("外部委托身份、原数量、限价、状态或累计成交冲突。")
    known = {(item.reference.account_id, item.fill_date, item.fill_id): item for item in ledger.fills}
    fresh = []
    for fill in result.fills:
        if fill.reference != reference:
            continue
        if (
            fill.security != order.plan.security
            or fill.side != order.side
            or not fill.fill_id
            or not reference.order_date <= fill.fill_date <= trading_date
            or type(fill.quantity) is not int
            or fill.quantity <= 0
            or not _money(fill.amount, positive=True)
            or fill.fee is None
            or not _money(fill.fee)
            or order.side == Side.BUY
            and fill.amount > order.plan.limit_price * fill.quantity
            or order.side == Side.SELL
            and fill.amount < order.plan.limit_price * fill.quantity
        ):
            raise ContractViolation("成交身份、日期、数量、限价、金额或实际费用无效。")
        key = (reference.account_id, fill.fill_date, fill.fill_id)
        previous = known.get(key)
        if previous is not None and previous != fill:
            raise ContractViolation("同一成交身份的重复证据冲突。")
        if previous is None:
            known[key] = fill
            fresh.append(fill)
    fills = tuple(item for item in known.values() if item.reference == reference)
    if sum(item.quantity for item in fills) != evidence.filled_quantity or (
        sum((item.amount for item in fills), Decimal(0)) != evidence.filled_amount
    ):
        raise ContractViolation("累计成交与完整逐笔明细不一致，不能核算或释放预占。")
    if order.order_evidence is not None:
        previous = order.order_evidence
        if (
            evidence.filled_quantity < previous.filled_quantity
            or evidence.filled_amount < previous.filled_amount
            or (
                order.state in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED_REMAINING)
                and evidence != previous
            )
        ):
            raise ContractViolation("已确认原单终态或累计成交不可倒退或改写。")
    state = (
        OrderState.FILLED
        if evidence.full_fill or evidence.status == OrderStatus.FILLED
        else OrderState.CANCELLED_REMAINING
        if evidence.status == OrderStatus.CANCELLED
        else OrderState.REJECTED
        if evidence.status == OrderStatus.REJECTED
        else OrderState.PARTIAL
        if evidence.filled_quantity
        else OrderState.ACCEPTED
        if evidence.status == OrderStatus.ACCEPTED
        else order.state
    )
    terminal = state in (OrderState.FILLED, OrderState.CANCELLED_REMAINING, OrderState.REJECTED)
    return replace(
        order,
        state=state,
        order_evidence=evidence,
        status=TaskStatus.COMPLETED if terminal else TaskStatus.AWAITING_FILLS,
        message="",
    ), tuple(fresh)
