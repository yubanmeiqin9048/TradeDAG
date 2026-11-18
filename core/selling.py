"""
卖出检查的事务与发送编排；复用共享查询、验收、发送闸门及委托核对。
"""

from dataclasses import replace
from datetime import timedelta, timezone
from typing import TYPE_CHECKING

from contracts.common import Deadline, Security, Side, current_deadline
from contracts.core import (
    OrderProgress,
    OrderState,
    QueryObservation,
    TaskProgress,
    TaskStatus,
)
from contracts.errors import ContractViolation
from contracts.execution_rules import HoldingAge, SellingRules, SellItem, SellPlan
from contracts.market import CalendarRequest, QuoteField, QuoteRequest, QuoteResult, ResultStatus
from contracts.market_rules import MarketDecision, RuleRequest, TradingAction
from contracts.portfolio import Ledger, TradingPause
from contracts.terminal import AccountSnapshot, QueryRequest, SendEvidence, SendStatus, SubmitRequest, TerminalCall
from core.reconciliation import observe_account, validate_query

if TYPE_CHECKING:
    from core.workflow import Workflow

BEIJING = timezone(timedelta(hours=8))


def holding_ages(
    workflow: "Workflow", task: TaskProgress, ledger: Ledger, selling: SellingRules, deadline: Deadline
) -> tuple[HoldingAge, ...]:
    """
    逐 lot 请求包含成交日与判定日的显式市场日历，缺任何自然日则未知。
    """
    values = []
    for lot in ledger.lots:
        if (
            lot.pool_id != task.context.pool_id
            or lot.quantity <= 0
            or task.request.security is not None
            and lot.security != task.request.security
        ):
            continue
        days = None
        request = CalendarRequest(lot.security.exchange, lot.filled_on, task.context.trading_date)
        try:
            if workflow._clock.monotonic() >= deadline.expires_at:
                raise ContractViolation("卖出总截止预算已耗尽。")
            calendar = workflow._market.calendar(request, deadline)
            expected = tuple(request.start + timedelta(days=i) for i in range((request.end - request.start).days + 1))
            if (
                calendar.request == request
                and calendar.status == ResultStatus.AVAILABLE
                and tuple(day.trading_date for day in calendar.days) == expected
                and calendar.days
                and calendar.days[0].is_trading_day is True
                and calendar.days[-1].is_trading_day is True
                and all(day.is_trading_day is not None for day in calendar.days)
            ):
                days = sum(day.is_trading_day is True for day in calendar.days[1:])
        except Exception:  # noqa: BLE001
            days = None
        values.append(HoldingAge(lot.lot_id, days, lot.duration_due, lot.timed_due))
    return selling.due(task.snapshot, tuple(values), workflow._clock.now())


def sell_input(
    workflow: "Workflow",
    task: TaskProgress,
    security: Security,
    account: AccountSnapshot,
    deadline: Deadline,
    plan: SellPlan | None = None,
) -> tuple[QuoteResult, MarketDecision]:
    """
    每次取得 fresh quote 与原生规则；固定计划时同时校验数量、零股及限价。
    """
    if workflow._clock.monotonic() >= deadline.expires_at:
        raise ContractViolation("卖出总截止预算已耗尽。")
    quote = workflow._market.quote(
        QuoteRequest(
            security, task.context.trading_date, (QuoteField.LAST, QuoteField.TRADING, QuoteField.PRECLOSE), 1
        ),
        deadline,
        refresh=True,
    )
    inputs = workflow._rule_inputs.get(security, task.context.trading_date)
    position = next((item for item in account.positions if item.security == security), None)
    at = workflow._clock.now()
    rules = workflow._market_rules.evaluate_trade(
        RuleRequest(
            security,
            task.context.trading_date,
            TradingAction.SELL,
            at,
            workflow._clock.monotonic(),
            quote,
            inputs,
            plan.quantity if plan else None,
            plan.limit_price if plan else None,
            position.quantity if position else 0,
        )
    )
    if (
        rules.security != security
        or rules.trading_date != task.context.trading_date
        or rules.action != TradingAction.SELL
        or rules.evaluated_at != at
        or at.astimezone(BEIJING).date() != task.context.trading_date
        or not workflow._market.is_trading_date(task.context.trading_date)
    ):
        raise ContractViolation("卖出行情、规则身份或交易日失效。")
    return quote, rules


def execute_sell(workflow: "Workflow", task: TaskProgress, selling: SellingRules) -> TaskProgress:
    """
    到期先锁存；固定计划、分配、预占、身份与进度原子保存，可能发送后绝不补发。
    """
    from core.workflow import commit

    deadline = current_deadline(workflow._clock)
    ages = holding_ages(workflow, task, workflow._storage.get_ledger(), selling, deadline)
    with workflow._storage.transaction() as transaction:
        ledger = transaction.get_ledger()
        due = {age.lot_id: age for age in ages}
        lots = tuple(
            replace(lot, duration_due=due[lot.lot_id].duration_due, timed_due=due[lot.lot_id].timed_due)
            if lot.lot_id in due
            else lot
            for lot in ledger.lots
        )
        if lots != ledger.lots:
            transaction.put_ledger(replace(ledger, lots=lots))
            commit(transaction)
    ledger = workflow._storage.get_ledger()
    securities = tuple(dict.fromkeys(lot.security for lot in ledger.lots if lot.lot_id in due and lot.quantity > 0))
    if not securities:
        return workflow._save(replace(task, status=TaskStatus.BLOCKED, message="目标股池没有剩余卖出份额。"))
    request = QueryRequest(task.context.trading_date, request_id=f"{task.context.operation_id}:sell-account")
    result = None
    try:
        result = workflow._terminal.query(request, call=TerminalCall(deadline.expires_at, workflow._send_gate))
        observation = QueryObservation(request, workflow._clock.now(), result)
        task = replace(task, queries=(*task.queries, observation))
        if not validate_query(result, request, workflow._terminal.account_id, workflow._clock.now()):
            raise ContractViolation("卖出账户四类证据不完整或超过五秒。")
        assert result.account is not None
        account = replace(result.account, positions=result.positions)
    except Exception:  # noqa: BLE001
        task = (
            replace(
                task,
                queries=(*task.queries, QueryObservation(request, workflow._clock.now(), result, "卖出账户查询不足。")),
            )
            if not task.queries
            else task
        )
        workflow._pause_account("卖出账户查询不足，不能使用旧可卖量。")
        return workflow._save(replace(task, status=TaskStatus.BLOCKED, message="卖出账户查询不足。"))
    observed = workflow._observed_pauses(ledger, task, result)
    if observed.pauses != ledger.pauses:
        with workflow._storage.transaction() as transaction:
            current = transaction.get_ledger()
            transaction.put_ledger(workflow._observed_pauses(current, task, result))
            recovery = transaction.get_recovery()
            if recovery.boundary is not None:
                transaction.put_recovery(
                    observe_account(recovery, current, result, workflow._clock.now(), tasks=workflow._storage.tasks())
                )
            transaction.put_task(task)
            commit(transaction)
        ledger = workflow._storage.get_ledger()
    items = []
    orders = []
    for security in securities:
        if workflow._paused(ledger, security, task.context.pool_id, Side.SELL):
            items.append(SellItem(security, "账户、证券或本池卖出已暂停。"))
            continue
        try:
            capacity = workflow._portfolio.selling_capacity(ledger, task.context.pool_id, security, ages, account)
            quote, rules = sell_input(workflow, task, security, account, deadline)
            item = selling.plan(task.context, task.snapshot, security, capacity, ages, quote, rules)
            if item.plan is not None:
                plan = replace(item.plan, resume_order_id=task.request.resume_order_id)
                quote, rules = sell_input(workflow, task, security, account, deadline, plan)
                if not rules.allowed:
                    item = SellItem(security, rules.reason)
                else:
                    item = replace(item, plan=plan)
                    orders.append(
                        OrderProgress(
                            f"{task.context.operation_id}:sell:{len(orders) + 1}",
                            plan,
                            TaskStatus.PREPARED,
                            side=Side.SELL,
                            board=rules.board,
                        )
                    )
        except Exception:  # noqa: BLE001
            item = SellItem(security, "卖出行情、日历或规则不足。")
        items.append(item)
    task = replace(
        task,
        sell_items=tuple(items),
        orders=tuple(orders),
        plan=orders[0].plan if orders else None,
        order_id=orders[0].order_id if orders else None,
        status=TaskStatus.PREPARED if orders else TaskStatus.BLOCKED,
        message="" if orders else "本轮没有可发送卖出计划。",
    )
    if not orders:
        return workflow._save(task)
    with workflow._storage.transaction() as transaction:
        current = transaction.get_ledger()
        if not workflow._current(transaction, task, False):
            transaction.rollback()
            return workflow._block_prepared(task, 0, "卖出日期、当前配置或授权已变化。")
        for order in orders:
            assert isinstance(order.plan, SellPlan)
            if workflow._paused(current, order.plan.security, task.context.pool_id, Side.SELL):
                raise ContractViolation("卖出预占前暂停已变化。")
            current = workflow._portfolio.reserve_sell(current, order.plan, order.order_id)
        transaction.put_ledger(current)
        transaction.put_task(task)
        commit(transaction)
    for index, order in enumerate(orders):
        assert isinstance(order.plan, SellPlan)
        fresh_request = QueryRequest(task.context.trading_date, request_id=f"{order.order_id}:fresh-account")
        fresh = None
        try:
            fresh = workflow._terminal.query(fresh_request, call=TerminalCall(deadline.expires_at, workflow._send_gate))
            task = replace(task, queries=(*task.queries, QueryObservation(fresh_request, workflow._clock.now(), fresh)))
            if not validate_query(fresh, fresh_request, workflow._terminal.account_id, workflow._clock.now()):
                raise ContractViolation("发送前账户证据失效。")
            assert fresh.account is not None
            fresh_account = replace(fresh.account, positions=fresh.positions)
            quote, rules = sell_input(workflow, task, order.plan.security, fresh_account, deadline, order.plan)
            current_ledger = workflow._storage.get_ledger()
            unreserved = replace(
                current_ledger,
                sell_reservations=tuple(
                    item for item in current_ledger.sell_reservations if item.order_id != order.order_id
                ),
            )
            fresh_ages = holding_ages(workflow, task, current_ledger, selling, deadline)
            capacity = workflow._portfolio.selling_capacity(
                unreserved, task.context.pool_id, order.plan.security, fresh_ages, fresh_account
            )
            latest = selling.plan(
                task.context, task.snapshot, order.plan.security, capacity, fresh_ages, quote, rules
            ).plan
            if (
                not rules.allowed
                or latest is None
                or latest.quantity != order.plan.quantity
                or latest.allocations != order.plan.allocations
                or latest.limit_price != order.plan.limit_price
                or latest.triggers != order.plan.triggers
            ):
                raise ContractViolation("发送前价格、条件或可卖份额变化，不能改价或缩量。")
            workflow._check_acceptance(task, rules, order.plan.security, workflow._clock.now(), Side.SELL)
            position = next((item for item in fresh_account.positions if item.security == order.plan.security), None)
            checked = workflow._market_rules.evaluate_trade(
                RuleRequest(
                    order.plan.security,
                    task.context.trading_date,
                    TradingAction.SELL,
                    workflow._clock.now(),
                    workflow._clock.monotonic(),
                    quote,
                    workflow._rule_inputs.get(order.plan.security, task.context.trading_date),
                    order.plan.quantity,
                    order.plan.limit_price,
                    position.quantity if position else 0,
                )
            )
            if (
                not checked.allowed
                or checked.security != rules.security
                or checked.trading_date != rules.trading_date
                or checked.action != TradingAction.SELL
                or checked.rule_version != rules.rule_version
                or checked.minimum_price != rules.minimum_price
                or checked.maximum_price != rules.maximum_price
                or checked.phase != rules.phase
                or checked.board != rules.board
            ):
                raise ContractViolation("验收后市场规则、边界或阶段变化，不能继续原卖出计划。")
        except Exception:  # noqa: BLE001
            if not any(item.request == fresh_request for item in task.queries):
                task = replace(
                    task,
                    queries=(
                        *task.queries,
                        QueryObservation(fresh_request, workflow._clock.now(), fresh, "发送前卖出查询失败。"),
                    ),
                )
            task = workflow._block_prepared(
                task, index, "发送前卖出价格、条件、账户或独立验收复核失败。", remaining=False
            )
            continue
        if workflow._time_safety is not None and not workflow._time_safety.check():
            return workflow._block_prepared(task, index, "卖出复核期间时间跳变，未调用终端。")
        with workflow._storage.transaction() as transaction:
            current = transaction.get_ledger()
            reserve = next((item for item in current.sell_reservations if item.order_id == order.order_id), None)
            position = next((item for item in fresh_account.positions if item.security == order.plan.security), None)
            if (
                not workflow._current(transaction, task, False)
                or workflow._clock.monotonic() >= deadline.expires_at
                or not validate_query(fresh, fresh_request, workflow._terminal.account_id, workflow._clock.now())
                or not workflow._fresh(
                    fresh_account, quote, auction=rules.phase is not None and rules.phase.pricing == "auction"
                )
                or workflow._paused(current, order.plan.security, task.context.pool_id, Side.SELL)
                or reserve is None
                or reserve.plan_id != order.plan.plan_id
                or reserve.allocations != order.plan.allocations
                or reserve.remaining_quantity != order.plan.quantity
                or position is None
                or position.sellable_quantity
                < sum(
                    item.remaining_quantity
                    for item in current.sell_reservations
                    if item.security == order.plan.security
                )
            ):
                transaction.rollback()
                return workflow._block_prepared(task, index, "卖出短事务复核日期、授权、暂停或全池预占失败。")
            possible = replace(
                order,
                status=TaskStatus.POSSIBLY_SENT,
                state=OrderState.SUBMITTING,
                possibly_sent_at=workflow._clock.now(),
            )
            task = workflow._order_task(task, index, possible, TaskStatus.POSSIBLY_SENT)
            transaction.put_task(task)
            transaction.put_ledger(
                replace(
                    current,
                    pauses=(
                        *current.pauses,
                        TradingPause(
                            order.plan.security,
                            None,
                            "委托可能发送，保留预占等待可靠核对。",
                            workflow._clock.now(),
                            order_id=order.order_id,
                        ),
                    ),
                )
            )
            commit(transaction)
        if workflow._clock.monotonic() >= deadline.expires_at or not workflow._send_gate.release():
            return workflow._save(
                workflow._order_task(
                    task, index, replace(possible, status=TaskStatus.REVIEW_REQUIRED), TaskStatus.REVIEW_REQUIRED
                )
            )
        time_valid = workflow._time_safety is None or workflow._time_safety.check()
        with workflow._storage.transaction() as transaction:
            current = workflow._current(transaction, task, False)
        if not current or not time_valid:
            return workflow._save(
                replace(task, status=TaskStatus.REVIEW_REQUIRED, message="放行后配置、授权或日期已失效，未调用终端。")
            )
        try:
            evidence = workflow._terminal.submit(
                SubmitRequest(
                    order.order_id,
                    workflow._terminal.account_id,
                    order.plan.security,
                    Side.SELL,
                    task.context.trading_date,
                    order.plan.quantity,
                    order.plan.limit_price,
                ),
                call=TerminalCall(deadline.expires_at, workflow._send_review(task, False)),
            )
        except Exception:  # noqa: BLE001
            evidence = SendEvidence(SendStatus.UNKNOWN, None, "卖出结果未知，保留份额预占。")
        reference = evidence.reference
        reliable = (
            evidence.status == SendStatus.ACCEPTED
            and reference is not None
            and reference.account_id == workflow._terminal.account_id
            and reference.order_date == task.context.trading_date
            and bool(reference.contract_number)
        )
        status = TaskStatus.AWAITING_FILLS if reliable else TaskStatus.REVIEW_REQUIRED
        task = workflow._order_task(
            task,
            index,
            replace(
                possible,
                status=status,
                state=OrderState.ACCEPTED if reliable else OrderState.UNKNOWN,
                send_evidence=evidence,
            ),
            status,
        )
        workflow._save(task)
        if not reliable:
            return task
    return task
