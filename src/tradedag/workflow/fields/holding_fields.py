from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal

from tradedag_sdk.types import PositionKey, Problem, Rejected, Subject

from tradedag.formula.holding import holding_peak
from tradedag.formula.models import FieldRefValue
from tradedag.trading.models import compute_open_budget
from tradedag.workflow.models import ComputedValue, Member, MemberOpenOrder

from .registry import (
    MEMBER_EVAL_ERROR_CODES,
    FieldEvalContext,
    FieldPrefetchSpec,
    FieldResult,
    FieldSpec,
    position_subject,
)


def _resolve_pos_key(op: FieldRefValue, member: Member) -> PositionKey | None:
    if op.unit_scope == "fixed" and op.unit_id:
        return PositionKey(op.unit_id, member.security)
    return position_subject(member)


def _eval_unit_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        pos_key = _resolve_pos_key(op, member)
        if pos_key is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    "缺少明确交易单元归属",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
            continue
        unit = ctx.get_unit(pos_key.unit_id, member.subject)
        if unit is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    f"交易单元 {pos_key.unit_id} 不存在",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
            continue
        if op.field == "available_cash":
            out[member.subject] = FieldResult(
                updated,
                value=float(max(Decimal(0), unit.cash - unit.reserved_cash)),
                data_backed=True,
            )
        elif op.field == "holding_count":
            positions = ctx.get_unit_positions(unit.unit_id, member.subject)
            out[member.subject] = FieldResult(updated, value=float(len(positions)), data_backed=True)
        elif op.field == "remaining_holding_quota":
            rem = max(0, unit.config.max_holdings - unit.occupied_holding_quota)
            out[member.subject] = FieldResult(updated, value=float(rem), data_backed=True)
        elif op.field == "position_limit_pct":
            out[member.subject] = FieldResult(
                updated,
                value=float(unit.effective_position_limit_pct(ctx.day)),
                data_backed=True,
            )
        elif op.field == "open_budget":
            limit_pct = unit.effective_position_limit_pct(ctx.day)
            avail_cash = max(Decimal(0), unit.cash - unit.reserved_cash)
            if limit_pct <= Decimal(0) or limit_pct >= Decimal(1):
                budget = compute_open_budget(avail_cash, None, limit_pct)
                assert budget is not None
                out[member.subject] = FieldResult(updated, value=float(budget), data_backed=True)
            else:
                _mv, total_assets, prob = ctx.compute_unit_valuation(unit.unit_id, member.subject)
                if prob is not None or total_assets is None:
                    out[member.subject] = FieldResult(
                        updated,
                        problem=replace(prob, subject=member.subject, field=op.field)
                        if prob is not None
                        else Problem(
                            "missing_input",
                            "无法计算单元可增持预算",
                            node_id=ctx.node_id,
                            subject=member.subject,
                            field=op.field,
                        ),
                    )
                else:
                    budget = compute_open_budget(avail_cash, total_assets, limit_pct)
                    if budget is None:
                        out[member.subject] = FieldResult(
                            updated,
                            problem=Problem(
                                "missing_input",
                                "无法计算单元可增持预算",
                                node_id=ctx.node_id,
                                subject=member.subject,
                                field=op.field,
                            ),
                        )
                    else:
                        out[member.subject] = FieldResult(updated, value=float(budget), data_backed=True)
        elif op.field == "position_ratio":
            mv, total_assets, prob = ctx.compute_unit_valuation(unit.unit_id, member.subject)
            if prob is not None or mv is None or total_assets is None:
                out[member.subject] = FieldResult(
                    updated,
                    problem=replace(prob, subject=member.subject, field=op.field)
                    if prob is not None
                    else Problem(
                        "missing_input",
                        "无法计算单元当前总仓位",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
            elif total_assets == 0:
                out[member.subject] = FieldResult(updated, value=0.0, data_backed=True)
            else:
                ratio = (mv + unit.reserved_cash) / total_assets
                out[member.subject] = FieldResult(updated, value=float(ratio), data_backed=True)
        else:
            mv, total_assets, prob = ctx.compute_unit_valuation(unit.unit_id, member.subject)
            val_dec = mv if op.field == "market_value" else total_assets
            if prob is not None or val_dec is None:
                out[member.subject] = FieldResult(
                    updated,
                    problem=replace(prob, subject=member.subject, field=op.field)
                    if prob is not None
                    else Problem(
                        "missing_input",
                        f"无法计算单元字段 {op.field}",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
            else:
                out[member.subject] = FieldResult(updated, value=float(val_dec), data_backed=True)
    return out


def _eval_position_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    if op.field in ("return_pct", "position_pct"):
        ctx.fetch_quotes_batch(members, ("last",))
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        pos_key = _resolve_pos_key(op, member)
        if pos_key is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    "缺少明确持仓归属",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
            continue
        if op.field == "day_start_shares":
            baseline = ctx.get_unit_day_start(pos_key.unit_id, member.subject)
            out[member.subject] = FieldResult(updated, value=float(baseline.get(member.security, 0)), data_backed=True)
            continue
        unit_positions = ctx.get_unit_positions(pos_key.unit_id, member.subject)
        pos = unit_positions.get(member.security)
        if op.field == "shares":
            out[member.subject] = FieldResult(
                updated,
                value=float(pos.shares if pos is not None else 0),
                data_backed=True,
            )
            continue
        if op.field == "sellable_shares":
            out[member.subject] = FieldResult(
                updated,
                value=float(pos.sellable_shares if pos is not None else 0),
                data_backed=True,
            )
            continue
        if op.field == "position_pct":
            _mv, total_assets, prob = ctx.compute_unit_valuation(pos_key.unit_id, member.subject)
            if prob is not None or total_assets is None or total_assets <= 0:
                out[member.subject] = FieldResult(
                    updated,
                    problem=replace(prob, subject=member.subject, field=op.field)
                    if prob is not None
                    else Problem(
                        "division_by_zero" if total_assets is not None else "missing_input",
                        "单元总资产无效或为零，无法计算持仓占比",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
                continue
            if pos is None:
                out[member.subject] = FieldResult(updated, value=0.0, data_backed=True)
                continue
            q = ctx.lookup_quote(member.security, frozenset(("last",)))
            if isinstance(q, Problem):
                if q.code not in MEMBER_EVAL_ERROR_CODES:
                    raise Rejected(replace(q, node_id=ctx.node_id, subject=member.subject, field="last"))
                out[member.subject] = FieldResult(updated, problem=q)
                continue
            if q is None or q.last is None or not q.last.is_finite() or q.last <= 0:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "缺少有效最新价，无法计算持仓占比",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
                continue
            ctx.add_member_evidence(member.subject, q.stamp, ctx.ttl)
            out[member.subject] = FieldResult(
                updated,
                value=float((q.last * pos.shares) / total_assets),
                data_backed=True,
            )
            continue
        if pos is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    f"交易单元 {pos_key.unit_id} 当前空仓，{op.field} 不可计算",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
            continue
        if op.field == "cost_price":
            out[member.subject] = FieldResult(updated, value=float(pos.cost_price), data_backed=True)
            continue
        if op.field == "return_pct":
            q = ctx.lookup_quote(member.security, frozenset(("last",)))
            if isinstance(q, Problem):
                if q.code not in MEMBER_EVAL_ERROR_CODES:
                    raise Rejected(replace(q, node_id=ctx.node_id, subject=member.subject, field="last"))
                out[member.subject] = FieldResult(updated, problem=q)
                continue
            if q is None or q.last is None or not q.last.is_finite() or q.last <= 0 or pos.cost_price <= 0:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "最新价缺失",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field="last",
                    ),
                )
                continue
            ctx.add_member_evidence(member.subject, q.stamp, ctx.ttl)
            out[member.subject] = FieldResult(updated, value=float(q.last / pos.cost_price - 1), data_backed=True)
            continue
        try:
            pos_ctx = ctx.get_position_context(pos_key, None, op.field == "held_days", member.subject)
            if op.field == "holding_high":
                pos_ctx, peak_stamp = holding_peak(ctx.market, pos_ctx, ctx.now, ctx.deadline)
                ctx.add_member_evidence(member.subject, peak_stamp, ctx.ttl)
        except Rejected as exc:
            if exc.problem.code not in MEMBER_EVAL_ERROR_CODES and exc.problem.code != "expired":
                raise Rejected(replace(exc.problem, node_id=ctx.node_id)) from exc
            out[member.subject] = FieldResult(
                updated,
                problem=replace(exc.problem, node_id=ctx.node_id, subject=member.subject, field=op.field),
            )
            continue
        raw_val = getattr(pos_ctx, op.field)
        if raw_val is None or not math.isfinite(raw_val):
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    "持仓字段缺失",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
        else:
            out[member.subject] = FieldResult(updated, value=float(raw_val), data_backed=True)
    return out


def _eval_trade_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        pos_key = _resolve_pos_key(op, member)
        if pos_key is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    "缺少明确交易单元归属",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
            continue
        unit_fills = ctx.get_unit_trade_fills(pos_key.unit_id, member.subject)
        sec_fills = [f for f in unit_fills if f.position.security == member.security and f.shares > 0]
        today_fills = [f for f in sec_fills if f.trading_date == ctx.day]
        if op.field == "today_buy_shares":
            out[member.subject] = FieldResult(
                updated,
                value=float(sum(f.shares for f in today_fills if f.side == "buy")),
                data_backed=True,
            )
        elif op.field == "today_buy_amount":
            out[member.subject] = FieldResult(
                updated,
                value=float(sum((f.amount for f in today_fills if f.side == "buy"), Decimal(0))),
                data_backed=True,
            )
        elif op.field == "today_buy_count":
            out[member.subject] = FieldResult(
                updated,
                value=float(len({f.order_id for f in today_fills if f.side == "buy"})),
                data_backed=True,
            )
        elif op.field == "today_sell_shares":
            out[member.subject] = FieldResult(
                updated,
                value=float(sum(f.shares for f in today_fills if f.side == "sell")),
                data_backed=True,
            )
        elif op.field == "today_sell_amount":
            out[member.subject] = FieldResult(
                updated,
                value=float(sum((f.amount for f in today_fills if f.side == "sell"), Decimal(0))),
                data_backed=True,
            )
        elif op.field == "today_sell_count":
            out[member.subject] = FieldResult(
                updated,
                value=float(len({f.order_id for f in today_fills if f.side == "sell"})),
                data_backed=True,
            )
        else:
            target_side = (
                "buy"
                if op.field in ("last_buy_price", "last_buy_elapsed_seconds")
                else "sell"
                if op.field in ("last_sell_price", "last_sell_elapsed_seconds")
                else None
            )
            latest = next((f for f in sec_fills if target_side is None or f.side == target_side), None)
            if latest is None:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"交易单元 {pos_key.unit_id} 无对应成交记录，{op.field} 不可计算",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
            elif op.field.endswith("_price"):
                out[member.subject] = FieldResult(updated, value=float(latest.price), data_backed=True)
            elif latest.filled_at is None:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"最近成交缺少成交时间记录，{op.field} 不可计算",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
            else:
                elapsed = max(0.0, (ctx.now - latest.filled_at).total_seconds())
                out[member.subject] = FieldResult(updated, value=elapsed, data_backed=True)
    return out


def _eval_open_order_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        pos_key = _resolve_pos_key(op, member)
        if pos_key is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    "缺少明确交易单元归属",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                ),
            )
            continue
        unit_orders = ctx.get_unit_open_orders(pos_key.unit_id, member.subject)
        sec_orders = [o for o in unit_orders if o.security == member.security]
        if op.field == "inflight_buy_shares":
            out[member.subject] = FieldResult(
                updated,
                value=float(sum(o.remaining_shares for o in sec_orders if o.side == "buy")),
                data_backed=True,
            )
        elif op.field == "inflight_sell_shares":
            out[member.subject] = FieldResult(
                updated,
                value=float(sum(o.remaining_shares for o in sec_orders if o.side == "sell")),
                data_backed=True,
            )
        else:
            attached = (
                next((o for o in member.open_orders if o.unit_id == pos_key.unit_id), None)
                if op.unit_scope == "current"
                else None
            )
            active_order = attached if attached is not None else (sec_orders[0] if sec_orders else None)
            if active_order is None:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"交易单元 {pos_key.unit_id} 当前无在途委托，{op.field} 不可计算",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    ),
                )
            elif op.field == "order_price":
                out[member.subject] = FieldResult(updated, value=float(active_order.order_price), data_backed=True)
            elif op.field == "order_shares":
                out[member.subject] = FieldResult(updated, value=float(active_order.order_shares), data_backed=True)
            elif op.field == "filled_shares":
                out[member.subject] = FieldResult(updated, value=float(active_order.filled_shares), data_backed=True)
            else:
                wait_s = (
                    active_order.wait_seconds
                    if isinstance(active_order, MemberOpenOrder)
                    else max(0.0, (ctx.now - active_order.submitted_at).total_seconds())
                )
                out[member.subject] = FieldResult(updated, value=wait_s, data_backed=True)
    return out


UNIT_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "unit",
        "total_assets",
        "单元总资产",
        "unit",
        "yuan",
        "单元总资产",
        False,
        "交易单元现金与当前全部持仓市值之和（元）",
        prefetch=FieldPrefetchSpec(needs_unit=True, needs_positions=True, live_quote=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "available_cash",
        "单元可用资金",
        "unit",
        "yuan",
        "单元可用资金",
        False,
        "交易单元现金扣除在途买单预占后的可用资金（元）",
        prefetch=FieldPrefetchSpec(needs_unit=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "market_value",
        "单元持仓市值",
        "unit",
        "yuan",
        "单元持仓市值",
        False,
        "交易单元当前全部持仓按最新价计算的市值（元）",
        prefetch=FieldPrefetchSpec(needs_unit=True, needs_positions=True, live_quote=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "holding_count",
        "单元持股数",
        "unit",
        "number",
        "单元持股数",
        False,
        "交易单元当前持有不同证券的只数",
        prefetch=FieldPrefetchSpec(needs_unit=True, needs_positions=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "remaining_holding_quota",
        "单元剩余持股名额",
        "unit",
        "number",
        "单元剩余持股名额",
        False,
        "交易单元最大持股数扣除持仓及在途买单占名额后的剩余名额",
        prefetch=FieldPrefetchSpec(needs_unit=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "position_limit_pct",
        "单元总仓位上限",
        "unit",
        "percent",
        "单元总仓位上限",
        False,
        "交易单元当日生效的总仓位比例上限（比例口径，0.6 表示 60%），免行情读取",
        keywords=("总仓位上限", "仓位上限", "单元仓位上限"),
        prefetch=FieldPrefetchSpec(needs_unit=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "position_ratio",
        "单元当前总仓位",
        "unit",
        "percent",
        "单元当前总仓位",
        False,
        "交易单元当前持仓市值与买入预占资金之和占单元总资产比例（总资产为 0 时为 0）",
        keywords=("当前总仓位", "单元总仓位", "总仓位"),
        prefetch=FieldPrefetchSpec(needs_unit=True, needs_positions=True, live_quote=True),
        evaluate=_eval_unit_field,
    ),
    FieldSpec(
        "unit",
        "open_budget",
        "单元可增持预算",
        "unit",
        "yuan",
        "单元可增持预算",
        False,
        "交易单元在当前生效总仓位上限下的可开仓总资金预算（元）；上限为 0% 或 100% 时免行情",
        keywords=("可增持预算", "可开仓预算", "单元预算"),
        prefetch=FieldPrefetchSpec(needs_unit=True),
        evaluate=_eval_unit_field,
    ),
)

POSITION_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "position",
        "shares",
        "持仓股数",
        "position",
        "shares",
        "持仓股数",
        False,
        "当前持仓总股数（股）",
        prefetch=FieldPrefetchSpec(needs_positions=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "sellable_shares",
        "可卖股数",
        "position",
        "shares",
        "可卖股数",
        False,
        "扣除预占后的当前可卖股数（股）",
        prefetch=FieldPrefetchSpec(needs_positions=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "cost_price",
        "持仓成本价",
        "position",
        "yuan",
        "持仓成本价",
        False,
        "剩余份额含费成本价（元/股）",
        prefetch=FieldPrefetchSpec(needs_positions=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "position_pct",
        "持仓占比",
        "position",
        "percent",
        "持仓占比",
        False,
        "该证券持仓市值占单元总资产比例（比例口径，0.2 表示 20%）",
        prefetch=FieldPrefetchSpec(quote_fields=("last",), needs_unit=True, needs_positions=True, live_quote=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "return_pct",
        "持仓收益率",
        "position",
        "percent",
        "持仓收益率",
        False,
        "相对含费成本收益率（比例口径，0.05 表示 5%）",
        prefetch=FieldPrefetchSpec(quote_fields=("last",), needs_positions=True, live_quote=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "held_days",
        "持有交易日数",
        "position",
        "days",
        "持有交易日数",
        False,
        "按最早剩余批次计算的交易日数",
        prefetch=FieldPrefetchSpec(needs_positions=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "day_start_shares",
        "日初持仓股数",
        "position",
        "shares",
        "日初持仓股数",
        False,
        "该单元该证券当日交易开始前的持仓股数，盘中重开保持",
        prefetch=FieldPrefetchSpec(needs_positions=True),
        evaluate=_eval_position_field,
    ),
    FieldSpec(
        "position",
        "holding_high",
        "买入以来最高价",
        "position",
        "yuan",
        "买入以来最高价",
        False,
        "持仓期间不复权最高价（元）",
        prefetch=FieldPrefetchSpec(needs_positions=True),
        evaluate=_eval_position_field,
    ),
)

TRADE_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "trade",
        "today_buy_shares",
        "今日买入股数",
        "trade",
        "shares",
        "今日买入股数",
        False,
        "该单元该证券今日已成交买入总股数",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "today_buy_amount",
        "今日买入金额",
        "trade",
        "yuan",
        "今日买入金额",
        False,
        "该单元该证券今日已成交买入总金额（元）",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "today_buy_count",
        "今日买入次数",
        "trade",
        "number",
        "今日买入次数",
        False,
        "该单元该证券今日有成交的独立买单张数（分笔计 1，无成交撤单计 0）",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "today_sell_shares",
        "今日卖出股数",
        "trade",
        "shares",
        "今日卖出股数",
        False,
        "该单元该证券今日已成交卖出总股数",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "today_sell_amount",
        "今日卖出金额",
        "trade",
        "yuan",
        "今日卖出金额",
        False,
        "该单元该证券今日已成交卖出总金额（元）",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "today_sell_count",
        "今日卖出次数",
        "trade",
        "number",
        "今日卖出次数",
        False,
        "该单元该证券今日有成交的独立卖单张数（分笔计 1，无成交撤单计 0）",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "last_fill_price",
        "最近成交价",
        "trade",
        "yuan",
        "最近成交价",
        False,
        "该单元该证券最近一笔成交均价（元/股）；无成交时不可计算",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "last_fill_elapsed_seconds",
        "距最近成交秒数",
        "trade",
        "seconds",
        "距最近成交秒数",
        False,
        "当前时刻距最近一笔成交经过的秒数；无成交时不可计算",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "last_buy_price",
        "最近买入价",
        "trade",
        "yuan",
        "最近买入价",
        False,
        "该单元该证券最近一笔买入成交均价（元/股）；无买入成交时不可计算",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "last_buy_elapsed_seconds",
        "距最近买入秒数",
        "trade",
        "seconds",
        "距最近买入秒数",
        False,
        "当前时刻距最近一笔买入成交经过的秒数；无买入成交时不可计算",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "last_sell_price",
        "最近卖出价",
        "trade",
        "yuan",
        "最近卖出价",
        False,
        "该单元该证券最近一笔卖出成交均价（元/股）；无卖出成交时不可计算",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
    FieldSpec(
        "trade",
        "last_sell_elapsed_seconds",
        "距最近卖出秒数",
        "trade",
        "seconds",
        "距最近卖出秒数",
        False,
        "当前时刻距最近一笔卖出成交经过的秒数；无卖出成交时不可计算",
        prefetch=FieldPrefetchSpec(needs_fills=True),
        evaluate=_eval_trade_field,
    ),
)

OPEN_ORDER_SUMMARY_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "open_order",
        "inflight_buy_shares",
        "在途买入股数",
        "open_order",
        "shares",
        "在途买入股数",
        False,
        "该单元该证券当前未终结买单的未成交余量（股）",
        prefetch=FieldPrefetchSpec(needs_open_orders=True),
        evaluate=_eval_open_order_field,
    ),
    FieldSpec(
        "open_order",
        "inflight_sell_shares",
        "在途卖出股数",
        "open_order",
        "shares",
        "在途卖出股数",
        False,
        "该单元该证券当前未终结卖单的未成交余量（股）",
        prefetch=FieldPrefetchSpec(needs_open_orders=True),
        evaluate=_eval_open_order_field,
    ),
)

OPEN_ORDER_DETAIL_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "open_order",
        "order_price",
        "委托限价",
        "open_order",
        "yuan",
        "委托限价",
        False,
        "当前未终结委托限价（元/股）；无在途委托时不可计算",
        prefetch=FieldPrefetchSpec(needs_open_orders=True),
        evaluate=_eval_open_order_field,
    ),
    FieldSpec(
        "open_order",
        "order_shares",
        "委托申报股数",
        "open_order",
        "shares",
        "委托申报股数",
        False,
        "当前未终结委托申报股数；无在途委托时不可计算",
        prefetch=FieldPrefetchSpec(needs_open_orders=True),
        evaluate=_eval_open_order_field,
    ),
    FieldSpec(
        "open_order",
        "filled_shares",
        "委托已成交股数",
        "open_order",
        "shares",
        "委托已成交股数",
        False,
        "当前未终结委托已成交股数；无在途委托时不可计算",
        prefetch=FieldPrefetchSpec(needs_open_orders=True),
        evaluate=_eval_open_order_field,
    ),
    FieldSpec(
        "open_order",
        "wait_seconds",
        "委托等待秒数",
        "open_order",
        "seconds",
        "委托等待秒数",
        False,
        "当前未终结委托自提交以来的等待秒数；无在途委托时不可计算",
        prefetch=FieldPrefetchSpec(needs_open_orders=True),
        evaluate=_eval_open_order_field,
    ),
)

OPEN_ORDER_FIELD_SPECS: tuple[FieldSpec, ...] = (
    *OPEN_ORDER_SUMMARY_FIELD_SPECS,
    *OPEN_ORDER_DETAIL_FIELD_SPECS,
)

__all__ = [
    "OPEN_ORDER_DETAIL_FIELD_SPECS",
    "OPEN_ORDER_FIELD_SPECS",
    "OPEN_ORDER_SUMMARY_FIELD_SPECS",
    "POSITION_FIELD_SPECS",
    "TRADE_FIELD_SPECS",
    "UNIT_FIELD_SPECS",
]
