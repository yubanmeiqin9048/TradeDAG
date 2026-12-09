"""
外部人工成交的确定性分摊；只接受调用方已排除本地未知原单的成交。
"""

import json
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal, cast
from uuid import uuid4

from pydantic import TypeAdapter

from app.plugin_api.terminal import FillEvidence
from app.plugin_api.terminal import Side as TerminalSide
from contracts.common import PositionKey, Problem, Rejected, Security, Side
from contracts.ledger import AccountSnapshot, ExternalAllocation, ExternalTrade, FeeRule
from contracts.runtime import ReadTx, WriteTx
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn

from .book import BEIJING, ZERO
from .settlement import CENT, Settlement


def _side(fill: FillEvidence) -> Side:
    # 方向缺失的成交已在终端活动边界拒绝。
    return cast(TerminalSide, fill.side).value


def _security(fill: FillEvidence) -> Security:
    # 北交所等不支持市场已在终端活动边界拒绝。
    return Security(cast(Literal["SH", "SZ"], fill.security.exchange.value), fill.security.code)


def external_identity(fill: FillEvidence) -> str:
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


class ExternalSettlement(Settlement):
    """
    人工成交的资金来源、持仓去向和费用依据在调用方事务内一次固定。
    """

    def external_trades(self, tx: ReadTx) -> tuple[ExternalTrade, ...]:
        """
        只读已入账记录，页面不重新采集或重新分配人工成交。
        """
        result = []
        for identity, evidence, allocation in legacy_read_conn(tx).execute(
            "SELECT id,evidence,allocation FROM wb_external_fill ORDER BY rowid DESC"
        ):
            fill = TypeAdapter(FillEvidence).validate_json(evidence)
            result.append(
                ExternalTrade(
                    identity,
                    fill.reference.order_date,
                    fill.reference.contract_number,
                    fill.fill_date,
                    fill.fill_id,
                    _security(fill),
                    _side(fill),
                    cast(datetime, fill.occurred_at),
                    TypeAdapter(tuple[ExternalAllocation, ...]).validate_json(allocation),
                )
            )
        return tuple(result)

    def establish_external_fees(self, tx: WriteTx, fills: tuple[FillEvidence, ...]) -> None:
        """
        基准前成交只固定同委托累计计费依据，不重复调整现金或份额。
        """
        if not fills:
            return
        conn = legacy_write_conn(tx)
        stored = conn.execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
        if stored is None:
            raise Rejected(Problem("missing_input", "基准成交需要账户费用规则"))
        amounts: dict[str, Decimal] = {}
        for fill in fills:
            key = TypeAdapter(type(fill.reference)).dump_json(fill.reference).decode()
            amounts[key] = amounts.get(key, ZERO) + fill.amount
        conn.executemany(
            "INSERT INTO wb_external_order VALUES(?,?,?)",
            ((key, str(amount), stored[0]) for key, amount in amounts.items()),
        )

    def establish_external_baseline(self, tx: WriteTx, account: AccountSnapshot) -> None:
        """
        核清既有归属后建立未分配资产基准；已有基准不能被余额覆盖。
        """
        conn = legacy_write_conn(tx)
        if conn.execute("SELECT 1 FROM wb_external_cash").fetchone():
            return
        if account.available_cash is None or account.frozen_cash is None:
            raise Rejected(Problem("read_failed", "建立基准需要有效现金证据"))
        owned_cash = sum((Decimal(row[0]) for row in conn.execute("SELECT cash FROM wb_unit")), ZERO)
        cash = account.available_cash + account.frozen_cash - owned_cash
        owned: Counter[Security] = Counter()
        mature: Counter[Security] = Counter()
        today = account.received_at.astimezone(BEIJING).date()
        for lot in self.lots(tx, ()):
            owned[lot.position.security] += lot.remaining_shares
            if lot.trading_date < today:
                mature[lot.position.security] += lot.remaining_shares
        actual = {h.security: h for h in account.holdings}
        if cash < 0 or any(s not in actual or actual[s].shares < q for s, q in owned.items()):
            raise Rejected(Problem("blocked", "基准账户与既有归属不符，请先核对"))
        conn.execute("INSERT INTO wb_external_cash VALUES(1,?)", (str(cash),))
        for holding in account.holdings:
            quantity = holding.shares - owned[holding.security]
            mature_total = holding.sellable_shares + holding.frozen_sell_shares
            if mature_total > holding.shares or mature_total < mature[holding.security]:
                raise Rejected(Problem("blocked", "基准可卖、冻结与既有批次不符，请先核对"))
            sellable = min(quantity, mature_total - mature[holding.security])
            for shares, bought in ((sellable, today - timedelta(days=1)), (quantity - sellable, today)):
                if shares:
                    conn.execute(
                        "INSERT INTO wb_external_lot VALUES(?,?,?,?,?)",
                        (uuid4().hex, holding.security.market, holding.security.code, bought.isoformat(), shares),
                    )

    def manual_fills_cash_delta(self, tx: ReadTx, fills: tuple[FillEvidence, ...]) -> Decimal:
        """
        按现有原单累计与账户费用规则计算一批新人工成交的规则现金净变动，不写入数据库。

        :param tx: 调用方事务句柄。
        :param fills: 按时间顺序排列的待入账外部人工成交。
        :return: 卖入减费与买入加费汇总后的现金净变动，单位元。
        :raises Rejected: 存在新原委托且尚未配置账户费用规则。
        """
        if not fills:
            return ZERO
        conn = legacy_read_conn(tx)
        default_rule: FeeRule | None = None
        orders: dict[str, tuple[Decimal, FeeRule]] = {}
        delta = ZERO
        for fill in fills:
            order_key = TypeAdapter(type(fill.reference)).dump_json(fill.reference).decode()
            state = orders.get(order_key)
            if state is None:
                previous = conn.execute("SELECT amount,rule FROM wb_external_order WHERE id=?", (order_key,)).fetchone()
                if previous:
                    state = Decimal(previous[0]), TypeAdapter(FeeRule).validate_json(previous[1])
                else:
                    if default_rule is None:
                        stored = conn.execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
                        if stored is None:
                            raise Rejected(Problem("missing_input", "人工成交归属需要账户费用规则"))
                        default_rule = TypeAdapter(FeeRule).validate_json(stored[0])
                    state = ZERO, default_rule
            amount, rule = state
            side = _side(fill)
            fee = self.cumulative_fee(rule, side, amount + fill.amount) - self.cumulative_fee(rule, side, amount)
            orders[order_key] = (amount + fill.amount, rule)
            delta += fill.amount - fee if side == "sell" else -(fill.amount + fee)
        return delta

    def stage_external_cash_for_fills(
        self, tx: WriteTx, fills: tuple[FillEvidence, ...], measured_total_cash: Decimal
    ) -> tuple[Decimal, Decimal]:
        """
        在分摊本轮新人工成交前，将区间现金同步差额先作用于未分配现金（最低归零），不修改已归属单元。

        :param tx: 调用方核对写事务句柄；后续失败时随事务回滚。
        :param fills: 按时间顺序排列的本轮新外部人工成交。
        :param measured_total_cash: 终端实测总现金（可用加冻结），单位元。
        :return: 同步前未分配现金与本区间现金同步差额（元）。
        :raises Rejected: 尚未建立未分配资产基准或缺少费用规则。
        """
        conn = legacy_write_conn(tx)
        row = conn.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if row is None:
            raise Rejected(Problem("blocked", "尚未建立账户成交基准"))
        unassigned_before = Decimal(row[0])
        owned_before = sum((Decimal(r[0]) for r in conn.execute("SELECT cash FROM wb_unit")), ZERO)
        net_manual = self.manual_fills_cash_delta(tx, fills)
        sync_delta = measured_total_cash - (owned_before + unassigned_before + net_manual)
        staged = max(ZERO, unassigned_before + sync_delta)
        if staged != unassigned_before:
            conn.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(staged),))
            conn.execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")
        return unassigned_before, sync_delta

    def apply_external_fill(self, tx: WriteTx, fill: FillEvidence) -> tuple[ExternalAllocation, ...]:
        """
        按未预占资源分摊一笔新人工成交；缺资源或日期证据抛错，由调用方回滚并阻断新委托。
        调用方须已在同一写事务内去重，成交已由终端适配层校验身份、方向、数量、金额和市场。
        """
        conn = legacy_write_conn(tx)
        identity = external_identity(fill)
        row = conn.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if row is None:
            raise Rejected(Problem("blocked", "尚未建立账户成交基准"))
        unassigned = Decimal(row[0])
        order_key = TypeAdapter(type(fill.reference)).dump_json(fill.reference).decode()
        previous = conn.execute("SELECT amount,rule FROM wb_external_order WHERE id=?", (order_key,)).fetchone()
        if previous:
            amount, rule = Decimal(previous[0]), TypeAdapter(FeeRule).validate_json(previous[1])
        else:
            stored = conn.execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
            if stored is None:
                raise Rejected(Problem("missing_input", "人工成交归属需要账户费用规则"))
            amount, rule = ZERO, TypeAdapter(FeeRule).validate_json(stored[0])
        side = _side(fill)
        fee = self.cumulative_fee(rule, side, amount + fill.amount) - self.cumulative_fee(rule, side, amount)
        security = _security(fill)
        units = {uid: Decimal(cash) for uid, cash in conn.execute("SELECT id,cash FROM wb_unit ORDER BY rowid")}
        reservations = [r for r in self.reservations(tx, ()) if r.status == "active"]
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
            conn.execute(
                "INSERT INTO wb_external_lot VALUES(?,?,?,?,?)",
                (identity, security.market, security.code, fill.fill_date.isoformat(), fill.quantity),
            )
        else:
            available: dict[str, int] = {}
            for uid in units:
                quantity = sum(
                    l.remaining_shares
                    for l in self.lots(tx, (uid,))
                    if l.position.security == security and l.trading_date < fill.fill_date
                )
                reserved = sum(r.shares for r in reservations if r.position == PositionKey(uid, security))
                available[uid] = max(0, quantity - reserved)
            lots = conn.execute(
                "SELECT id,shares FROM wb_external_lot WHERE market=? AND code=? AND bought<? AND shares>0 ORDER BY bought,rowid",
                (security.market, security.code, fill.fill_date.isoformat()),
            ).fetchall()
            own = min(fill.quantity, sum(row[1] for row in lots))
            if fill.quantity - own > sum(available.values()):
                raise Rejected(Problem("insufficient_assets", "人工卖出不能挪用预占或成交日不可卖份额"))
            quantities = {"": own, **split_integer(fill.quantity - own, available)}
            amounts = split_integer(int(fill.amount / CENT), quantities)
            fees = split_integer(int(fee / CENT), quantities)
            allocations = tuple(
                ExternalAllocation(uid, q, amounts[uid] * CENT, fees[uid] * CENT, (amounts[uid] - fees[uid]) * CENT)
                for uid, q in quantities.items()
            )
            remaining = own
            for lid, quantity in lots:
                take = min(remaining, quantity)
                conn.execute("UPDATE wb_external_lot SET shares=shares-? WHERE id=?", (take, lid))
                remaining -= take
            for uid, q in quantities.items():
                if uid and q:
                    self._consume_lots(tx, PositionKey(uid, security), q, fill.fill_date)
        for allocation in allocations:
            if allocation.unit_id:
                conn.execute(
                    "UPDATE wb_unit SET cash=? WHERE id=?",
                    (str(units[allocation.unit_id] + allocation.cash_delta), allocation.unit_id),
                )
            else:
                conn.execute(
                    "UPDATE wb_external_cash SET cash=? WHERE id=1", (str(unassigned + allocation.cash_delta),)
                )
        conn.execute(
            "INSERT INTO wb_external_order VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET amount=excluded.amount",
            (order_key, str(amount + fill.amount), TypeAdapter(FeeRule).dump_json(rule).decode()),
        )
        conn.execute(
            "INSERT INTO wb_external_fill VALUES(?,?,?)",
            (
                identity,
                TypeAdapter(FillEvidence).dump_json(fill).decode(),
                TypeAdapter(tuple[ExternalAllocation, ...]).dump_json(allocations).decode(),
            ),
        )
        conn.execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")
        return allocations
