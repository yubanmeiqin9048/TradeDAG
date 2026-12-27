"""
外部人工成交的确定性分摊；只接受调用方已排除本地未知原单的成交。
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from tradedag_sdk.terminal import ExternalOrderRef
from tradedag_sdk.types import BEIJING, PositionKey, Problem, Rejected, Security, is_etf_security

from tradedag.kernel.rules import CENT, ZERO, cumulative_fee
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.trading.ledger._sql import ExternalLotDeduction, ExternalLotRecord, PortfolioStore
from tradedag.trading.ledger.state import plan_lot_consumptions
from tradedag.trading.models import (
    AccountSnapshot,
    ExternalAllocation,
    ExternalFill,
    ExternalTrade,
    FeeRule,
    Lot,
    LotConsumption,
    Reservation,
)


def external_identity(fill: ExternalFill) -> str:
    """
    成交身份包含账户、原委托日、合同号、成交日及原始成交编号。
    """
    ref = fill.reference
    return json.dumps(
        [ref.account_id, ref.order_date.isoformat(), ref.contract_number, fill.fill_date.isoformat(), fill.fill_id]
    )


def split_integer(total: int, weights: dict[str, int]) -> dict[str, int]:
    """
    按整数权重用最大余数法分摊，余数相同按调用方稳定顺序分配。
    """
    denominator = sum(weights.values())
    if total < 0 or any(v < 0 for v in weights.values()) or (total and not denominator):
        raise Rejected(Problem("insufficient_assets", "没有足够未预占资源可供分摊"))
    result = {k: total * v // denominator if denominator else 0 for k, v in weights.items()}
    ranked = sorted(weights, key=lambda k: -(total * weights[k] % denominator)) if denominator else []
    for key in ranked[: total - sum(result.values())]:
        result[key] += 1
    return result


def _deduct_external_lots(lots: tuple[ExternalLotRecord, ...], shares: int) -> list[ExternalLotDeduction]:
    deductions: list[ExternalLotDeduction] = []
    remaining = shares
    for external_lot in lots:
        take = min(remaining, external_lot.shares)
        if take:
            deductions.append(ExternalLotDeduction(external_lot.lot_id, take))
        remaining -= take
        if not remaining:
            break
    return deductions


def _incremental_fee(rule: FeeRule, amount: Decimal, fill: ExternalFill) -> Decimal:
    return cumulative_fee(rule, fill.side, amount + fill.amount, fill.security) - cumulative_fee(
        rule, fill.side, amount, fill.security
    )


class ExternalSettlementMixin:
    """
    人工成交的资金来源、持仓去向和费用依据在调用方事务内一次固定。
    """

    store: PortfolioStore

    def lots(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Lot, ...]:
        """
        返回仍有份额的批次；已清仓批次不参与 FIFO 和持有日数。
        """
        return self.store.list_active_lots(tx, unit_ids)

    def active_reservations(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> tuple[Reservation, ...]:
        """
        返回当前处于 active 状态的实盘在途预占。
        """
        return self.store.list_active_reservations(tx, exclude_order_id=exclude_order_id)

    def external_trades(self, tx: ReadTx) -> tuple[ExternalTrade, ...]:
        """
        只读已入账记录，页面不重新采集或重新分配人工成交。
        """
        return self.store.list_external_trades(tx)

    def establish_external_fees(self, tx: WriteTx, fills: tuple[ExternalFill, ...]) -> None:
        """
        基准前成交只固定同委托累计计费依据，不重复调整现金或份额。
        """
        if not fills:
            return
        rule = self.store.get_fee_rule(tx)
        if rule is None:
            raise Rejected(Problem("missing_input", "基准成交需要账户费用规则"))
        amounts: dict[ExternalOrderRef, Decimal] = {}
        for fill in fills:
            amounts[fill.reference] = amounts.get(fill.reference, ZERO) + fill.amount
        self.store.record_external_order_fees(tx, tuple((ref, amount, rule) for ref, amount in amounts.items()))

    def establish_external_baseline(self, tx: WriteTx, account: AccountSnapshot) -> None:
        """
        核清既有归属后建立未分配资产基准；已有基准不能被余额覆盖。
        """
        if self.store.get_external_cash(tx) is not None:
            return
        if account.available_cash is None or account.frozen_cash is None:
            raise Rejected(Problem("read_failed", "建立基准需要有效现金证据"))
        owned_cash = self.store.total_unit_cash(tx)
        cash = account.available_cash + account.frozen_cash - owned_cash
        owned: Counter[Security] = Counter()
        mature: Counter[Security] = Counter()
        today = account.received_at.astimezone(BEIJING).date()
        live_ids = self.store.list_unit_cashes(tx)
        for lot in self.lots(tx, ()):
            if lot.position.unit_id not in live_ids:
                continue
            owned[lot.position.security] += lot.remaining_shares
            if lot.is_sellable_on(today):
                mature[lot.position.security] += lot.remaining_shares
        actual = {h.security: h for h in account.holdings}
        if cash < 0 or any(s not in actual or actual[s].shares < q for s, q in owned.items()):
            raise Rejected(Problem("blocked", "基准账户与既有归属不符，请先核对"))
        seeds: list[ExternalLotRecord] = []
        for holding in account.holdings:
            quantity = holding.shares - owned[holding.security]
            mature_total = holding.sellable_shares + holding.frozen_sell_shares
            if mature_total > holding.shares or mature_total < mature[holding.security]:
                raise Rejected(Problem("blocked", "基准可卖、冻结与既有批次不符，请先核对"))
            sellable = min(quantity, mature_total - mature[holding.security])
            for shares, bought in ((sellable, today - timedelta(days=1)), (quantity - sellable, today)):
                if shares:
                    seeds.append(ExternalLotRecord(uuid4().hex, holding.security, bought, shares))
        self.store.save_external_baseline(tx, cash, tuple(seeds))

    def manual_fills_cash_delta(self, tx: ReadTx, fills: tuple[ExternalFill, ...]) -> Decimal:
        """
        按现有原单累计与账户费用规则计算一批新人工成交的规则现金净变动，不写入数据库。

        :param tx: 调用方事务句柄。
        :param fills: 按时间顺序排列的待入账外部人工成交。
        :return: 卖入减费与买入加费汇总后的现金净变动，单位元。
        :raises Rejected: 存在新原委托且尚未配置账户费用规则。
        """
        if not fills:
            return ZERO
        default_rule: FeeRule | None = None
        orders: dict[ExternalOrderRef, tuple[Decimal, FeeRule]] = {}
        delta = ZERO
        for fill in fills:
            state = orders.get(fill.reference)
            if state is None:
                previous = self.store.get_external_order_fee_state(tx, fill.reference)
                if previous is not None:
                    state = previous.cumulative_amount, previous.fee_rule
                else:
                    if default_rule is None:
                        stored = self.store.get_fee_rule(tx)
                        if stored is None:
                            raise Rejected(Problem("missing_input", "人工成交归属需要账户费用规则"))
                        default_rule = stored
                    state = ZERO, default_rule
            amount, rule = state
            side = fill.side
            fee = _incremental_fee(rule, amount, fill)
            orders[fill.reference] = (amount + fill.amount, rule)
            delta += fill.amount - fee if side == "sell" else -(fill.amount + fee)
        return delta

    def stage_external_cash_for_fills(
        self, tx: WriteTx, fills: tuple[ExternalFill, ...], measured_total_cash: Decimal
    ) -> tuple[Decimal, Decimal]:
        """
        在分摊本轮新人工成交前，将区间现金同步差额先作用于未分配现金（最低归零），不修改已归属单元。

        :param tx: 调用方核对写事务句柄；后续失败时随事务回滚。
        :param fills: 按时间顺序排列的本轮新外部人工成交。
        :param measured_total_cash: 终端实测总现金（可用加冻结），单位元。
        :return: 同步前未分配现金与本区间现金同步差额（元）。
        :raises Rejected: 尚未建立未分配资产基准或缺少费用规则。
        """
        unassigned_before = self.store.get_external_cash(tx)
        if unassigned_before is None:
            raise Rejected(Problem("blocked", "尚未建立账户成交基准"))
        owned_before = self.store.total_unit_cash(tx)
        net_manual = self.manual_fills_cash_delta(tx, fills)
        sync_delta = measured_total_cash - (owned_before + unassigned_before + net_manual)
        staged = max(ZERO, unassigned_before + sync_delta)
        if staged != unassigned_before:
            self.store.set_external_cash(tx, staged)
            self.store.bump_resource_revision(tx)
        return unassigned_before, sync_delta

    def apply_external_fill(self, tx: WriteTx, fill: ExternalFill) -> tuple[ExternalAllocation, ...]:
        """
        按未预占资源分摊一笔新人工成交；缺资源或日期证据抛错，由调用方回滚并阻断新委托。
        调用方须已在同一写事务内去重，成交已由终端适配层校验身份、方向、数量、金额和市场。
        """
        identity = external_identity(fill)
        unassigned = self.store.get_external_cash(tx)
        if unassigned is None:
            raise Rejected(Problem("blocked", "尚未建立账户成交基准"))
        previous = self.store.get_external_order_fee_state(tx, fill.reference)
        if previous is not None:
            amount, rule = previous.cumulative_amount, previous.fee_rule
        else:
            stored = self.store.get_fee_rule(tx)
            if stored is None:
                raise Rejected(Problem("missing_input", "人工成交归属需要账户费用规则"))
            amount, rule = ZERO, stored
        side = fill.side
        fee = _incremental_fee(rule, amount, fill)
        security = fill.security
        units = self.store.list_unit_cashes(tx)
        reservations = self.active_reservations(tx)
        new_external_lot: ExternalLotRecord | None = None
        external_lot_deductions: list[ExternalLotDeduction] = []
        unit_lot_consumptions: list[LotConsumption] = []
        if side == "buy":
            total = int((fill.amount + fee) / CENT)
            reserved = {uid: sum((r.cash for r in reservations if r.position.unit_id == uid), ZERO) for uid in units}
            weights = {uid: int(max(ZERO, cash - reserved[uid]) / CENT) for uid, cash in units.items()}
            own = min(total, int(unassigned / CENT))
            if total - own > sum(weights.values()):
                raise Rejected(Problem("insufficient_assets", "人工买入不能挪用在途预占现金"))
            funding = {"": own, **split_integer(total - own, weights)}
            fees = split_integer(int(fee / CENT), funding)
            allocations = tuple(
                ExternalAllocation(
                    uid, fill.quantity if uid == "" else 0, (cents - fees[uid]) * CENT, fees[uid] * CENT, -cents * CENT
                )
                for uid, cents in funding.items()
            )
            new_external_lot = ExternalLotRecord(identity, security, fill.fill_date, fill.quantity)
        else:
            is_etf = is_etf_security(security)
            mature_available: dict[str, int] = {}
            same_day_available: dict[str, int] = {}
            for uid in units:
                unit_lots = [lot for lot in self.lots(tx, (uid,)) if lot.position.security == security]
                mature_qty = sum(lot.remaining_shares for lot in unit_lots if lot.trading_date < fill.fill_date)
                same_day_qty = (
                    sum(lot.remaining_shares for lot in unit_lots if lot.trading_date == fill.fill_date)
                    if is_etf
                    else 0
                )
                reserved = sum(r.shares for r in reservations if r.position == PositionKey(uid, security))
                mature_unreserved = max(0, mature_qty - reserved)
                total_unreserved = max(0, mature_qty + same_day_qty - reserved)
                mature_available[uid] = mature_unreserved
                same_day_available[uid] = total_unreserved - mature_unreserved
            mature_external_lots = self.store.list_external_lots_for_consumption(
                tx, security, fill.fill_date, mature=True
            )
            same_day_external_lots = (
                tuple(
                    lot
                    for lot in self.store.list_external_lots_for_consumption(tx, security, fill.fill_date, mature=False)
                    if lot.bought == fill.fill_date
                )
                if is_etf
                else ()
            )
            remaining_need = fill.quantity
            own_mature = min(remaining_need, sum(lot.shares for lot in mature_external_lots))
            remaining_need -= own_mature
            unit_mature_total = sum(mature_available.values())
            if remaining_need <= unit_mature_total:
                unit_mature_take = split_integer(remaining_need, mature_available)
                remaining_need = 0
            else:
                unit_mature_take = dict(mature_available)
                remaining_need -= unit_mature_total
            own_same_day = 0
            unit_same_day_take: dict[str, int] = {}
            if remaining_need > 0 and is_etf:
                own_same_day = min(remaining_need, sum(lot.shares for lot in same_day_external_lots))
                remaining_need -= own_same_day
                if remaining_need > 0:
                    if remaining_need > sum(same_day_available.values()):
                        raise Rejected(Problem("insufficient_assets", "人工卖出不能挪用预占或成交日不可卖份额"))
                    unit_same_day_take = split_integer(remaining_need, same_day_available)
                    remaining_need = 0
            if remaining_need > 0:
                raise Rejected(Problem("insufficient_assets", "人工卖出不能挪用预占或成交日不可卖份额"))
            quantities = {
                "": own_mature + own_same_day,
                **{uid: unit_mature_take.get(uid, 0) + unit_same_day_take.get(uid, 0) for uid in units},
            }
            amounts = split_integer(int(fill.amount / CENT), quantities)
            fees = split_integer(int(fee / CENT), quantities)
            allocations = tuple(
                ExternalAllocation(uid, q, amounts[uid] * CENT, fees[uid] * CENT, (amounts[uid] - fees[uid]) * CENT)
                for uid, q in quantities.items()
            )
            external_lot_deductions.extend(_deduct_external_lots(mature_external_lots, own_mature))
            external_lot_deductions.extend(_deduct_external_lots(same_day_external_lots, own_same_day))
            for uid, q in quantities.items():
                if uid and q:
                    pos_key = PositionKey(uid, security)
                    unit_lots_now = self.lots(tx, (uid,))
                    pre_shares = sum(lot.remaining_shares for lot in unit_lots_now if lot.position == pos_key)
                    self.store.ensure_day_start_position(
                        tx,
                        unit_id=uid,
                        cycle_id=None,
                        trading_date=fill.fill_date,
                        security=security,
                        shares=pre_shares,
                    )
                    _, consumptions = plan_lot_consumptions(
                        unit_lots_now,
                        pos_key,
                        q,
                        fill.fill_date,
                        allow_same_day_etf=True,
                    )
                    unit_lot_consumptions.extend(consumptions)
        unit_cash_updates: list[tuple[str, Decimal]] = []
        new_external_cash: Decimal | None = None
        for allocation in allocations:
            if allocation.unit_id:
                unit_cash_updates.append((allocation.unit_id, units[allocation.unit_id] + allocation.cash_delta))
            else:
                new_external_cash = unassigned + allocation.cash_delta
        self.store.record_external_fill(
            tx,
            identity=identity,
            fill=fill,
            allocations=allocations,
            cumulative_order_amount=amount + fill.amount,
            fee_rule=rule,
            unit_cash_updates=tuple(unit_cash_updates),
            new_external_cash=new_external_cash,
            new_external_lot=new_external_lot,
            external_lot_deductions=tuple(external_lot_deductions),
            unit_lot_consumptions=tuple(unit_lot_consumptions),
        )
        self.store.bump_resource_revision(tx)
        return allocations


__all__ = [
    "ExternalSettlementMixin",
    "external_identity",
    "split_integer",
]
