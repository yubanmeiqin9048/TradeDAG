from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from tradedag_sdk.types import Security, Side, is_etf_security

from tradedag.backtest.models import (
    BacktestAssetFees,
    BacktestAttribution,
    BacktestCashFlow,
    BacktestContribution,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestFillRecord,
    BacktestOrderGroup,
    BacktestOrderRecord,
    BacktestSubmissionPeriod,
    BacktestTradingAnalysis,
    UnsettledHoldingWarning,
)
from tradedag.kernel.rules import ZERO, fee_components, proportional_lot_cost
from tradedag.trading.analytics.trades import (
    SESSION_BUCKET_SPECS,
    ExecutionSample,
    FeeSample,
    TradeSample,
    by_order,
    execution_stats,
    fee_stats,
    rate,
    session_key,
    trade_distributions,
    trade_stats,
)
from tradedag.trading.models import ExecutionStats, FeeRule

_RATIO = Decimal("0.000001")
_SCORE = Decimal("0.0001")


def _execution(orders: Sequence[BacktestOrderRecord]) -> ExecutionStats:
    return execution_stats(ExecutionSample(o.shares, o.order.filled_shares) for o in orders)


def _order_groups(orders: Sequence[BacktestOrderRecord]) -> tuple[BacktestOrderGroup, ...]:
    groups: defaultdict[tuple[str, str, Side], list[BacktestOrderRecord]] = defaultdict(list)
    for order in orders:
        groups[order.workflow_id, order.node_id, order.side].append(order)
    return tuple(
        BacktestOrderGroup(
            workflow_id=workflow,
            workflow_name=items[0].workflow_name,
            node_id=node,
            side=side,
            rejected=sum(item.order.termination in ("rejected", "not_sent") for item in items),
            execution=_execution(items),
        )
        for (workflow, node, side), items in groups.items()
    )


type _Asset = Literal["stock", "etf"]


def _asset(security: Security) -> _Asset:
    return "etf" if is_etf_security(security) else "stock"


def _sessions(orders: Sequence[BacktestOrderRecord]) -> tuple[BacktestSubmissionPeriod, ...]:
    groups: defaultdict[str, list[BacktestOrderRecord]] = defaultdict(list)
    for order in orders:
        groups[session_key(order.submitted_at)].append(order)
    return tuple(
        BacktestSubmissionPeriod(
            label=label,
            execution=_execution(groups[key]),
            turnover=sum((o.order.filled_amount for o in groups[key]), ZERO),
        )
        for key, label in SESSION_BUCKET_SPECS
        if key in groups
    )


def _asset_fees(
    orders: Sequence[BacktestOrderRecord],
    fee_rules: Mapping[str, FeeRule],
    fees: Mapping[_Asset, list[FeeSample]],
    sales: Mapping[_Asset, list[TradeSample]],
) -> tuple[BacktestAssetFees, ...]:
    groups: defaultdict[_Asset, list[BacktestOrderRecord]] = defaultdict(list)
    for order in orders:
        groups[_asset(order.security)].append(order)
    rows: list[BacktestAssetFees] = []
    for asset, items in groups.items():
        commission = stamp = transfer = ZERO
        for rec in items:
            comm, trans, tax = fee_components(fee_rules[rec.unit_id], rec.side, rec.order.filled_amount, rec.security)
            commission += comm
            stamp += tax
            transfer += trans
        rows.append(
            BacktestAssetFees(
                asset=asset,
                fees=fee_stats(fees.get(asset, []), sales.get(asset, [])),
                commission=commission,
                stamp_tax=stamp,
                transfer=transfer,
            )
        )
    return tuple(rows)


def _fee_sample(fill: BacktestFillRecord, rule: FeeRule) -> FeeSample:
    etf = is_etf_security(fill.position.security)
    return FeeSample(
        fill.order_id,
        fill.amount,
        fill.fee,
        rule.etf_commission_rate if etf else rule.commission_rate,
        rule.etf_minimum_commission if etf else rule.minimum_commission,
    )


def _realized(fill: BacktestFillRecord) -> Decimal:
    return fill.realized_pnl if fill.realized_pnl is not None else ZERO


def trading_analysis(
    snapshots: Sequence[BacktestDailySnapshot],
    orders: Sequence[BacktestOrderRecord],
    fills: Sequence[BacktestFillRecord],
    fee_rules: Mapping[str, FeeRule],
    warnings: Sequence[UnsettledHoldingWarning],
) -> BacktestTradingAnalysis:
    """
    由账本的成交移除成本生成逐笔和原单统计。分布按实际匹配批次分摊净回款，末批承接分币尾差。
    """
    fees: defaultdict[_Asset, list[FeeSample]] = defaultdict(list)
    sales: defaultdict[_Asset, list[TradeSample]] = defaultdict(list)
    samples: list[TradeSample] = []
    portions: list[TradeSample] = []
    for fill in fills:
        asset = _asset(fill.position.security)
        fees[asset].append(_fee_sample(fill, fee_rules[fill.position.unit_id]))
        if fill.side != "sell":
            continue
        remaining = fill.shares
        proceeds = fill.amount - fill.fee
        for match in fill.matches:
            net = proportional_lot_cost(proceeds, match.shares, remaining, remaining - match.shares)
            portions.append(
                TradeSample(fill.order_id, net - match.cost, match.cost, match.buy_at, match.buy_date, match.held_days)
            )
            remaining -= match.shares
            proceeds -= net
        first = fill.matches[0]
        samples.append(
            TradeSample(
                fill.order_id, _realized(fill), fill.cost_removed, first.buy_at, first.buy_date, first.held_days
            )
        )
        sales[asset].append(samples[-1])
    ratios = [s.exposure.position_ratio for s in snapshots if s.exposure.position_ratio is not None]
    return BacktestTradingAnalysis(
        orders=trade_stats(by_order(samples), rate_quant=_RATIO, score_quant=_SCORE),
        fills=trade_stats(samples, rate_quant=_RATIO, score_quant=_SCORE),
        distributions=trade_distributions(portions),
        fees=fee_stats((sample for group in fees.values() for sample in group), samples),
        sessions=_sessions(orders),
        asset_fees=_asset_fees(orders, fee_rules, fees, sales),
        execution=_execution(orders),
        nodes=_order_groups(orders),
        average_position=rate(sum(ratios, ZERO), len(ratios), _RATIO),
        maximum_position=max(ratios, default=None),
        cash_days=sum(s.holding_count == 0 for s in snapshots),
        unsettled_ratio=rate(sum((w.market_value for w in warnings), ZERO), snapshots[-1].total_equity, _RATIO)
        if snapshots
        else None,
    )


def cash_flows(
    snapshots: Sequence[BacktestDailySnapshot],
    fills: Sequence[BacktestFillRecord],
    dividends: Sequence[BacktestDividendRecord],
    opening_cash: Decimal,
) -> dict[date, BacktestCashFlow]:
    """
    按交易日核对实际现金与买卖成交、费用及现金分红。
    """
    amounts: defaultdict[tuple[date, Side], Decimal] = defaultdict(Decimal)
    income: defaultdict[date, Decimal] = defaultdict(Decimal)
    for fill in fills:
        amounts[fill.trading_date, fill.side] += fill.amount
    for div in dividends:
        income[div.ex_date] += div.cash_payout
    result: dict[date, BacktestCashFlow] = {}
    for snap in snapshots:
        day = snap.trading_date
        purchases, sales = amounts[day, "buy"], amounts[day, "sell"]
        result[day] = BacktestCashFlow(
            opening_cash=opening_cash,
            purchases=purchases,
            sales=sales,
            dividends=income[day],
            difference=snap.cash - (opening_cash + sales - purchases + income[day] - snap.fee_amount),
        )
        opening_cash = snap.cash
    return result


@dataclass
class _Contribution:
    realized: Decimal = ZERO
    floating: Decimal = ZERO
    dividends: Decimal = ZERO
    fees: Decimal = ZERO
    turnover: Decimal = ZERO
    ending_value: Decimal = ZERO

    def row(
        self, opening: Decimal, *, unit_id: str | None = None, security: Security | None = None
    ) -> BacktestContribution:
        pnl = self.realized + self.floating + self.dividends
        return BacktestContribution(
            unit_id=unit_id,
            security=security,
            realized_pnl=self.realized,
            unrealized_change=self.floating,
            dividends=self.dividends,
            fees=self.fees,
            turnover=self.turnover,
            ending_value=self.ending_value,
            total_pnl=pnl,
            contribution=rate(pnl, opening, _RATIO),
        )


def attribution(
    start: date,
    end: date,
    opening: Decimal,
    closing: Decimal,
    units: Sequence[str],
    positions: Sequence[BacktestDailyPosition],
    fills: Sequence[BacktestFillRecord],
    dividends: Sequence[BacktestDividendRecord],
) -> BacktestAttribution:
    """
    用区间两端的持仓快照与区间内的账本流水解释权益变化。每笔流水分别进入一个单元和一只证券。
    """
    by_unit = {uid: _Contribution() for uid in units}
    by_asset: defaultdict[_Asset, _Contribution] = defaultdict(_Contribution)
    by_security: defaultdict[Security, _Contribution] = defaultdict(_Contribution)
    for position in positions:
        for group in (by_unit[position.unit_id], by_security[position.security], by_asset[_asset(position.security)]):
            if position.trading_date == end:
                group.ending_value += position.market_value
                group.floating += position.unrealized_pnl
            else:
                group.floating -= position.unrealized_pnl
    for fill in fills:
        for group in (
            by_unit[fill.position.unit_id],
            by_security[fill.position.security],
            by_asset[_asset(fill.position.security)],
        ):
            group.realized += _realized(fill)
            group.fees += fill.fee
            group.turnover += fill.amount
    for div in dividends:
        for group in (by_unit[div.unit_id], by_security[div.security], by_asset[_asset(div.security)]):
            group.dividends += div.cash_payout
    return BacktestAttribution(
        start_date=start,
        end_date=end,
        opening_equity=opening,
        total_pnl=closing - opening,
        by_asset={asset: group.row(opening) for asset, group in by_asset.items()},
        by_unit=tuple(
            sorted((group.row(opening, unit_id=uid) for uid, group in by_unit.items()), key=lambda row: -row.total_pnl)
        ),
        by_security=tuple(
            sorted(
                (group.row(opening, security=sec) for sec, group in by_security.items()), key=lambda row: -row.total_pnl
            )
        ),
    )
