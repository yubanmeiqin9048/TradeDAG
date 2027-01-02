from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal

from tradedag_sdk.types import Security, Side

from tradedag.backtest.models import BacktestFillAggregate, BacktestFillComparison, FillDifference
from tradedag.trading.models import FillRecord

type _FillKey = tuple[date, str | None, Security, Side]


def _sort_key(key: _FillKey) -> tuple[date, str, str, str, Side]:
    day, unit_id, security, side = key
    return day, unit_id or "", security.market, security.code, side


def _aggregate(fills: Sequence[FillRecord]) -> BacktestFillAggregate:
    shares = sum(fill.shares for fill in fills)
    amount = sum((fill.amount for fill in fills), Decimal(0))
    return BacktestFillAggregate(
        shares=shares,
        amount=amount,
        weighted_price=amount / shares,
        fees=sum((fill.fee for fill in fills), Decimal(0)),
        order_count=len({fill.order_id for fill in fills}),
        fill_count=len(fills),
    )


def compare_fills(
    fills_by_report: Mapping[str, Sequence[FillRecord]],
    trading_days: set[date],
    unit_ids: set[str] | None,
) -> tuple[BacktestFillComparison, ...]:
    """
    在共同完整交易日内对齐全部实际成交并标记差异。指定共同单元时逐单元比较，传入 None 时按各视角的已筛选成交汇总。
    """
    groups: dict[_FillKey, dict[str, BacktestFillAggregate]] = defaultdict(dict)
    names: dict[tuple[str, str], str] = {}
    for report_id, fills in fills_by_report.items():
        buckets: dict[_FillKey, list[FillRecord]] = defaultdict(list)
        for fill in fills:
            if fill.trading_date not in trading_days:
                continue
            if unit_ids is not None and fill.position.unit_id not in unit_ids:
                continue
            security = fill.position.security
            if security.name:
                names.setdefault((security.market, security.code), security.name)
            unit_id = fill.position.unit_id if unit_ids is not None else None
            buckets[fill.trading_date, unit_id, security, fill.side].append(fill)
        for key, bucket in buckets.items():
            groups[key][report_id] = _aggregate(bucket)

    fields: tuple[FillDifference, ...] = ("shares", "amount", "weighted_price", "fees", "order_count", "fill_count")
    rows: list[BacktestFillComparison] = []
    for key in sorted(groups, key=_sort_key):
        group = groups[key]
        differences: list[FillDifference] = []
        if len(group) < len(fills_by_report):
            differences.append("presence")
        differences.extend(field for field in fields if len({getattr(v, field) for v in group.values()}) > 1)
        day, unit_id, security, side = key
        resolved_name = security.name or names.get((security.market, security.code))
        resolved_security = Security(security.market, security.code, resolved_name)
        rows.append(
            BacktestFillComparison(
                trading_date=day,
                unit_id=unit_id,
                security=resolved_security,
                side=side,
                values={report_id: group.get(report_id) for report_id in fills_by_report},
                differences=tuple(differences),
                split_only=bool(differences) and set(differences) <= {"order_count", "fill_count"},
            )
        )
    return tuple(rows)
