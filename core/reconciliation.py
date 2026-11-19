"""
精确关联外部委托、校验累计与逐笔、推进原单事实；调用方共同提交核算。
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from contracts.common import Security, Side
from contracts.core import OrderProgress, OrderState, TaskProgress, TaskStatus
from contracts.errors import ContractViolation
from contracts.portfolio import Ledger, Portfolio, TradingPause
from contracts.recovery import AccountQuantity, ExternalBoundary, RecoveryState
from contracts.terminal import (
    EvidenceKind,
    ExternalOrderReference,
    FillEvidence,
    OrderEvidence,
    OrderStatus,
    QueryRequest,
    QueryResult,
)

BEIJING = timezone(timedelta(hours=8))


def account_prepared_orders(
    ledger: Ledger,
    prepared: tuple[tuple[OrderProgress, tuple[FillEvidence, ...]], ...],
    portfolio: Portfolio,
    now: datetime,
) -> Ledger:
    """
    查询与人工核对共用成交核算及终态释放，保留 #49 的卖出 lot 分配和原单暂停。
    """
    for order, fills in prepared:
        for fill in fills:
            ledger = portfolio.account_fill(ledger, order.plan, order.order_id, fill)
            ledger = replace(ledger, fills=(*ledger.fills, fill))
        if order.status != TaskStatus.COMPLETED:
            continue
        ledger = replace(
            ledger,
            reservations=tuple(item for item in ledger.reservations if item.order_id != order.order_id),
            sell_reservations=tuple(item for item in ledger.sell_reservations if item.order_id != order.order_id),
            pauses=tuple(item for item in ledger.pauses if item.order_id != order.order_id),
        )
        if order.side == Side.SELL and order.state in (OrderState.CANCELLED_REMAINING, OrderState.REJECTED):
            if not any(
                item.security == order.plan.security and item.pool_id == order.plan.context.pool_id and item.sell_only
                for item in ledger.pauses
            ):
                ledger = replace(
                    ledger,
                    pauses=(
                        *ledger.pauses,
                        TradingPause(
                            order.plan.security,
                            order.plan.context.pool_id,
                            "卖单已拒绝或已撤余量，须人工按原单恢复卖出。",
                            now,
                            True,
                        ),
                    ),
                )
            if not any(item.security == order.plan.security for item in ledger.sell_reservations):
                ledger = replace(
                    ledger,
                    pauses=tuple(
                        item
                        for item in ledger.pauses
                        if not (
                            item.security == order.plan.security
                            and item.pool_id is None
                            and item.order_id == order.order_id
                        )
                    ),
                )
    return ledger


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


def validate_external_fill(fill: FillEvidence, account_id: str, today: date) -> None:
    """
    外部逐笔必须有真实账户、方向、原引用、成交日与金额实际费用，不能按净额认领。
    """
    if (
        fill.reference.account_id != account_id
        or not fill.reference.contract_number
        or not fill.fill_id
        or fill.side not in (Side.BUY, Side.SELL)
        or not fill.reference.order_date <= fill.fill_date <= today
        or type(fill.quantity) is not int
        or fill.quantity <= 0
        or not _money(fill.amount, positive=True)
        or fill.fee is None
        or not _money(fill.fee)
    ):
        raise ContractViolation("外部成交账户、身份、方向、日期、股数、金额或实际费用无效。")


def history_covers(result: QueryResult, start: date, end: date) -> bool:
    """
    完整实际历史须覆盖原边界至今日，当前完整性不能代替历史范围。
    """
    history = result.history
    return bool(
        history is not None
        and history.complete
        and history.requested_start <= start
        and history.requested_end >= end
        and history.covered_start is not None
        and history.covered_end is not None
        and history.covered_start <= start
        and history.covered_end >= end
    )


def history_covers_request(result: QueryResult, request: QueryRequest, start: date, end: date) -> bool:
    """
    实际历史须覆盖目标日期，且实际请求范围满足查询声明的历史起止；当日四类完整不能替代。
    """
    history = result.history
    return bool(
        history is not None
        and history_covers(result, start, end)
        and request.history_start is not None
        and request.history_end is not None
        and history.requested_start <= request.history_start
        and history.requested_end >= request.history_end
    )


def observe_account(
    state: RecoveryState,
    ledger: Ledger,
    result: QueryResult,
    now: datetime,
    *,
    reliable: bool = True,
    tasks: tuple[TaskProgress, ...] = (),
) -> RecoveryState:
    """
    锁存首次可信性和已观察差异；总量回到一致或后续完整历史都不能删除早前风险。
    """
    if state.account_id and state.account_id != result.account_id:
        raise ContractViolation("账户观察与固定恢复账户不一致。")
    today = now.astimezone(BEIJING).date()
    boundary = state.boundary
    quantities = {item.security: item for item in state.quantities}
    positions = {item.security: item for item in result.positions}
    owned = {
        security: sum(item.quantity for item in ledger.holdings if item.security == security)
        for security in {item.security for item in ledger.holdings}
    }
    unresolved = set(state.unresolved_stocks)
    unresolved.update(unresolved_order_securities(state, result, today, tasks, reliable=reliable))
    known_fills = {
        (fill.reference.account_id, fill.fill_date, fill.fill_id): fill
        for fill in (*ledger.fills, *state.system_fills, *state.external_fills)
    }
    if state.boundary is not None:
        known_fills.update(
            ((fill.reference.account_id, fill.fill_date, fill.fill_id), fill) for fill in state.boundary.reflected_fills
        )
    for fill in result.fills:
        if known_fills.get((fill.reference.account_id, fill.fill_date, fill.fill_id)) != fill:
            unresolved.add(fill.security)
    system = list(state.system_fills)
    reflected: tuple[FillEvidence, ...] = ()
    if boundary is None:
        trusted = reliable and not ledger.fills and not ledger.holdings and history_covers(result, today, today)
        reflected_valid = reliable
        try:
            for fill in result.fills:
                validate_external_fill(fill, result.account_id, today)
            keys = {(fill.reference.account_id, fill.fill_date, fill.fill_id) for fill in result.fills}
            trusted = trusted and len(keys) == len(result.fills)
            reflected_valid = reflected_valid and len(keys) == len(result.fills)
        except ContractViolation:
            trusted = False
            reflected_valid = False
        reflected = result.fills if reflected_valid else ()
        boundary = ExternalBoundary(today, now, trusted, reflected)
        system = list(ledger.fills)
    for security in (
        set(quantities) | set(positions) | set(owned) | {item.security for item in (*result.orders, *result.fills)}
    ):
        position = positions.get(security)
        observed = position.quantity if position else 0
        if type(observed) is not int or observed < 0:
            unresolved.add(security)
            continue
        current = quantities.get(security)
        if current is None:
            initial = max(0, observed - owned.get(security, 0)) if state.boundary is None else 0
            current = AccountQuantity(
                security,
                observed,
                (owned.get(security, 0) + initial) if state.boundary is None else 0,
                initial,
                position.sellable_quantity if position else 0,
                now,
                initial,
            )
        quantities[security] = replace(
            current,
            observed_quantity=observed,
            sellable_quantity=position.sellable_quantity if position else 0,
            observed_at=now,
        )
    known_system = {(item.reference.account_id, item.fill_date, item.fill_id): item for item in system}
    reflected_keys = {
        (item.reference.account_id, item.fill_date, item.fill_id): item for item in boundary.reflected_fills
    }
    for fill in ledger.fills:
        key = (fill.reference.account_id, fill.fill_date, fill.fill_id)
        if key in known_system:
            if known_system[key] != fill:
                raise ContractViolation("已核算系统成交身份冲突。")
            continue
        if key in reflected_keys:
            if reflected_keys[key] != fill:
                raise ContractViolation("首次已反映成交身份被改写。")
        else:
            current = quantities[fill.security]
            quantities[fill.security] = replace(
                current,
                expected_quantity=current.expected_quantity
                + (fill.quantity if fill.side == Side.BUY else -fill.quantity),
            )
        known_system[key] = fill
        system.append(fill)
    for security, current in quantities.items():
        if current.observed_quantity != current.expected_quantity or current.observed_quantity < owned.get(security, 0):
            unresolved.add(security)
    return replace(
        state,
        account_id=result.account_id,
        boundary=boundary,
        quantities=tuple(quantities[key] for key in sorted(quantities, key=lambda item: (item.exchange, item.code))),
        system_fills=tuple(system),
        unresolved_stocks=tuple(sorted(unresolved, key=lambda item: (item.exchange, item.code))),
    )


def unresolved_order_securities(
    state: RecoveryState,
    result: QueryResult,
    today: date,
    tasks: tuple[TaskProgress, ...] = (),
    *,
    reliable: bool = True,
) -> set[Security]:
    """
    有序可信观察不可回退或改写终态；同次重复引用须完全一致，空查询不重置原证据。
    外部原单消失不证明终结；历史跨日必须完整且保留精确原引用与累计逐笔证明。
    """
    queries = tuple(
        (
            item.result,
            not item.error and validate_query(item.result, item.request, result.account_id, item.observed_at),
        )
        for item in state.observations
        if item.result is not None
    ) + ((result, reliable),)
    observed = []
    pending = set()
    previous_by_reference: dict[ExternalOrderReference, OrderEvidence] = {}
    for query, query_reliable in queries:
        current_by_reference: dict[ExternalOrderReference, OrderEvidence] = {}
        for evidence in query.orders:
            observed.append(evidence)
            duplicate = current_by_reference.get(evidence.reference)
            if duplicate is not None and duplicate != evidence:
                pending.update((duplicate.security, evidence.security))
            else:
                current_by_reference[evidence.reference] = evidence
        for evidence in current_by_reference.values():
            if not query_reliable or (
                evidence.reference.order_date < query.order_date
                and not history_covers(query, evidence.reference.order_date, query.order_date)
            ):
                continue
            previous = previous_by_reference.get(evidence.reference)
            if previous is not None and (
                evidence.filled_quantity < previous.filled_quantity
                or evidence.filled_amount < previous.filled_amount
                or (
                    previous.full_fill
                    or previous.status in (OrderStatus.FILLED, OrderStatus.REJECTED, OrderStatus.CANCELLED)
                )
                and evidence != previous
            ):
                pending.update((evidence.security, previous.security))
            previous_by_reference[evidence.reference] = evidence
    system_orders = tuple(order for task in tasks for order in task.orders)
    for original in observed:
        related = tuple(
            order
            for order in system_orders
            if (order.reconciled_reference or (order.send_evidence.reference if order.send_evidence else None))
            == original.reference
        )
        if related:
            current = tuple(item for item in result.orders if item.reference == original.reference)
            for order in related:
                identity = (order.plan.security, order.side, order.plan.quantity, order.plan.limit_price)
                previous = order.order_evidence
                if any(
                    (item.security, item.side, item.quantity, item.limit_price) != identity
                    for item in (original, *current)
                ) or any(
                    previous is not None
                    and (
                        item.filled_quantity < previous.filled_quantity
                        or item.filled_amount < previous.filled_amount
                        or order.state in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED_REMAINING)
                        and item != previous
                    )
                    for item in current
                ):
                    pending.update((original.security, order.plan.security, *(item.security for item in current)))
            continue
        matches = tuple(item for item in result.orders if item.reference == original.reference)
        current = matches[0] if matches else None
        if current is None or any(item != current for item in matches):
            pending.add(original.security)
            continue
        fills = tuple(dict.fromkeys(item for item in result.fills if item.reference == original.reference))
        final = (
            current.reference.account_id == result.account_id
            and bool(current.reference.contract_number)
            and current.security == original.security
            and current.side == original.side
            and current.quantity == original.quantity
            and current.limit_price == original.limit_price
            and type(current.quantity) is int
            and current.quantity > 0
            and type(current.filled_quantity) is int
            and 0 <= current.filled_quantity <= current.quantity
            and _money(current.limit_price, positive=True)
            and _money(current.filled_amount)
            and current.filled_quantity == sum(fill.quantity for fill in fills)
            and current.filled_amount == sum((fill.amount for fill in fills), Decimal(0))
            and (
                current.status == OrderStatus.FILLED
                and current.filled_quantity == current.quantity
                or current.full_fill
                and current.filled_quantity == current.quantity
                or current.status == OrderStatus.REJECTED
                and current.filled_quantity == 0
                or current.status == OrderStatus.CANCELLED
                and current.cancelled_quantity == current.quantity - current.filled_quantity
            )
            and original.reference.order_date <= today
            and (original.reference.order_date == today or history_covers(result, original.reference.order_date, today))
        )
        try:
            for fill in fills:
                validate_external_fill(fill, result.account_id, today)
        except ContractViolation:
            final = False
        if not final:
            pending.add(original.security)
    return pending


def prepare_order(
    order: OrderProgress,
    result: QueryResult,
    ledger: Ledger,
    account_id: str,
    trading_date: date,
) -> tuple[OrderProgress, tuple[FillEvidence, ...]]:
    """
    按账户、原日及原文合同关联；跨日原单必须由实际历史覆盖，人工证据不能替代。
    """
    reference = order.reconciled_reference or (order.send_evidence.reference if order.send_evidence else None)
    unknown = replace(order, status=TaskStatus.REVIEW_REQUIRED, message="原单身份、明细或历史覆盖不足，保留预占。")
    if (
        reference is None
        or not reference.contract_number
        or reference.account_id != account_id
        or (reference.order_date != order.plan.context.trading_date)
    ):
        return replace(
            unknown,
            state=OrderState.UNKNOWN if order.state in (OrderState.PENDING, OrderState.SUBMITTING) else order.state,
        ), ()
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
