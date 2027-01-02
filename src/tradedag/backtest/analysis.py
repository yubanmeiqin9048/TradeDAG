from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from tradedag_sdk.types import PositionKey, Security, Side, is_etf_security

from tradedag.backtest.models import (
    BacktestAssetFees,
    BacktestAttribution,
    BacktestCashFlow,
    BacktestContribution,
    BacktestDailyPosition,
    BacktestDailySnapshot,
    BacktestDividendRecord,
    BacktestFillRecord,
    BacktestImpedimentGroup,
    BacktestLotMatch,
    BacktestNodeContribution,
    BacktestOrderGroup,
    BacktestOrderRecord,
    BacktestPositionCycle,
    BacktestPositionCycles,
    BacktestSecurityExecution,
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


def _sell_fill_portions(fill: BacktestFillRecord) -> list[tuple[int, BacktestLotMatch, Decimal]]:
    remaining = fill.shares
    proceeds = fill.amount - fill.fee
    result: list[tuple[int, BacktestLotMatch, Decimal]] = []
    for idx, match in enumerate(fill.matches):
        net = proportional_lot_cost(proceeds, match.shares, remaining, remaining - match.shares)
        result.append((idx, match, net))
        remaining -= match.shares
        proceeds -= net
    return result


def _node_trade_samples(fills: Sequence[BacktestFillRecord]) -> dict[tuple[str, str, Side], list[TradeSample]]:
    grouped: defaultdict[tuple[str, str, Side], list[TradeSample]] = defaultdict(list)
    for fill in fills:
        if fill.side != "sell":
            continue
        for idx, match, net in _sell_fill_portions(fill):
            if match.buy_workflow_id and match.buy_node_id:
                grouped[match.buy_workflow_id, match.buy_node_id, "buy"].append(
                    TradeSample(
                        match.buy_fill_id or f"{fill.fill_id}:{idx}",
                        net - match.cost,
                        match.cost,
                        match.buy_at,
                        match.buy_date,
                        match.held_days,
                    )
                )
        first = fill.matches[0] if fill.matches else None
        grouped[fill.workflow_id, fill.main_node_id, "sell"].append(
            TradeSample(
                fill.order_id,
                _realized(fill),
                fill.cost_removed,
                first.buy_at if first else None,
                first.buy_date if first else None,
                first.held_days if first else None,
            )
        )
    return grouped


def _order_groups(
    orders: Sequence[BacktestOrderRecord],
    fills: Sequence[BacktestFillRecord],
    node_names: Mapping[tuple[str, str], str],
    workflow_names: Mapping[str, str],
) -> tuple[BacktestOrderGroup, ...]:
    groups: defaultdict[tuple[str, str, Side], list[BacktestOrderRecord]] = defaultdict(list)
    resolved_wf_names = dict(workflow_names)
    for order in orders:
        groups[order.workflow_id, order.node_id, order.side].append(order)
        if order.workflow_name:
            resolved_wf_names.setdefault(order.workflow_id, order.workflow_name)
    realized_by_node = {
        key: trade_stats(by_order(samples), rate_quant=_RATIO, score_quant=_SCORE)
        for key, samples in _node_trade_samples(fills).items()
    }
    rows: list[BacktestOrderGroup] = [
        BacktestOrderGroup(
            workflow_id=workflow,
            workflow_name=items[0].workflow_name or resolved_wf_names.get(workflow, workflow),
            node_id=node,
            side=side,
            rejected=sum(item.order.termination in ("rejected", "not_sent") for item in items),
            execution=_execution(items),
            node_name=node_names.get((workflow, node)) or node,
            realized=realized_by_node.get((workflow, node, side)),
        )
        for (workflow, node, side), items in groups.items()
    ]
    for (workflow, node, side), stats in realized_by_node.items():
        if (workflow, node, side) in groups:
            continue
        rows.append(
            BacktestOrderGroup(
                workflow_id=workflow,
                workflow_name=resolved_wf_names.get(workflow, workflow),
                node_id=node,
                side=side,
                rejected=0,
                execution=execution_stats(()),
                node_name=node_names.get((workflow, node)) or node,
                realized=stats,
            )
        )
    return tuple(rows)


def _node_contributions(
    fills: Sequence[BacktestFillRecord],
    opening: Decimal,
    node_names: Mapping[tuple[str, str], str],
    workflow_names: Mapping[str, str],
) -> tuple[BacktestNodeContribution, ...]:
    rows: list[BacktestNodeContribution] = []
    for (workflow_id, node_id, side), raw_samples in _node_trade_samples(fills).items():
        merged = by_order(raw_samples)
        stats = trade_stats(merged, rate_quant=_RATIO, score_quant=_SCORE)
        rows.append(
            BacktestNodeContribution(
                workflow_id=workflow_id,
                workflow_name=workflow_names.get(workflow_id) or workflow_id,
                node_id=node_id,
                node_name=node_names.get((workflow_id, node_id)) or node_id,
                side=side,
                stats=stats,
                cost_removed=sum((sample.cost for sample in merged), ZERO),
                contribution=rate(stats.realized_pnl, opening, _RATIO),
            )
        )
    return tuple(sorted(rows, key=lambda row: (-row.stats.realized_pnl, row.side, row.workflow_id, row.node_id)))


type _Asset = Literal["stock", "etf"]


def _asset(security: Security) -> _Asset:
    return "etf" if is_etf_security(security) else "stock"


def _impediments(orders: Sequence[BacktestOrderRecord]) -> tuple[BacktestImpedimentGroup, ...]:
    groups: defaultdict[str | None, list[BacktestOrderRecord]] = defaultdict(list)
    for record in orders:
        if record.order.filled_shares >= record.shares:
            continue
        reason = record.impediments.last.reason if record.impediments else None
        groups[reason].append(record)
    return tuple(
        BacktestImpedimentGroup(
            reason=reason,
            order_count=len(items),
            partial_count=sum(item.order.filled_shares > 0 for item in items),
            unfilled_shares=sum(item.shares - item.order.filled_shares for item in items),
        )
        for reason, items in sorted(groups.items(), key=lambda pair: -len(pair[1]))
    )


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
    groups: Mapping[_Asset, list[BacktestOrderRecord]],
    fee_rules: Mapping[str, FeeRule],
    fees: Mapping[_Asset, list[FeeSample]],
    sales: Mapping[_Asset, list[TradeSample]],
) -> tuple[BacktestAssetFees, ...]:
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


@dataclass
class _PositionCycle:
    first: BacktestFillRecord
    first_day: int
    unit_name: str
    bought: int = 0
    added: int = 0
    sold: int = 0
    buy_fees: Decimal = ZERO
    sell_fees: Decimal = ZERO
    dividends: Decimal = ZERO
    realized: Decimal = ZERO
    cost_removed: Decimal = ZERO

    @property
    def remaining(self) -> int:
        return self.bought + self.added - self.sold

    def row(self, day: int, sale: BacktestFillRecord | None = None) -> BacktestPositionCycle:
        net = self.realized + self.dividends
        return BacktestPositionCycle(
            position=self.first.position,
            unit_name=self.unit_name,
            opened_at=self.first.filled_at or self.first.trading_date,
            closed_at=(sale.filled_at or sale.trading_date) if sale else None,
            held_days=day - self.first_day,
            bought_shares=self.bought,
            added_shares=self.added,
            sold_shares=self.sold,
            remaining_shares=self.remaining,
            buy_fees=self.buy_fees,
            sell_fees=self.sell_fees,
            dividends=self.dividends,
            net_pnl=net,
            return_rate=rate(net, self.cost_removed, _RATIO) if sale else None,
            open_run_id=self.first.run_id or None,
            open_node_id=self.first.main_node_id or None,
            close_run_id=(sale.run_id or None) if sale else None,
            close_node_id=(sale.main_node_id or None) if sale else None,
        )


def _position_cycles(
    snapshots: Sequence[BacktestDailySnapshot],
    orders: Sequence[BacktestOrderRecord],
    fills: Sequence[BacktestFillRecord],
    dividends: Sequence[BacktestDividendRecord],
) -> BacktestPositionCycles:
    names = {order.unit_id: order.unit_name for order in orders}
    by_day: defaultdict[date, list[BacktestFillRecord]] = defaultdict(list)
    pre_open: defaultdict[date, list[BacktestDividendRecord]] = defaultdict(list)
    for fill in fills:
        by_day[fill.trading_date].append(fill)
    for div in dividends:
        pre_open[div.ex_date].append(div)

    active: dict[PositionKey, _PositionCycle] = {}
    closed: list[BacktestPositionCycle] = []
    samples: list[TradeSample] = []
    for day, snapshot in enumerate(snapshots):
        for div in pre_open.get(snapshot.trading_date, ()):
            cycle = active[PositionKey(div.unit_id, div.security)]
            cycle.added += div.added_shares
            cycle.dividends += div.cash_payout
        for fill in by_day.get(snapshot.trading_date, ()):
            key = fill.position
            if fill.side == "buy":
                if key not in active:
                    active[key] = _PositionCycle(fill, day, names.get(key.unit_id, key.unit_id))
                cycle = active[key]
                cycle.bought += fill.shares
                cycle.buy_fees += fill.fee
                continue
            cycle = active[key]
            cycle.sold += sum(match.shares for match in fill.matches)
            cycle.sell_fees += fill.fee
            cycle.cost_removed += fill.cost_removed
            cycle.realized += _realized(fill)
            if cycle.remaining == 0:
                del active[key]
                row = cycle.row(day, fill)
                closed.append(row)
                first = cycle.first
                samples.append(
                    TradeSample(
                        first.fill_id,
                        row.net_pnl,
                        cycle.cost_removed,
                        first.filled_at,
                        first.trading_date,
                        row.held_days,
                    )
                )
    return BacktestPositionCycles(
        stats=trade_stats(samples, rate_quant=_RATIO, score_quant=_SCORE),
        closed=tuple(reversed(closed)),
        holding=tuple(cycle.row(len(snapshots) - 1) for cycle in reversed(active.values())),
    )


def trading_analysis(
    snapshots: Sequence[BacktestDailySnapshot],
    orders: Sequence[BacktestOrderRecord],
    fills: Sequence[BacktestFillRecord],
    fee_rules: Mapping[str, FeeRule],
    warnings: Sequence[UnsettledHoldingWarning],
    dividends: Sequence[BacktestDividendRecord] = (),
    *,
    starts_flat: bool = True,
    node_names: Mapping[tuple[str, str], str] | None = None,
    workflow_names: Mapping[str, str] | None = None,
) -> BacktestTradingAnalysis:
    """
    由账本的成交移除成本生成逐笔和原单统计。分布按实际匹配批次分摊净回款，末批承接分币尾差。
    空仓起步时按盘前权益、当日实际入账先后划分持仓周期，只有完成清仓的周期计入胜率。
    """
    resolved_node_names = node_names or {}
    resolved_workflow_names = workflow_names or {}
    by_security: defaultdict[Security, list[BacktestOrderRecord]] = defaultdict(list)
    by_asset: defaultdict[_Asset, list[BacktestOrderRecord]] = defaultdict(list)
    for order in orders:
        by_security[order.security].append(order)
        by_asset[_asset(order.security)].append(order)
    fees: defaultdict[_Asset, list[FeeSample]] = defaultdict(list)
    sales: defaultdict[_Asset, list[TradeSample]] = defaultdict(list)
    samples: list[TradeSample] = []
    portions: list[TradeSample] = []
    for fill in fills:
        asset = _asset(fill.position.security)
        fees[asset].append(_fee_sample(fill, fee_rules[fill.position.unit_id]))
        if fill.side != "sell":
            continue
        for _, match, net in _sell_fill_portions(fill):
            portions.append(
                TradeSample(fill.order_id, net - match.cost, match.cost, match.buy_at, match.buy_date, match.held_days)
            )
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
        position_cycles=_position_cycles(snapshots, orders, fills, dividends) if starts_flat else None,
        distributions=trade_distributions(portions),
        fees=fee_stats((sample for group in fees.values() for sample in group), samples),
        sessions=_sessions(orders),
        asset_fees=_asset_fees(by_asset, fee_rules, fees, sales),
        execution=_execution(orders),
        execution_by_security=tuple(
            BacktestSecurityExecution(security, _execution(items))
            for security, items in sorted(by_security.items(), key=lambda pair: -len(pair[1]))
        ),
        execution_by_asset={asset: _execution(items) for asset, items in by_asset.items()},
        impediments=_impediments(orders),
        nodes=_order_groups(orders, fills, resolved_node_names, resolved_workflow_names),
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
    *,
    node_names: Mapping[tuple[str, str], str] | None = None,
    workflow_names: Mapping[str, str] | None = None,
) -> BacktestAttribution:
    """
    用区间两端的持仓快照与区间内的账本流水解释权益变化。每笔流水分别进入一个单元和一只证券。
    """
    resolved_node_names = node_names or {}
    resolved_workflow_names = workflow_names or {}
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
    total_pnl = closing - opening
    by_security_rows = tuple(
        sorted(
            (group.row(opening, security=sec) for sec, group in by_security.items()),
            key=lambda row: -row.total_pnl,
        )
    )
    winners = [row.total_pnl for row in by_security_rows if row.total_pnl > ZERO]
    ex_top_one_pnl = total_pnl - (winners[0] if winners else ZERO)
    ex_top_three_pnl = total_pnl - sum(winners[:3], ZERO)
    return BacktestAttribution(
        start_date=start,
        end_date=end,
        opening_equity=opening,
        total_pnl=total_pnl,
        by_asset={asset: group.row(opening) for asset, group in by_asset.items()},
        by_unit=tuple(
            sorted((group.row(opening, unit_id=uid) for uid, group in by_unit.items()), key=lambda row: -row.total_pnl)
        ),
        by_security=by_security_rows,
        positive_security_count=len(winners),
        negative_security_count=sum(1 for row in by_security_rows if row.total_pnl < ZERO),
        ex_top_one_pnl=ex_top_one_pnl,
        ex_top_one_return=rate(ex_top_one_pnl, opening, _RATIO),
        ex_top_three_pnl=ex_top_three_pnl,
        ex_top_three_return=rate(ex_top_three_pnl, opening, _RATIO),
        by_node=_node_contributions(fills, opening, resolved_node_names, resolved_workflow_names),
    )
