"""
共享核心事实到现有页面 JSON 的显式投影，不读取存储或重算交易规则。
"""

import re
from dataclasses import fields, is_dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from contracts.configuration import PoolConfiguration
from contracts.core import OperationAction, TaskProgress, TaskStatus
from contracts.management import FactorPreset, ManagementState
from contracts.market import OpeningResult
from contracts.pools import BatchStatus, PoolDay, PoolView
from contracts.recovery import ReconciliationAudit
from management.schemas import TaskProgress as HttpTaskProgress

HTTP_ACTIONS = {
    OperationAction.BUY: "buy_check",
    OperationAction.SELL: "sell_check",
}
VERDICTS = {"pass": "passed", "reject": "rejected", "uncomputable": "uncomputable", "not_run": "not_run"}
ORDER_STATES = {"pending": "pending_submit", "partial": "partially_filled", "cancelled_remaining": "cancelled"}


def safe_text(value: str) -> str:
    """
    不回传 URL 查询参数及常见凭据说明；可信用户自由文本仍须经过该出口。
    """
    value = re.sub(r"https?://[^\s]+", "[链接已脱敏]", value)
    return re.sub(r"(?i)(token|password|secret|account_id|authorization)\s*[:=]\s*[^\s,;]+", "凭据已脱敏", value)


def plain(value: object) -> Any:
    """
    仅投影已知纯合同结构；内部账户身份不进入公开完整证据。
    """
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: plain(getattr(value, field.name)) for field in fields(value) if field.name != "account_id"}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items() if key != "account_id"}
    return safe_text(value) if isinstance(value, str) else value


def configuration(value: PoolConfiguration | None) -> dict[str, object] | None:
    """
    因子参数元组转换为原 HTTP 对象，Decimal 保持字符串精度。
    """
    if value is None:
        return None
    result = plain(value)
    result.pop("legacy_mapping_reason", None)
    result["factors"] = [
        {
            "factor_id": item.factor_id,
            "enabled": item.enabled,
            "parameters": {key: str(number) for key, number in item.parameters},
        }
        for item in value.factors
    ]
    return result


def task(value: TaskProgress, *, include_screening: bool = False) -> HttpTaskProgress:
    """
    awaiting_fills 表示本次检查已完成；真正受托管执行才显示 running。
    """
    if value.running:
        status = "running"
    elif value.status in (TaskStatus.PREPARED, TaskStatus.POSSIBLY_SENT, TaskStatus.REVIEW_REQUIRED):
        status = "interrupted"
    elif value.status == TaskStatus.AWAITING_FILLS:
        status = "completed"
    else:
        status = value.status.value
    return HttpTaskProgress.model_validate(
        {
            "operation_id": value.context.operation_id,
            "request_id": value.request.request_id,
            "action": HTTP_ACTIONS.get(value.request.action, value.request.action.value),
            "target_id": value.request.target_id or value.request.resume_order_id or (value.request.pool_id or None),
            "trigger": value.request.trigger.value,
            "automation_generation": value.snapshot.authorization_generation,
            "configuration_version": value.snapshot.version,
            "configuration_snapshot": configuration(value.snapshot.configuration),
            "selection": plain(value.snapshot.selection),
            "combination_id": value.snapshot.combination_id,
            "screening": screening(value) if include_screening else None,
            "requested_date": value.context.trading_date,
            "batch_id": value.context.batch_id,
            "status": status,
            "error_code": value.error_code,
            "message": safe_text(value.message),
            "created_at": value.created_at,
            "updated_at": value.updated_at,
        }
    )


def pauses(state: ManagementState) -> list[dict[str, str]]:
    """
    保留 UI 使用的账户、证券、本池卖出、时间和日历范围名称。
    """
    return [
        {
            "scope": f"sell:{item.pool_id}:{item.security.code}"
            if item.sell_only and item.security
            else f"stock:{item.security.code}"
            if item.security
            else "account",
            "message": safe_text(item.reason),
        }
        for item in state.ledger.pauses
    ] + [{"scope": scope, "message": safe_text(message)} for scope, message in state.time_pauses]


def screening(value: TaskProgress | None, state: ManagementState | None = None) -> dict[str, object] | None:
    """
    所有候选与所有因子顺序保留，摘要和完整原始证据共同提供。
    """
    if value is None or value.screening is None:
        return None
    names = {item.factor_id: item.name for item in state.catalog.items} if state else {}
    results = []
    for candidate in value.screening.candidates:
        explanations = []
        for factor in candidate.factors:
            evidence = (
                *factor.evidence,
                *factor.history_evidence,
                *(factor.opening.evidence if factor.opening else ()),
            )
            explanations.append(
                {
                    "factor_id": factor.factor_id,
                    "name": names.get(factor.factor_id, factor.factor_id),
                    "parameters": {key: str(number) for key, number in factor.parameters},
                    "value": str(factor.value) if factor.value is not None else None,
                    "condition": factor.comparison,
                    "step": factor.step,
                    "basis": safe_text(factor.basis),
                    "status": VERDICTS[factor.verdict.value],
                    "reason": safe_text(factor.reason),
                    "input_dates": [item.isoformat() for item in factor.input_dates],
                    "sources": list(dict.fromkeys(item.source_id for item in evidence)),
                    "fetched_at": list(dict.fromkeys(item.fetched_at.isoformat() for item in evidence)),
                    "evidence": plain(factor),
                }
            )
        results.append(
            {
                "stock_code": candidate.security.code,
                "status": VERDICTS[candidate.verdict.value],
                "reason": safe_text(candidate.reason),
                "score": str(candidate.score) if candidate.score is not None else None,
                "rank": candidate.rank,
                "factors": explanations,
            }
        )
    return {
        "operation_id": value.context.operation_id,
        "batch_id": value.context.batch_id,
        "trading_date": value.context.trading_date.isoformat(),
        "configuration_version": value.snapshot.version,
        "selection": plain(value.snapshot.selection),
        "created_at": plain(value.created_at),
        "ordered": [item.code for item in value.screening.ordered] if value.screening.ordered is not None else None,
        "blocked_reason": safe_text(value.screening.blocked_reason),
        "results": results,
    }


def buy_plan(value: TaskProgress | None) -> dict[str, object] | None:
    """
    原整批固定计划与跳过解释，不在页面重新分配资金。
    """
    if value is None or not value.buy_items:
        return None
    return {
        "operation_id": value.context.operation_id,
        "batch_id": value.context.batch_id,
        "screening_operation_id": value.screening.context.operation_id if value.screening else None,
        "trading_date": value.context.trading_date.isoformat(),
        "configuration_version": value.snapshot.version,
        "message": safe_text(value.message),
        "items": [
            {
                "stock_code": item.security.code,
                "status": "reserved" if item.plan else "skipped",
                "reason": safe_text(item.reason),
                "allocation_yuan": str(item.plan.allocation) if item.plan else None,
                "quantity": item.plan.quantity if item.plan else None,
                "price_yuan": str(item.plan.limit_price) if item.plan else None,
                "principal_yuan": str(item.plan.principal) if item.plan else None,
                "fee_yuan": str(item.plan.fee) if item.plan else None,
            }
            for item in value.buy_items
        ],
    }


def pool(value: PoolView, state: ManagementState, *, run: TaskProgress | None = None) -> dict[str, object]:
    """
    完整池详情，包括旧日仅展示的原批次及最新完整筛选解释。
    """
    snapshot, day = value.configuration, value.day
    related = tuple(
        item
        for item in state.tasks
        if item.context.pool_id == snapshot.pool_id and item.snapshot.combination_id == snapshot.combination_id
    )
    current_source_tasks = tuple(item for item in related if item.snapshot.source_id == snapshot.source_id)
    batch = day.batch if day else None
    latest_batch = day.latest if day else None
    latest_screening = (
        run
        if snapshot.combination_id is not None
        else next(
            (item for item in reversed(current_source_tasks) if item.screening and item.batch in (batch, latest_batch)),
            None,
        )
    )
    evidence_tasks = (
        (run,)
        if run is not None
        else tuple(item for item in current_source_tasks if batch is not None and item.batch == batch)
    )
    result_run = run or latest_screening
    today = state.at.astimezone(timezone(timedelta(hours=8))).date()
    plans = [buy_plan(item) for item in current_source_tasks if item.buy_items]
    budget = next((item for item in state.budgets if item.pool_id == snapshot.pool_id), None)
    candidates = []
    if batch:
        for candidate in batch.candidates:
            opening = next(
                (
                    factor.opening
                    for saved in reversed(evidence_tasks)
                    if saved.screening
                    for stock in saved.screening.candidates
                    if stock.security == candidate.security
                    for factor in stock.factors
                    if factor.opening and factor.opening.request.trading_date == batch.trading_date
                ),
                None,
            )
            if opening is None:
                opening = next(
                    (
                        item.opening
                        for saved in reversed(evidence_tasks)
                        for item in saved.buy_items
                        if item.security == candidate.security
                        and item.opening
                        and item.opening.request.trading_date == batch.trading_date
                    ),
                    None,
                )

            def opening_field(rise: bool, opening: OpeningResult | None = opening) -> dict[str, object]:
                amount = opening.percent if rise and opening else opening.opening.value if opening else None
                evidence = opening.evidence if opening else ()
                return {
                    "value": float(amount) if isinstance(amount, Decimal) else None,
                    "trading_date": batch.trading_date.isoformat(),
                    "source": ", ".join(dict.fromkeys(item.source_id for item in evidence))
                    if evidence
                    else batch.source_id,
                    "fetched_at": evidence[0].fetched_at.isoformat() if evidence else batch.fetched_at.isoformat(),
                    "validity": "valid" if opening and opening.status.value == "available" else "unavailable",
                    "unit": "百分比" if rise else "元",
                    "reference": "同日有效昨收参考价" if rise else "实际开盘价",
                    "message": "" if opening else "统一开盘证据尚未取得，不能用于交易。",
                }

            candidates.append(
                {
                    "stock_code": candidate.security.code,
                    "stock_name": candidate.name,
                    "source_order": candidate.source_order,
                    "source_opening_change": str(candidate.source_opening_change)
                    if candidate.source_opening_change is not None
                    else None,
                    "source": batch.source_id,
                    "trading_date": batch.trading_date.isoformat(),
                    "fetched_at": batch.fetched_at.isoformat(),
                    "identity_validity": "valid" if candidate.security.confirmed else "unconfirmed",
                    "open_price": opening_field(False),
                    "open_rise": opening_field(True),
                    "sort_block_reason": None if opening else "统一开盘证据未取得。",
                    "trade_block_reason": candidate.security.reason,
                }
            )
    legacy_mapping = None
    if snapshot.configuration is not None and snapshot.configuration.legacy_mapping_reason:
        legacy_mapping = {
            "reason": snapshot.configuration.legacy_mapping_reason,
            "configuration": configuration(snapshot.history[-1].configuration),
        }
    return {
        "pool_id": snapshot.pool_id,
        "combination_id": snapshot.combination_id,
        "configuration": configuration(snapshot.configuration),
        "version": snapshot.version,
        "selection": plain(snapshot.selection),
        "saved_at": plain(snapshot.saved_at),
        "effective_from": "后续接收的轮次生效，原任务保留原快照。",
        "stale": (
            batch is not None
            and batch.trading_date != today
            or result_run is not None
            and (
                result_run.context.trading_date != today
                or result_run.snapshot.selection != snapshot.selection
                or result_run.snapshot.source_id != snapshot.source_id
                or result_run.snapshot.polling_generation != snapshot.polling_generation
                or tuple(item for item in result_run.snapshot.factors if item.enabled)
                != tuple(item for item in snapshot.factors if item.enabled)
            )
        ),
        "last_success": plain(batch.fetched_at) if batch else None,
        "last_attempt": plain(day.latest.fetched_at) if day else None,
        "error_code": day.latest.status.value if day and day.latest.status.value != "valid" else None,
        "message": safe_text(day.latest.reason) if day else "尚未拉取本次候选。",
        "legacy_mapping": legacy_mapping,
        "configuration_errors": [],
        "batch": {
            "batch_id": batch.batch_id,
            "trading_date": batch.trading_date.isoformat(),
            "requested_date": batch.trading_date.isoformat(),
            "source": batch.source_id,
            "configuration_version": run.snapshot.version
            if run is not None
            else next(
                (item.snapshot.version for item in current_source_tasks if item.batch == batch), snapshot.version
            ),
            "fetched_at": batch.fetched_at.isoformat(),
            "date_validation": "valid",
            "candidates": candidates,
        }
        if batch
        else None,
        "tasks": [task(item).model_dump(mode="json", exclude={"screening"}) for item in related],
        "screening": screening(latest_screening, state),
        "selected_operation_id": run.context.operation_id if run else None,
        "selected_run_status": run.status.value if run is not None else None,
        "budget": {
            "configured_yuan": str(budget.configured) if budget.configured is not None else None,
            "position_principal_yuan": str(budget.position_principal),
            "reserved_principal_yuan": str(budget.reserved_principal),
            "reserved_fee_yuan": str(budget.reserved_fee),
            "remaining_yuan": str(budget.remaining),
            "occupied_slots": budget.occupied_slots,
        }
        if budget
        else None,
        "account": {
            "available_cash_yuan": str(budget.available_cash) if budget and budget.available_cash is not None else None,
            "unreserved_cash_yuan": str(budget.unreserved_cash)
            if budget and budget.unreserved_cash is not None
            else None,
            "message": "新鲜账户证据可用。" if state.account else "账户未配置、未查询或证据已失效。",
            "fetched_at": plain(state.account.completed_at) if state.account else None,
        },
        "buy_plan": plans[-1] if plans else None,
        "buy_plans": plans,
    }


def combination(
    state: ManagementState, pool_id: str, combination_id: str, operation_id: str | None
) -> dict[str, object] | None:
    """
    只读组合详情；指定运行必须属于该组合，未指定时选择该组合最近取得的结果。
    """
    parent = next((item.configuration for item in state.pools if item.configuration.pool_id == pool_id), None)
    if parent is None:
        return None
    related = tuple(
        item
        for item in state.tasks
        if item.context.pool_id == pool_id and item.snapshot.combination_id == combination_id
    )
    snapshot = parent.for_combination(combination_id)
    archived = snapshot is None
    if snapshot is None:
        if not related or related[-1].snapshot.configuration is None:
            return None
        prior = related[-1].snapshot
        snapshot = replace(prior, configuration=replace(related[-1].snapshot.configuration, polling_enabled=False))
    run = next(
        (
            item
            for item in reversed(related)
            if (
                item.context.operation_id == operation_id
                if operation_id is not None
                else item.request.action in (OperationAction.PULL_AND_SCREEN, OperationAction.POOL_POLL)
                and (item.batch is not None or item.screening is not None)
            )
        ),
        None,
    )
    if operation_id is not None and run is None:
        return None
    batch = run.batch if run else None
    day = (
        PoolDay(
            pool_id, batch.trading_date, batch if batch.status == BatchStatus.VALID else None, batch, batch.source_id
        )
        if batch
        else None
    )
    result = pool(PoolView(snapshot, day), state, run=run)
    result["automatic_buy_enabled"] = (
        not archived and state.recovery.authorization.buy.generation_for(pool_id, combination_id) is not None
    )
    if archived:
        result["archived"] = True
        result["stale"] = True
    return result


def pool_listing(state: ManagementState) -> dict[str, object]:
    """
    列表每一项均为完整详情，页面无需自行查询注册表或逐池拼接。
    """
    return {
        "pools": [pool(item, state) for item in state.pools],
        "sources": [
            {"key": key, "name": name}
            for key, name in (
                ("auction_long", "竞价长龙"),
                ("morning_star", "早盘之星"),
                ("auction_alpha", "竞价阿尔法"),
                ("gold_230", "金股230"),
                ("half_past_ten", "十点半"),
            )
        ],
        "factors": [
            {
                "factor_id": item.factor_id,
                "name": item.name,
                "custom": item.custom,
                "parameters": {
                    "properties": {key: {"type": kind, "title": title} for key, kind, title in item.parameters},
                    "required": [key for key, _, _ in item.parameters],
                },
            }
            for item in state.catalog.items
        ],
        "factor_failures": [{"file": file, "message": safe_text(message)} for file, message in state.catalog.failures],
        "selection_plans": [
            {"plan_id": key, "version": version, "name": safe_text(name)} for key, version, name in state.catalog.plans
        ],
    }


def factor_preset(value: FactorPreset, state: ManagementState) -> dict[str, object]:
    """
    预设与当前股池配置完全一致时计入引用；应用动作仍由客户端写入配置。
    """
    usage = []
    for item in state.pools:
        config = item.configuration.configuration
        if config is None:
            continue
        for factor in config.factors:
            if (
                factor.enabled
                and factor.factor_id == value.factor_id
                and dict(factor.parameters) == dict(value.parameters)
            ):
                usage.append(
                    {
                        "pool_id": item.configuration.pool_id,
                        "pool_name": config.name,
                        "combination_id": None,
                    }
                )
                break
    return {
        "preset_id": value.preset_id,
        "name": value.name,
        "factor_id": value.factor_id,
        "parameters": {key: str(number) for key, number in value.parameters},
        "note": value.note,
        "updated_at": plain(value.updated_at),
        "usage": usage,
    }


def factor_library(
    state: ManagementState, presets: tuple[FactorPreset, ...], preset_error: str = ""
) -> dict[str, object]:
    """
    只读目录、预设和引用关系；预设文件损坏只影响本页提示，不阻断目录。
    """
    listing = pool_listing(state)
    return {
        "factors": listing["factors"],
        "factor_failures": listing["factor_failures"],
        "selection_plans": listing["selection_plans"],
        "presets": [factor_preset(item, state) for item in presets],
        "preset_error": preset_error,
    }


def audit(value: ReconciliationAudit) -> dict[str, object]:
    """
    失败与成功均有原请求及原时间，证据为脱敏 JSON 字符串。
    """
    import json

    return {
        "request_id": value.request.request_id,
        "scope": value.scope,
        "status": value.status.value,
        "message": safe_text(value.message),
        "created_at": value.created_at.isoformat(),
        "evidence": json.dumps(plain(value), ensure_ascii=False),
    }


def orders(state: ManagementState) -> dict[str, object]:
    """
    原单状态驱动现有按钮；撤单回显不视为余量确认，未知不会成为可重试拒绝。
    """
    values = []
    for item in state.orders:
        order, saved = item.order, item.task
        reference = order.reconciled_reference or (order.send_evidence.reference if order.send_evidence else None)
        status = ORDER_STATES.get(order.state.value, order.state.value)
        if order.state.value == "pending" and order.status == TaskStatus.BLOCKED:
            status = "blocked"
        values.append(
            {
                "order_id": order.order_id,
                "operation_id": saved.context.operation_id,
                "pool_id": saved.context.pool_id,
                "stock_code": order.plan.security.code,
                "side": order.side.value,
                "trading_date": saved.context.trading_date.isoformat(),
                "configuration_version": saved.snapshot.version,
                "quantity": order.plan.quantity,
                "price_yuan": str(order.plan.limit_price),
                "status": status,
                "contract_no": reference.contract_number if reference else None,
                "cancel_status": "confirmed"
                if order.state.value == "cancelled_remaining"
                else "pending"
                if order.cancel_actions
                else "none",
                "filled_quantity": item.filled_quantity,
                "filled_amount_yuan": str(item.filled_amount),
                "filled_fee_yuan": str(item.filled_fee),
                "message": safe_text(order.message),
                "updated_at": plain(saved.updated_at),
                "reservation": {
                    "quantity": item.reserved_quantity,
                    "principal_yuan": str(item.reserved_principal),
                    "fee_yuan": str(item.reserved_fee),
                },
                "evidence": plain(order),
            }
        )
    fill_views = [
        {
            "side": fill.side.value if fill.side is not None else None,
            "trading_date": fill.fill_date.isoformat(),
            "contract_no": fill.reference.contract_number,
            "trade_id": fill.fill_id,
            "pool_id": item.task.context.pool_id,
            "stock_code": fill.security.code,
            "quantity": fill.quantity,
            "amount_yuan": str(fill.amount),
            "fee_yuan": str(fill.fee),
        }
        for item in state.orders
        for fill in item.fills
    ]
    return {
        "terminal": {"accepted": state.terminal_accepted, "message": "交易准入仍须逐次验证独立适用证据。"},
        "pauses": pauses(state),
        "orders": values,
        "fills": fill_views,
        "external_reconciliation": {
            "available": bool(state.recovery.boundary),
            "history_start": plain(state.recovery.boundary.history_start) if state.recovery.boundary else None,
            "message": "须完整独立查询并逐笔核对。",
        },
        "reconciliations": [audit(item) for item in state.recovery.audits],
        "recoveries": [
            {
                "recovery_id": item.recovery_id,
                "status": item.status.value,
                "backup_created_at": item.backup_created_at.isoformat(),
                "differences": [
                    {"table": diff.table, "identity": list(diff.identity), "evidence": plain(diff)}
                    for diff in item.differences
                ],
            }
            for item in state.recovery.sources
        ],
    }


def holdings(state: ManagementState) -> dict[str, object]:
    """
    T+1、外部份额和本池预占使用核心领域查询结果。
    """
    return {
        "positions": [
            {
                "pool_id": item.pool_id,
                "stock_code": item.security.code,
                "quantity": item.quantity,
                "principal_yuan": str(item.principal),
                "average_buy_price_yuan": str(item.average_price),
                "sellable_quantity": item.sellable_quantity,
                "reserved_quantity": item.reserved_quantity,
                "lots": [
                    {"filled_on": lot.filled_on.isoformat(), "quantity": lot.quantity, "holding_days": days}
                    for lot, days in item.lots
                ],
            }
            for item in state.positions
        ],
        "account_positions": [
            {
                "stock_code": item.security.code,
                "quantity": item.observed_quantity,
                "sellable_quantity": item.sellable_quantity,
                "external_quantity": item.external_quantity,
                "expected_quantity": item.expected_quantity,
                "fetched_at": item.observed_at.isoformat(),
            }
            for item in state.recovery.quantities
        ],
        "checks": [
            {
                "operation_id": saved.context.operation_id,
                "pool_id": saved.context.pool_id,
                "items": [
                    {
                        "stock_code": item.security.code,
                        "triggers": list(item.plan.triggers) if item.plan else [],
                        "reason": safe_text(item.reason),
                        "order_id": next((order.order_id for order in saved.orders if order.plan == item.plan), None),
                    }
                    for item in saved.sell_items
                ],
            }
            for saved in state.tasks
            if saved.sell_items
        ],
    }


def acceptance(state: ManagementState) -> dict[str, object]:
    """
    显示独立记录，缺适用上下文的离线登记永不开放四板块生产准入。
    """
    groups = {}
    for scope, keys in (
        ("source", ("pool", "calendar", "history", "quotes")),
        ("market", ("main", "chinext", "star", "beijing")),
        ("terminal", ("xiadan", "portable")),
    ):
        groups[scope] = [
            {
                "key": key,
                "name": key,
                "available": next(
                    (available for group, available, _ in state.acceptance_summary if group == f"{scope}:{key}"), False
                ),
                "items": [
                    {
                        "item": item.item,
                        "label": item.item,
                        "state": item.result,
                        "required_verification": "windows" if scope == "terminal" else "online",
                        "evidence": {
                            "reference": safe_text(item.reference),
                            "notes": safe_text(item.notes),
                            "version": item.version,
                            "verified_at": item.verified_at.isoformat(),
                        },
                    }
                    for item in state.acceptance
                    if item.scope == scope and item.key == key
                ],
            }
            for key in keys
        ]
    return {
        "sources": groups["source"],
        "markets": groups["market"],
        "terminals": groups["terminal"],
        "evidence": [plain(item) for item in state.acceptance],
    }


def market_data(state: ManagementState) -> dict[str, object]:
    """
    已保存缓存的真实覆盖、出处和原获取时间；无缓存明确不可用，读取不触发请求。
    """

    def source_status(history: bool) -> dict[str, object]:
        if history:
            results = state.histories
            evidence = tuple(
                e for result in results for bar in result.bars for field in bar.fields for e in field.evidence
            )
            dates = tuple(bar.trading_date for result in results for bar in result.bars)
            rows = len(dates)
        else:
            results = state.calendars
            evidence = tuple(e for result in results for day in result.days for e in day.evidence)
            dates = tuple(day for result in results for day in result.coverage)
            rows = len(set(dates))
        issues = tuple(issue for result in results for issue in result.issues)
        fetched = max((item.fetched_at for item in evidence), default=None)
        state_name = (
            "conflict"
            if any(issue.code == "conflict" for issue in issues)
            else "valid"
            if results and all(result.status.value == "available" for result in results)
            else "missing_dates"
            if results
            else "source_failure"
        )
        if fetched is not None and not 0 <= (state.at - fetched).total_seconds() <= 86400 and not history:
            state_name = "stale"
        return {
            "state": state_name,
            "source": ", ".join(dict.fromkeys(item.source_id for item in evidence)) or "eltdx / BaoStock",
            "cached_rows": rows,
            "coverage_start": min(dates).isoformat() if dates else None,
            "coverage_end": max(dates).isoformat() if dates else None,
            "fetched_at": plain(fetched),
            "last_success": plain(fetched),
            "error_code": issues[-1].code if issues else None,
            "message": safe_text(issues[-1].reason)
            if issues
            else "已保存原始证据，使用前仍复核有效性。"
            if results
            else "尚无已保存的有效覆盖；管理可用，交易依赖仍阻断。",
        }

    available = all(
        next((passed for group, passed, _ in state.acceptance_summary if group == f"source:{key}"), False)
        for key in ("calendar", "history", "quotes")
    )
    return {
        "calendar": source_status(False),
        "history": source_status(True),
        "acceptance": {
            "state": "passed" if available else "pending",
            "available": available,
            "message": "独立现场来源检查项覆盖已满足。" if available else "来源独立现场验收尚未完整满足。",
        },
        "calendar_contract": "上交所来源的共用 A 股日历，实际市场适用范围须独立验证；缺日不能当休市。",
        "units": {"price": "元", "volume": "股", "amount": "元"},
    }
