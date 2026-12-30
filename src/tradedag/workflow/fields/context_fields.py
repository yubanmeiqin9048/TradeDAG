from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal

from tradedag_sdk.types import BEIJING, Problem, Subject

from tradedag.formula.models import FieldRefValue
from tradedag.workflow.models import ComputedValue, Member

from .registry import (
    FieldEvalContext,
    FieldPrefetchSpec,
    FieldResult,
    FieldSpec,
    lookup_computed_value,
)


def _eval_advice_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    if not members:
        return {}
    pct, stamp = ctx.get_position_advice()
    val = float(pct)
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        ctx.add_member_evidence(member.subject, stamp)
        out[member.subject] = FieldResult(updated, value=val, data_backed=True)
    return out


def _eval_source_field(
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
        val = member.strategy_hit_count
        if val is None:
            prob = Problem(
                "missing_input",
                "缺少完整来源策略快照，无法计算来源策略命中数",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        else:
            out[member.subject] = FieldResult(updated, value=float(val), data_backed=True)
    return out


def _eval_watchlist_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    now = ctx.now
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        wm = member.watchlist_snapshot
        if wm is None:
            prob = Problem(
                "missing_input",
                "当前股票缺少股票池入池快照",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            continue
        if op.field == "entry_price":
            if wm.entry_price is None:
                prob = (
                    replace(wm.entry_price_problem, node_id=ctx.node_id, subject=member.subject, field=op.field)
                    if wm.entry_price_problem is not None
                    else Problem(
                        "missing_input",
                        "入池时缺少有效报价",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=op.field,
                    )
                )
                out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            else:
                out[member.subject] = FieldResult(updated, value=float(wm.entry_price), data_backed=True)
        elif op.field == "entry_rank":
            if wm.entry_rank is None:
                prob = Problem(
                    "missing_input",
                    "入池快照未记录名次",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                )
                out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            else:
                out[member.subject] = FieldResult(updated, value=float(wm.entry_rank), data_backed=True)
        elif op.field == "entry_score":
            if wm.entry_score is None:
                prob = Problem(
                    "missing_input",
                    "入池快照未记录评分",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=op.field,
                )
                out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            else:
                out[member.subject] = FieldResult(updated, value=wm.entry_score, data_backed=True)
        elif op.field == "days_in_watchlist":
            days = max(0, (now.astimezone(BEIJING).date() - wm.entered_at.astimezone(BEIJING).date()).days)
            out[member.subject] = FieldResult(updated, value=float(days), data_backed=True)
        elif op.field == "elapsed_seconds_in_watchlist":
            elapsed = max(0.0, (now - wm.entered_at).total_seconds())
            out[member.subject] = FieldResult(updated, value=elapsed, data_backed=True)
        else:
            prob = Problem(
                "invalid",
                f"不支持的股票池字段 {op.field}",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
    return out


def _eval_sort_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _spec: FieldSpec,
    rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        val = member.rank if op.field == "rank" else member.score
        if val is None:
            prob = Problem("missing_input", "缺少排序依据", node_id=ctx.node_id, subject=member.subject, field=op.field)
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        else:
            out[member.subject] = FieldResult(updated, value=float(val), data_backed=rank_data_backed)
    return out


def _eval_event_field(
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
        oe = member.order_event
        if oe is None:
            prob = Problem(
                "missing_input",
                "当前股票缺少委托事件事实",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            continue
        val_map: dict[str, tuple[Decimal | int | None, str]] = {
            "fill_price": (oe.fill_price, "当前委托事件缺少本笔成交价"),
            "fill_shares": (oe.fill_shares, "当前委托事件缺少本笔成交股数"),
            "cumulative_filled_shares": (oe.cumulative_filled_shares, "当前委托事件缺少累计成交股数"),
            "cumulative_filled_amount": (oe.cumulative_filled_amount, "当前委托事件缺少累计成交金额"),
        }
        if op.field not in val_map:
            prob = Problem(
                "invalid",
                f"不支持的委托事件字段 {op.field}",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            continue
        raw_val, missing_msg = val_map[op.field]
        if raw_val is None:
            prob = Problem(
                "missing_input",
                missing_msg,
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        else:
            out[member.subject] = FieldResult(updated, value=float(raw_val), data_backed=True)
    return out


def evaluate_watchlist_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    """
    求值动态命名空间 watchlist_field 下的入池快照命名字段。
    """
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        wm = member.watchlist_snapshot
        if wm is None:
            prob = Problem(
                "missing_input",
                "当前股票缺少股票池入池快照",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
            continue
        sf = next((item for item in wm.snapshot_fields if item.name == op.field), None)
        if sf is None:
            prob = Problem(
                "missing_input",
                f"入池快照缺少字段「{op.field}」",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        elif sf.problem is not None:
            out[member.subject] = FieldResult(
                updated,
                problem=replace(sf.problem, node_id=ctx.node_id, subject=member.subject, field=op.field),
                data_backed=False,
            )
        elif sf.value is None:
            prob = Problem(
                "missing_input",
                f"入池快照字段「{op.field}」不可计算",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        else:
            out[member.subject] = FieldResult(updated, value=sf.value, data_backed=True)
    return out


def evaluate_computed_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    _rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    """
    求值动态命名空间 computed 下的上游或本节点先前已计算的命名字段。
    """
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        cv = lookup_computed_value(member, op.field, op.source_node_id, local_computed)
        if cv is None:
            prob = Problem(
                "missing_input",
                f"缺少计算字段「{op.field}」",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        elif cv.problem is not None:
            out[member.subject] = FieldResult(updated, problem=cv.problem, data_backed=False)
        elif cv.value is None or not math.isfinite(cv.value):
            prob = Problem(
                "missing_input",
                f"计算字段「{op.field}」无效",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
            out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
        else:
            out[member.subject] = FieldResult(updated, value=float(cv.value), data_backed=True)
    return out


ADVICE_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "advice",
        "position_pct",
        "外部建议仓位",
        "advice",
        "percent",
        "外部建议仓位",
        False,
        "来自外部仓位建议插件的当日目标总仓位比例（比例口径，0.6 表示 60%）",
        keywords=("外部建议仓位", "建议仓位", "总仓位建议", "仓位建议"),
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_advice_field,
    ),
)

SOURCE_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "source",
        "strategy_hit_count",
        "来源策略命中数",
        "source",
        "number",
        "来源策略命中数",
        False,
        "按不同外部选股策略完整原始快照去重统计的命中数",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_source_field,
    ),
)

WATCHLIST_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "watchlist",
        "entry_price",
        "入池价格",
        "watchlist",
        "yuan",
        "入池价格",
        False,
        "入池时固定的最新成交价（元）；入池缺少报价时不可计算",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_watchlist_field,
    ),
    FieldSpec(
        "watchlist",
        "entry_rank",
        "入池名次",
        "watchlist",
        "number",
        "入池名次",
        False,
        "入池时记录的上游排序名次",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_watchlist_field,
    ),
    FieldSpec(
        "watchlist",
        "entry_score",
        "入池评分",
        "watchlist",
        "number",
        "入池评分",
        False,
        "入池时记录的上游排序得分",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_watchlist_field,
    ),
    FieldSpec(
        "watchlist",
        "days_in_watchlist",
        "入池天数",
        "watchlist",
        "days",
        "入池天数",
        False,
        "按北京时间自然日计算的入池天数，入池当日为 0",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_watchlist_field,
    ),
    FieldSpec(
        "watchlist",
        "elapsed_seconds_in_watchlist",
        "入池经过秒数",
        "watchlist",
        "seconds",
        "入池经过秒数",
        False,
        "自入池时刻起至今经过的秒数",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_watchlist_field,
    ),
)

SORT_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "sort",
        "rank",
        "排序名次",
        "sort",
        "number",
        "排序名次",
        False,
        "上游排序产生的稳定名次（从 1 开始）",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_sort_field,
    ),
    FieldSpec(
        "sort",
        "score",
        "排序得分",
        "sort",
        "number",
        "排序得分",
        False,
        "上游单项或加权排序产生的得分",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_sort_field,
    ),
)

EVENT_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "event",
        "fill_price",
        "本笔成交价",
        "event",
        "yuan",
        "本笔成交价",
        False,
        "本笔成交价格（元/股）",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_event_field,
    ),
    FieldSpec(
        "event",
        "fill_shares",
        "本笔成交股数",
        "event",
        "shares",
        "本笔成交股数",
        False,
        "本笔成交股数（股）",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_event_field,
    ),
    FieldSpec(
        "event",
        "cumulative_filled_shares",
        "累计成交股数",
        "event",
        "shares",
        "累计成交股数",
        False,
        "原单累计成交股数（股）",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_event_field,
    ),
    FieldSpec(
        "event",
        "cumulative_filled_amount",
        "累计成交金额",
        "event",
        "yuan",
        "累计成交金额",
        False,
        "原单累计成交金额（元）",
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_event_field,
    ),
)

__all__ = [
    "ADVICE_FIELD_SPECS",
    "EVENT_FIELD_SPECS",
    "SORT_FIELD_SPECS",
    "SOURCE_FIELD_SPECS",
    "WATCHLIST_FIELD_SPECS",
    "evaluate_computed_field",
    "evaluate_watchlist_field",
]
