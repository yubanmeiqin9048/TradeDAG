from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace

from tradedag_sdk.types import Problem, Rejected, Subject, is_etf_security, security_type_code

from tradedag.formula.engine import resolve_etf_quote
from tradedag.formula.language import ETF_QUOTE_FIELDS
from tradedag.formula.models import FieldRefValue
from tradedag.workflow.models import ComputedValue, Member

from .registry import (
    LIVE_QUOTE_FIELDS,
    MEMBER_EVAL_ERROR_CODES,
    FieldEvalContext,
    FieldPrefetchSpec,
    FieldResult,
    FieldSpec,
)


def _eval_security_type(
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
        sec = op.security or member.security
        out[member.subject] = FieldResult(updated, value=float(security_type_code(sec)), data_backed=True)
    return out


def _eval_quote_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    assert spec.quote_field is not None
    qf = spec.quote_field
    etf_field = qf in ("iopv", "premium_rate")
    fields = ETF_QUOTE_FIELDS if etf_field else (qf,)
    rows = [m for m in members if not etf_field or is_etf_security(op.security or m.security)]
    ctx.fetch_quotes_batch(rows, fields, security_override=op.security)
    need_set = frozenset(fields)
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        sec = op.security or member.security
        if etf_field and not is_etf_security(sec):
            problem = resolve_etf_quote(sec, qf, None)
            assert isinstance(problem, Problem)
            out[member.subject] = FieldResult(
                updated,
                problem=replace(problem, node_id=ctx.node_id, subject=member.subject),
            )
            continue
        raw = ctx.lookup_quote(sec, need_set)
        if raw is None:
            out[member.subject] = FieldResult(
                updated,
                problem=Problem("missing_input", "行情字段缺失", node_id=ctx.node_id, subject=member.subject, field=qf),
            )
            continue
        if isinstance(raw, Problem):
            if raw.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(raw, node_id=ctx.node_id, subject=member.subject, field=qf))
            out[member.subject] = FieldResult(
                updated,
                problem=replace(raw, node_id=ctx.node_id, subject=member.subject, field=qf),
            )
            continue
        field_problem = next((p for p in raw.problems if p.field in need_set), None)
        if field_problem is not None:
            if field_problem.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(field_problem, node_id=ctx.node_id, subject=member.subject))
            out[member.subject] = FieldResult(
                updated,
                problem=replace(field_problem, node_id=ctx.node_id, subject=member.subject),
            )
            continue
        ctx.add_member_evidence(member.subject, raw.stamp, ctx.ttl if qf in LIVE_QUOTE_FIELDS else None)
        if qf == "main_net_inflow":
            if raw.flow_stamp is None or raw.flow_stamp.trading_date != raw.stamp.trading_date:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "主力净流入缺失",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=qf,
                    ),
                )
                continue
            ctx.add_member_evidence(member.subject, raw.flow_stamp, ctx.ttl)
        if etf_field:
            evaluated = resolve_etf_quote(sec, qf, raw)
            if isinstance(evaluated, Problem):
                out[member.subject] = FieldResult(
                    updated,
                    problem=replace(evaluated, node_id=ctx.node_id, subject=member.subject),
                )
            else:
                out[member.subject] = FieldResult(updated, value=evaluated, data_backed=True)
            continue
        v = getattr(raw, qf)
        if v is None or not math.isfinite(v):
            out[member.subject] = FieldResult(
                updated,
                problem=Problem(
                    "missing_input",
                    f"行情字段 {spec.label} 缺失",
                    node_id=ctx.node_id,
                    subject=member.subject,
                    field=qf,
                ),
            )
            continue
        val = float(v)
        out[member.subject] = FieldResult(updated, value=val, data_backed=True)
    return out


def _eval_fact_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    spec: FieldSpec,
    _rank_data_backed: bool,
    _local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    assert spec.fact_field is not None
    ff = spec.fact_field
    ctx.fetch_facts_batch(members, (ff,), security_override=op.security)
    need_set = frozenset((ff,))
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        sec = op.security or member.security
        raw = ctx.lookup_facts(sec, need_set)
        if raw is None or isinstance(raw, Problem):
            prob = raw if isinstance(raw, Problem) else Problem("missing_input", "行情事实缺失", field=ff)
            if prob.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(prob, node_id=ctx.node_id, subject=member.subject, field=ff))
            out[member.subject] = FieldResult(
                updated,
                problem=replace(prob, node_id=ctx.node_id, subject=member.subject, field=ff),
            )
            continue
        field_problem = next((p for p in raw.problems if p.field == ff), None)
        if field_problem is not None:
            if field_problem.code not in MEMBER_EVAL_ERROR_CODES:
                raise Rejected(replace(field_problem, node_id=ctx.node_id, subject=member.subject))
            out[member.subject] = FieldResult(
                updated,
                problem=replace(field_problem, node_id=ctx.node_id, subject=member.subject),
            )
            continue
        ctx.add_member_evidence(member.subject, raw.stamp)
        if raw.finance_stamp is not None:
            ctx.add_member_evidence(member.subject, raw.finance_stamp)
        if ff == "listing_date":
            if (
                raw.listing_date is None
                or raw.finance_stamp is None
                or raw.listing_date > raw.finance_stamp.trading_date
            ):
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        "上市日期缺失",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=ff,
                    ),
                )
                continue
            out[member.subject] = FieldResult(
                updated,
                value=float((raw.finance_stamp.trading_date - raw.listing_date).days),
                data_backed=True,
            )
        elif ff in ("upper_limit", "lower_limit"):
            limit_val = getattr(raw, ff)
            if limit_val is None or not math.isfinite(limit_val) or limit_val <= 0:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"行情字段 {spec.label} 缺失",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=ff,
                    ),
                )
                continue
            out[member.subject] = FieldResult(updated, value=float(limit_val), data_backed=True)
        else:
            shares = getattr(raw, ff)
            if shares is None or not math.isfinite(shares) or shares <= 0:
                out[member.subject] = FieldResult(
                    updated,
                    problem=Problem(
                        "missing_input",
                        f"{spec.label}缺失",
                        node_id=ctx.node_id,
                        subject=member.subject,
                        field=ff,
                    ),
                )
                continue
            out[member.subject] = FieldResult(updated, value=float(shares), data_backed=True)
    return out


MARKET_FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "market",
        "last",
        "最新价",
        "market",
        "yuan",
        "DYNAINFO(7)",
        True,
        "当前最新成交价（元）",
        quote_field="last",
        keywords=("现价", "最新"),
        prefetch=FieldPrefetchSpec(quote_fields=("last",), live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "open",
        "开盘价",
        "market",
        "yuan",
        "DYNAINFO(4)",
        True,
        "当日开盘价（元）",
        quote_field="open",
        keywords=("开盘价", "今开", "开盘"),
        prefetch=FieldPrefetchSpec(quote_fields=("open",)),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "high",
        "当日最高价",
        "market",
        "yuan",
        "DYNAINFO(5)",
        True,
        "当日最高价（元）",
        quote_field="high",
        keywords=("最高价", "最高"),
        prefetch=FieldPrefetchSpec(quote_fields=("high",), live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "low",
        "当日最低价",
        "market",
        "yuan",
        "DYNAINFO(6)",
        True,
        "当日最低价（元）",
        quote_field="low",
        keywords=("最低价", "最低"),
        prefetch=FieldPrefetchSpec(quote_fields=("low",), live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "previous_close",
        "昨收价",
        "market",
        "yuan",
        "DYNAINFO(3)",
        True,
        "有效昨日收盘价（元）",
        quote_field="previous_close",
        keywords=("昨收", "前收盘价"),
        prefetch=FieldPrefetchSpec(quote_fields=("previous_close",)),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "change_rate",
        "涨跌幅",
        "market",
        "percent",
        "DYNAINFO(14)",
        True,
        "相对昨收涨跌幅（比例口径，0.05 表示 5%）",
        quote_field="change_rate",
        keywords=("涨幅",),
        prefetch=FieldPrefetchSpec(quote_fields=("change_rate",), live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "amount",
        "当日成交额",
        "market",
        "yuan",
        "DYNAINFO(10)",
        True,
        "当日累计成交额（元）",
        quote_field="amount",
        keywords=("成交额", "总额"),
        prefetch=FieldPrefetchSpec(quote_fields=("amount",), live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "upper_limit",
        "涨停价",
        "market",
        "yuan",
        "涨停价",
        True,
        "当日涨停价（元，指数不适用）",
        fact_field="upper_limit",
        keywords=("涨停",),
        prefetch=FieldPrefetchSpec(fact_fields=("upper_limit",)),
        evaluate=_eval_fact_field,
    ),
    FieldSpec(
        "market",
        "lower_limit",
        "跌停价",
        "market",
        "yuan",
        "跌停价",
        True,
        "当日跌停价（元，指数不适用）",
        fact_field="lower_limit",
        keywords=("跌停",),
        prefetch=FieldPrefetchSpec(fact_fields=("lower_limit",)),
        evaluate=_eval_fact_field,
    ),
    FieldSpec(
        "market",
        "auction_amount",
        "竞价成交额",
        "market",
        "yuan",
        "DYNAINFO(15)",
        True,
        "当日 09:25 集合竞价成交额（元）",
        quote_field="auction_amount",
        keywords=("开盘金额", "竞价金额", "竞价"),
        prefetch=FieldPrefetchSpec(quote_fields=("auction_amount",)),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "auction_unmatched_amount",
        "竞价未匹配额",
        "market",
        "yuan",
        "竞价未匹配额",
        True,
        "当日 09:25 开盘集合竞价未匹配净额（元，买余为正、卖余为负，指数不适用）",
        quote_field="auction_unmatched_amount",
        keywords=("竞价", "未匹配额", "未匹配", "买压", "卖压"),
        prefetch=FieldPrefetchSpec(quote_fields=("auction_unmatched_amount",)),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "auction_unmatched_ratio",
        "竞价未匹配比",
        "market",
        "percent",
        "竞价未匹配比",
        True,
        "当日 09:25 开盘集合竞价未匹配净量与已匹配量之比（比例口径，-0.03 表示 -3%，指数不适用）",
        quote_field="auction_unmatched_ratio",
        keywords=("竞价", "未匹配比", "未匹配", "买压", "卖压"),
        prefetch=FieldPrefetchSpec(quote_fields=("auction_unmatched_ratio",)),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "main_net_inflow",
        "当日主力净流入",
        "market",
        "yuan",
        "当日主力净流入",
        True,
        "当日主力资金净流入（元）",
        quote_field="main_net_inflow",
        prefetch=FieldPrefetchSpec(quote_fields=("main_net_inflow",)),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "iopv",
        "IOPV",
        "market",
        "yuan",
        "DYNAINFO(54)",
        True,
        "场内 ETF 盘中实时参考净值（元/份），非 ETF 或缺少有效正值时不可计算",
        quote_field="iopv",
        keywords=("IOPV", "参考净值", "基金净值", "净值"),
        prefetch=FieldPrefetchSpec(quote_fields=ETF_QUOTE_FIELDS, live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "premium_rate",
        "折溢价率",
        "market",
        "percent",
        "折溢价率",
        True,
        "场内 ETF 最新价相对实时 IOPV 的折价或溢价比例（最新价 / IOPV - 1，0.015 表示 1.5%），非 ETF 或缺值时不可计算",
        quote_field="premium_rate",
        keywords=("溢价率", "折价率", "折溢价", "IOPV"),
        prefetch=FieldPrefetchSpec(quote_fields=ETF_QUOTE_FIELDS, live_quote=True),
        evaluate=_eval_quote_field,
    ),
    FieldSpec(
        "market",
        "security_type",
        "品种类型",
        "market",
        "number",
        "FINANCE(3)",
        True,
        "沪深品种类型：0 指数、1 主板、3 创业板、4 科创板、7 基金/场内 ETF（静态求值，不触发网络请求）",
        keywords=("ETF", "场内ETF", "基金", "品种", "主板", "创业板", "科创板", "FINANCE(3)"),
        prefetch=FieldPrefetchSpec(),
        evaluate=_eval_security_type,
    ),
    FieldSpec(
        "market",
        "listing_days",
        "上市自然日数",
        "market",
        "days",
        "FINANCE(42)",
        True,
        "按自然日计算的上市天数，上市当日为 0",
        fact_field="listing_date",
        keywords=("上市天数", "上市"),
        prefetch=FieldPrefetchSpec(fact_fields=("listing_date",)),
        evaluate=_eval_fact_field,
    ),
)

__all__ = ["MARKET_FIELD_SPECS"]
